from __future__ import annotations

import os
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Sequence

from .db import InventoryDatabase
from .exiftool import ExifToolSession, resolve_exiftool


class ManualGPSWriter:
    """Write one immutable manual GPS draft batch and verify every JPEG."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        exiftool_path: str | None = None,
        session_factory: Callable[[Sequence[str]], ExifToolSession] = ExifToolSession,
        progress_callback: Callable[[dict[str, object]], None] | None = None,
        eta_warmup_items: int = 10,
    ) -> None:
        self.database_path = Path(database_path)
        self.exiftool_path = exiftool_path
        self.session_factory = session_factory
        self.progress_callback = progress_callback
        self.eta_warmup_items = max(1, eta_warmup_items)

    def execute_batch(self, batch_id: int) -> dict[str, object]:
        executable = resolve_exiftool(self.exiftool_path)
        with InventoryDatabase(self.database_path) as database:
            database.start_manual_gps_batch(batch_id)
            items = database.manual_gps_batch_items(batch_id, state="queued")
            total = int(database.manual_gps_batch(batch_id)["planned_count"])
            durations: deque[float] = deque(maxlen=50)
            failure: str | None = None
            self._report_progress(database.manual_gps_batch(batch_id), total, None, None, None)
            with self.session_factory(executable) as exiftool:
                for item in items:
                    started = time.monotonic()
                    succeeded, failure = self._execute_item(database, exiftool, item)
                    durations.append(max(time.monotonic() - started, 0.001))
                    batch = database.manual_gps_batch(batch_id)
                    processed = int(batch["processed_count"])
                    remaining = max(total - processed, 0)
                    eta_seconds = None
                    recent_rate = None
                    if processed >= self.eta_warmup_items and durations:
                        average_duration = sum(durations) / len(durations)
                        eta_seconds = average_duration * remaining
                        recent_rate = 60.0 / average_duration
                    self._report_progress(batch, total, item, eta_seconds, recent_rate)
                    if not succeeded:
                        break
            result = database.finish_manual_gps_batch(batch_id, failure)
            self._report_progress(
                result,
                total,
                None,
                0.0 if result["state"] == "complete" else None,
                None,
            )
            return result

    def _execute_item(
        self,
        database: InventoryDatabase,
        exiftool: ExifToolSession,
        item: dict[str, object],
    ) -> tuple[bool, str | None]:
        item_id = int(item["id"])
        backup: Path | None = None
        target: Path | None = None
        output_verified = False
        try:
            root = Path(str(item["root_path"])).resolve()
            target = (root / str(item["relative_path"])).resolve()
            if root not in target.parents:
                raise ValueError("目標檔案超出相機資料夾")
            if not target.is_file():
                raise ValueError("目標不是一般檔案")
            stat = target.stat()
            if (
                stat.st_size != int(item["pre_size"])
                or stat.st_mtime_ns // 1_000_000_000
                != int(item["pre_mtime_ns"]) // 1_000_000_000
            ):
                raise ValueError("檔案在建立草稿後已變更，拒絕寫入")

            before_records, before_warnings = exiftool.extract([str(target)])
            if len(before_records) != 1:
                raise RuntimeError("ExifTool 無法在寫入前讀取檔案")
            before = before_records[0]
            before_latitude = before.get("GPSLatitude")
            before_longitude = before.get("GPSLongitude")
            replacing = bool(item["replace_existing"])
            if replacing:
                if before_latitude is None or before_longitude is None:
                    raise ValueError("照片原有 GPS 已消失，拒絕依草稿覆蓋")
                expected_latitude = item.get("expected_latitude")
                expected_longitude = item.get("expected_longitude")
                if expected_latitude is None or expected_longitude is None:
                    raise ValueError("草稿缺少原 GPS 驗證值，拒絕覆蓋")
                if (
                    abs(float(before_latitude) - float(expected_latitude)) > 1e-6
                    or abs(float(before_longitude) - float(expected_longitude)) > 1e-6
                ):
                    raise ValueError("照片原有 GPS 已在草稿建立後變更，拒絕覆蓋")
            elif before_latitude is not None or before_longitude is not None:
                raise ValueError("照片目前已經有 GPS，拒絕套用未授權覆蓋的草稿")

            image_data_hash = str(before.get("ImageDataHash") or "")
            if not image_data_hash:
                raise RuntimeError("無法取得 JPEG 影像資料雜湊")
            if any("Error:" in warning for warning in before_warnings):
                raise RuntimeError("\n".join(before_warnings))

            backup = target.with_name(
                f".{target.stem}.cphotos-manual-{item_id}.backup{target.suffix}"
            )
            if backup.exists():
                raise ValueError("NAS 暫存原檔已存在，拒絕覆蓋")
            database.update_manual_gps_batch_item(
                item_id,
                state="writing",
                backup_path=str(backup),
                image_data_hash=image_data_hash,
            )
            os.replace(target, backup)

            output, warnings = exiftool.write_gps(
                str(backup),
                float(item["latitude"]),
                float(item["longitude"]),
                output_path=str(target),
            )
            combined = "\n".join([output, *warnings]).strip()
            confirmed = "1 image files updated" in output or "1 image files created" in output
            if not confirmed or "Error:" in combined:
                raise RuntimeError(combined or "ExifTool 未確認成功更新檔案")
            database.update_manual_gps_batch_item(item_id, state="written")

            records, verify_warnings = exiftool.extract([str(target)])
            if len(records) != 1:
                raise RuntimeError("ExifTool 無法讀回已寫入檔案")
            record = records[0]
            if str(record.get("ImageDataHash") or "") != image_data_hash:
                raise RuntimeError("GPS 寫入改變了 JPEG 影像資料")
            latitude = float(record.get("GPSLatitude"))
            longitude = float(record.get("GPSLongitude"))
            if (
                abs(latitude - float(item["latitude"])) > 1e-6
                or abs(longitude - float(item["longitude"])) > 1e-6
            ):
                raise RuntimeError("GPS 寫入後讀回數值不一致")
            if any("Error:" in warning for warning in verify_warnings):
                raise RuntimeError("\n".join(verify_warnings))

            current_stat = target.stat()
            backup_stat = backup.stat()
            os.utime(target, ns=(current_stat.st_atime_ns, backup_stat.st_mtime_ns))
            final_stat = target.stat()
            if final_stat.st_mtime_ns // 1_000_000_000 != int(item["pre_mtime_ns"]) // 1_000_000_000:
                raise RuntimeError("無法恢復原始檔案修改時間")

            output_verified = True
            database.verify_manual_gps_batch_item(
                item_id,
                size=final_stat.st_size,
                mtime_ns=final_stat.st_mtime_ns,
            )
            try:
                backup.unlink()
            except OSError:
                # The output is verified. Retain the recoverable original when
                # cleanup fails, and expose its path in the batch record.
                pass
            else:
                try:
                    database.clear_manual_gps_batch_item_backup(item_id)
                except Exception:
                    pass
            return True, None
        except Exception as error:
            recovery_error: Exception | None = None
            if not output_verified and backup and backup.is_file() and target is not None:
                try:
                    os.replace(backup, target)
                    database.clear_manual_gps_batch_item_backup(item_id)
                except Exception as restore_error:
                    recovery_error = restore_error
            elif backup is not None and not backup.exists():
                try:
                    database.clear_manual_gps_batch_item_backup(item_id)
                except Exception as cleanup_error:
                    recovery_error = cleanup_error
            message = str(error)
            if recovery_error is not None:
                message += f"；原檔自動還原失敗：{recovery_error}"
            message = message[:4000]
            database.update_manual_gps_batch_item(item_id, state="failed", error=message)
            return False, message

    def _report_progress(
        self,
        batch: dict[str, object],
        total: int,
        item: dict[str, object] | None,
        eta_seconds: float | None,
        recent_rate_per_minute: float | None,
    ) -> None:
        if self.progress_callback is None:
            return
        processed = int(batch["processed_count"])
        started_at = batch.get("started_at")
        elapsed = 0.0
        if started_at:
            try:
                elapsed = max(
                    (datetime.now().astimezone() - datetime.fromisoformat(str(started_at))).total_seconds(),
                    0.0,
                )
            except ValueError:
                elapsed = 0.0
        rate_per_minute = recent_rate_per_minute
        if rate_per_minute is None and processed and elapsed and batch["state"] != "running":
            rate_per_minute = processed / elapsed * 60.0
        completion = None
        if eta_seconds is not None:
            completion = (datetime.now().astimezone() + timedelta(seconds=eta_seconds)).isoformat()
        self.progress_callback(
            {
                "kind": "manual",
                "state": batch["state"],
                "batch_id": int(batch["id"]),
                "processed": processed,
                "total": total,
                "verified": int(batch["verified_count"]),
                "failed": int(batch["failed_count"]),
                "current": str(item["relative_path"]) if item else None,
                "rate_per_minute": rate_per_minute,
                "eta_seconds": eta_seconds,
                "estimated_completion_at": completion,
            }
        )
