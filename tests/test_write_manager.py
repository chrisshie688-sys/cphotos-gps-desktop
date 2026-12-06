from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cphotos_gps.config import AppConfig
from cphotos_gps.db import InventoryDatabase
from cphotos_gps.server import WriteManager
from test_manual_writer import prepare_camera


class CompletingManualWriter:
    calls: list[int] = []

    def __init__(self, database_path: Path, **_kwargs: object) -> None:
        self.database_path = database_path

    def execute_batch(self, batch_id: int) -> dict[str, object]:
        self.calls.append(batch_id)
        with InventoryDatabase(self.database_path) as database:
            database.start_manual_gps_batch(batch_id)
            for item in database.manual_gps_batch_items(batch_id, state="queued"):
                database.verify_manual_gps_batch_item(
                    int(item["id"]),
                    size=int(item["pre_size"]),
                    mtime_ns=int(item["pre_mtime_ns"]),
                )
            return database.finish_manual_gps_batch(batch_id)


class FailingFirstManualWriter(CompletingManualWriter):
    def execute_batch(self, batch_id: int) -> dict[str, object]:
        self.calls.append(batch_id)
        with InventoryDatabase(self.database_path) as database:
            database.start_manual_gps_batch(batch_id)
            item = database.manual_gps_batch_items(batch_id, state="queued")[0]
            database.update_manual_gps_batch_item(
                int(item["id"]),
                state="failed",
                error="simulated queue failure",
            )
            return database.finish_manual_gps_batch(batch_id, "simulated queue failure")


def config_for(database_path: Path) -> AppConfig:
    return AppConfig(
        source_path=database_path.parent / "config.json",
        database_path=database_path,
        exiftool_path=None,
        bind="127.0.0.1",
        port=8765,
        inventory_batch_size=250,
        metadata_batch_size=100,
        enable_writes=True,
        writer_url=None,
        roots=(),
    )


def wait_until_idle(manager: WriteManager) -> None:
    deadline = time.monotonic() + 2
    while manager.busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    if manager.busy():
        raise AssertionError("write manager did not become idle")


class WriteManagerTests(unittest.TestCase):
    def test_schedule_all_queues_and_runs_every_draft_in_fifo_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, _camera_path, ids = prepare_camera(Path(temporary))
            with InventoryDatabase(database_path) as database:
                first = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [ids["two.jpg"]],
                    latitude=35.68,
                    longitude=139.65,
                    source_kind="coordinates",
                )
            CompletingManualWriter.calls = []
            manager = WriteManager(config_for(database_path))
            with patch("cphotos_gps.server.ManualGPSWriter", CompletingManualWriter):
                result = manager.schedule_all_manual()
                wait_until_idle(manager)
            self.assertEqual(result["batch_count"], 2)
            self.assertEqual(result["planned_count"], 2)
            self.assertEqual(
                CompletingManualWriter.calls,
                [int(first["batch"]["id"]), int(second["batch"]["id"])],
            )

    def test_scheduled_batches_run_in_fifo_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, _camera_path, ids = prepare_camera(Path(temporary))
            with InventoryDatabase(database_path) as database:
                first = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [ids["two.jpg"]],
                    latitude=35.68,
                    longitude=139.65,
                    source_kind="coordinates",
                )
            first_id = int(first["batch"]["id"])
            second_id = int(second["batch"]["id"])
            CompletingManualWriter.calls = []
            manager = WriteManager(config_for(database_path))
            with patch("cphotos_gps.server.ManualGPSWriter", CompletingManualWriter):
                manager.schedule_manual(first_id)
                manager.schedule_manual(second_id)
                wait_until_idle(manager)
            self.assertEqual(CompletingManualWriter.calls, [first_id, second_id])
            with InventoryDatabase(database_path, read_only=True) as database:
                self.assertEqual(database.manual_gps_batch(first_id)["state"], "complete")
                self.assertEqual(database.manual_gps_batch(second_id)["state"], "complete")

    def test_failure_stops_later_queued_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, _camera_path, ids = prepare_camera(Path(temporary))
            with InventoryDatabase(database_path) as database:
                first = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [ids["two.jpg"]],
                    latitude=35.68,
                    longitude=139.65,
                    source_kind="coordinates",
                )
                first_id = int(first["batch"]["id"])
                second_id = int(second["batch"]["id"])
                database.queue_manual_gps_batch(first_id)
                database.queue_manual_gps_batch(second_id)
            FailingFirstManualWriter.calls = []
            manager = WriteManager(config_for(database_path))
            with patch("cphotos_gps.server.ManualGPSWriter", FailingFirstManualWriter):
                self.assertTrue(manager.resume_manual_queue())
                wait_until_idle(manager)
            self.assertEqual(FailingFirstManualWriter.calls, [first_id])
            with InventoryDatabase(database_path, read_only=True) as database:
                self.assertEqual(database.manual_gps_batch(first_id)["state"], "failed")
                self.assertEqual(database.manual_gps_batch(second_id)["state"], "queued")
            with self.assertRaisesRegex(ValueError, "後續佇列保持停止"):
                manager.schedule_manual(second_id)

    def test_closing_failed_batch_resumes_later_queue(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, _camera_path, ids = prepare_camera(Path(temporary))
            with InventoryDatabase(database_path) as database:
                first = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                second = database.apply_manual_gps_drafts(
                    [ids["two.jpg"]],
                    latitude=35.68,
                    longitude=139.65,
                    source_kind="coordinates",
                )
                first_id = int(first["batch"]["id"])
                second_id = int(second["batch"]["id"])
                database.queue_manual_gps_batch(first_id)
                database.queue_manual_gps_batch(second_id)
            manager = WriteManager(config_for(database_path))
            FailingFirstManualWriter.calls = []
            with patch("cphotos_gps.server.ManualGPSWriter", FailingFirstManualWriter):
                self.assertTrue(manager.resume_manual_queue())
                wait_until_idle(manager)
            CompletingManualWriter.calls = []
            with patch("cphotos_gps.server.ManualGPSWriter", CompletingManualWriter):
                result = manager.discard_manual(first_id)
                wait_until_idle(manager)
            self.assertEqual(result["state"], "cancelled")
            self.assertEqual(CompletingManualWriter.calls, [second_id])
            with InventoryDatabase(database_path, read_only=True) as database:
                self.assertEqual(database.manual_gps_batch(second_id)["state"], "complete")

    def test_failed_batch_can_refresh_current_files_and_resume(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database_path, camera_path, ids = prepare_camera(Path(temporary))
            with InventoryDatabase(database_path) as database:
                draft = database.apply_manual_gps_drafts(
                    [ids["one.jpg"]],
                    latitude=25.03,
                    longitude=121.56,
                    source_kind="coordinates",
                )
                batch_id = int(draft["batch"]["id"])
            manager = WriteManager(config_for(database_path))
            FailingFirstManualWriter.calls = []
            with patch("cphotos_gps.server.ManualGPSWriter", FailingFirstManualWriter):
                manager.schedule_manual(batch_id)
                wait_until_idle(manager)
            target = camera_path / "one.jpg"
            changed_mtime = target.stat().st_mtime_ns + 123_456
            target.touch()
            target_stat = target.stat()
            self.assertNotEqual(changed_mtime, 0)
            CompletingManualWriter.calls = []
            with patch("cphotos_gps.server.ManualGPSWriter", CompletingManualWriter):
                retried = manager.retry_manual(batch_id)
                wait_until_idle(manager)
            self.assertEqual(retried["state"], "queued")
            self.assertEqual(CompletingManualWriter.calls, [batch_id])
            with InventoryDatabase(database_path, read_only=True) as database:
                completed = database.manual_gps_batch(batch_id)
                item = database.manual_gps_batch_items(batch_id, state="verified")[0]
            self.assertEqual(completed["state"], "complete")
            self.assertEqual(completed["verified_count"], 1)
            self.assertEqual(int(item["pre_mtime_ns"]), target_stat.st_mtime_ns)


if __name__ == "__main__":
    unittest.main()
