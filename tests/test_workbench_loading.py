import concurrent.futures
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from cphotos_gps.workbench.server import Workbench
from cphotos_gps.workbench.store import Store


class LoadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = Workbench(Path(self.temp.name)/'data', start_worker=False)
        self.addCleanup(self.app.close)

    def test_concurrent_status_reads_share_inventory_and_keep_saving_live(self):
        started, finish = threading.Event(), threading.Event()
        original = self.app.store.inventory_summary

        def slow_inventory():
            started.set()
            self.assertTrue(finish.wait(5))
            return original()

        with patch.object(self.app.store, 'inventory_summary', side_effect=slow_inventory) as loader:
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
                reads = [pool.submit(self.app.status) for _ in range(5)]
                self.assertTrue(started.wait(5))
                finish.set()
                values = [read.result(timeout=5) for read in reads]
            self.assertEqual(loader.call_count, 1)
            self.assertTrue(all(value['epoch'] == 0 for value in values))
            values[0]['totals']['indexed'] = -1
            self.app.worker_error = 'disk failure'
            self.assertNotEqual(self.app.status()['totals']['indexed'], -1)
            self.assertEqual(self.app.status()['saving']['error'], 'disk failure')
            self.assertEqual(loader.call_count, 1)

    def test_write_during_snapshot_is_not_cached_as_new_revision(self):
        original = self.app.store.inventory_summary

        def changed_inventory():
            self.app.invalidate()
            return original()

        with patch.object(self.app.store, 'inventory_summary', side_effect=changed_inventory) as loader:
            self.assertEqual(self.app.status()['epoch'], 0)
            self.assertEqual(self.app.status()['epoch'], 1)
            self.assertEqual(loader.call_count, 2)

    def test_folder_cache_invalidates_and_active_scan_expires(self):
        with patch.object(self.app.store, 'folders', wraps=self.app.store.folders) as loader:
            self.app.folders()
            self.app.folders()
            self.assertEqual(loader.call_count, 1)
            self.app.invalidate()
            self.app.folders()
            self.assertEqual(loader.call_count, 2)
            self.app.scan_thread = Mock(is_alive=Mock(return_value=True))
            self.app.snapshots['folders'] = (self.app.epoch, 0, [])
            self.app.folders()
            self.app.folders()
            self.assertEqual(loader.call_count, 3)
            self.app.scan_thread = None

    def test_queue_progress_updates_without_recomputing_inventory(self):
        source = Path(self.temp.name)/'Photos'
        source.mkdir()
        root = self.app.store.add_root(source)
        with self.app.store.connect() as db:
            media_id = db.execute('''INSERT INTO media_index
                (root_id,relative_path,size,mtime_ns,generation,status,media_kind,
                 declared_extension,detected_file_type,screenshot_state,make,model)
                VALUES(?,'one.jpg',0,0,1,'indexed','image','.jpg','JPEG','no','Test','Camera')''', (root,)).lastrowid
        with patch.object(self.app.store, 'inventory_summary', wraps=self.app.store.inventory_summary) as loader:
            self.assertEqual(self.app.status()['saving']['remaining'], 0)
            self.app.store.submit('loading-test-001', {'ids':[media_id], 'latitude':25, 'longitude':121})
            self.assertEqual(self.app.status()['saving']['remaining'], 1)
            self.assertEqual(loader.call_count, 1)


class AlbumScopeTests(unittest.TestCase):
    def test_unicode_literal_folder_scope_uses_index_before_parent_evaluation(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base/'Photos').mkdir()
            store = Store(base/'data')
            root = store.add_root(base/'Photos')
            paths = ['旅行_100%/one.jpg', '旅行_100%/two.jpg', '旅行_100%/child/nested.jpg',
                     '旅行_100%other/leak.jpg', 'top.jpg']
            paths += [f'other/{i}.jpg' for i in range(2000)]
            with store.connect() as db:
                db.executemany('''INSERT INTO media_index
                    (root_id,relative_path,size,mtime_ns,generation,status,media_kind,
                     declared_extension,detected_file_type,screenshot_state)
                    VALUES(?,?,0,0,1,'indexed','image','.jpg','JPEG','no')''', ((root,p) for p in paths))
            evaluated = []
            original = store.connect

            @contextmanager
            def counted_connection():
                with original() as db:
                    def parent(path):
                        evaluated.append(path)
                        return Path(path).parent.as_posix()
                    db.create_function('parent_path', 1, parent, deterministic=True)
                    yield db

            with patch.object(store, 'connect', counted_connection):
                rows = store.media(root, '旅行_100%')
            self.assertEqual({r['relative_path'] for r in rows}, {'旅行_100%/one.jpg','旅行_100%/two.jpg'})
            self.assertTrue(evaluated)
            self.assertLessEqual(len(evaluated), 3, 'unrelated source photos must not be scanned')
            self.assertEqual([r['relative_path'] for r in store.media(root,'.')], ['top.jpg'])
