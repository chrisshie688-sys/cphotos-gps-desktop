from __future__ import annotations

import os
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Sequence

from .db import InventoryDatabase
from .exiftool import ExifToolSession, resolve_exiftool


class GPSWriter:
    """Execute a prepared GPS write run with same-directory transactional backups."""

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

    def prepare(self, match_run_id: int, backup_dir: str | Path, limit: int | None) -> dict[str, object]:
        with InventoryDatabase(self.database_path) as database:
            return database.create_gps_write_run(
                match_run_id=match_run_id,
                backup_dir=backup_dir,
                limit=limit,
            )

    def execute(self, write_run_id: int) -> dict[str, object]:
        executable = resolve_exiftool(self.exiftool_path)
        with InventoryDatabase(self.database_path) as database:
            run = database.gps_write_run(write_run_id)
            database.start_gps_write_run(write_run_id)
            items = database.gps_write_items(write_run_id)
            total = len(items)
            durations: deque[float] = deque(maxlen=50)
            self._report_progress(database.gps_write_run(write_run_id), total, None, None, None)
            with self.session_factory(executable) as exiftool:
                for item in items:
                    started = time.monotonic()
                    succeeded = self._execute_item(database, exiftool, item)
                    durations.append(max(time.monotonic() - started, 0.001))
                    current_run = database.gps_write_run(write_run_id)
                    processed = int(current_run["processed_count"])
                    remaining = max(total - processed, 0)
                    eta_seconds = None
                    recent_rate = None
                    if processed >= self.eta_warmup_items and durations:
                        average_duration = sum(durations) / len(durations)
                        eta_seconds = average_duration * remaining
                        recent_rate = 60.0 / average_duration
                    self._report_progress(current_run, total, item, eta_seconds, recent_rate)
                    if not succeeded:
                        break
            result = database.finish_gps_write_run(write_run_id)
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
    ) -> bool:
        item_id = int(item["id"])
        backup: Path | None = None
        target: Path | None = None
        output_verified = False
        try:
            root = Path(str(item["root_path"])).resolve()
            target = (root / str(item["relative_path"])).resolve()
            if root not in target.parents:
                raise ValueError("目標檔案超出相機資料夾")
            stat = target.stat()
            if (
                stat.st_size != int(item["pre_size"])
                or stat.st_mtime_ns // 1_000_000_000
                != int(item["pre_mtime_ns"]) // 1_000_000_000
            ):
                raise ValueError("檔案在配對後已變更，拒絕寫入")
            if not target.is_file():
                raise ValueError("目標不是一般檔案")

            before_records, before_warnings = exiftool.extract([str(target)])
            if len(before_records) != 1:
                raise RuntimeError("ExifTool 無法在寫入前讀取檔案")
            before = before_records[0]
            if before.get("GPSLatitude") is not None or before.get("GPSLongitude") is not None:
                raise ValueError("檔案目前已經有 GPS，拒絕覆蓋")
            image_data_hash = str(before.get("ImageDataHash") or "")
            if not image_data_hash:
                raise RuntimeError("無法取得 JPEG 影像資料雜湊")
            if any("Error:" in warning for warning in before_warnings):
                raise RuntimeError("\n".join(before_warnings))

            backup = target.with_name(
                f".{target.stem}.cphotos-gps-{item_id}.backup{target.suffix}"
            )
            if backup.exists():
                raise ValueError("NAS 暫存原檔已存在，拒絕覆蓋")
            database.update_gps_write_item(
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
            database.update_gps_write_item(item_id, state="written")

            records, verify_warnings = exiftool.extract([str(target)])
            if len(records) != 1:
                raise RuntimeError("ExifTool 無法讀回已寫入檔案")
            record = records[0]
            if str(record.get("ImageDataHash") or "") != image_data_hash:
                raise RuntimeError("GPS 寫入改變了 JPEG 影像資料")
            latitude = float(record.get("GPSLatitude"))
            longitude = float(record.get("GPSLongitude"))
            if abs(latitude - float(item["latitude"])) > 1e-6 or abs(longitude - float(item["longitude"])) > 1e-6:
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
            database.mark_media_gps_written(
                int(item["target_media_id"]),
                latitude=float(item["latitude"]),
                longitude=float(item["longitude"]),
                size=final_stat.st_size,
                mtime_ns=final_stat.st_mtime_ns,
            )
            database.update_gps_write_item(item_id, state="verified")
            try:
                backup.unlink()
            except OSError:
                # The output is already fully verified. A cleanup failure must
                # retain the recoverable original instead of rolling back a
                # successful GPS write.
                pass
            else:
                try:
                    database.clear_gps_write_item_backup(item_id)
                except Exception:
                    # The photo and cleanup both succeeded. A stale database
                    # path is safer than changing a verified file again.
                    pass
            return True
        except Exception as error:
            recovery_error: Exception | None = None
            if not output_verified and backup and backup.is_file() and target is not None:
                try:
                    os.replace(backup, target)
                    database.clear_gps_write_item_backup(item_id)
                except Exception as restore_error:
                    recovery_error = restore_error
            elif backup is not None and not backup.exists():
                try:
                    database.clear_gps_write_item_backup(item_id)
                except Exception as cleanup_error:
                    recovery_error = cleanup_error
            message = str(error)
            if recovery_error is not None:
                message += f"；原檔自動還原失敗：{recovery_error}"
            database.update_gps_write_item(item_id, state="failed", error=message[:4000])
            return False

    def _report_progress(
        self,
        run: dict[str, object],
        total: int,
        item: dict[str, object] | None,
        eta_seconds: float | None,
        recent_rate_per_minute: float | None,
    ) -> None:
        if self.progress_callback is None:
            return
        processed = int(run["processed_count"])
        started_at = run.get("started_at")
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
        if rate_per_minute is None and processed and elapsed and run["state"] not in {"running", "prepared"}:
            rate_per_minute = processed / elapsed * 60.0
        completion = None
        if eta_seconds is not None:
            completion = (datetime.now().astimezone() + timedelta(seconds=eta_seconds)).isoformat()
        self.progress_callback(
            {
                "state": run["state"],
                "processed": processed,
                "total": total,
                "verified": int(run["verified_count"]),
                "failed": int(run["failed_count"]),
                "current": str(item["relative_path"]) if item else None,
                "rate_per_minute": rate_per_minute,
                "eta_seconds": eta_seconds,
                "estimated_completion_at": completion,
            }
        )
