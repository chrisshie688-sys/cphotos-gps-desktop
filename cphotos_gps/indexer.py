from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .db import InventoryDatabase, InventoryRecord
from .exiftool import ExifToolSession, resolve_exiftool
from .media import classify_inventory_path, excluded_directory, normalize_exiftool_record


@dataclass(frozen=True)
class ScanProgress:
    state: str
    root_id: int
    root_label: str
    scan_run_id: int
    generation: int
    enumerated: int = 0
    metadata: int = 0
    skipped_unchanged: int = 0
    errors: int = 0
    last_path: str | None = None
    message: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ScanCancelled(Exception):
    pass


def _batched(items: Sequence[str], size: int) -> Iterator[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class MediaIndexer:
    """Read-only filesystem scanner with bounded memory and resumable DB commits."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        exiftool_path: str | None = None,
        inventory_batch_size: int = 250,
        metadata_batch_size: int = 100,
        progress_callback: Callable[[ScanProgress], None] | None = None,
    ) -> None:
        self.database_path = Path(database_path)
        self.exiftool_path = exiftool_path
        self.inventory_batch_size = inventory_batch_size
        self.metadata_batch_size = metadata_batch_size
        self.progress_callback = progress_callback

    def _emit(self, progress: ScanProgress) -> None:
        if self.progress_callback:
            self.progress_callback(progress)

    @staticmethod
    def _walk(root: Path, cancel: threading.Event) -> Iterator[InventoryRecord]:
        def onerror(error: OSError) -> None:
            raise error

        for directory, directory_names, file_names in os.walk(root, followlinks=False, onerror=onerror):
            if cancel.is_set():
                raise ScanCancelled
            directory_names[:] = [name for name in directory_names if not excluded_directory(name)]
            directory_path = Path(directory)
            for name in file_names:
                if cancel.is_set():
                    raise ScanCancelled
                path = directory_path / name
                relative = path.relative_to(root)
                classification = classify_inventory_path(relative)
                try:
                    stat = path.lstat()
                except OSError:
                    yield InventoryRecord(
                        relative_path=relative.as_posix(),
                        size=0,
                        mtime_ns=0,
                        declared_extension=relative.suffix.lower(),
                        category="unreadable",
                        exclusion_reason="stat_failed",
                    )
                    continue
                if not path.is_file() or path.is_symlink():
                    continue
                if "\n" in str(relative) or "\r" in str(relative):
                    classification = type(classification)("unsupported", "newline_in_path")
                yield InventoryRecord(
                    relative_path=relative.as_posix(),
                    size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    declared_extension=relative.suffix.lower(),
                    category=classification.category,
                    exclusion_reason=classification.reason,
                )

    def scan_root(self, root_id: int, cancel: threading.Event | None = None) -> ScanProgress:
        cancel = cancel or threading.Event()
        with InventoryDatabase(self.database_path) as database:
            root = database.get_root(root_id)
            root_path = Path(root["path"])
            if not root_path.is_dir():
                raise FileNotFoundError(f"Root is not mounted or is not a directory: {root_path}")
            scan_run_id, generation = database.start_scan(root_id)
            base = ScanProgress(
                state="running",
                root_id=root_id,
                root_label=str(root["label"]),
                scan_run_id=scan_run_id,
                generation=generation,
            )
            self._emit(base)
            counters = {"enumerated": 0, "metadata": 0, "skipped": 0, "errors": 0}
            last_path: str | None = None

            def progress(state: str = "running", message: str | None = None) -> ScanProgress:
                return ScanProgress(
                    state=state,
                    root_id=root_id,
                    root_label=str(root["label"]),
                    scan_run_id=scan_run_id,
                    generation=generation,
                    enumerated=counters["enumerated"],
                    metadata=counters["metadata"],
                    skipped_unchanged=counters["skipped"],
                    errors=counters["errors"],
                    last_path=last_path,
                    message=message,
                )

            try:
                executable = resolve_exiftool(self.exiftool_path)
                with ExifToolSession(executable) as exiftool:
                    inventory: list[InventoryRecord] = []
                    for record in self._walk(root_path, cancel):
                        inventory.append(record)
                        if len(inventory) >= self.inventory_batch_size:
                            last_path = self._process_inventory(
                                database, exiftool, root_path, root_id, generation, inventory, counters, cancel
                            )
                            inventory.clear()
                            database.update_scan_progress(
                                scan_run_id,
                                root_id,
                                enumerated=counters["enumerated"],
                                metadata=counters["metadata"],
                                skipped_unchanged=counters["skipped"],
                                errors=counters["errors"],
                                last_path=last_path,
                            )
                            self._emit(progress())
                    if inventory:
                        last_path = self._process_inventory(
                            database, exiftool, root_path, root_id, generation, inventory, counters, cancel
                        )
                    database.update_scan_progress(
                        scan_run_id,
                        root_id,
                        enumerated=counters["enumerated"],
                        metadata=counters["metadata"],
                        skipped_unchanged=counters["skipped"],
                        errors=counters["errors"],
                        last_path=last_path,
                    )
                if cancel.is_set():
                    raise ScanCancelled
                database.finish_scan(scan_run_id, root_id, generation)
                result = progress("complete", "唯讀建庫完成")
                self._emit(result)
                return result
            except ScanCancelled:
                database.cancel_scan(scan_run_id, root_id)
                result = progress("cancelled", "掃描已停止；下次重跑會跳過未變更檔案")
                self._emit(result)
                return result
            except Exception as error:
                database.fail_scan(scan_run_id, root_id, str(error))
                result = progress("failed", str(error))
                self._emit(result)
                raise

    def _process_inventory(
        self,
        database: InventoryDatabase,
        exiftool: ExifToolSession,
        root_path: Path,
        root_id: int,
        generation: int,
        inventory: Sequence[InventoryRecord],
        counters: dict[str, int],
        cancel: threading.Event,
    ) -> str | None:
        metadata_paths, skipped = database.upsert_inventory_batch(root_id, generation, inventory)
        counters["enumerated"] += len(inventory)
        counters["skipped"] += skipped
        for relative_paths in _batched(metadata_paths, self.metadata_batch_size):
            if cancel.is_set():
                raise ScanCancelled
            absolute_paths = [str(root_path / relative) for relative in relative_paths]
            records, warnings = exiftool.extract(absolute_paths)
            # ExifTool may return forward slashes on Windows even when passed
            # backslashes. Native Path equality handles both and Windows casing.
            by_source = {Path(str(record.get("SourceFile", ""))): record for record in records}
            updates: list[tuple[str, dict[str, Any]]] = []
            for relative, absolute in zip(relative_paths, absolute_paths):
                raw = by_source.get(Path(absolute))
                if raw is None:
                    database.mark_error(root_id, relative, "ExifTool returned no metadata record")
                    counters["errors"] += 1
                    continue
                metadata = normalize_exiftool_record(raw)
                if metadata["status"] == "unreadable":
                    counters["errors"] += 1
                updates.append((relative, metadata))
            database.update_metadata_batch(root_id, updates)
            counters["metadata"] += len(relative_paths)
            if warnings:
                # Minor MakerNote warnings remain preserved in raw metadata; they
                # are not file-read failures and must not inflate the error count.
                pass
        return inventory[-1].relative_path if inventory else None
