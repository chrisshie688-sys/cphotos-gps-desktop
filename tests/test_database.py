from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cphotos_gps.db import InventoryDatabase, InventoryRecord


class DatabaseTests(unittest.TestCase):
    def test_unchanged_indexed_file_is_skipped_on_rescan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "index.sqlite3"
            with InventoryDatabase(path) as database:
                root = database.add_root("test", temporary)
                _, generation = database.start_scan(root)
                record = InventoryRecord("a.jpg", 10, 20, ".jpg", "supported")
                pending, skipped = database.upsert_inventory_batch(root, generation, [record])
                self.assertEqual((pending, skipped), (["a.jpg"], 0))
                database.update_metadata(root, "a.jpg", {"status": "indexed", "raw": {}})
                _, next_generation = database.start_scan(root)
                pending, skipped = database.upsert_inventory_batch(root, next_generation, [record])
                self.assertEqual((pending, skipped), ([], 1))

    def test_accounting_is_balanced(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "index.sqlite3"
            with InventoryDatabase(path) as database:
                root = database.add_root("test", temporary)
                _, generation = database.start_scan(root)
                database.upsert_inventory_batch(
                    root,
                    generation,
                    [InventoryRecord("note.txt", 2, 3, ".txt", "unsupported", "known_non_media_extension")],
                )
                summary = database.summary()
                self.assertTrue(summary["balanced"])
                self.assertEqual(summary["totals"]["files"], 1)


if __name__ == "__main__":
    unittest.main()
