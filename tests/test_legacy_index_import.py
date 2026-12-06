import tempfile
import unittest
from pathlib import Path

from tools.import_legacy_index import migrate
from cphotos_gps.workbench.store import Store
from cphotos_gps.workbench.writer import digest
from test_workbench import fixture,submit


class LegacyIndexImportTests(unittest.TestCase):
    def test_imports_index_only_and_preserves_previous_database(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);source,root,ids=fixture(base);submit(source,[ids['one.jpg']])
            before=digest(root/'one.jpg')
            target=Store(base/'target');target.add_root(root)
            report=migrate(source.path,target.directory)
            self.assertEqual(report['totals']['indexed'],3)
            self.assertEqual(report['totals']['gps'],1)
            self.assertTrue(Path(report['backup']).is_file())
            with target.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM wb_desired').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM scan_run').fetchone()[0],0)
            self.assertEqual(source.summary()['saving']['remaining'],1)
            self.assertEqual(digest(root/'one.jpg'),before)
            self.assertEqual(target.check_root(1),root.resolve())

    def test_refuses_destination_with_pending_work(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);source,root,ids=fixture(base)
            target_dir=base/'target';target_dir.mkdir();target,other,other_ids=fixture(target_dir)
            submit(target,[other_ids['one.jpg']])
            with self.assertRaises(ValueError):migrate(source.path,target.directory)
            self.assertEqual(target.summary()['saving']['remaining'],1)
            self.assertEqual(target.summary()['totals']['indexed'],3)

if __name__=='__main__':unittest.main()
