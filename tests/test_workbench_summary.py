import tempfile
import unittest
from pathlib import Path

from cphotos_gps.workbench.store import Store


class SummaryTests(unittest.TestCase):
    def test_categories_partition_only_indexed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base/'photos').mkdir()
            store = Store(base/'data')
            root = store.add_root(base/'photos')
            cases = [
                ('image', '.JPG', 'no', 0, 'indexed'),
                ('image', '.jpg', 'yes', 0, 'indexed'),
                ('image', '.jpg', 'yes', 1, 'indexed'),
                ('image', '.png', 'unknown', 0, 'indexed'),
                ('video', '.mov', 'no', 0, 'indexed'),
                ('image', '.arw', 'no', 0, 'indexed'),
                ('image', '.heic', 'no', 0, 'indexed'),
                ('sidecar', '.xmp', 'no', 0, 'indexed'),
                ('image', '.jpg', 'no', 0, 'missing'),
                ('image', '.jpg', 'no', 0, 'pending'),
            ]
            with store.connect() as db:
                for i, (kind, ext, screenshot, gps, status) in enumerate(cases):
                    db.execute('''INSERT INTO media_index
                        (root_id,relative_path,size,mtime_ns,generation,media_kind,
                         declared_extension,screenshot_state,has_gps,status)
                        VALUES(?,?,0,0,1,?,?,?,?,?)''',
                        (root, str(i)+ext, kind, ext, screenshot, gps, status))
            with store.connect() as db:
                db.execute("UPDATE media_index SET make='Test',model='Camera' WHERE relative_path IN ('0.JPG','5.arw','6.heic')")
            summary = store.summary()
            b = summary['gps_breakdown']
            self.assertEqual(b, dict(located=1, jpeg_missing=1, screenshots=1,
                downloads=0, unconfirmed=1, not_needed=1, videos=1, raw=1, other_images=1, other_files=1, other_missing=4))
            self.assertEqual(sum(b[k] for k in ('located','jpeg_missing','screenshots','not_needed','other_missing')),
                             summary['totals']['indexed'])
            self.assertEqual(summary['roots'][0]['gps_breakdown'], b)

    def test_empty_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(all(n == 0 for n in Store(tmp).summary()['gps_breakdown'].values()))

    def test_real_folder_names_replace_legacy_labels_without_database_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            store = Store(base/'data')
            for name, old in [('Pictures', '相機照片'), ('Phone Photos', '手機照片')]:
                path = base/name
                path.mkdir()
                root = store.add_root(path)
                with store.connect() as db:
                    db.execute('UPDATE root SET label=? WHERE id=?', (old, root))
                    db.execute('''INSERT INTO media_index
                        (root_id,relative_path,size,mtime_ns,generation,status,media_kind,
                         declared_extension,screenshot_state,has_gps)
                        VALUES(?,'trip/photo.jpg',0,0,1,'indexed','image','.jpg','no',0)''', (root,))
            self.assertEqual({r['label'] for r in store.summary()['roots']}, {'Pictures', 'Phone Photos'})
            self.assertEqual({r['label'] for r in store.folders()}, {'Pictures', 'Phone Photos'})
            with store.connect() as db:
                self.assertEqual({r[0] for r in db.execute('SELECT label FROM root')}, {'相機照片', '手機照片'})
