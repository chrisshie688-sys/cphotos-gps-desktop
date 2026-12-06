"""GPS-only sync from the durable write journal. Never opens photo files."""
from __future__ import annotations

import json
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from contextlib import contextmanager
from pathlib import PurePosixPath

from .network import https_context
from .store import coordinates

SERVICE = 'CPhotos GPS Immich'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('Immich 網址發生轉址；請填入最終伺服器網址')


def normalize_url(value):
    value = str(value).strip().rstrip('/')
    parsed = urllib.parse.urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('請輸入 http 或 https 伺服器網址，不含帳密、查詢或錨點')
    if any(c.isspace() for c in value):
        raise ValueError('伺服器網址不可含空白')
    _ = parsed.port
    return value[:-4] if value.endswith('/api') else value


class Client:
    def __init__(self, url, key):
        self.url, self.key = url, key
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=https_context()))

    def request(self, method, path, body=None):
        req = urllib.request.Request(self.url + '/api' + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={'x-api-key': self.key, 'Content-Type': 'application/json'}, method=method)
        try:
            with self.opener.open(req, timeout=30) as response:
                data = response.read()
                return json.loads(data) if data else None
        except urllib.error.HTTPError as error:
            error.close()
            raise ValueError(f'Immich 回應 HTTP {error.code}；請檢查金鑰權限與伺服器') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ValueError('無法連接 Immich；請檢查網址與網路，再重試') from None
        except (ValueError, json.JSONDecodeError):
            raise ValueError('Immich 回應無法解析；請檢查伺服器網址') from None

    def identify(self):
        version = self.request('GET', '/server/version')
        if (version.get('major', 0), version.get('minor', 0)) < (3, 2):
            raise ValueError('此同步功能需要 Immich 3.2 或更新版本')
        user = self.request('GET', '/users/me')
        if not user.get('id'):
            raise ValueError('無法確認 Immich 使用者')
        return {'id': user['id'], 'name': user.get('name', ''), 'version': f"{version['major']}.{version['minor']}.{version['patch']}"}

    def search(self, field, values):
        if not values:
            return []
        result, cursor, seen = [], None, set()
        while True:
            body = {'filter': {field: {'in': values}}, 'withExif': True, 'withStacked': True, 'size': 1000}
            if cursor:
                body['cursor'] = cursor
            data = self.request('POST', '/search/metadata', body)['assets']
            result.extend(data['items'])
            cursor = data.get('nextCursor')
            if not cursor:
                if data.get('nextPage'):
                    raise ValueError('Immich 未提供完整查詢游標，已停止同步')
                return result
            if cursor in seen:
                raise ValueError('Immich 查詢游標重複')
            seen.add(cursor)

    def update(self, ids, latitude, longitude):
        return self.request('PUT', '/assets', {'ids': ids, 'latitude': latitude, 'longitude': longitude})


def same_gps(asset, lat, lon):
    exif = asset.get('exifInfo') or {}
    try:
        return abs(float(exif['latitude']) - lat) < 1e-6 and abs(float(exif['longitude']) - lon) < 1e-6
    except (KeyError, TypeError, ValueError):
        return False


def protected(asset):
    exif = asset.get('exifInfo') or {}
    return {key: exif.get(key) for key in ('dateTimeOriginal', 'timeZone', 'description', 'rating')}


class ImmichSync:
    def __init__(self, store, credentials=None, client_factory=Client):
        self.store, self.credentials, self.client_factory = store, credentials, client_factory
        self.path = store.directory / 'immich-sync.sqlite3'
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.progress = {'state': 'idle', 'processed': 0, 'total': 0, 'message': ''}
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS ledger(target TEXT, media_id INTEGER, revision INTEGER, remote_path TEXT,
                  asset_id TEXT, latitude REAL, longitude REAL, synced_at TEXT DEFAULT CURRENT_TIMESTAMP,
                  PRIMARY KEY(target,media_id));
                CREATE TABLE IF NOT EXISTS plan(media_id INTEGER PRIMARY KEY, revision INTEGER, remote_path TEXT,
                  asset_id TEXT, latitude REAL, longitude REAL, state TEXT, note TEXT, before_json TEXT);
                CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, target TEXT, media_id INTEGER,
                  asset_id TEXT, before_json TEXT, latitude REAL, longitude REAL, state TEXT,
                  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            ''')
            db.execute("UPDATE plan SET state='pending',note='上次同步中斷，將先核對遠端狀態' WHERE state='writing'")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def vault(self):
        if self.credentials is not None:
            return self.credentials
        try:
            import keyring
            return keyring
        except ImportError:
            raise ValueError('系統憑證庫不可用；請使用完整桌面版本') from None

    def config(self):
        with self.db() as db:
            row = db.execute('SELECT value FROM settings WHERE id=1').fetchone()
        return json.loads(row[0]) if row else {'url': '', 'mappings': [], 'has_key': False, 'account': None}

    def save(self, payload):
        with self.lock:
            self.require_idle()
            current = self.config()
            url = normalize_url(payload['url'])
            mappings = []
            with self.store.connect() as db:
                roots = {r['id'] for r in db.execute('SELECT id FROM root')}
            for item in payload.get('mappings', []):
                root = item['root_id']
                remote = str(item['remote_path']).strip().rstrip('/')
                if type(root) is not int or root not in roots or not remote.startswith('/') or '..' in PurePosixPath(remote).parts or '\\' in remote:
                    raise ValueError('請為每個來源設定 Immich 中的完整資料夾路徑')
                if any(m['root_id'] == root or m['remote_path'] == remote for m in mappings):
                    raise ValueError('資料夾對應不可重複')
                mappings.append({'root_id': root, 'remote_path': remote})
            if not mappings:
                raise ValueError('請至少設定一個照片來源')
            key = str(payload.get('key') or '').strip()
            if key:
                if len(key) > 512 or any(c.isspace() for c in key):
                    raise ValueError('API 金鑰格式無效')
                try:
                    self.vault().set_password(SERVICE, url, key)
                except Exception:
                    raise ValueError('無法將 Immich 金鑰存入系統憑證庫') from None
            has_key = bool(key) or (url == current['url'] and current.get('has_key', False))
            settings = {'url': url, 'mappings': mappings, 'has_key': has_key, 'account': None}
            with self.db() as db:
                db.execute('INSERT OR REPLACE INTO settings VALUES(1,?)', (json.dumps(settings),))
                db.execute('DELETE FROM plan')
            self.progress = {'state': 'idle', 'processed': 0, 'total': 0, 'message': '設定已儲存，請測試連線'}
            return settings

    def remove_key(self):
        with self.lock:
            self.require_idle()
            config = self.config()
            try:
                vault = self.vault()
                if config['url'] and vault.get_password(SERVICE, config['url']):
                    vault.delete_password(SERVICE, config['url'])
            except Exception:
                raise ValueError('無法移除 Immich 金鑰') from None
            config.update(has_key=False, account=None)
            with self.db() as db:
                db.execute('INSERT OR REPLACE INTO settings VALUES(1,?)', (json.dumps(config),))
                db.execute('DELETE FROM plan')
            return config

    def client(self, config):
        try:
            key = self.vault().get_password(SERVICE, config['url'])
        except Exception:
            raise ValueError('無法讀取 Immich 金鑰') from None
        if not key:
            raise ValueError('請先設定 Immich API 金鑰')
        return self.client_factory(config['url'], key)

    def test(self):
        with self.lock:
            self.require_idle()
            config = self.config()
            account = self.client(config).identify()
            previous = config.get('account')
            config['account'] = account
            with self.db() as db:
                if previous and previous['id'] != account['id']:
                    db.execute('DELETE FROM plan')
                db.execute('INSERT OR REPLACE INTO settings VALUES(1,?)', (json.dumps(config),))
            return account

    def target(self, config):
        return config['url'] + '|' + config['account']['id']

    def candidates(self, config):
        mappings = {m['root_id']: m['remote_path'] for m in config['mappings']}
        with self.store.connect() as db:
            rows = db.execute('''SELECT d.media_id,d.revision,d.latitude,d.longitude,m.root_id,m.relative_path
                FROM wb_desired d JOIN media_index m ON m.id=d.media_id
                JOIN (SELECT DISTINCT media_id,revision,latitude,longitude FROM wb_flight WHERE state='complete') f
                  ON f.media_id=d.media_id AND f.revision=d.revision
                  AND abs(f.latitude-d.latitude)<0.000001 AND abs(f.longitude-d.longitude)<0.000001
                WHERE d.state='complete' AND m.status='indexed'
                  AND abs(m.latitude-d.latitude)<0.000001 AND abs(m.longitude-d.longitude)<0.000001
                ORDER BY d.media_id''').fetchall()
        with self.db() as db:
            ledger = {r['media_id']: r for r in db.execute('SELECT * FROM ledger WHERE target=?', (self.target(config),))}
        result = []
        for row in rows:
            row = dict(row)
            relative = PurePosixPath(row['relative_path'].replace('\\', '/'))
            if row['root_id'] not in mappings or relative.is_absolute() or '..' in relative.parts:
                continue
            row['remote_path'] = str(PurePosixPath(mappings[row['root_id']]) / relative)
            row['latitude'], row['longitude'] = coordinates(row['latitude'], row['longitude'])
            old = ledger.get(row['media_id'])
            if old and all(old[k] == row[k] for k in ('revision', 'remote_path', 'latitude', 'longitude')):
                continue
            result.append(row)
        return result

    def status(self):
        with self.lock:
            config = self.config()
            with self.store.connect() as db:
                roots = [dict(r) for r in db.execute('SELECT id,path,label FROM root')]
                completed = db.execute("SELECT count(*) FROM wb_desired WHERE state='complete'").fetchone()[0]
                source_missing = db.execute("SELECT count(*) FROM wb_desired d JOIN media_index m ON m.id=d.media_id WHERE d.state='complete' AND m.status!='indexed'").fetchone()[0]
            with self.db() as db:
                counts = {r[0]: r[1] for r in db.execute('SELECT state,count(*) FROM plan GROUP BY state')}
                issues = [dict(r) for r in db.execute("SELECT remote_path,state,note FROM plan WHERE state IN ('missing','ambiguous','conflict','failed') LIMIT 30")]
                synced = db.execute('SELECT count(*) FROM ledger WHERE target=?', (self.target(config),)).fetchone()[0] if config.get('account') else 0
            return {'settings': config, 'roots': roots, 'completed': completed, 'synced': synced, 'source_missing': source_missing,
                    'counts': counts, 'issues': issues, **self.progress}

    def require_idle(self):
        if self.thread and self.thread.is_alive():
            raise ValueError('Immich 同步正在執行，請先停止')

    def start(self, mode):
        with self.lock:
            self.require_idle()
            config = self.config()
            if not config.get('account'):
                raise ValueError('請先測試 Immich 連線')
            self.cancel.clear()
            self.progress = {'state': 'running', 'processed': 0, 'total': 0, 'message': '正在比對修改紀錄' if mode == 'preview' else '正在同步 GPS'}
            self.thread = threading.Thread(target=self._run, args=(mode, config), daemon=True)
            self.thread.start()
            return {'started': True}

    def close(self):
        self.cancel.set()
        if self.thread:
            self.thread.join(timeout=35)

    def _run(self, mode, config):
        try:
            client = self.client(config)
            if client.identify()['id'] != config['account']['id']:
                raise ValueError('金鑰的使用者已改變，請重新測試連線')
            if mode == 'preview':
                self._preview(config, client)
            else:
                self._sync(config, client)
            self.progress.update(state='stopped' if self.cancel.is_set() else 'complete', message='已停止；下次可接續' if self.cancel.is_set() else '本次處理完成')
        except Exception as error:
            # Only our own sanitized errors reach UI; never expose request/key contents.
            self.progress.update(state='failed', message=str(error) if isinstance(error, ValueError) else '同步發生錯誤，請重新比對後再試')

    def _remember(self, db, config, row):
        db.execute('''INSERT OR REPLACE INTO ledger(target,media_id,revision,remote_path,asset_id,latitude,longitude)
            VALUES(?,?,?,?,?,?,?)''', (self.target(config), *(row[k] for k in ('media_id','revision','remote_path','asset_id','latitude','longitude'))))

    def _preview(self, config, client):
        rows = self.candidates(config)
        self.progress['total'] = len(rows)
        with self.db() as db:
            db.execute('DELETE FROM plan')
        duplicate_paths = defaultdict(int)
        for row in rows:
            duplicate_paths[row['remote_path']] += 1
        for offset in range(0, len(rows), 100):
            if self.cancel.is_set():
                return
            batch = rows[offset:offset+100]
            matches = defaultdict(list)
            for asset in client.search('originalPath', [r['remote_path'] for r in batch]):
                matches[asset['originalPath']].append(asset)
            with self.db() as db:
                for row in batch:
                    assets = matches[row['remote_path']]
                    state, note, asset = 'pending', '', None
                    if duplicate_paths[row['remote_path']] > 1 or len(assets) > 1:
                        state, note = 'ambiguous', '同一路徑有多筆對應，已略過'
                    elif not assets:
                        state, note = 'missing', 'Immich 找不到此完整路徑'
                    else:
                        asset = assets[0]
                        if asset.get('ownerId') != config['account']['id'] or asset.get('isTrashed') or asset.get('isOffline') or not asset.get('libraryId'):
                            state, note = 'conflict', '照片不是此帳戶的有效外部圖庫項目'
                        elif same_gps(asset, row['latitude'], row['longitude']):
                            state, note = 'same', 'GPS 已相同'
                    row['asset_id'] = asset['id'] if asset else None
                    db.execute('INSERT INTO plan VALUES(?,?,?,?,?,?,?,?,?)', (*(row[k] for k in ('media_id','revision','remote_path','asset_id','latitude','longitude')), state, note, json.dumps(asset) if asset else None))
                    if state == 'same':
                        self._remember(db, config, row)
            self.progress['processed'] = min(offset+100, len(rows))

    def _sync(self, config, client):
        with self.db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM plan WHERE state IN ('pending','failed','writing') ORDER BY media_id")]
        self.progress['total'] = len(rows)
        for offset in range(0, len(rows), 100):
            if self.cancel.is_set():
                return
            batch = rows[offset:offset+100]
            current = {a['id']: a for a in client.search('originalPath', [r['remote_path'] for r in batch])}
            candidates = {r['media_id']: r for r in self.candidates(config)}
            groups = defaultdict(list)
            for row in batch:
                fresh, asset = candidates.get(row['media_id']), current.get(row['asset_id'])
                valid = fresh and all(fresh[k] == row[k] for k in ('revision','remote_path','latitude','longitude'))
                valid = valid and asset and asset.get('originalPath') == row['remote_path'] and asset.get('ownerId') == config['account']['id'] and asset.get('libraryId') and not asset.get('isTrashed') and not asset.get('isOffline')
                if not valid:
                    self._state(row, 'conflict', '來源紀錄或遠端照片已改變，請重新比對')
                    continue
                if same_gps(asset, row['latitude'], row['longitude']):
                    if row['state'] in ('failed', 'writing') and protected(asset) != protected(json.loads(row['before_json'])):
                        self._state(row, 'failed', 'GPS 相同，但其他資訊未通過驗證')
                        raise ValueError('其他資訊未通過驗證，已停止同步')
                    with self.db() as db:
                        self._remember(db, config, row)
                        db.execute("UPDATE plan SET state='synced',note='' WHERE media_id=?", (row['media_id'],))
                    continue
                before = json.loads(row['before_json'])
                if any((before.get('exifInfo') or {}).get(k) != (asset.get('exifInfo') or {}).get(k) for k in ('latitude','longitude')):
                    self._state(row, 'conflict', 'Immich GPS 在比對後已改變，請重新比對')
                    continue
                row['before_json'] = json.dumps(asset)
                groups[(row['latitude'], row['longitude'])].append(row)
            for (lat, lon), group in groups.items():
                if self.cancel.is_set():
                    return
                with self.db() as db:
                    for row in group:
                        row['audit_id'] = db.execute('INSERT INTO audit(target,media_id,asset_id,before_json,latitude,longitude,state) VALUES(?,?,?,?,?,?,?)', (self.target(config), row['media_id'], row['asset_id'], row['before_json'], lat, lon, 'writing')).lastrowid
                        db.execute("UPDATE plan SET state='writing',before_json=? WHERE media_id=?", (row['before_json'],row['media_id']))
                client.update([r['asset_id'] for r in group], lat, lon)
                verified = {a['id']: a for a in client.search('originalPath', [r['remote_path'] for r in group])}
                with self.db() as db:
                    for row in group:
                        asset = verified.get(row['asset_id'])
                        valid = asset and asset.get('originalPath') == row['remote_path'] and same_gps(asset, lat, lon) and protected(asset) == protected(json.loads(row['before_json']))
                        state = 'synced' if valid else 'failed'
                        note = '' if valid else '讀回驗證未通過，請檢查遠端照片'
                        db.execute('UPDATE plan SET state=?,note=? WHERE media_id=?', (state, note, row['media_id']))
                        db.execute('UPDATE audit SET state=? WHERE id=?', (state, row['audit_id']))
                        if valid:
                            self._remember(db, config, row)
                if any(not (verified.get(r['asset_id']) and same_gps(verified[r['asset_id']],lat,lon) and protected(verified[r['asset_id']]) == protected(json.loads(r['before_json']))) for r in group):
                    raise ValueError('讀回驗證未通過，已停止其餘同步')
            self.progress['processed'] = min(offset+100, len(rows))

    def _state(self, row, state, note):
        with self.db() as db:
            db.execute('UPDATE plan SET state=?,note=? WHERE media_id=?', (state,note,row['media_id']))
