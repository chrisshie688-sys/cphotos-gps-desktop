from __future__ import annotations

import hashlib
import os
import shutil
import stat
import time
from pathlib import Path

from ..exiftool import ExifToolSession, resolve_exiftool
from .store import SourceIdentityChanged


class InstanceLock:
    """OS-owned lock: automatically released on process death, no stale PID guessing."""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.file = self.path.open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                if self.file.tell() == 0:
                    self.file.write(b'0'); self.file.flush()
                self.file.seek(0)
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError('此照片庫已有另一個工作台正在使用')
        return self

    def __exit__(self, *_):
        if os.name == 'nt':
            import msvcrt
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        self.file.close()


def digest(path):
    with Path(path).open('rb') as stream:
        value = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            value.update(chunk)
        return value.hexdigest()


def sync_file(path):
    # Windows FlushFileBuffers requires a write-capable handle. Opening an
    # existing file with r+b does not truncate or modify its contents.
    with Path(path).open('r+b' if os.name == 'nt' else 'rb') as stream:
        os.fsync(stream.fileno())


ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION = 32, 33


def _read_only(path):
    """The Windows read-only attribute; POSIX permissions are a folder matter here."""
    try:
        return bool(getattr(os.stat(path), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_READONLY', 0))
    except OSError:
        return False


def _held_open(path):
    """True when another program keeps the file open without letting it be replaced.

    Opens with DELETE access only, the same right os.replace needs, so it never
    changes the file. Explorer preview, Photos, antivirus and OneDrive cause this.
    """
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    DELETE, SHARE_ALL, OPEN_EXISTING = 0x00010000, 0x7, 3
    handle = kernel32.CreateFileW(str(path), DELETE, SHARE_ALL, None, OPEN_EXISTING, 0, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        return ctypes.get_last_error() in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION)
    kernel32.CloseHandle(handle)
    return False


def permission_message(error, target, relative_path):
    """Name the real cause of a refused write; every cause keeps the 30-second retry."""
    if getattr(error, 'winerror', None) in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION) or (target and _held_open(target)):
        return '檔案正被其他程式使用：' + relative_path
    if target and _read_only(target):
        return '檔案設為唯讀：' + relative_path
    return '沒有寫入權限：' + str(Path(relative_path).parent)


def sync_dir(path):
    if os.name != 'nt':
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


class DurableWriter:
    """One verified JPEG at a time. Old draft queues are never touched."""
    permission_retry_seconds = 30
    def __init__(self, store, *, executable=None, session_factory=ExifToolSession, checkpoint=None):
        self.store = store
        self.executable = executable
        self.session_factory = session_factory
        self.checkpoint = checkpoint or (lambda _: None)
        self.waiting = None
        self.retry_at = 0

    @staticmethod
    def record(tool, path):
        rows, warnings = tool.extract([str(path)])
        if len(rows) != 1 or rows[0].get('Error') or any('Error:' in warning for warning in warnings):
            raise ValueError('ExifTool 無法安全讀取照片')
        if not rows[0].get('ImageDataHash') or rows[0].get('FileType') != 'JPEG':
            raise ValueError('目前只允許通過影像資料驗證的 JPEG 寫入')
        return rows[0]

    def verify(self, tool, path, item):
        record = self.record(tool, path)
        if record['ImageDataHash'] != item['image_hash']:
            raise ValueError('影像內容驗證失敗，已停止後續寫入')
        if (abs(float(record.get('GPSLatitude', 999))-item['latitude']) > 1e-6 or
                abs(float(record.get('GPSLongitude', 999))-item['longitude']) > 1e-6):
            raise ValueError('GPS 讀回驗證失敗')

    def step(self):
        if time.monotonic() < self.retry_at:
            return False  # Still waiting for write permission; keep the message.
        self.waiting = None
        with InstanceLock(self.store.directory / 'writer.lock'):
            item = self.store.next_item()
            if not item:
                return False
            desired = item.get('desired')
            media_id = desired['media_id'] if desired else item['media_id']
            with self.store.connect() as db:
                media = dict(db.execute('SELECT * FROM media_index WHERE id=?', (media_id,)).fetchone())
            target = None
            try:
                root = self.store.check_root(media['root_id'])
                raw_target = root / media['relative_path']
                target = raw_target.resolve(strict=True)
                if root not in target.parents or target != raw_target or raw_target.is_symlink():
                    raise ValueError('照片路徑改變或超出已授權資料夾')
                with self.session_factory(resolve_exiftool(self.executable)) as tool:
                    if desired:
                        stat = target.stat()
                        if (stat.st_size,stat.st_mtime_ns) != (desired['expected_size'],desired['expected_mtime']):
                            raise ValueError('照片在修改提交後被外部更動，已停止')
                        before = self.record(tool, target)
                        pre_sha = digest(target)
                        item = self.store.claim(desired, media, pre_sha, before['ImageDataHash'], root)
                        if item is None:
                            return True  # Newer desired revision won before any side effect.
                        self.checkpoint('intent')
                    self._execute(tool, target, item)
                return True
            except SourceIdentityChanged as error:
                self.waiting = str(error)
                return False
            except PermissionError as error:
                # Nothing is replaced without permission, and every journal state resumes
                # safely. Wait instead of failing, so fixing the share resumes the queue.
                self.waiting = permission_message(error, target, media['relative_path'])
                self.retry_at = time.monotonic() + self.permission_retry_seconds
                return False
            except FileNotFoundError as error:
                # No blind retries for a missing single file in an otherwise online root.
                if not Path(root if 'root' in locals() else '/__unavailable__').exists():
                    self.waiting = '來源離線，重新連接後自動繼續'
                    return False
                self._failed(item, media_id, str(error))
                return False
            except Exception as error:
                self._failed(item, media_id, str(error))
                return False

    def _failed(self, item, media_id, message):
        with self.store.connect() as db:
            if 'id' in item:
                db.execute("UPDATE wb_flight SET state='failed',error=? WHERE id=?", (message, item['id']))
            db.execute("UPDATE wb_desired SET state='failed',error=? WHERE media_id=?", (message, media_id))

    def _execute(self, tool, target, item):
        backup, output = Path(item['backup']), Path(item['output'])
        for path in (backup, output):
            if path.parent != target.parent or path.is_symlink() or not path.name.startswith('.cphotos-save-'+item['id']):
                raise ValueError('暫存路徑驗證失敗')
        current_sha = digest(target)
        if item['state'] == 'intent':
            if current_sha != item['pre_sha']:
                raise ValueError('中斷後原檔與預期不符，保留檔案等待處理')
            if backup.exists() and digest(backup) != item['pre_sha']:
                # An interrupted copy is expendable only while the original is proven intact.
                backup.unlink()
            if not backup.exists():
                shutil.copy2(target, backup)
                if os.name == 'nt' and _read_only(backup):
                    # copy2 also copies the read-only attribute, which would later stop
                    # sync_file and the final cleanup of this app-owned backup.
                    os.chmod(backup, stat.S_IREAD | stat.S_IWRITE)
                sync_file(backup); sync_dir(target.parent)
            if digest(backup) != item['pre_sha']:
                raise ValueError('備份驗證失敗，未修改原檔')
            self.checkpoint('backup')
            if output.exists():
                # A prior ExifTool child may still be finishing after a forced parent kill.
                # Never let that child write a reused output pathname.
                import uuid
                previous = str(output)
                output = target.with_name(f'.cphotos-save-{item["id"]}-{uuid.uuid4().hex}.output.jpg')
                with self.store.connect() as db:
                    db.execute('INSERT OR IGNORE INTO wb_artifact VALUES(?,?)', (item['id'], previous))
                self.store.flight_update(item['id'], output=str(output))
                item['output'] = str(output)
            result, warnings = tool.write_gps(str(backup), item['latitude'], item['longitude'], output_path=str(output))
            if ('1 image files created' not in result and '1 image files updated' not in result) or any('Error:' in w for w in warnings):
                raise ValueError('ExifTool 寫入暫存檔失敗；原檔未動：'+str(warnings))
            self.checkpoint('output')
            self.verify(tool, output, item)
            os.utime(output, ns=(output.stat().st_atime_ns,item['pre_mtime']))
            sync_file(output)
            item['output_sha'] = digest(output)
            self.store.flight_update(item['id'], state='ready', output_sha=item['output_sha'])
            item['state'] = 'ready'
            self.checkpoint('ready')
        if current_sha == item['pre_sha']:
            if not backup.is_file() or digest(backup) != item['pre_sha']:
                raise ValueError('必要原檔備份缺失或損壞，未修改照片')
            if not output.is_file() or digest(output) != item['output_sha']:
                raise ValueError('已驗證輸出檔遺失或變動，未修改照片')
            # Recheck original immediately before replacement, after potentially long encoding.
            if digest(target) != item['pre_sha']:
                raise ValueError('原檔在處理期間被外部更動')
            os.replace(output, target)
            sync_dir(target.parent)
            self.checkpoint('replace')
        elif current_sha != item['output_sha']:
            raise ValueError('照片與中斷前的原檔／輸出都不符，停止且保留備份')
        self.verify(tool, target, item)
        if digest(target) != item['output_sha']:
            raise ValueError('替換後檔案指紋不符，保留備份')
        self.store.flight_update(item['id'], state='verified')
        self.checkpoint('verified')
        # Only known, validated backup paths may be deleted. Original photos are never unlinked.
        if backup.exists():
            if digest(backup) != item['pre_sha']:
                raise ValueError('清理前備份內容異常，保留備份並停止')
            backup.unlink()
        with self.store.connect() as db:
            artifacts = db.execute('SELECT path FROM wb_artifact WHERE flight_id=?', (item['id'],)).fetchall()
        for row in artifacts:
            artifact = Path(row['path'])
            if artifact.parent != target.parent or artifact.is_symlink() or not artifact.name.startswith('.cphotos-save-'+item['id']):
                raise ValueError('中斷暫存路徑不符，停止清理')
            artifact.unlink(missing_ok=True)
        sync_dir(target.parent)
        self.checkpoint('cleanup')
        self.store.complete(item, target.stat())
        self.checkpoint('complete')
