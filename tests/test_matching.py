from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cphotos_gps.db import InventoryDatabase, InventoryRecord
from cphotos_gps.matching import (
    MatchPreviewBuilder,
    is_mobile_device,
    wall_clock_date,
    wall_clock_seconds,
)


class MatchingTests(unittest.TestCase):
    def test_mobile_classification_uses_make_and_model(self) -> None:
        self.assertTrue(is_mobile_device("Apple", "iPhone 16 Pro"))
        self.assertTrue(is_mobile_device("samsung", "SM-N9500"))
        self.assertFalse(is_mobile_device("SONY", "ILCE-7M3"))

    def test_wall_clock_comparison_keeps_local_event_time(self) -> None:
        self.assertEqual(
            wall_clock_seconds("2026-08-27T10:00:00+09:00"),
            wall_clock_seconds("2026-08-27T10:00:00"),
        )
        self.assertEqual(wall_clock_date("2026-08-27T23:59:00+09:00"), "2026-08-27")

    def test_preview_uses_nearest_phone_anchor_without_writing_media(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "index.sqlite3"
            with InventoryDatabase(path) as database:
                camera = database.add_root("camera", Path(temporary) / "camera", "camera")
                phone = database.add_root("phone", Path(temporary) / "phone", "phone")
                camera_run, camera_generation = database.start_scan(camera)
                camera_records = [
                    InventoryRecord("near.jpg", 10, 1, ".jpg", "supported"),
                    InventoryRecord("far.jpg", 10, 2, ".jpg", "supported"),
                    InventoryRecord("next-day.jpg", 10, 3, ".jpg", "supported"),
                    InventoryRecord("iphone.jpg", 10, 4, ".jpg", "supported"),
                ]
                database.upsert_inventory_batch(camera, camera_generation, camera_records)
                database.update_metadata_batch(
                    camera,
                    [
                        (
                            "near.jpg",
                            {
                                "status": "indexed",
                                "media_kind": "image",
                                "capture_time_normalized": "2026-08-27T10:30:00",
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                        (
                            "far.jpg",
                            {
                                "status": "indexed",
                                "media_kind": "image",
                                "capture_time_normalized": "2026-08-27T23:50:00",
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                        (
                            "next-day.jpg",
                            {
                                "status": "indexed",
                                "media_kind": "image",
                                "capture_time_normalized": "2026-08-28T00:05:00",
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                        (
                            "iphone.jpg",
                            {
                                "status": "indexed",
                                "media_kind": "image",
                                "make": "Apple",
                                "model": "iPhone 16 Pro",
                                "capture_time_normalized": "2026-08-27T10:20:00",
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                    ],
                )
                database.finish_scan(camera_run, camera, camera_generation)

                phone_run, phone_generation = database.start_scan(phone)
                database.upsert_inventory_batch(
                    phone,
                    phone_generation,
                    [
                        InventoryRecord("morning.mov", 20, 1, ".mov", "supported"),
                        InventoryRecord("afternoon.jpg", 20, 2, ".jpg", "supported"),
                    ],
                )
                database.update_metadata_batch(
                    phone,
                    [
                        (
                            "morning.mov",
                            {
                                "status": "indexed",
                                "media_kind": "video",
                                "make": "Apple",
                                "model": "iPhone 16 Pro",
                                "capture_time_normalized": "2026-08-27T10:00:00+08:00",
                                "latitude": 25.04,
                                "longitude": 121.56,
                                "has_gps": True,
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                        (
                            "afternoon.jpg",
                            {
                                "status": "indexed",
                                "media_kind": "image",
                                "make": "Google",
                                "model": "Pixel 9 Pro",
                                "capture_time_normalized": "2026-08-27T14:00:00+08:00",
                                "latitude": 24.99,
                                "longitude": 121.31,
                                "has_gps": True,
                                "screenshot_state": "no",
                                "raw": {},
                            },
                        ),
                    ],
                )
                database.finish_scan(phone_run, phone, phone_generation)

            result = MatchPreviewBuilder(path, batch_size=1).build()
            self.assertEqual(result["policy"], "same_day_nearest")
            self.assertEqual(result["target_count"], 3)
            self.assertEqual(result["anchor_count"], 2)
            self.assertEqual(result["suggested_count"], 2)
            self.assertEqual(result["outside_window_count"], 1)
            self.assertEqual(result["unmatched_count"], 1)
            self.assertEqual(result["coverage"]["within_60"], 1)
            self.assertEqual(result["coverage"]["same_day"], 2)
            self.assertEqual(result["coverage"]["no_same_day"], 1)
            with InventoryDatabase(path, read_only=True) as database:
                page = database.match_page(run_id=int(result["id"]), limit=10)
                self.assertEqual(page["total"], 3)
                self.assertEqual(
                    {item["state"] for item in page["items"]},
                    {"suggested", "no_same_day_anchor"},
                )
                by_name = {str(item["target_path"]): item for item in page["items"]}
                self.assertEqual(by_name["near.jpg"]["anchor_path"], "morning.mov")
                self.assertEqual(by_name["far.jpg"]["anchor_path"], "afternoon.jpg")
                self.assertIsNone(by_name["next-day.jpg"]["anchor_path"])
                gps_values = database.connection.execute(
                    "SELECT SUM(has_gps) FROM media_index WHERE root_id=?",
                    (camera,),
                ).fetchone()[0]
                self.assertEqual(gps_values, 0)


if __name__ == "__main__":
    unittest.main()
