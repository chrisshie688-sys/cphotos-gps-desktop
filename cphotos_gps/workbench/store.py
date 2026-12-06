from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
from stat import S_ISDIR
import uuid
from contextlib import contextmanager
from pathlib import Path, PurePath, PureWindowsPath

from ..db import InventoryDatabase
from .classification import photo_kind, classification_note


BROWSABLE = "m.status='indexed' AND m.media_kind='image'"
ELIGIBLE = "m.status='indexed' AND m.media_kind='image' AND lower(m.declared_extension) IN ('.jpg','.jpeg') AND m.screenshot_state='no' AND m.photo_kind='camera'"
MANUAL_WRITABLE = "m.status='indexed' AND m.media_kind='image' AND lower(m.declared_extension) IN ('.jpg','.jpeg') AND upper(m.detected_file_type)='JPEG'"


def permission_denied(message):
    return '[Errno 13]' in str(message or '') or 'Permission denied' in str(message or '')


class SourceIdentityChanged(ValueError):
    """A mounted source must be rescanned before the saved index can be used."""


def source_identity(stat):
    """Keep the full Windows file ID; SQLite INTEGER is limited to signed 64 bits.

    Prefix wider values so INTEGER affinity cannot silently turn them into REAL.
    Existing macOS/Linux integer identities remain compatible without migration.
    """
    return tuple(value if -(1 << 63) <= value < (1 << 63) else f'wide:{value}'
                 for value in (stat.st_dev, stat.st_ino))


def system_root(root: PurePath, system_drive: str | None = None) -> bool:
    """True only for a whole system disk: `/`, or the Windows drive that holds Windows.

    Other drive roots (E:\\ for a card or USB disk) and network share roots
    (\\\\NAS\\photos, which resolve() also makes of a mapped Z:\\) are valid sources.
    """
    if root != type(root)(root.anchor):
        return False
    if not isinstance(root, PureWindowsPath):
        return True
    if root.drive.startswith('\\\\'):
        return False  # \\server\share
    system = (system_drive or os.environ.get('SystemDrive') or 'C:').rstrip('\\/').casefold()
    return not root.drive or root.drive.casefold() == system


def source_label(path):
    """A readable name even for a drive or share root (E:\\ → E:)."""
    return Path(path).name or str(path).rstrip('\\/') or str(path)


def source_name(path):
    """The source folder's own name; folders above the source never classify photos."""
    return str(path or '').replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]


def coordinates(lat, lon):
    lat, lon = float(lat), float(lon)
    if not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError('無效的 GPS 座標')
    return lat, lon


class Store:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / 'workbench.sqlite3'
        with InventoryDatabase(self.path):
            pass
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS wb_preference(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS wb_request(id TEXT PRIMARY KEY, digest TEXT NOT NULL, response TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS wb_root(root_id INTEGER PRIMARY KEY, device INTEGER, inode INTEGER);
                CREATE TABLE IF NOT EXISTS wb_desired(
                  media_id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, latitude REAL, longitude REAL,
                  label TEXT, state TEXT NOT NULL, expected_size INTEGER, expected_mtime INTEGER, error TEXT);
                CREATE INDEX IF NOT EXISTS wb_desired_state ON wb_desired(state,media_id);
                CREATE TABLE IF NOT EXISTS wb_flight(
                  id TEXT PRIMARY KEY, media_id INTEGER NOT NULL, revision INTEGER NOT NULL,
                  latitude REAL, longitude REAL, label TEXT, state TEXT NOT NULL,
                  pre_sha TEXT, output_sha TEXT, image_hash TEXT, backup TEXT, output TEXT,
                  pre_size INTEGER, pre_mtime INTEGER, error TEXT);
                CREATE INDEX IF NOT EXISTS wb_flight_state ON wb_flight(state,media_id);
                CREATE TABLE IF NOT EXISTS wb_artifact(flight_id TEXT,path TEXT PRIMARY KEY);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.create_function('parent_path', 1, lambda p: Path(p).parent.as_posix(), deterministic=True)
        db.create_function('photo_kind', 4, photo_kind, deterministic=True)
        db.create_function('source_name', 1, source_name, deterministic=True)
        # Classify by the path inside the source plus the source folder's own name:
        # adding .../Screenshots or its parent gives the same result, while a source
        # kept under ...\\Downloads\\ is not marked as downloads as a whole.
        db.execute('''CREATE TEMP VIEW wb_classified AS SELECT m.*,
                      photo_kind(m.make,m.model,m.screenshot_state,source_name(r.path) || '/' || m.relative_path) photo_kind
                      FROM media_index m JOIN root r ON r.id=m.root_id''')
        db.execute('PRAGMA synchronous=FULL')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    PREFERENCES = {'hide_non_gps': True, 'hide_done': True, 'dense': False}

    def preferences(self):
        with self.connect() as db:
            saved={r['key']:r['value']=='true' for r in db.execute('SELECT key,value FROM wb_preference')}
        return {key: saved.get(key,default) for key,default in self.PREFERENCES.items()}

    def set_preferences(self, *hide_non_gps, **values):
        if hide_non_gps:
            values['hide_non_gps'],=hide_non_gps
        if not values or any(k not in self.PREFERENCES or type(v) is not bool for k,v in values.items()):
            raise ValueError('顯示設定必須為開啟或關閉')
        with self.connect() as db:
            for key,value in values.items():
                db.execute("INSERT INTO wb_preference VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           (key,'true' if value else 'false'))
        return self.preferences()

    def add_root(self, path):
        root = Path(path).expanduser().resolve(strict=True)
        if not root.is_dir() or system_root(root):
            raise ValueError('請選擇照片資料夾，不可選擇整個系統磁碟')
        with InventoryDatabase(self.path, read_only=True) as inventory:
            for item in inventory.roots():
                existing = Path(item['path'])
                if root == existing:
                    return item['id']
                if root in existing.parents or existing in root.parents:
                    raise ValueError('此資料夾與已加入來源重疊')
        with InventoryDatabase(self.path) as inventory:
            root_id = inventory.add_root(root.name, root)
        stat = root.stat()
        with self.connect() as db:
            db.execute('INSERT INTO wb_root VALUES(?,?,?)', (root_id, *source_identity(stat)))
        return root_id

    def check_root(self, root_id):
        with self.connect() as db:
            row = db.execute('SELECT r.path,w.device,w.inode FROM root r JOIN wb_root w ON w.root_id=r.id WHERE r.id=?', (root_id,)).fetchone()
        if not row:
            raise ValueError('來源尚未經新版工作台授權')
        root = Path(row['path'])
        stat = root.stat()  # Missing mounts are a waiting condition, not deleted media.
        if source_identity(stat) != (row['device'], row['inode']):
            raise SourceIdentityChanged('來源重新掛載或身份已改變；請先更新索引，確認來源後才能配對或寫入')
        return root

    def source_health(self):
        """Probe sources separately from the cached inventory; never rebind here."""
        with self.connect() as db:
            rows = db.execute('''SELECT r.id,r.path,w.device,w.inode FROM root r
                                 LEFT JOIN wb_root w ON w.root_id=r.id''').fetchall()
        result = {}
        for row in rows:
            try:
                root = Path(row['path'])
                stat = root.stat()
                if not S_ISDIR(stat.st_mode):
                    state = 'offline'
                elif source_identity(stat) != (row['device'], row['inode']):
                    state = 'changed'
                else:
                    state = 'online'
            except FileNotFoundError:
                state = 'offline'
            except OSError:
                state = 'unreadable'
            result[row['id']] = state
        return result

    def reconcile_root_for_scan(self, root_id):
        """Accept a remount only during an explicit scan and after corroborating old files.

        Network shares can receive a new st_dev on every mount.  The writer never
        calls this method: until the scan completes, its old index stays unusable.
        """
        with self.connect() as db:
            row = db.execute('''SELECT r.path,w.device,w.inode FROM root r
                                JOIN wb_root w ON w.root_id=r.id WHERE r.id=?''', (root_id,)).fetchone()
            if not row:
                raise ValueError('來源尚未經新版工作台授權')
            root = Path(row['path'])
            stat = root.stat()
            device, inode = source_identity(stat)
            if root.resolve(strict=True) != root or inode != row['inode']:
                raise ValueError('來源目錄身份不同，停止更新索引')
            if device == row['device']:
                return root
            samples = db.execute('''SELECT relative_path,size,mtime_ns FROM media_index
                                    WHERE root_id=? AND status='indexed'
                                    ORDER BY RANDOM() LIMIT 64''', (root_id,)).fetchall()
            matched = 0
            for sample in samples:
                candidate = root / sample['relative_path']
                try:
                    current = candidate.stat()
                except FileNotFoundError:
                    continue  # A removed photo will be marked missing by the scan.
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                if (current.st_size, current.st_mtime_ns) == (sample['size'], sample['mtime_ns']):
                    matched += 1
            if matched < min(32, len(samples)):
                raise ValueError('重新掛載的來源與既有索引無法充分核對，未更新來源身份')
            db.execute('UPDATE wb_root SET device=? WHERE root_id=? AND device=? AND inode=?',
                       (device, root_id, row['device'], row['inode']))
            db.execute("UPDATE root SET status='idle',last_error='來源重新掛載，需完成更新索引' WHERE id=?", (root_id,))
        return root

    def summary(self):
        result = self.inventory_summary()
        result['saving'] = self.saving_summary()
        return result

    def inventory_summary(self):
        with InventoryDatabase(self.path, read_only=True) as inventory:
            result = inventory.summary()
            # Exclusive categories: the counts add up to indexed files (not unique photos).
            with self.connect() as db:
                rows = db.execute(f'''SELECT root_id, CASE
                  WHEN has_gps=1 THEN 'located'
                  WHEN photo_kind='screenshot' THEN 'screenshots'
                  WHEN media_kind='image' AND photo_kind='download' THEN 'downloads'
                  WHEN media_kind='image' AND photo_kind='unknown' THEN 'unconfirmed'
                  WHEN {ELIGIBLE} THEN 'jpeg_missing'
                  WHEN media_kind='video' THEN 'videos'
                  WHEN media_kind='image' AND lower(declared_extension) IN
                    ('.arw','.cr2','.cr3','.dng','.nef','.nrw','.orf','.raf','.rw2','.pef','.srw') THEN 'raw'
                  WHEN media_kind='image' THEN 'other_images'
                  ELSE 'other_files' END category, count(*) n
                FROM wb_classified m WHERE status='indexed' GROUP BY root_id,category
                ''').fetchall()
            keys = ('located', 'jpeg_missing', 'screenshots', 'downloads', 'unconfirmed',
                    'videos', 'raw', 'other_images', 'other_files')
            total = dict.fromkeys(keys, 0)
            roots = {r['id']: dict.fromkeys(keys, 0) for r in result['roots']}
            for row in rows:
                total[row['category']] += row['n']
                roots[row['root_id']][row['category']] += row['n']
            for counts in [total, *roots.values()]:
                counts['not_needed'] = counts['downloads'] + counts['unconfirmed']
                counts['other_missing'] = sum(counts[k] for k in keys[5:])
            result['gps_breakdown'] = total
            for root in result['roots']:
                root['gps_breakdown'] = roots[root['id']]
                # Legacy labels described devices; UI names always reflect the folder.
                root['label'] = source_label(root['path'])
        return result

    def saving_summary(self):
        with self.connect() as db:
            counts = {r['state']: r['n'] for r in db.execute('SELECT state,count(*) n FROM wb_desired GROUP BY state')}
            error = db.execute("SELECT f.id,f.error,m.relative_path,m.root_id FROM wb_flight f "
                               "JOIN media_index m ON m.id=f.media_id WHERE f.state='failed' LIMIT 1").fetchone()
            desired_error = db.execute("SELECT error FROM wb_desired WHERE state='failed' LIMIT 1").fetchone()
            return {'remaining': counts.get('pending', 0), 'complete': counts.get('complete', 0),
                                'skipped': counts.get('skipped', 0),
                                'error': error['error'] if error else desired_error[0] if desired_error else None,
                                'failed_flight_id': error['id'] if error else None,
                                'failed_name': Path(error['relative_path']).name if error else None,
                                'failed_folder': str(Path(error['relative_path']).parent) if error else None,
                                'failed_root_id': error['root_id'] if error else None,
                                'permission': bool(error and permission_denied(error['error'])),
                                'can_retry': bool(error),
                                'can_skip': bool(error and error['error'].startswith('ExifTool 寫入暫存檔失敗；原檔未動'))}

    def retry_failed_write(self, flight_id):
        """Resume one failed write from its journal, only while the original is proven unchanged."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT f.*,d.state desired_state,m.relative_path,r.path root_path,
                                      w.device,w.inode
                               FROM wb_flight f JOIN wb_desired d ON d.media_id=f.media_id
                               JOIN media_index m ON m.id=f.media_id
                               JOIN root r ON r.id=m.root_id
                               JOIN wb_root w ON w.root_id=m.root_id
                               WHERE f.id=?''',(flight_id,)).fetchone()
            if not row or row['state']!='failed' or row['desired_state']!='failed':
                raise ValueError('找不到這筆失敗的照片寫入')
            root=Path(row['root_path'])
            try:
                stat=root.stat()
            except OSError as error:
                raise ValueError('來源未連接，請先連接再重試') from error
            if source_identity(stat)!=(row['device'],row['inode']):
                raise ValueError('來源身份已改變，請先更新索引')
            raw=root/row['relative_path']; target=raw.resolve(strict=True)
            if raw.is_symlink() or target!=raw or root not in target.parents:
                raise ValueError('照片路徑已變動，無法重試')
            if not row['pre_sha']:
                raise ValueError('缺少原始寫入紀錄，無法重試')
            value=hashlib.sha256()
            with target.open('rb') as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b''):
                    value.update(chunk)
            if value.hexdigest()!=row['pre_sha']:
                raise ValueError('原檔已變動，無法重試；照片與暫存檔需人工檢查')
            # Back to the first journal state: the writer re-verifies backup and output itself.
            db.execute("UPDATE wb_flight SET state='intent',error=NULL WHERE id=? AND state='failed'",(flight_id,))
            db.execute("UPDATE wb_desired SET state='pending',error=NULL WHERE media_id=? AND state='failed'",(row['media_id'],))
            return {'retrying':True,'media_id':row['media_id']}

    def skip_unchanged_failed_photo(self, flight_id):
        """Skip one failed write only when the original and backup are proven unchanged."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('''SELECT f.*,d.state desired_state,m.relative_path,r.path root_path,
                                      w.device,w.inode
                               FROM wb_flight f JOIN wb_desired d ON d.media_id=f.media_id
                               JOIN media_index m ON m.id=f.media_id
                               JOIN root r ON r.id=m.root_id
                               JOIN wb_root w ON w.root_id=m.root_id
                               WHERE f.id=?''',(flight_id,)).fetchone()
            if not row:
                raise ValueError('找不到這筆失敗的照片寫入')
            if row['state']=='skipped' and row['desired_state']=='skipped':
                return {'skipped':True,'media_id':row['media_id']}
            if (row['state']!='failed' or row['desired_state']!='failed' or
                    not str(row['error'] or '').startswith('ExifTool 寫入暫存檔失敗；原檔未動')):
                raise ValueError('此錯誤不可安全略過，照片與暫存檔需人工檢查')
            root=Path(row['root_path'])
            try:
                stat=root.stat()
            except OSError as error:
                raise ValueError('來源未連接，請先連接再重試') from error
            if source_identity(stat)!=(row['device'],row['inode']):
                raise ValueError('來源身份已改變，不可略過')
            raw=root/row['relative_path']; target=raw.resolve(strict=True)
            if raw.is_symlink() or target!=raw or root not in target.parents:
                raise ValueError('照片路徑已變動，不可略過')
            if not row['backup'] or not row['output'] or not row['pre_sha']:
                raise ValueError('缺少原始寫入紀錄，不可略過')
            backup,output=Path(row['backup']),Path(row['output'])
            if any(p.parent!=target.parent or p.is_symlink() or not p.name.startswith('.cphotos-save-'+flight_id) for p in (backup,output)):
                raise ValueError('暫存路徑異常，不可略過')
            if output.exists() or not backup.is_file():
                raise ValueError('輸出暫存檔仍存在或備份遺失，不可略過')
            def sha(path):
                value=hashlib.sha256()
                with path.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(1024*1024),b''):
                        value.update(chunk)
                return value.hexdigest()
            if sha(target)!=row['pre_sha'] or sha(backup)!=row['pre_sha']:
                raise ValueError('原檔或備份已變動，不可略過')
            db.execute("UPDATE wb_desired SET state='skipped' WHERE media_id=? AND state='failed'",(row['media_id'],))
            db.execute("UPDATE wb_flight SET state='skipped' WHERE id=? AND state='failed'",(flight_id,))
            return {'skipped':True,'media_id':row['media_id']}

    def folders(self):
        with self.connect() as db:
            rows = [dict(r) for r in db.execute(f'''SELECT m.root_id,r.path root_path,parent_path(m.relative_path) folder,
                count(*) count,sum(CASE WHEN {ELIGIBLE} THEN 1 ELSE 0 END) camera_count,
                sum(CASE WHEN {ELIGIBLE} AND m.has_gps=1 THEN 1 ELSE 0 END) gps_count,
                sum(CASE WHEN {ELIGIBLE} AND m.has_gps=0 AND d.media_id IS NOT NULL THEN 1 ELSE 0 END) pending_count
                FROM wb_classified m JOIN root r ON r.id=m.root_id
                LEFT JOIN wb_desired d ON d.media_id=m.id AND d.state='pending'
                WHERE {BROWSABLE} GROUP BY m.root_id,folder ORDER BY r.path,folder''')]
            for row in rows:
                row['label'] = source_label(row['root_path'])
            return rows

    def media(self, root_id, folder):
        # Metadata only: full folder scope, bounded thumbnail/DOM loading in the UI.
        # Use the existing (root_id, relative_path) index before parent_path or
        # classification runs, rather than evaluating every photo in the source.
        prefix = folder + '/' if folder != '.' else ''
        scope = 'AND m.relative_path>=? AND m.relative_path<?' if prefix else ''
        params = (root_id, prefix, prefix[:-1] + '0', folder) if prefix else (root_id, folder)
        with self.connect() as db:
            rows = [dict(r) for r in db.execute(f'''SELECT m.id,m.relative_path,m.capture_time_normalized,
              m.latitude,m.longitude,m.has_gps,m.mtime_ns,d.latitude desired_latitude,d.longitude desired_longitude,
              d.label,d.state save_state,m.make,m.model,m.photo_kind,
              CASE WHEN {ELIGIBLE} THEN 1 ELSE 0 END writable,
              CASE WHEN {MANUAL_WRITABLE} THEN 1 ELSE 0 END manual_writable
              FROM wb_classified m LEFT JOIN wb_desired d ON d.media_id=m.id
              WHERE {BROWSABLE} AND m.root_id=? {scope} AND parent_path(m.relative_path)=?
              ORDER BY m.capture_time_normalized DESC,m.id DESC''', params)]
            for row in rows:
                row['classification_note'] = classification_note(row['photo_kind'],row['make'],row['model'])
            return rows

    def submit(self, request_id, payload, entries=None):
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 128:
            raise ValueError('缺少修改請求識別碼')
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        # Only an explicit manual submission overrides provenance exclusions.
        # Automatic plans retain their camera and non-screenshot constraints.
        allowed = MANUAL_WRITABLE if entries is None and payload.get('kind') == 'manual' else ELIGIBLE
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute('SELECT * FROM wb_request WHERE id=?', (request_id,)).fetchone()
            if old:
                if old['digest'] != digest:
                    raise ValueError('同一請求識別碼不可提交不同內容')
                return json.loads(old['response'])
            if entries is None:
                lat, lon = coordinates(payload['latitude'], payload['longitude'])
                label = str(payload.get('label') or '自訂位置')[:300]
                if 'folder' in payload:
                    rows = db.execute(f'SELECT m.id FROM wb_classified m WHERE {allowed} AND m.root_id=? AND parent_path(m.relative_path)=?',
                                      (int(payload['root_id']), str(payload['folder']))).fetchall()
                    ids = [row[0] for row in rows]
                else:
                    ids = list(dict.fromkeys(int(i) for i in payload['ids']))
                if not ids:
                    raise ValueError('沒有可修改的 JPEG 照片')
                entries = [(i, lat, lon, label) for i in ids]
            # Entire accepted scope is durable in one transaction; no volatile expansion queue.
            count = 0
            for media_id, lat, lon, label in entries:
                lat, lon = coordinates(lat, lon)
                m = db.execute(f'SELECT m.* FROM wb_classified m WHERE {allowed} AND m.id=?', (media_id,)).fetchone()
                if not m:
                    raise ValueError('手動修改僅支援已索引 JPEG；自動同步僅處理具備相機資訊的非截圖 JPEG')
                d = db.execute('SELECT * FROM wb_desired WHERE media_id=?', (media_id,)).fetchone()
                if d and d['state'] == 'failed':
                    raise ValueError('此照片有未解決的寫入錯誤')
                if d and d['state'] != 'skipped' and (d['latitude'], d['longitude'], d['label']) == (lat, lon, label):
                    continue
                if not d and m['has_gps'] and abs(m['latitude']-lat)<1e-7 and abs(m['longitude']-lon)<1e-7:
                    continue
                revision = d['revision']+1 if d else 1
                db.execute('''INSERT INTO wb_desired VALUES(?,?,?,?,?,'pending',?,?,NULL)
                  ON CONFLICT(media_id) DO UPDATE SET revision=excluded.revision,latitude=excluded.latitude,
                  longitude=excluded.longitude,label=excluded.label,state='pending',
                  expected_size=excluded.expected_size,expected_mtime=excluded.expected_mtime,error=NULL''',
                  (media_id, revision, lat, lon, label, m['size'], m['mtime_ns']))
                count += 1
            result = {'accepted': count, 'request_id': request_id}
            db.execute('INSERT INTO wb_request VALUES(?,?,?)', (request_id, digest, json.dumps(result)))
            return result

    def next_item(self):
        with self.connect() as db:
            if db.execute("SELECT 1 FROM wb_desired WHERE state='failed' LIMIT 1").fetchone():
                return None
            row = db.execute("SELECT * FROM wb_flight WHERE state NOT IN ('complete','failed','skipped') LIMIT 1").fetchone()
            if row:
                return dict(row)
            row = db.execute("SELECT * FROM wb_desired WHERE state='pending' ORDER BY media_id LIMIT 1").fetchone()
            return {'desired': dict(row)} if row else None

    def flight_update(self, flight_id, **fields):
        allowed = {'state','pre_sha','output_sha','image_hash','backup','output','error'}
        if not fields.keys() <= allowed:
            raise ValueError('Invalid journal field')
        with self.connect() as db:
            db.execute('UPDATE wb_flight SET '+','.join(k+'=?' for k in fields)+' WHERE id=?', (*fields.values(), flight_id))

    def claim(self, desired, media, pre_sha, image_hash, root):
        ident = uuid.uuid4().hex
        target = root / media['relative_path']
        backup = target.with_name(f'.cphotos-save-{ident}.backup.jpg')
        output = target.with_name(f'.cphotos-save-{ident}.output.jpg')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            latest = db.execute('SELECT revision FROM wb_desired WHERE media_id=?', (media['id'],)).fetchone()
            if latest[0] != desired['revision']:
                return None
            db.execute('''INSERT INTO wb_flight(id,media_id,revision,latitude,longitude,label,state,pre_sha,
                 image_hash,backup,output,pre_size,pre_mtime) VALUES(?,?,?,?,?,?,'intent',?,?,?,?,?,?)''',
                 (ident, media['id'], desired['revision'], desired['latitude'], desired['longitude'], desired['label'],
                  pre_sha, image_hash, str(backup), str(output), media['size'], media['mtime_ns']))
            return dict(db.execute('SELECT * FROM wb_flight WHERE id=?', (ident,)).fetchone())

    def complete(self, item, stat):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''UPDATE media_index SET latitude=?,longitude=?,has_gps=1,size=?,mtime_ns=? WHERE id=?''',
                       (item['latitude'],item['longitude'],stat.st_size,stat.st_mtime_ns,item['media_id']))
            db.execute('''UPDATE wb_desired SET state=CASE WHEN revision=? THEN 'complete' ELSE state END,
                       expected_size=?,expected_mtime=? WHERE media_id=?''',
                       (item['revision'],stat.st_size,stat.st_mtime_ns,item['media_id']))
            db.execute("UPDATE wb_flight SET state='complete' WHERE id=?", (item['id'],))
