from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cphotos_gps.db import InventoryDatabase, InventoryRecord


class ManualMapTests(unittest.TestCase):
    def _database(self, base: Path) -> Path:
        path = base / "index.sqlite3"
        with InventoryDatabase(path) as database:
            camera = database.add_root("camera", base / "camera", "camera")
            phone = database.add_root("phone", base / "phone", "phone")
            camera_run, camera_generation = database.start_scan(camera)
            database.upsert_inventory_batch(
                camera,
                camera_generation,
                [
                    InventoryRecord("Years/2024/08 東京/missing.jpg", 10, 1, ".jpg", "supported"),
                    InventoryRecord("Years/2024/08 東京/located.jpg", 10, 2, ".jpg", "supported"),
                    InventoryRecord("Years/2024/08 東京/screen.jpg", 10, 3, ".jpg", "supported"),
                    InventoryRecord("Years/2024/08 東京/raw.arw", 10, 4, ".arw", "supported"),
                    InventoryRecord("Years/2025/01 台北/other.jpg", 10, 5, ".jpg", "supported"),
                    InventoryRecord("Years/2024/08 東京/clip.mov", 10, 6, ".mov", "supported"),
                ],
            )
            database.update_metadata_batch(
                camera,
                [
                    (
                        "Years/2024/08 東京/missing.jpg",
                        {
                            "status": "indexed",
                            "media_kind": "image",
                            "capture_time_normalized": "2026-08-27T10:00:00",
                            "screenshot_state": "no",
                            "raw": {},
                        },
                    ),
                    (
                        "Years/2024/08 東京/located.jpg",
                        {
                            "status": "indexed",
                            "media_kind": "image",
                            "capture_time_normalized": "2026-08-27T11:00:00",
                            "has_gps": True,
                            "latitude": 25.04,
                            "longitude": 121.56,
                            "screenshot_state": "no",
                            "raw": {},
                        },
                    ),
                    (
                        "Years/2024/08 東京/screen.jpg",
                        {
                            "status": "indexed",
                            "media_kind": "image",
                            "capture_time_normalized": "2026-08-27T12:00:00",
                            "screenshot_state": "yes",
                            "raw": {},
                        },
                    ),
                    (
                        "Years/2024/08 東京/raw.arw",
                        {
                            "status": "indexed",
                            "media_kind": "image",
                            "capture_time_normalized": "2026-08-27T13:00:00",
                            "screenshot_state": "no",
                            "raw": {},
                        },
                    ),
                    (
                        "Years/2025/01 台北/other.jpg",
                        {
                            "status": "indexed",
                            "media_kind": "image",
                            "capture_time_normalized": "2026-08-28T10:00:00",
                            "screenshot_state": "no",
                            "raw": {},
                        },
                    ),
                    (
                        "Years/2024/08 東京/clip.mov",
                        {
                            "status": "indexed",
                            "media_kind": "video",
                            "capture_time_normalized": "2026-08-27T14:00:00",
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
                [InventoryRecord("phone.jpg", 10, 1, ".jpg", "supported")],
            )
            database.update_metadata(
                phone,
                "phone.jpg",
                {
                    "status": "indexed",
                    "media_kind": "image",
                    "has_gps": True,
                    "latitude": 24.99,
                    "longitude": 121.31,
                    "screenshot_state": "no",
                    "raw": {},
                },
            )
            database.finish_scan(phone_run, phone, phone_generation)
        return path

    def test_gallery_defaults_to_missing_camera_jpeg_and_excludes_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path, read_only=True) as database:
                page = database.manual_media_page()
            self.assertEqual(page["total"], 2)
            self.assertEqual(
                {item["relative_path"] for item in page["items"]},
                {
                    "Years/2024/08 東京/missing.jpg",
                    "Years/2025/01 台北/other.jpg",
                },
            )

    def test_drafts_do_not_change_photo_index_gps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                ids = {
                    row["relative_path"]: int(row["id"])
                    for row in database.connection.execute(
                        "SELECT id, relative_path FROM media_index"
                    )
                }
                result = database.apply_manual_gps_drafts(
                    [ids["Years/2024/08 東京/missing.jpg"]],
                    latitude=25.033,
                    longitude=121.565,
                    source_kind="copied",
                    source_media_id=ids["Years/2024/08 東京/located.jpg"],
                )
                media = database.connection.execute(
                    "SELECT has_gps, latitude, longitude FROM media_index WHERE id=?",
                    (ids["Years/2024/08 東京/missing.jpg"],),
                ).fetchone()
                draft = database.manual_media_page(gps="draft")["items"][0]
            self.assertEqual(result["updated"], 1)
            self.assertEqual(media["has_gps"], 0)
            self.assertIsNone(media["latitude"])
            self.assertAlmostEqual(draft["draft_latitude"], 25.04)
            self.assertAlmostEqual(draft["draft_longitude"], 121.56)

    def test_draft_preserves_user_selected_place_label_and_detail(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                result = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=47.562170,
                    longitude=13.648670,
                    source_kind="map",
                    location_label="哈爾施塔特",
                    location_detail="Hallstatt, Oberösterreich, Österreich",
                )
                item = database.manual_media_page(gps="draft")["items"][0]

            self.assertEqual(result["batch"]["location_label"], "哈爾施塔特")
            self.assertEqual(
                result["batch"]["location_detail"],
                "Hallstatt, Oberösterreich, Österreich",
            )
            self.assertEqual(item["draft_location_label"], "哈爾施塔特")
            self.assertEqual(
                item["draft_location_detail"],
                "Hallstatt, Oberösterreich, Österreich",
            )

    def test_batch_with_ineligible_photo_is_rejected_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                ids = {
                    row["relative_path"]: int(row["id"])
                    for row in database.connection.execute(
                        "SELECT id, relative_path FROM media_index"
                    )
                }
                with self.assertRaisesRegex(ValueError, "截圖"):
                    database.apply_manual_gps_drafts(
                        [
                            ids["Years/2024/08 東京/missing.jpg"],
                            ids["Years/2024/08 東京/screen.jpg"],
                        ],
                        latitude=25.033,
                        longitude=121.565,
                        source_kind="map",
                    )
                self.assertEqual(database.manual_gps_draft_summary()["count"], 0)

    def test_selected_existing_photo_can_get_an_explicit_replace_draft(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/located.jpg'"
                    ).fetchone()["id"]
                )
                source_media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='phone.jpg'"
                    ).fetchone()["id"]
                )
                result = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=0,
                    longitude=0,
                    source_kind="copied",
                    source_media_id=source_media_id,
                    replace_existing=True,
                )
                item = database.manual_media_page(gps="draft")["items"][0]
                indexed = database.connection.execute(
                    "SELECT latitude, longitude FROM media_index WHERE id=?",
                    (media_id,),
                ).fetchone()

            self.assertEqual(result["updated"], 1)
            self.assertEqual(result["batch"]["replace_existing_count"], 1)
            self.assertEqual(item["draft_replace_existing"], 1)
            self.assertAlmostEqual(item["draft_latitude"], 24.99)
            self.assertAlmostEqual(item["draft_longitude"], 121.31)
            self.assertAlmostEqual(indexed["latitude"], 25.04)
            self.assertAlmostEqual(indexed["longitude"], 121.56)

    def test_manual_batch_can_move_to_writer_database_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            source_path = self._database(base / "source")
            writer_path = self._database(base / "writer")
            with InventoryDatabase(source_path) as source:
                media_id = int(
                    source.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                created = source.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.67686,
                    longitude=139.76389,
                    source_kind="coordinates",
                    location_label="東京",
                    location_detail="Tokyo, Japan",
                )
                source_batch_id = int(created["batch"]["id"])
                exported = source.export_manual_gps_batch(source_batch_id)
                legacy_shape = dict(exported)
                legacy_shape.pop("location_label")
                legacy_shape.pop("location_detail")
                self.assertEqual(
                    source._manual_transfer_key(exported),
                    source._manual_transfer_key(legacy_shape),
                )

            with InventoryDatabase(writer_path) as writer:
                writer.connection.execute(
                    """
                    UPDATE media_index SET has_gps=1, latitude=25.03, longitude=121.56
                    WHERE relative_path='Years/2024/08 東京/missing.jpg'
                    """
                )
                writer.connection.commit()
                imported = writer.import_manual_gps_batch(exported)
                repeated = writer.import_manual_gps_batch(exported)
                item = writer.manual_gps_batch_items(int(imported["id"]), state="draft")[0]

            self.assertEqual(imported["id"], repeated["id"])
            self.assertEqual(imported["replace_existing_count"], 1)
            self.assertEqual(imported["location_label"], "東京")
            self.assertEqual(imported["location_detail"], "Tokyo, Japan")
            self.assertEqual(item["replace_existing"], 1)
            self.assertAlmostEqual(item["expected_latitude"], 25.03)
            self.assertEqual(Path(item["root_path"]).parts[-2:], ("writer", "camera"))

            with InventoryDatabase(source_path) as source:
                transferred = source.mark_manual_gps_batch_transferred(
                    source_batch_id,
                    transfer_key=str(exported["transfer_key"]),
                    remote_batch_id=int(imported["id"]),
                    writer_url="http://192.0.2.10:8765",
                )
                repeated_transfer = source.mark_manual_gps_batch_transferred(
                    source_batch_id,
                    transfer_key=str(exported["transfer_key"]),
                    remote_batch_id=int(imported["id"]),
                    writer_url="http://192.0.2.10:8765",
                )
                draft_count = source.manual_gps_draft_summary()["count"]

            self.assertEqual(transferred["state"], "transferred")
            self.assertEqual(repeated_transfer["state"], "transferred")
            self.assertEqual(draft_count, 0)

    def test_folder_browser_returns_exact_hierarchy_and_folder_items(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path, read_only=True) as database:
                folders = database.manual_folders(gps="all")
                page = database.manual_media_page(
                    gps="all",
                    folder="Years/2024/08 東京",
                    limit=5000,
                )
            by_path = {item["folder_path"]: item for item in folders["items"]}
            self.assertEqual(folders["folder_count"], 2)
            self.assertEqual(by_path["Years/2024/08 東京"]["folder_name"], "08 東京")
            self.assertEqual(by_path["Years/2024/08 東京"]["count"], 2)
            self.assertEqual(page["total"], 2)
            self.assertEqual(
                {item["relative_path"] for item in page["items"]},
                {
                    "Years/2024/08 東京/missing.jpg",
                    "Years/2024/08 東京/located.jpg",
                },
            )

    def test_whole_folder_drafts_all_jpegs_and_marks_existing_gps(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                result = database.apply_manual_gps_drafts_to_folder(
                    "Years/2024/08 東京",
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                )
                drafts = database.manual_media_page(
                    gps="draft",
                    folder="Years/2024/08 東京",
                    limit=5000,
                )["items"]
                indexed = list(
                    database.connection.execute(
                        "SELECT relative_path, has_gps, latitude, longitude "
                        "FROM media_index WHERE relative_path LIKE 'Years/2024/08 東京/%'"
                    )
                )
            self.assertEqual(result["updated"], 2)
            self.assertEqual(result["replace_existing"], 1)
            self.assertEqual(len(drafts), 2)
            draft_by_name = {item["relative_path"]: item for item in drafts}
            self.assertEqual(
                draft_by_name["Years/2024/08 東京/missing.jpg"]["draft_replace_existing"],
                0,
            )
            self.assertEqual(
                draft_by_name["Years/2024/08 東京/located.jpg"]["draft_replace_existing"],
                1,
            )
            indexed_by_name = {row["relative_path"]: row for row in indexed}
            self.assertEqual(indexed_by_name["Years/2024/08 東京/missing.jpg"]["has_gps"], 0)
            self.assertIsNone(indexed_by_name["Years/2024/08 東京/missing.jpg"]["latitude"])
            self.assertAlmostEqual(indexed_by_name["Years/2024/08 東京/located.jpg"]["latitude"], 25.04)

    def test_parent_folder_can_draft_and_clear_all_descendant_jpegs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                camera = int(
                    database.connection.execute(
                        "SELECT id FROM root WHERE role_hint='camera'"
                    ).fetchone()["id"]
                )
                _, generation = database.start_scan(camera)
                database.upsert_inventory_batch(
                    camera,
                    generation,
                    [
                        InventoryRecord(
                            "Years/2024/09 京都/child.jpg",
                            10,
                            7,
                            ".jpg",
                            "supported",
                        )
                    ],
                )
                database.update_metadata(
                    camera,
                    "Years/2024/09 京都/child.jpg",
                    {
                        "status": "indexed",
                        "media_kind": "image",
                        "capture_time_normalized": "2026-08-29T10:00:00",
                        "screenshot_state": "no",
                        "raw": {},
                    },
                )
                result = database.apply_manual_gps_drafts_to_folder(
                    "Years/2024",
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                    include_descendants=True,
                )
                drafts = database.manual_media_page(gps="draft", limit=5000)["items"]
                cleared = database.clear_manual_gps_drafts_for_folder(
                    "Years/2024",
                    include_descendants=True,
                )

            self.assertEqual(result["updated"], 3)
            self.assertEqual(result["replace_existing"], 1)
            self.assertTrue(result["include_descendants"])
            self.assertEqual(
                {item["relative_path"] for item in drafts},
                {
                    "Years/2024/08 東京/missing.jpg",
                    "Years/2024/08 東京/located.jpg",
                    "Years/2024/09 京都/child.jpg",
                },
            )
            self.assertEqual(cleared["cleared"], 3)
            self.assertTrue(cleared["include_descendants"])

    def test_clear_whole_folder_drafts_does_not_touch_other_folder(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                database.apply_manual_gps_drafts_to_folder(
                    "Years/2024/08 東京",
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                )
                database.apply_manual_gps_drafts_to_folder(
                    "Years/2025/01 台北",
                    latitude=25.033,
                    longitude=121.5654,
                    source_kind="map",
                )
                result = database.clear_manual_gps_drafts_for_folder("Years/2024/08 東京")
                remaining = database.manual_media_page(gps="draft", limit=5000)
            self.assertEqual(result["cleared"], 2)
            self.assertEqual(remaining["total"], 1)
            self.assertEqual(remaining["items"][0]["folder_path"], "Years/2025/01 台北")

    def test_each_apply_creates_a_distinct_batch_and_newer_draft_supersedes_old(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                first = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=25.033,
                    longitude=121.565,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                batches = database.manual_gps_batches()
                draft = database.manual_media_page(gps="draft")["items"][0]
            self.assertNotEqual(first["batch"]["id"], second["batch"]["id"])
            by_id = {int(batch["id"]): batch for batch in batches}
            self.assertEqual(by_id[int(first["batch"]["id"])]["state"], "superseded")
            self.assertEqual(by_id[int(second["batch"]["id"])]["state"], "draft")
            self.assertEqual(draft["draft_batch_id"], second["batch"]["id"])
            self.assertAlmostEqual(draft["draft_latitude"], 35.6762)

    def test_queued_batch_is_immutable_and_cannot_be_scheduled_twice(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                draft = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=25.033,
                    longitude=121.565,
                    source_kind="coordinates",
                )
                batch_id = int(draft["batch"]["id"])
                queued = database.queue_manual_gps_batch(batch_id)
                summary = database.manual_gps_draft_summary()
                with self.assertRaisesRegex(ValueError, "不能重複"):
                    database.queue_manual_gps_batch(batch_id)
                with self.assertRaisesRegex(ValueError, "排程中的寫入批次"):
                    database.apply_manual_gps_drafts(
                        [media_id],
                        latitude=35.6762,
                        longitude=139.6503,
                        source_kind="coordinates",
                    )
            self.assertEqual(queued["state"], "queued")
            self.assertEqual(queued["queued_count"], 1)
            self.assertEqual(summary["count"], 1)
            self.assertEqual(summary["queueable_count"], 0)
            self.assertEqual(summary["batch_count"], 0)

    def test_all_live_draft_batches_are_queued_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                ids = {
                    row["relative_path"]: int(row["id"])
                    for row in database.connection.execute(
                        "SELECT id, relative_path FROM media_index"
                    )
                }
                first = database.apply_manual_gps_drafts(
                    [ids["Years/2024/08 東京/missing.jpg"]],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [ids["Years/2025/01 台北/other.jpg"]],
                    latitude=25.033,
                    longitude=121.565,
                    source_kind="coordinates",
                )
                result = database.queue_all_manual_gps_batches()
                states = {
                    int(batch["id"]): batch["state"] for batch in database.manual_gps_batches()
                }
            self.assertEqual(result["batch_ids"], [first["batch"]["id"], second["batch"]["id"]])
            self.assertEqual(result["batch_count"], 2)
            self.assertEqual(result["planned_count"], 2)
            self.assertEqual(result["replace_existing_count"], 0)
            self.assertEqual(states[int(first["batch"]["id"])], "queued")
            self.assertEqual(states[int(second["batch"]["id"])], "queued")

    def test_queue_all_keeps_every_draft_untouched_when_a_failed_batch_blocks_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                draft = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                database.connection.execute(
                    "UPDATE manual_gps_batch SET state='failed', error='simulated blocker' WHERE id=?",
                    (int(draft["batch"]["id"]),),
                )
                database.connection.commit()
                with self.assertRaisesRegex(ValueError, "後續佇列保持停止"):
                    database.queue_all_manual_gps_batches()
                item_state = database.connection.execute(
                    "SELECT state FROM manual_gps_batch_item WHERE batch_id=?",
                    (int(draft["batch"]["id"]),),
                ).fetchone()["state"]
            self.assertEqual(item_state, "draft")

    def test_draft_batch_can_be_discarded_without_changing_photo(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                draft = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                batch_id = int(draft["batch"]["id"])
                result = database.discard_manual_gps_batch(batch_id)
                media = database.connection.execute(
                    "SELECT has_gps, latitude, longitude FROM media_index WHERE id=?",
                    (media_id,),
                ).fetchone()
                draft_summary = database.manual_gps_draft_summary()
                visible_batches = database.manual_gps_batches()
            self.assertEqual(result["state"], "cancelled")
            self.assertEqual(result["discarded_from"], "draft")
            self.assertEqual(result["cancelled_count"], 1)
            self.assertEqual(result["draft_count"], 0)
            self.assertEqual(draft_summary["count"], 0)
            self.assertNotIn(batch_id, {int(batch["id"]) for batch in visible_batches})
            self.assertEqual(media["has_gps"], 0)
            self.assertIsNone(media["latitude"])
            self.assertIsNone(media["longitude"])

    def test_queued_batch_can_be_cancelled_before_writing(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                draft = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)
                result = database.discard_manual_gps_batch(batch_id)
                self.assertIsNone(database.next_queued_manual_gps_batch())
            self.assertEqual(result["state"], "cancelled")
            self.assertEqual(result["discarded_from"], "queued")

    def test_running_or_completed_batch_cannot_be_discarded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                draft = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="coordinates",
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)
                database.start_manual_gps_batch(batch_id)
                with self.assertRaisesRegex(ValueError, "正在寫入"):
                    database.discard_manual_gps_batch(batch_id)

    def test_legacy_drafts_without_batch_are_backfilled_on_open(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = self._database(Path(temporary))
            with InventoryDatabase(path) as database:
                media_id = int(
                    database.connection.execute(
                        "SELECT id FROM media_index WHERE relative_path='Years/2024/08 東京/missing.jpg'"
                    ).fetchone()["id"]
                )
                result = database.apply_manual_gps_drafts(
                    [media_id],
                    latitude=25.033,
                    longitude=121.565,
                    source_kind="coordinates",
                )
                database.connection.execute(
                    "DELETE FROM manual_gps_batch WHERE id=?",
                    (int(result["batch"]["id"]),),
                )
                database.connection.commit()
                legacy = database.connection.execute(
                    "SELECT batch_id FROM manual_gps_draft WHERE media_id=?",
                    (media_id,),
                ).fetchone()
                self.assertIsNone(legacy["batch_id"])
            with InventoryDatabase(path) as migrated:
                batches = migrated.manual_gps_batches()
                draft = migrated.manual_media_page(gps="draft")["items"][0]
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0]["state"], "draft")
            self.assertEqual(batches[0]["draft_count"], 1)
            self.assertEqual(draft["draft_batch_id"], batches[0]["id"])


if __name__ == "__main__":
    unittest.main()
