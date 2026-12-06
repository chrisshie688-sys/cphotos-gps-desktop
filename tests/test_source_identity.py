import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from cphotos_gps.workbench.store import Store, SourceIdentityChanged, source_identity


class SourceIdentityTests(unittest.TestCase):
    def test_wide_identifiers_survive_sqlite_without_rounding(self):
        stat = SimpleNamespace(st_dev=(1 << 64) - 1, st_ino=(1 << 127) + 12345)
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE source(device INTEGER, inode INTEGER)')
            db.execute('INSERT INTO source VALUES(?,?)', source_identity(stat))
            device, inode, kind = db.execute('SELECT device,inode,typeof(inode) FROM source').fetchone()
        self.assertEqual((device, inode), source_identity(stat))
        self.assertEqual(kind, 'text')
        self.assertEqual(int(inode.removeprefix('wide:')), stat.st_ino)
        self.assertEqual(source_identity(SimpleNamespace(st_dev=7, st_ino=12)), (7, 12))

    def test_wide_identity_comparison_still_rejects_a_changed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / 'photos'; root.mkdir()
            store = Store(base / 'data'); root_id = store.add_root(root)
            stat = SimpleNamespace(st_dev=7, st_ino=(1 << 127) + 12345)
            with store.connect() as db:
                db.execute('UPDATE wb_root SET device=?,inode=?', source_identity(stat))
            with patch.object(Path, 'stat', return_value=stat):
                self.assertEqual(store.check_root(root_id), root)
            changed = SimpleNamespace(st_dev=7, st_ino=stat.st_ino + 1)
            with patch.object(Path, 'stat', return_value=changed):
                with self.assertRaises(SourceIdentityChanged):
                    store.check_root(root_id)
