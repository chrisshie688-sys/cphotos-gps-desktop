import tempfile
import unittest
from pathlib import Path
from PIL import Image
from cphotos_gps.indexer import MediaIndexer
from cphotos_gps.workbench.classification import photo_kind
from cphotos_gps.workbench.matching import load_candidates, nearest_pairs
from cphotos_gps.workbench.writer import DurableWriter
from test_workbench import fixture, submit

class ClassificationTests(unittest.TestCase):
    def test_provenance_requires_positive_evidence_and_marks_uncertainty(self):
        cases = [
            ('Apple','iPhone 16','no','/photos/Camera/IMG_1.jpg','camera'),
            ('samsung','SM-N9500','no','/photos/panorama.jpg','camera'),
            ('SONY','ILCE-7M4','yes','/photos/a.jpg','screenshot'),
            ('Apple','iPhone','no','/photos/Screenshots/IMG_2.png','screenshot'),
            ('Apple','iPhone','no','C:\\Photos\\Downloads\\IMG_2.jpg','download'),
            (None,None,'no','/photos/web.jpg','unknown'),
            ('Apple',None,'no','/photos/edited.jpg','unknown'),
            ('unknown','unknown','no','/photos/a.jpg','unknown'),
            (None,None,'no','/photos/下載/a.jpg','download'),
            (None,None,'no','/photos/Screenshot_1.jpg','screenshot'),
        ]
        for *args, expected in cases:
            with self.subTest(args=args):self.assertEqual(photo_kind(*args),expected)

    def test_non_camera_images_visible_but_not_matchable_or_writable(self):
        with tempfile.TemporaryDirectory() as tmp:
            store,root,ids=fixture(Path(tmp))
            with store.connect() as db:
                db.execute("UPDATE media_index SET make=NULL,model=NULL WHERE id=?",(ids['one.jpg'],))
                db.execute("UPDATE media_index SET screenshot_state='yes' WHERE id=?",(ids['two.jpg'],))
            media={r['id']:r for r in store.media(1,'.')}
            self.assertEqual(media[ids['one.jpg']]['photo_kind'],'unknown')
            self.assertEqual(media[ids['two.jpg']]['photo_kind'],'screenshot')
            self.assertFalse(media[ids['one.jpg']]['writable'])
            self.assertFalse(media[ids['two.jpg']]['writable'])
            self.assertTrue(media[ids['one.jpg']]['manual_writable'])
            self.assertTrue(media[ids['two.jpg']]['manual_writable'])
            self.assertEqual(sum(r['count'] for r in store.folders()),3)
            self.assertEqual(sum(r['camera_count'] for r in store.folders()),1)
            self.assertEqual(sum(r['gps_count'] for r in store.folders()),1)
            self.assertEqual(nearest_pairs(load_candidates(store))[0],0)
            for name in ('one.jpg','two.jpg'):
                with self.assertRaises(ValueError):submit(store,[ids[name]])
            self.assertEqual(store.summary()['saving']['remaining'],0)
            self.assertEqual(store.summary()['gps_breakdown']['jpeg_missing'],0)

    def test_explicit_manual_selection_writes_excluded_jpegs_without_enabling_auto_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            store,root,ids=fixture(Path(tmp))
            Image.new('RGB',(32,24)).save(root/'one.jpg')
            MediaIndexer(store.path).scan_root(1)
            with store.connect() as db:
                db.execute("UPDATE media_index SET make=NULL,model=NULL WHERE id=?",(ids['one.jpg'],))
                db.execute("UPDATE media_index SET screenshot_state='yes' WHERE id=?",(ids['two.jpg'],))
            self.assertEqual(nearest_pairs(load_candidates(store))[0],0)
            payload={'kind':'manual','ids':[ids['one.jpg'],ids['two.jpg']],
                     'latitude':25.0,'longitude':121.0,'label':'手動選擇'}
            result=store.submit('manual-excluded-0001',payload)
            self.assertEqual(result['accepted'],2)
            writer=DurableWriter(store)
            self.assertTrue(writer.step());self.assertTrue(writer.step())
            self.assertEqual(store.summary()['saving']['complete'],2)
            self.assertEqual(nearest_pairs(load_candidates(store))[0],0)
            self.assertEqual(sum(f['camera_count'] for f in store.folders()),1)

    def test_manual_mixed_format_batch_remains_atomic(self):
        with tempfile.TemporaryDirectory() as tmp:
            store,root,ids=fixture(Path(tmp))
            with store.connect() as db:
                db.execute("UPDATE media_index SET detected_file_type='PNG' WHERE id=?",(ids['two.jpg'],))
            with self.assertRaises(ValueError):
                store.submit('manual-mixed-0001',{'kind':'manual','ids':[ids['one.jpg'],ids['two.jpg']],
                             'latitude':25.0,'longitude':121.0})
            self.assertEqual(store.summary()['saving']['remaining'],0)

    def test_download_root_is_excluded_even_when_exif_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            store,root,ids=fixture(Path(tmp))
            # The source itself can be named Downloads, with no such relative path segment.
            with store.connect() as db:
                db.execute("UPDATE root SET path=path || '/Downloads'")
            self.assertTrue(all(r['photo_kind']=='download' for r in store.media(1,'.')))
            self.assertEqual(load_candidates(store),[])
            with self.assertRaises(ValueError):submit(store,[ids['one.jpg']])

    def test_skipped_photos_do_not_reappear_in_automatic_matching(self):
        with tempfile.TemporaryDirectory() as tmp:
            store,root,ids=fixture(Path(tmp));submit(store,[ids['one.jpg']])
            with store.connect() as db:db.execute("UPDATE wb_desired SET state='skipped'")
            targets,pairs,_=nearest_pairs(load_candidates(store))
            self.assertEqual(targets,1)
            self.assertNotIn(ids['one.jpg'],[r['id'] for r in pairs])
