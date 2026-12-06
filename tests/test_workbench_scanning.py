import tempfile
import threading
import unittest
from pathlib import Path

from cphotos_gps.workbench.scanning import run_scan
from cphotos_gps.indexer import MediaIndexer
from cphotos_gps.workbench.server import Workbench
from cphotos_gps.workbench.store import Store, source_identity
from test_workbench import fixture


class ManualScanningTests(unittest.TestCase):
    def test_nested_folder_browsing_and_submission_use_portable_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            album=root/'2024'/'旅行照片'
            album.mkdir(parents=True)
            (root/'one.jpg').rename(album/'one.jpg')
            MediaIndexer(store.path).scan_root(store.summary()['roots'][0]['id'])
            folder=next(f for f in store.folders() if f['folder']=='2024/旅行照片')
            photos=store.media(folder['root_id'],folder['folder'])
            self.assertEqual([p['relative_path'] for p in photos],['2024/旅行照片/one.jpg'])
            store.submit('nested-folder-0001',{'root_id':folder['root_id'],
                'folder':folder['folder'],'latitude':25.0,'longitude':121.0})
            self.assertEqual(store.summary()['saving']['remaining'],1)

    def test_remount_requires_scan_before_preview_and_preserves_completed_work(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            with store.connect() as db:
                db.execute('UPDATE wb_root SET device=device+1')
            app=Workbench(store.directory,start_worker=False)
            try:
                with self.assertRaisesRegex(ValueError,'更新索引'):
                    app.preview(3,True)
                events=[]
                run_scan(store,store.summary()['roots'],threading.Event(),events.append)
                self.assertEqual(events[-1]['state'],'complete')
                self.assertEqual(store.summary()['roots'][0]['status'],'complete')
                self.assertEqual(app.preview(3,True)['matched'],1)
                with store.connect() as db:
                    self.assertEqual(db.execute('SELECT device FROM wb_root').fetchone()[0],source_identity(root.stat())[0])
            finally:
                app.close()

    def test_changed_source_is_not_rebound(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory))
            with store.connect() as db:
                db.execute('UPDATE wb_root SET device=device+1')
            (root/'one.jpg').write_bytes(b'different photo')
            events=[]
            run_scan(store,store.summary()['roots'],threading.Event(),events.append)
            self.assertEqual(events[-1]['state'],'failed')
            with store.connect() as db:
                self.assertNotEqual(db.execute('SELECT device FROM wb_root').fetchone()[0],source_identity(root.stat())[0])

    def test_register_and_restart_never_start_scan(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory); source=base/'source'; source.mkdir()
            app=Workbench(base/'data',start_worker=False)
            app.store.add_root(source); app.resume_scans()
            self.assertIsNone(app.scan_thread)
            with app.store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM scan_run').fetchone()[0],0)
            app.close()

    def test_two_phase_progress_and_incremental_skip(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));events=[]
            roots=store.summary()['roots']
            run_scan(store,roots,threading.Event(),events.append)
            self.assertTrue(any(e['phase']=='enumerating' and e['total'] is None for e in events))
            self.assertTrue(any(e['phase']=='indexing' and e['total']==3 for e in events))
            self.assertEqual(events[-1]['state'],'complete')
            self.assertEqual(events[-1]['processed'],3)
            self.assertEqual(events[-1]['skipped_unchanged'],3)
            self.assertEqual(events[-1]['metadata'],0)
            self.assertEqual(events[-1]['eta_seconds'],0)
            self.assertEqual(list(store.directory.glob('scan-list-*')),[])

    def test_stop_during_listing_preserves_existing_index(self):
        with tempfile.TemporaryDirectory() as directory:
            store,root,ids=fixture(Path(directory));events=[];cancel=threading.Event()
            def emit(event):
                events.append(event)
                if event['enumerated']>0:cancel.set()
            run_scan(store,store.summary()['roots'],cancel,emit)
            self.assertEqual(events[-1]['state'],'cancelled')
            self.assertEqual(store.summary()['totals']['indexed'],3)
            self.assertEqual(list(store.directory.glob('scan-list-*')),[])

if __name__=='__main__':unittest.main()
