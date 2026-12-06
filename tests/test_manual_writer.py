from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from cphotos_gps.db import InventoryDatabase, InventoryRecord
from cphotos_gps.manual_writer import ManualGPSWriter


class ManualExifTool:
    initial_gps: dict[str, tuple[float, float]] = {}

    def __init__(self, _executable: object) -> None:
        self.written: dict[str, tuple[float, float]] = {}

    def __enter__(self) -> ManualExifTool:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def extract(self, paths: list[str]) -> tuple[list[dict[str, object]], list[str]]:
        path = str(Path(paths[0]).resolve())
        record: dict[str, object] = {"ImageDataHash": "same-image-data"}
        coordinates = self.written.get(path) or self.initial_gps.get(path)
        if coordinates is not None:
            record["GPSLatitude"], record["GPSLongitude"] = coordinates
        return [record], []

    def write_gps(
        self,
        path: str,
        latitude: float,
        longitude: float,
        *,
        output_path: str | None = None,
    ) -> tuple[str, list[str]]:
        assert output_path is not None
        Path(output_path).write_bytes(Path(path).read_bytes())
        self.written[str(Path(output_path).resolve())] = (latitude, longitude)
        return "1 image files created", []


class FailingManualExifTool(ManualExifTool):
    def write_gps(
        self,
        path: str,
        latitude: float,
        longitude: float,
        *,
        output_path: str | None = None,
    ) -> tuple[str, list[str]]:
        assert output_path is not None
        Path(output_path).write_bytes(b"damaged-output")
        return "0 image files updated", ["Error: simulated manual write failure"]


def prepare_camera(base: Path) -> tuple[Path, Path, dict[str, int]]:
    database_path = base / "index.sqlite3"
    camera_path = base / "camera"
    camera_path.mkdir()
    files = {
        "one.jpg": b"one-original-jpeg",
        "two.jpg": b"two-original-jpeg",
        "located.jpg": b"located-original-jpeg",
    }
    records: list[InventoryRecord] = []
    for index, (name, content) in enumerate(files.items(), start=1):
        target = camera_path / name
        target.write_bytes(content)
        stat = target.stat()
        records.append(
            InventoryRecord(name, stat.st_size, stat.st_mtime_ns, ".jpg", "supported")
        )
    with InventoryDatabase(database_path) as database:
        root_id = database.add_root("camera", camera_path, "camera")
        run_id, generation = database.start_scan(root_id)
        database.upsert_inventory_batch(root_id, generation, records)
        for name in files:
            metadata: dict[str, object] = {
                "status": "indexed",
                "media_kind": "image",
                "capture_time_normalized": "2026-08-27T10:00:00",
                "screenshot_state": "no",
                "raw": {},
            }
            if name == "located.jpg":
                metadata.update(
                    {"has_gps": True, "latitude": 25.04, "longitude": 121.56}
                )
            database.update_metadata(root_id, name, metadata)
        database.finish_scan(run_id, root_id, generation)
        ids = {
            str(row["relative_path"]): int(row["id"])
            for row in database.connection.execute(
                "SELECT id, relative_path FROM media_index ORDER BY id"
            )
        }
    return database_path, camera_path, ids


class ManualWriterTests(unittest.TestCase):
    def setUp(self) -> None:
        ManualExifTool.initial_gps = {}

    def test_manual_batch_writes_verifies_and_removes_draft_and_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            target = camera_path / "one.jpg"
            original = target.read_bytes()
            original_mtime = target.stat().st_mtime_ns
            with InventoryDatabase(database_path) as database:
                draft = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)

            progress: list[dict[str, object]] = []
            writer = ManualGPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=ManualExifTool,
                progress_callback=progress.append,
                eta_warmup_items=1,
            )
            result = writer.execute_batch(batch_id)

            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["verified_count"], 1)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(target.stat().st_mtime_ns, original_mtime)
            self.assertEqual(list(camera_path.glob(".*.cphotos-manual-*.backup.*")), [])
            with InventoryDatabase(database_path, read_only=True) as database:
                media = database.connection.execute(
                    "SELECT has_gps, latitude, longitude FROM media_index WHERE id=?",
                    (ids["one.jpg"],),
                ).fetchone()
                self.assertEqual(media["has_gps"], 1)
                self.assertAlmostEqual(media["latitude"], 35.6762)
                self.assertAlmostEqual(media["longitude"], 139.6503)
                self.assertEqual(database.manual_gps_draft_summary()["count"], 0)
            self.assertTrue(any(item["state"] == "complete" for item in progress))

    def test_subsecond_mtime_difference_does_not_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            target = camera_path / "one.jpg"
            original_stat = target.stat()
            with InventoryDatabase(database_path) as database:
                draft = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)

            same_second = (original_stat.st_mtime_ns // 1_000_000_000) * 1_000_000_000
            os.utime(target, ns=(original_stat.st_atime_ns, same_second + 930_426_900))
            result = ManualGPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=ManualExifTool,
            ).execute_batch(batch_id)

            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["verified_count"], 1)

    def test_replacement_is_rejected_if_original_gps_changed_after_draft(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            target = camera_path / "located.jpg"
            original = target.read_bytes()
            ManualExifTool.initial_gps[str(target.resolve())] = (24.0, 120.0)
            with InventoryDatabase(database_path) as database:
                draft = database.apply_manual_gps_drafts(
                    [ids["located.jpg"]],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                    replace_existing=True,
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)

            writer = ManualGPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=ManualExifTool,
            )
            result = writer.execute_batch(batch_id)

            self.assertEqual(result["state"], "failed")
            self.assertEqual(result["failed_count"], 1)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(camera_path.glob(".*.cphotos-manual-*.backup.*")), [])

    def test_replacement_writes_when_original_gps_still_matches_draft(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            target = camera_path / "located.jpg"
            original = target.read_bytes()
            original_mtime = target.stat().st_mtime_ns
            ManualExifTool.initial_gps[str(target.resolve())] = (25.04, 121.56)
            with InventoryDatabase(database_path) as database:
                draft = database.apply_manual_gps_drafts(
                    [ids["located.jpg"]],
                    latitude=35.6762,
                    longitude=139.6503,
                    source_kind="map",
                    replace_existing=True,
                )
                batch_id = int(draft["batch"]["id"])
                database.queue_manual_gps_batch(batch_id)

            writer = ManualGPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=ManualExifTool,
            )
            result = writer.execute_batch(batch_id)

            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["verified_count"], 1)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(target.stat().st_mtime_ns, original_mtime)
            self.assertEqual(list(camera_path.glob(".*.cphotos-manual-*.backup.*")), [])
            with InventoryDatabase(database_path, read_only=True) as database:
                media = database.connection.execute(
                    "SELECT has_gps, latitude, longitude FROM media_index WHERE id=?",
                    (ids["located.jpg"],),
                ).fetchone()
                self.assertEqual(media["has_gps"], 1)
                self.assertAlmostEqual(media["latitude"], 35.6762)
                self.assertAlmostEqual(media["longitude"], 139.6503)

    def test_failure_restores_current_file_and_leaves_later_batch_queued(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            first = camera_path / "one.jpg"
            original = first.read_bytes()
            with InventoryDatabase(database_path) as database:
                first_draft = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                second_draft = database.apply_manual_gps_drafts(
                    [ids["two.jpg"]],
                    latitude=35.68,
                    longitude=139.65,
                    source_kind="coordinates",
                )
                first_batch_id = int(first_draft["batch"]["id"])
                second_batch_id = int(second_draft["batch"]["id"])
                database.queue_manual_gps_batch(first_batch_id)
                database.queue_manual_gps_batch(second_batch_id)

            writer = ManualGPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=FailingManualExifTool,
            )
            result = writer.execute_batch(first_batch_id)

            self.assertEqual(result["state"], "failed")
            self.assertEqual(first.read_bytes(), original)
            self.assertEqual(list(camera_path.glob(".*.cphotos-manual-*.backup.*")), [])
            with InventoryDatabase(database_path, read_only=True) as database:
                later = database.manual_gps_batch(second_batch_id)
                self.assertEqual(later["state"], "queued")
                self.assertEqual(later["queued_count"], 1)


if __name__ == "__main__":
    unittest.main()
