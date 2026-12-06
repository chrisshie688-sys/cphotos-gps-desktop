from __future__ import annotations

import argparse
import bisect
import copy
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ..db import InventoryDatabase
from ..exiftool import resolve_exiftool
from ..indexer import MediaIndexer
from ..locations import CityLocationResolver
from ..thumbnails import ThumbnailService
from .matching import load_candidates, nearest_pairs
from .store import Store
from .writer import DurableWriter, InstanceLock
from .scanning import run_scan
from .geocoding import GoogleGeocoder
from .geocode_usage import GeocodeUsage
from .immich import ImmichSync
from .. import __version__

ASSETS = Path(__file__).with_name('static')
# A fixed table, not mimetypes: on Windows mimetypes reads the registry, and a
# wrong .js entry there plus nosniff would leave the whole interface blank.
STATIC_TYPES = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml'}
STATIC_FILES = {'index.html','app.js','app.css','map.js','folders.js','brand.svg','gallery.js','immich.js','platform.js'}
VIDEO_TYPES = {'.mp4': 'video/mp4', '.m4v': 'video/mp4', '.mov': 'video/quicktime', '.webm': 'video/webm',
               '.ogv': 'video/ogg', '.3gp': 'video/3gpp', '.avi': 'video/x-msvideo', '.mkv': 'video/x-matroska'}


def platform_name():
    """The words the interface uses for Finder, the credential store and shortcut keys."""
    return 'mac' if sys.platform == 'darwin' else 'windows' if sys.platform == 'win32' else 'linux'


def thumbnail_exiftool(configured):
    """The frozen Windows app keeps exiftool.exe in its bundle, not on PATH."""
    try:
        return resolve_exiftool(configured)
    except FileNotFoundError:
        return None


class Workbench:
    def __init__(self, directory, exiftool=None, *, start_worker=True):
        self.store = Store(directory)
        self.exiftool = exiftool
        self.token = secrets.token_urlsafe(32)
        self.desktop = False
        self.thumbnails = ThumbnailService(self.store.path, exiftool_path=thumbnail_exiftool(exiftool))
        self.cities = CityLocationResolver()
        self.geocode_usage = GeocodeUsage(self.store.directory / 'google-usage.sqlite3')
        self.geocoder = GoogleGeocoder(usage=self.geocode_usage, settings_path=self.store.directory / 'google-key-state.json')
        self.immich = ImmichSync(self.store)
        self.writer = DurableWriter(self.store, executable=exiftool)
        self.mutation = threading.RLock()
        self.stop = threading.Event()
        self.scan = None
        self.scan_thread = None
        self.scan_cancel = threading.Event()
        self.worker_error = None
        self.epoch = 0
        self.snapshots = {}
        self.snapshot_locks = {name: threading.Lock() for name in ('inventory', 'folders')}
        self.match_cache = {}
        self.plans = {}
        self.worker = threading.Thread(target=self._worker, daemon=True)
        if start_worker:
            self.worker.start()

    def close(self):
        self.immich.close()
        self.stop.set()
        self.scan_cancel.set()
        if self.worker.is_alive():
            self.worker.join(timeout=10)
        if self.scan_thread:
            self.scan_thread.join(timeout=10)

    def _worker(self):
        while not self.stop.is_set():
            try:
                with self.mutation:
                    if not self.scan_thread or not self.scan_thread.is_alive():
                        if self.writer.step():
                            self.invalidate()
            except Exception as error:
                self.worker_error = str(error)
                return  # Disk/journal failures are never silently retried.
            self.stop.wait(.5)

    def invalidate(self):
        self.epoch += 1
        self.match_cache.clear()
        self.plans.clear()

    def _snapshot(self, name, loader):
        # Coalesce concurrent reads. A write/scan invalidates the snapshot by
        # revision; an active scan also expires it to show incremental progress.
        with self.snapshot_locks[name]:
            epoch = self.epoch
            cached = self.snapshots.get(name)
            scanning = self.scan_thread and self.scan_thread.is_alive()
            if cached and cached[0] == epoch and (not scanning or time.monotonic() - cached[1] < 2):
                return cached[0], cached[2]
            value = loader()
            self.snapshots[name] = (epoch, time.monotonic(), value)
            return epoch, value

    def status(self):
        epoch, inventory = self._snapshot('inventory', self.store.inventory_summary)
        result = copy.deepcopy(inventory)
        health = self.store.source_health()
        for root in result['roots']:
            root['availability'] = health.get(root['id'], 'unreadable')
        result.update(scan=self.scan, epoch=epoch, saving=self.store.saving_summary())
        result['saving']['error'] = self.worker_error or result['saving']['error']
        result['saving']['waiting'] = self.writer.waiting
        failed_root = result['saving'].get('failed_root_id')
        result['saving']['source_offline'] = failed_root is not None and health.get(failed_root, 'unreadable') != 'online'
        return result

    def folders(self):
        return self._snapshot('folders', self.store.folders)[1]

    def start_scan(self, root_ids=None):
        with self.mutation:
            if self.scan_thread and self.scan_thread.is_alive():
                raise ValueError('資料庫正在更新')
            with InventoryDatabase(self.store.path, read_only=True) as db:
                roots = db.roots()
            ids = root_ids if root_ids is not None else [r['id'] for r in roots]
            if not ids:
                raise ValueError('請先加入照片資料夾')
            if not isinstance(ids, list) or any(type(i) is not int for i in ids) or not set(ids) <= {r['id'] for r in roots}:
                raise ValueError('照片來源無效')
            health = self.store.source_health()
            for root in roots:
                if root['id'] in ids and health[root['id']] in ('offline', 'unreadable'):
                    raise ValueError(f'無法讀取來源：{root["path"]}。請先連接 NAS 或外接硬碟，並確認資料夾權限，再按更新索引。')
            self.invalidate()
            self.scan_cancel.clear()
            self.scan = {'state':'running','phase':'enumerating','total':None,'processed':0,'enumerated':0}
            def run():
                try:
                    run_scan(self.store,[r for r in roots if r['id'] in ids],self.scan_cancel,
                        lambda value:setattr(self,'scan',value),self.exiftool)
                finally:
                    with self.mutation:
                        self.invalidate()
            self.scan_thread = threading.Thread(target=run,daemon=True)
            self.scan_thread.start()

    def resume_scans(self):
        # Kept for callers of the initial development build; scans are now always explicit.
        return

    def preview(self, hours, same_day):
        if not .25 <= hours <= 24:
            raise ValueError('時間範圍須為 0.25–24 小時')
        with self.mutation:
            with InventoryDatabase(self.store.path, read_only=True) as db:
                roots = db.roots()
            for root in roots:
                try:
                    self.store.check_root(root['id'])
                except FileNotFoundError as error:
                    raise ValueError('照片來源離線；重新連接後請更新索引') from error
            if not roots or any(r['status'] != 'complete' for r in roots) or (self.scan_thread and self.scan_thread.is_alive()):
                raise ValueError('請先完成資料庫索引，再建立全庫配對')
            if same_day not in self.match_cache:
                self.match_cache[same_day] = nearest_pairs(load_candidates(self.store),same_day)
            total,pairs,anchors = self.match_cache[same_day]
            count = bisect.bisect_right([p['delta'] for p in pairs],hours*3600)
            token = uuid.uuid4().hex
            self.plans[token] = {'epoch':self.epoch,'pairs':pairs,'count':count}
            while len(self.plans)>8:
                del self.plans[next(iter(self.plans))]
            examples = [dict(pair) for pair in pairs[:min(count,6)]]
            ids = {p[k] for p in examples for k in ('id','anchor')}
            if ids:
                with InventoryDatabase(self.store.path, read_only=True) as db:
                    rows = {row['id']: row for row in db.connection.execute(f'''
                                 SELECT m.id,r.path root_path,m.relative_path,m.media_kind
                                 FROM media_index m JOIN root r ON r.id=m.root_id
                                 WHERE m.id IN ({','.join('?' for _ in ids)})''', tuple(ids))}
                for example in examples:
                    target,anchor = rows[example['id']],rows[example['anchor']]
                    example['target_path'] = str(Path(target['root_path']) / target['relative_path'])
                    example['anchor_path'] = str(Path(anchor['root_path']) / anchor['relative_path'])
                    # The UI shows a play badge and streams the file only for videos.
                    example['target_kind'] = target['media_kind']
                    example['anchor_kind'] = anchor['media_kind']
            return {'token':token,'total':total,'matched':count,'anchors':anchors,
                    'percent':round(count/total*100,1) if total else None,'examples':examples}

    def video(self, media_id):
        """Resolve an indexed video to its file for streaming; images are never served raw."""
        with InventoryDatabase(self.store.path, read_only=True) as db:
            media = db.media_file(media_id)
        if media.get('media_kind') != 'video':
            raise ValueError('此項目不是影片')
        source = ThumbnailService._safe_source(media)
        return source,VIDEO_TYPES.get(source.suffix.lower(),'video/mp4')

    def submit(self, payload):
        with self.mutation:
            if self.worker_error:
                raise ValueError(self.worker_error)
            request_id = payload['request_id']
            if payload.get('kind') == 'sync':
                # Honor idempotency even when the preview was invalidated after successful submission.
                with self.store.connect() as db:
                    previous = db.execute('SELECT 1 FROM wb_request WHERE id=?',(request_id,)).fetchone()
                if previous:
                    return self.store.submit(request_id,payload,[])
                plan = self.plans.get(payload.get('token'))
                if not plan or plan['epoch'] != self.epoch:
                    raise ValueError('照片庫已變動，請重新預覽配對')
                entries = [(p['id'],p['latitude'],p['longitude'],'') for p in plan['pairs'][:plan['count']]]
                result = self.store.submit(request_id,payload,entries)
            else:
                result = self.store.submit(request_id,payload)
            self.invalidate()
            return result

    def retry_failed(self, flight_id):
        with self.mutation:
            result=self.store.retry_failed_write(flight_id)
            self.writer.retry_at = 0
            self.invalidate()
            return result

    def skip_failed(self, flight_id):
        with self.mutation:
            result=self.store.skip_unchanged_failed_photo(flight_id)
            self.invalidate()
            return result


def choose_directory():
    if sys.platform == 'darwin':
        result = subprocess.run(['osascript','-e','POSIX path of (choose folder with prompt "選擇照片資料夾")'],
                                capture_output=True,text=True,timeout=180)
        return result.stdout.strip() if result.returncode == 0 else None
    if getattr(sys, 'frozen', False):
        # sys.executable is the app itself here, not Python: never relaunch it.
        raise ValueError('這裡無法開啟資料夾選擇器。請按「輸入路徑」，貼上照片資料夾的完整路徑，再按「加入」。')
    # A child owns its UI event loop; no tkinter calls from server worker threads.
    code = 'import tkinter as t; from tkinter import filedialog; r=t.Tk(); r.withdraw(); print(filedialog.askdirectory(title="選擇照片資料夾")); r.destroy()'
    result = subprocess.run([sys.executable,'-c',code],capture_output=True,text=True,timeout=180)
    if result.returncode:
        raise ValueError('系統資料夾選擇器不可用，請使用資料夾路徑')
    return result.stdout.strip() or None


class Server(ThreadingHTTPServer):
    daemon_threads = True
    def __init__(self, address, app):
        self.app = app
        super().__init__(address,Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, data, status=200, content_type='application/json; charset=utf-8', cache_control='no-store'):
        body = json.dumps(data,ensure_ascii=False).encode() if not isinstance(data,bytes) else data
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control',cache_control)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        scripts = "'self' 'unsafe-eval'" if self.server.app.desktop else "'self'"
        self.send_header('Content-Security-Policy',f"default-src 'self'; script-src {scripts}; style-src 'self' 'unsafe-inline'; img-src 'self' data: https://tile.openstreetmap.org; media-src 'self'; connect-src 'self' https://nominatim.openstreetmap.org; frame-src https://www.google.com; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type):
        """Stream a file with byte-range support so the native <video> element can seek."""
        size = path.stat().st_size
        start,end = 0,size-1
        status = 200
        header = self.headers.get('Range','')
        if header.startswith('bytes='):
            first,_,last = header[6:].partition('-')
            try:
                if first:
                    start = int(first)
                    end = int(last) if last else size-1
                elif last:
                    start = max(0,size-int(last))
            except ValueError:
                start,end = 0,size-1
            if start >= size or start > end:
                self.send_response(416)
                self.send_header('Content-Range',f'bytes */{size}')
                self.send_header('Content-Length','0')
                self.end_headers()
                return
            end = min(end,size-1)
            status = 206
        length = end-start+1
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(length))
        self.send_header('Accept-Ranges','bytes')
        if status == 206:
            self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
        self.send_header('Cache-Control','private, max-age=3600')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.end_headers()
        remaining = length
        try:
            with path.open('rb') as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(1<<20,remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except ConnectionError:
            # The player closed the connection after seeking (Windows raises
            # ConnectionAbortedError 10053); the headers are sent, so just stop.
            pass

    def allowed_host(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def do_GET(self):
        if not self.allowed_host():
            return self.send({'error':'Host rejected'},403)
        app = self.server.app
        parsed = urlsplit(self.path)
        q = parse_qs(parsed.query)
        try:
            if parsed.path == '/api/session':
                return self.send({'token':app.token,'version':__version__})
            if parsed.path == '/api/immich/status':
                return self.send(app.immich.status())
            if parsed.path == '/api/preferences':
                return self.send(app.store.preferences())
            if parsed.path == '/api/geocode/usage':
                return self.send(app.geocode_usage.snapshot())
            if parsed.path == '/api/geocode/settings':
                return self.send(app.geocoder.settings())
            if parsed.path == '/api/status':
                return self.send(app.status())
            if parsed.path == '/api/folders':
                return self.send(app.folders())
            if parsed.path == '/api/media':
                rows = app.store.media(int(q['root'][0]),q['folder'][0])
                # Labels are resolved only for requested visible tiles, never all 100k on load.
                return self.send(rows)
            if parsed.path == '/api/location':
                place = dict(app.cities.resolve(q['lat'][0],q['lon'][0]) or {'label':'GPS 位置'})
                if place.get('distance_km',0) > 10:
                    place['label'] = '近 ' + place.get('city',place['label'])
                return self.send(place)
            if parsed.path == '/api/preview':
                return self.send(app.preview(float(q.get('hours',['3'])[0]),q.get('same_day',['true'])[0]=='true'))
            if parsed.path.startswith('/api/video/'):
                source,content_type = app.video(int(parsed.path.rsplit('/',1)[1]))
                return self.send_file(source,content_type)
            if parsed.path.startswith('/api/thumbnail/'):
                thumb = app.thumbnails.get(int(parsed.path.rsplit('/',1)[1]),q.get('variant',['tile'])[0])
                return self.send(thumb.body,content_type=thumb.content_type,
                    cache_control='private, max-age=3600' if thumb.content_type=='image/jpeg' else 'no-store')
            name = 'index.html' if parsed.path == '/' else parsed.path.lstrip('/')
            if name not in STATIC_FILES:
                return self.send({'error':'Not found'},404)
            body = (ASSETS / name).read_bytes()
            if name == 'index.html':
                # Every script can read the platform before its first render.
                body = body.replace(b'<html lang="zh-Hant">',f'<html lang="zh-Hant" data-platform="{platform_name()}">'.encode(),1)
            return self.send(body,content_type=STATIC_TYPES[Path(name).suffix]+'; charset=utf-8')
        except (ValueError,KeyError,FileNotFoundError) as error:
            self.send({'error':str(error)},400)
        except Exception as error:
            self.send({'error':str(error)},500)

    def do_POST(self):
        app = self.server.app
        origin = f'http://127.0.0.1:{self.server.server_port}'
        if not self.allowed_host() or self.headers.get('Origin') != origin or not secrets.compare_digest(self.headers.get('X-CPhotos-Token',''),app.token):
            return self.send({'error':'Request rejected'},403)
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 < length <= 8*1024*1024:
                raise ValueError('修改請求大小無效')
            payload = json.loads(self.rfile.read(length))
            if self.path == '/api/immich/settings':
                return self.send(app.immich.save(payload))
            if self.path == '/api/immich/test':
                return self.send(app.immich.test())
            if self.path == '/api/immich/remove-key':
                return self.send(app.immich.remove_key())
            if self.path in ('/api/immich/preview', '/api/immich/sync'):
                return self.send(app.immich.start(self.path.rsplit('/',1)[1]))
            if self.path == '/api/immich/stop':
                app.immich.cancel.set()
                return self.send({'stopping':True})
            if self.path == '/api/preferences':
                return self.send(app.store.set_preferences(**{k:payload[k] for k in ('hide_non_gps','hide_done','dense') if k in payload}))
            if self.path == '/api/source':
                path = payload.get('path') or choose_directory()
                if not path:
                    return self.send({'cancelled':True})
                with app.mutation:
                    if app.scan_thread and app.scan_thread.is_alive():
                        raise ValueError('資料庫正在更新，完成後再加入其他資料夾')
                    root_id = app.store.add_root(path)
                    app.invalidate()
                return self.send({'root_id':root_id})
            if self.path == '/api/scan':
                app.start_scan(payload.get('root_ids'))
                return self.send({'started':True})
            if self.path == '/api/scan/cancel':
                app.scan_cancel.set()
                return self.send({'stopping':True})
            if self.path == '/api/change':
                return self.send(app.submit(payload))
            if self.path == '/api/save/retry-failed':
                return self.send(app.retry_failed(str(payload['flight_id'])))
            if self.path == '/api/save/skip-failed':
                return self.send(app.skip_failed(str(payload['flight_id'])))
            if self.path == '/api/geocode/limit':
                return self.send(app.geocode_usage.set_limit(payload['limit']))
            if self.path == '/api/geocode/reconnect':
                return self.send(app.geocoder.reconnect())
            if self.path == '/api/geocode/key':
                return self.send(app.geocoder.save(payload['key']))
            if self.path == '/api/geocode/remove-key':
                return self.send(app.geocoder.remove())
            if self.path == '/api/geocode/search':
                return self.send(app.geocoder.search(payload['query']))
            return self.send({'error':'Not found'},404)
        except (ValueError,KeyError,TypeError) as error:
            self.send({'error':str(error)},400)
        except Exception as error:
            self.send({'error':str(error)},500)


def main(argv=None):
    parser = argparse.ArgumentParser(description='CPhotos GPS 本機工作台')
    if sys.platform == 'darwin':
        default = Path.home()/'Library'/'Application Support'/'CPhotos GPS'
    elif os.name == 'nt':
        default = Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'CPhotos GPS'
    else:
        default = Path(os.environ.get('XDG_DATA_HOME',str(Path.home()/'.local'/'share')))/'cphotos-gps'
    parser.add_argument('--data-dir',type=Path,default=default)
    parser.add_argument('--port',type=int,default=8879)
    parser.add_argument('--exiftool')
    parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--desktop',action='store_true',help='使用內嵌桌面視窗')
    args = parser.parse_args(argv)
    args.data_dir.mkdir(parents=True,exist_ok=True)
    with InstanceLock(args.data_dir/'instance.lock'):
        app = Workbench(args.data_dir,args.exiftool)
        server = Server(('127.0.0.1',args.port),app)
        address = f'http://127.0.0.1:{server.server_port}/'
        if sys.stdout:
            print(address,flush=True)
        if not args.no_browser and not args.desktop:
            webbrowser.open(address)
        try:
            if args.desktop:
                from .desktop import run
                run(server,address)
            else:
                server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            app.close()
            server.server_close()


if __name__ == '__main__':
    main()
