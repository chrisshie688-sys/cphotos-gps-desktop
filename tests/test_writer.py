from __future__ import annotations

import os
import tempfile
import sys
import unittest
from pathlib import Path

from cphotos_gps.db import InventoryDatabase, InventoryRecord
from cphotos_gps.matching import MatchPreviewBuilder
from cphotos_gps.writer import GPSWriter


class FakeExifTool:
    def __init__(self, _executable: object) -> None:
        self.latitude = 0.0
        self.longitude = 0.0
        self.written = False

    def __enter__(self) -> FakeExifTool:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def write_gps(
        self,
        path: str,
        latitude: float,
        longitude: float,
        *,
        output_path: str | None = None,
    ) -> tuple[str, list[str]]:
        self.latitude = latitude
        self.longitude = longitude
        self.written = True
        if output_path is not None:
            Path(output_path).write_bytes(Path(path).read_bytes())
            return "1 image files created", []
        return "1 image files updated", []

    def extract(self, _paths: list[str]) -> tuple[list[dict[str, float]], list[str]]:
        record: dict[str, float | str] = {"ImageDataHash": "same-image-data"}
        if self.written:
            record.update({"GPSLatitude": self.latitude, "GPSLongitude": self.longitude})
        return [record], []


class FailingExifTool(FakeExifTool):
    def write_gps(
        self,
        path: str,
        latitude: float,
        longitude: float,
        *,
        output_path: str | None = None,
    ) -> tuple[str, list[str]]:
        if output_path is not None:
            Path(output_path).write_bytes(b"damaged-output")
        return "0 image files updated", ["Error: simulated write failure"]


def prepare_one(base: Path) -> tuple[Path, Path, object, dict[str, object]]:
    database_path = base / "index.sqlite3"
    camera_path = base / "camera"
    phone_path = base / "phone"
    camera_path.mkdir()
    phone_path.mkdir()
    target = camera_path / "target.jpg"
    target.write_bytes(b"original-jpeg-bytes")
    stat = target.stat()

    with InventoryDatabase(database_path) as database:
        camera = database.add_root("camera", camera_path, "camera")
        phone = database.add_root("phone", phone_path, "phone")
        camera_run, camera_generation = database.start_scan(camera)
        database.upsert_inventory_batch(
            camera,
            camera_generation,
            [InventoryRecord("target.jpg", stat.st_size, stat.st_mtime_ns, ".jpg", "supported")],
        )
        database.update_metadata(
            camera,
            "target.jpg",
            {
                "status": "indexed",
                "media_kind": "image",
                "make": "Sony",
                "model": "ILCE-7M3",
                "capture_time_normalized": "2026-08-27T10:30:00",
                "screenshot_state": "no",
                "raw": {},
            },
        )
        database.finish_scan(camera_run, camera, camera_generation)

        phone_run, phone_generation = database.start_scan(phone)
        database.upsert_inventory_batch(
            phone,
            phone_generation,
            [InventoryRecord("anchor.jpg", 1, 1, ".jpg", "supported")],
        )
        database.update_metadata(
            phone,
            "anchor.jpg",
            {
                "status": "indexed",
                "media_kind": "image",
                "make": "Apple",
                "model": "iPhone 16 Pro",
                "capture_time_normalized": "2026-08-27T10:00:00+08:00",
                "latitude": 25.04,
                "longitude": 121.56,
                "has_gps": True,
                "screenshot_state": "no",
                "raw": {},
            },
        )
        database.finish_scan(phone_run, phone, phone_generation)

    match = MatchPreviewBuilder(database_path).build()
    return database_path, target, stat, match


class WriterTests(unittest.TestCase):
    def test_canary_write_deletes_same_directory_backup_after_verification(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            database_path, target, stat, match = prepare_one(base)
            camera_path = target.parent
            progress: list[dict[str, object]] = []
            writer = GPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=FakeExifTool,
                progress_callback=progress.append,
                eta_warmup_items=1,
            )
            plan = writer.prepare(int(match["id"]), base / "backups", 1)
            result = writer.execute(int(plan["id"]))
            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["verified_count"], 1)
            self.assertEqual(target.read_bytes(), b"original-jpeg-bytes")
            self.assertEqual(target.stat().st_mtime_ns, stat.st_mtime_ns)
            with InventoryDatabase(database_path, read_only=True) as database:
                media = database.connection.execute(
                    "SELECT has_gps, latitude, longitude FROM media_index WHERE relative_path='target.jpg'"
                ).fetchone()
                self.assertEqual(media["has_gps"], 1)
                self.assertAlmostEqual(media["latitude"], 25.04)
                self.assertAlmostEqual(media["longitude"], 121.56)
                write_summary = database.gps_write_summary()
                self.assertEqual(write_summary["verified"], 1)
                self.assertEqual(write_summary["failed"], 0)
                self.assertEqual(write_summary["backups"], 0)
                self.assertEqual(database.gps_write_eligible_count(int(match["id"])), 0)
            backups = list(camera_path.glob(".*.cphotos-gps-*.backup.*"))
            self.assertEqual(backups, [])
            running = [item for item in progress if item["state"] == "running" and item["processed"] == 1]
            self.assertEqual(len(running), 1)
            self.assertEqual(running[0]["eta_seconds"], 0.0)
            self.assertGreater(float(running[0]["rate_per_minute"]), 0)
            self.assertIsNotNone(running[0]["estimated_completion_at"])

    def test_subsecond_mtime_difference_does_not_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            database_path, target, stat, match = prepare_one(base)
            plan = GPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=FakeExifTool,
            ).prepare(int(match["id"]), base / "backups", 1)

            same_second = (stat.st_mtime_ns // 1_000_000_000) * 1_000_000_000
            os.utime(target, ns=(stat.st_atime_ns, same_second + 930_426_900))
            result = GPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=FakeExifTool,
            ).execute(int(plan["id"]))

            self.assertEqual(result["state"], "complete")
            self.assertEqual(result["verified_count"], 1)

    def test_write_failure_restores_original_and_stops(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            database_path, target, stat, match = prepare_one(base)
            writer = GPSWriter(
                database_path,
                exiftool_path=sys.executable,
                session_factory=FailingExifTool,
            )
            plan = writer.prepare(int(match["id"]), base / "unused", 1)
            result = writer.execute(int(plan["id"]))

            self.assertEqual(result["state"], "completed_with_errors")
            self.assertEqual(result["failed_count"], 1)
            self.assertEqual(target.read_bytes(), b"original-jpeg-bytes")
            self.assertEqual(target.stat().st_mtime_ns, stat.st_mtime_ns)
            self.assertEqual(list(target.parent.glob(".*.cphotos-gps-*.backup.*")), [])
            with InventoryDatabase(database_path, read_only=True) as database:
                media = database.connection.execute(
                    "SELECT has_gps FROM media_index WHERE relative_path='target.jpg'"
                ).fetchone()
                self.assertEqual(media["has_gps"], 0)


if __name__ == "__main__":
    unittest.main()
