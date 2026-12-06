import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cphotos_gps.workbench.server import Workbench
from test_workbench import fixture


class SourceRecoveryTests(unittest.TestCase):
    def test_status_tracks_disconnect_and_reconnect_without_changing_index(self):
        with tempfile.TemporaryDirectory() as directory:
            store, root, ids = fixture(Path(directory))
            app = Workbench(store.directory, start_worker=False)
            try:
                before = app.status()
                self.assertEqual(before['roots'][0]['availability'], 'online')
                away = root.with_name('temporarily-disconnected')
                root.rename(away)
                status = app.status()
                self.assertEqual(status['roots'][0]['availability'], 'offline')
                self.assertEqual(status['totals'], before['totals'])
                self.assertEqual(status['roots'][0]['status'], 'complete')
                with self.assertRaisesRegex(ValueError, '先連接 NAS'):
                    app.start_scan()
                self.assertIsNone(app.scan_thread)
                missing = app.thumbnails.get(ids['one.jpg'])
                self.assertIn('來源未連接'.encode(), missing.body)
                self.assertNotIn('找不到照片'.encode(), missing.body)
                away.rename(root)
                self.assertEqual(app.status()['roots'][0]['availability'], 'online')
                self.assertEqual(app.thumbnails.get(ids['one.jpg']).content_type, 'image/jpeg')
                (root/'one.jpg').unlink()
                self.assertIn('找不到照片'.encode(), app.thumbnails.get(ids['one.jpg']).body)
            finally:
                app.close()

    def test_remount_is_reported_without_silently_rebinding(self):
        with tempfile.TemporaryDirectory() as directory:
            store, root, ids = fixture(Path(directory))
            app = Workbench(store.directory, start_worker=False)
            try:
                with store.connect() as db:
                    db.execute('UPDATE wb_root SET device=device+1')
                    expected = db.execute('SELECT device FROM wb_root').fetchone()[0]
                self.assertEqual(app.status()['roots'][0]['availability'], 'changed')
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT device FROM wb_root').fetchone()[0], expected)
                with patch.object(app.thumbnails, '_safe_source', side_effect=PermissionError()):
                    self.assertIn('連線與權限'.encode(), app.thumbnails.get(ids['one.jpg']).body)
                root = root.resolve()
                original = Path.stat
                def denied(path, *args, **kwargs):
                    if path == root:
                        raise PermissionError('denied')
                    return original(path, *args, **kwargs)
                with patch.object(Path, 'stat', denied):
                    self.assertEqual(app.status()['roots'][0]['availability'], 'unreadable')
            finally:
                app.close()

    def test_selected_source_scan_ignores_another_offline_source(self):
        with tempfile.TemporaryDirectory() as directory:
            store, root, ids = fixture(Path(directory))
            other = Path(directory)/'offline'; other.mkdir()
            store.add_root(other); other.rmdir()
            app = Workbench(store.directory, start_worker=False)
            try:
                root_id = store.summary()['roots'][0]['id']
                for invalid in ([9999], [True], '1'):
                    with self.assertRaisesRegex(ValueError, '來源無效'):
                        app.start_scan(invalid)
                app.start_scan([root_id])
                app.scan_thread.join(10)
                self.assertFalse(app.scan_thread.is_alive())
                self.assertEqual(app.scan['state'], 'complete')
                self.assertEqual(app.scan['processed'], 3)
            finally:
                app.close()
