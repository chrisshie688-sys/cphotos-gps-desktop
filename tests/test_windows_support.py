"""Windows behavior that can be checked on every OS, plus real checks on Windows CI."""
import io
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch
from urllib.request import urlopen

from PIL import Image

from cphotos_gps.db import InventoryDatabase
from cphotos_gps.indexer import MediaIndexer
from cphotos_gps.media import classify_inventory_path, excluded_directory
from cphotos_gps.workbench import desktop, server as workbench_server
from cphotos_gps.workbench.server import Handler, Server, Workbench, choose_directory
from cphotos_gps.workbench.store import Store, system_root
from cphotos_gps.workbench.writer import DurableWriter, digest, permission_message
from test_workbench import fixture, submit


class SharingViolation(PermissionError):
    winerror = 32  # ERROR_SHARING_VIOLATION, as Windows reports it


class StaticFileTests(unittest.TestCase):
    def test_static_types_ignore_the_mimetypes_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Workbench(Path(directory) / 'data', start_worker=False)
            server = Server(('127.0.0.1', 0), app)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            origin = f'http://127.0.0.1:{server.server_port}'
            try:
                # A broken Windows registry entry must not change what the app sends.
                with patch('mimetypes.guess_type', return_value=('text/plain', None)):
                    for name, expected in [('app.js', 'text/javascript'), ('platform.js', 'text/javascript'),
                                           ('app.css', 'text/css'), ('brand.svg', 'image/svg+xml'), ('', 'text/html')]:
                        with self.subTest(name=name), urlopen(f'{origin}/{name}') as response:
                            self.assertEqual(response.headers['Content-Type'], expected + '; charset=utf-8')
                            self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                for platform, marker in [('win32', 'windows'), ('darwin', 'mac'), ('linux', 'linux')]:
                    with self.subTest(platform=platform), patch.object(workbench_server.sys, 'platform', platform), \
                            urlopen(origin + '/') as response:
                        self.assertIn(f'<html lang="zh-Hant" data-platform="{marker}">', response.read().decode())
            finally:
                server.shutdown(); server.server_close(); app.close()

    def test_video_types_come_from_a_fixed_table(self):
        self.assertEqual(workbench_server.VIDEO_TYPES['.mov'], 'video/quicktime')
        self.assertEqual(workbench_server.VIDEO_TYPES['.mp4'], 'video/mp4')


class StreamingTests(unittest.TestCase):
    def test_player_abort_during_streaming_is_not_a_server_error(self):
        class AbortingStream:
            def write(self, data):
                raise ConnectionAbortedError(10053, 'An established connection was aborted')

        with tempfile.TemporaryDirectory() as directory:
            clip = Path(directory) / 'clip.mp4'
            clip.write_bytes(b'x' * 4096)
            handler = object.__new__(Handler)
            handler.headers = {'Range': 'bytes=0-'}
            handler.wfile = AbortingStream()
            sent = []
            handler.send_response = lambda status: sent.append(status)
            handler.send_header = lambda *_: None
            handler.end_headers = lambda: None
            handler.send_file(clip, 'video/mp4')  # Must return quietly.
            self.assertEqual(sent, [206])


class FolderPickerTests(unittest.TestCase):
    def test_frozen_windows_app_never_relaunches_itself_as_python(self):
        with patch.object(workbench_server.sys, 'platform', 'win32'), \
                patch.object(workbench_server.sys, 'frozen', True, create=True), \
                patch.object(workbench_server.subprocess, 'run', side_effect=AssertionError('relaunched')):
            with self.assertRaisesRegex(ValueError, '完整路徑'):
                choose_directory()


class DesktopFallbackTests(unittest.TestCase):
    class FakeServer:
        def __init__(self):
            self.stopped = threading.Event()
            self.app = type('App', (), {'desktop': False})()

        def serve_forever(self):
            self.stopped.wait(10)

        def shutdown(self):
            self.stopped.set()

    def test_missing_webview2_explains_and_opens_the_browser(self):
        boxes, opened = [], []

        def notify(text, flags):
            boxes.append((text, flags))
            return desktop.IDOK

        desktop.browser_fallback(self.FakeServer(), 'http://127.0.0.1:5000/', notify, opened.append)
        self.assertIn(desktop.WEBVIEW2_URL, boxes[0][0])
        self.assertIn('WebView2', boxes[0][0])
        self.assertEqual(opened, ['http://127.0.0.1:5000/'])
        self.assertIn('http://127.0.0.1:5000/', boxes[1][0])
        self.assertEqual(len(boxes), 2, 'the second box keeps the app alive until the user ends it')

    def test_cancel_ends_without_opening_a_browser(self):
        opened = []
        desktop.browser_fallback(self.FakeServer(), 'http://127.0.0.1:5000/', lambda *_: 2, opened.append)
        self.assertEqual(opened, [])

    def test_windows_without_webview2_serves_until_the_user_ends_it(self):
        fake = self.FakeServer()
        with patch.object(desktop.sys, 'platform', 'win32'), \
                patch.object(desktop, 'edge_webview_ready', return_value=False), \
                patch.object(desktop, 'show_window', side_effect=AssertionError('no window')), \
                patch.object(desktop, 'browser_fallback') as fallback:
            desktop.run(fake, 'http://127.0.0.1:5000/')
        fallback.assert_called_once_with(fake, 'http://127.0.0.1:5000/')
        self.assertTrue(fake.stopped.is_set())

    def test_window_failure_before_the_page_loads_falls_back_on_windows_only(self):
        for platform, falls_back in [('win32', True), ('darwin', False)]:
            fake = self.FakeServer()
            fake.app.desktop = True
            with self.subTest(platform=platform), patch.object(desktop.sys, 'platform', platform), \
                    patch.object(desktop, 'edge_webview_ready', return_value=True), \
                    patch.object(desktop, 'show_window', side_effect=RuntimeError('WebView2 failed')), \
                    patch.object(desktop, 'browser_fallback') as fallback:
                if falls_back:
                    desktop.run(fake, 'http://127.0.0.1:5000/')
                    fallback.assert_called_once()
                    self.assertFalse(fake.app.desktop)
                else:
                    with self.assertRaises(RuntimeError):
                        desktop.run(fake, 'http://127.0.0.1:5000/')
                    fallback.assert_not_called()
                self.assertTrue(fake.stopped.is_set())


class WriterMessageTests(unittest.TestCase):
    def test_messages_name_the_cause_and_the_file(self):
        target = Path('photos/2024/IMG_0001.jpg')
        with patch('cphotos_gps.workbench.writer._held_open', return_value=False), \
                patch('cphotos_gps.workbench.writer._read_only', return_value=False):
            self.assertEqual(permission_message(SharingViolation(13, 'used'), target, '2024/IMG_0001.jpg'),
                             '檔案正被其他程式使用：2024/IMG_0001.jpg')
            self.assertEqual(permission_message(PermissionError(13, 'denied'), target, '2024/IMG_0001.jpg'),
                             '沒有寫入權限：2024')
        with patch('cphotos_gps.workbench.writer._held_open', return_value=False), \
                patch('cphotos_gps.workbench.writer._read_only', return_value=True):
            self.assertEqual(permission_message(PermissionError(13, 'denied'), target, '2024/IMG_0001.jpg'),
                             '檔案設為唯讀：2024/IMG_0001.jpg')
        # Windows reports "access denied" when a program holds the file open during replace.
        with patch('cphotos_gps.workbench.writer._held_open', return_value=True):
            self.assertEqual(permission_message(PermissionError(13, 'denied'), target, '2024/IMG_0001.jpg'),
                             '檔案正被其他程式使用：2024/IMG_0001.jpg')

    def test_file_in_use_waits_and_resumes_without_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            store, root, ids = fixture(Path(directory))
            path = root / 'one.jpg'
            before = digest(path)
            submit(store, [ids['one.jpg']])
            original = os.replace

            def locked(source, destination):
                if Path(destination).name == 'one.jpg':
                    raise SharingViolation(13, 'The process cannot access the file')
                return original(source, destination)

            writer = DurableWriter(store)
            with patch('cphotos_gps.workbench.writer.os.replace', locked):
                self.assertFalse(writer.step())
            self.assertEqual(writer.waiting, '檔案正被其他程式使用：one.jpg')
            saving = store.summary()['saving']
            self.assertIsNone(saving['error'])
            self.assertEqual(saving['remaining'], 1)
            self.assertEqual(digest(path), before)
            self.assertFalse(writer.step(), 'waits 30 seconds before trying the file again')
            writer.retry_at = 0
            self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'], 1)
            self.assertEqual(list(root.glob('.cphotos-save-*')), [])

    @unittest.skipUnless(os.name == 'nt', 'the read-only attribute is a Windows feature')
    def test_read_only_photo_waits_then_resumes_after_the_attribute_is_cleared(self):
        with tempfile.TemporaryDirectory() as directory:
            store, root, ids = fixture(Path(directory))
            path = root / 'one.jpg'
            submit(store, [ids['one.jpg']])
            os.chmod(path, stat.S_IREAD)
            writer = DurableWriter(store)
            try:
                self.assertFalse(writer.step())
                self.assertEqual(writer.waiting, '檔案設為唯讀：one.jpg')
                self.assertIsNone(store.summary()['saving']['error'])
            finally:
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
            writer.retry_at = 0
            self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'], 1)
            self.assertEqual(list(root.glob('.cphotos-save-*')), [], 'the backup copy must be removable')


class SourceRootTests(unittest.TestCase):
    def test_only_the_system_disk_is_refused(self):
        cases = [
            (PurePosixPath('/'), True),
            (PurePosixPath('/Volumes/Card'), False),
            (PureWindowsPath('C:\\'), True),
            (PureWindowsPath('c:\\'), True),
            (PureWindowsPath('E:\\'), False),
            (PureWindowsPath('E:\\DCIM'), False),
            (PureWindowsPath('\\\\NAS\\photos\\'), False),
            (PureWindowsPath('\\\\NAS\\photos\\2024'), False),
            (PureWindowsPath('\\'), True),
        ]
        for path, refused in cases:
            with self.subTest(path=str(path)):
                self.assertEqual(system_root(path, 'C:'), refused)
        self.assertTrue(system_root(PureWindowsPath('D:\\'), 'D:'), 'Windows installed on D:')

    def test_posix_root_is_still_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'data')
            if os.name != 'nt':
                with self.assertRaisesRegex(ValueError, '系統磁碟'):
                    store.add_root('/')

    def test_system_folders_on_drive_roots_are_not_indexed(self):
        for name in ['$RECYCLE.BIN', '$Recycle.Bin', 'System Volume Information', '.Trashes',
                     '.Trash-1000', '.Spotlight-V100', '.fseventsd', '@eaDir', '#recycle']:
            with self.subTest(name=name):
                self.assertTrue(excluded_directory(name))
                self.assertEqual(classify_inventory_path(Path(name) / 'a.jpg').category, 'excluded')
        self.assertFalse(excluded_directory('Trash photos'))
        with tempfile.TemporaryDirectory() as directory:
            card = Path(directory) / 'card'
            for folder in ['DCIM', '$RECYCLE.BIN', 'System Volume Information', '.Trash-1000']:
                (card / folder).mkdir(parents=True)
                Image.new('RGB', (8, 8)).save(card / folder / 'a.jpg')
            store = Store(Path(directory) / 'data')
            root_id = store.add_root(card)
            MediaIndexer(store.path).scan_root(root_id)
            with store.connect() as db:
                paths = [row[0] for row in db.execute('SELECT relative_path FROM media_index')]
            self.assertEqual(paths, ['DCIM/a.jpg'])


class ClassificationScopeTests(unittest.TestCase):
    def test_folders_above_the_source_do_not_classify_its_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            store, root, ids = fixture(Path(tmp))
            for path, expected in [
                ('/Users/someone/Downloads/Trip', 'camera'),
                ('C:\\Users\\someone\\Downloads\\Trip', 'camera'),
                ('C:\\Users\\someone\\Pictures\\Screenshots\\Trip', 'camera'),
                ('C:\\Users\\someone\\Pictures\\Screenshots', 'screenshot'),
                ('E:\\', 'camera'),
                ('\\\\NAS\\Downloads', 'download'),
            ]:
                with self.subTest(path=path):
                    with store.connect() as db:
                        db.execute('UPDATE root SET path=?', (path,))
                        kinds = {r['photo_kind'] for r in db.execute(
                            'SELECT photo_kind FROM wb_classified WHERE relative_path=?', ('one.jpg',))}
                    self.assertEqual(kinds, {expected})


class DatabaseUriTests(unittest.TestCase):
    def test_read_only_database_opens_from_unusual_folder_names(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ['100% 照片', 'a#b', 'what?', 'two  spaces']:
                if name == 'what?' and os.name == 'nt':
                    continue  # '?' cannot be part of a Windows folder name
                with self.subTest(name=name):
                    path = Path(directory) / name / 'workbench.sqlite3'
                    with InventoryDatabase(path) as database:
                        database.add_root('photos', Path(directory))
                    with InventoryDatabase(path, read_only=True) as database:
                        self.assertEqual(len(database.roots()), 1)


if __name__ == '__main__':
    unittest.main()
