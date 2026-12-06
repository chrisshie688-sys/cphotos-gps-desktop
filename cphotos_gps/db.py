from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator, Sequence


SCHEMA_VERSION = 10


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class InventoryRecord:
    relative_path: str
    size: int
    mtime_ns: int
    declared_extension: str
    category: str
    exclusion_reason: str | None = None


def read_only_uri(path: Path) -> str:
    """A SQLite URI for an absolute path; `#`, `?`, `%` and spaces are percent-encoded."""
    uri = path.as_uri()
    if uri.startswith("file://") and not uri.startswith("file:///"):
        # A Windows share (file://server/share/...) needs an empty URI authority.
        uri = "file:////" + uri[len("file://"):]
    return uri + "?mode=ro"


class InventoryDatabase:
    """The durable inventory and write-queue database.

    Stateful operations use short transactions while dashboard requests use
    read-only connections, so scans, queues, and UI polling remain isolated.
    """

    def __init__(self, path: str | Path, *, read_only: bool = False) -> None:
        self.path = Path(path).expanduser().resolve()
        self.read_only = read_only
        if read_only:
            self.connection = sqlite3.connect(read_only_uri(self.path), uri=True, timeout=30)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function(
            "parent_path",
            1,
            lambda value: str(PurePosixPath(str(value)).parent) if value else "",
            deterministic=True,
        )
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.execute("PRAGMA busy_timeout = 30000")
        if not read_only:
            self.connection.execute("PRAGMA journal_mode = WAL")
            self.connection.execute("PRAGMA synchronous = NORMAL")
            self._migrate()

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> InventoryDatabase:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self.connection:
            yield self.connection

    def _migrate(self) -> None:
        with self.transaction() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS root (
                    id INTEGER PRIMARY KEY,
                    label TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE,
                    role_hint TEXT NOT NULL DEFAULT 'mixed',
                    status TEXT NOT NULL DEFAULT 'idle',
                    generation INTEGER NOT NULL DEFAULT 0,
                    started_at TEXT,
                    completed_at TEXT,
                    last_error TEXT,
                    enumerated_count INTEGER NOT NULL DEFAULT 0,
                    metadata_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scan_run (
                    id INTEGER PRIMARY KEY,
                    root_id INTEGER NOT NULL REFERENCES root(id) ON DELETE CASCADE,
                    generation INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    enumerated_count INTEGER NOT NULL DEFAULT 0,
                    metadata_count INTEGER NOT NULL DEFAULT 0,
                    skipped_unchanged_count INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    last_path TEXT,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS media_index (
                    id INTEGER PRIMARY KEY,
                    root_id INTEGER NOT NULL REFERENCES root(id) ON DELETE CASCADE,
                    relative_path TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    declared_extension TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    exclusion_reason TEXT,
                    detected_file_type TEXT,
                    mime_type TEXT,
                    media_kind TEXT,
                    make TEXT,
                    model TEXT,
                    software TEXT,
                    capture_time_raw TEXT,
                    capture_time_normalized TEXT,
                    capture_time_source TEXT,
                    timezone_source TEXT,
                    offset_time_original TEXT,
                    latitude REAL,
                    longitude REAL,
                    altitude REAL,
                    has_gps INTEGER NOT NULL DEFAULT 0,
                    screenshot_state TEXT NOT NULL DEFAULT 'unknown',
                    screenshot_reason TEXT,
                    image_width INTEGER,
                    image_height INTEGER,
                    duration_seconds REAL,
                    content_identifier TEXT,
                    metadata_json TEXT,
                    error TEXT,
                    indexed_at TEXT,
                    verified_at TEXT,
                    UNIQUE(root_id, relative_path)
                );

                CREATE INDEX IF NOT EXISTS media_status_idx
                    ON media_index(root_id, status);
                CREATE INDEX IF NOT EXISTS media_device_idx
                    ON media_index(make, model);
                CREATE INDEX IF NOT EXISTS media_capture_idx
                    ON media_index(capture_time_normalized, id);
                CREATE INDEX IF NOT EXISTS media_gps_idx
                    ON media_index(has_gps, capture_time_normalized);
                CREATE INDEX IF NOT EXISTS media_screenshot_idx
                    ON media_index(screenshot_state, id);

                CREATE TABLE IF NOT EXISTS match_run (
                    id INTEGER PRIMARY KEY,
                    state TEXT NOT NULL,
                    policy TEXT NOT NULL DEFAULT 'window',
                    window_seconds INTEGER NOT NULL,
                    inventory_signature TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    completed_at TEXT,
                    target_count INTEGER NOT NULL DEFAULT 0,
                    anchor_count INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    suggested_count INTEGER NOT NULL DEFAULT 0,
                    outside_window_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS match_suggestion (
                    id INTEGER PRIMARY KEY,
                    run_id INTEGER NOT NULL REFERENCES match_run(id) ON DELETE CASCADE,
                    target_media_id INTEGER NOT NULL REFERENCES media_index(id) ON DELETE CASCADE,
                    anchor_media_id INTEGER REFERENCES media_index(id) ON DELETE SET NULL,
                    delta_seconds REAL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_id, target_media_id)
                );

                CREATE INDEX IF NOT EXISTS match_suggestion_run_state_idx
                    ON match_suggestion(run_id, state, target_media_id);

                CREATE TABLE IF NOT EXISTS gps_write_run (
                    id INTEGER PRIMARY KEY,
                    match_run_id INTEGER NOT NULL REFERENCES match_run(id),
                    state TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    backup_dir TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    planned_count INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    verified_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT
                );

                CREATE TABLE IF NOT EXISTS gps_write_item (
                    id INTEGER PRIMARY KEY,
                    write_run_id INTEGER NOT NULL REFERENCES gps_write_run(id) ON DELETE CASCADE,
                    match_suggestion_id INTEGER NOT NULL REFERENCES match_suggestion(id),
                    target_media_id INTEGER NOT NULL REFERENCES media_index(id),
                    anchor_media_id INTEGER NOT NULL REFERENCES media_index(id),
                    root_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    pre_size INTEGER NOT NULL,
                    pre_mtime_ns INTEGER NOT NULL,
                    pre_image_data_hash TEXT,
                    backup_path TEXT,
                    state TEXT NOT NULL DEFAULT 'pending',
                    error TEXT,
                    written_at TEXT,
                    verified_at TEXT,
                    UNIQUE(write_run_id, target_media_id)
                );

                CREATE INDEX IF NOT EXISTS gps_write_item_run_state_idx
                    ON gps_write_item(write_run_id, state, id);

                CREATE TABLE IF NOT EXISTS manual_gps_batch (
                    id INTEGER PRIMARY KEY,
                    state TEXT NOT NULL DEFAULT 'draft',
                    source_kind TEXT NOT NULL,
                    source_media_id INTEGER REFERENCES media_index(id) ON DELETE SET NULL,
                    location_label TEXT,
                    location_detail TEXT,
                    folder_path TEXT,
                    created_at TEXT NOT NULL,
                    queued_at TEXT,
                    started_at TEXT,
                    completed_at TEXT,
                    planned_count INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    verified_count INTEGER NOT NULL DEFAULT 0,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    replace_existing_count INTEGER NOT NULL DEFAULT 0,
                    transfer_key TEXT,
                    remote_batch_id INTEGER,
                    remote_writer_url TEXT,
                    transferred_at TEXT,
                    error TEXT
                );

                CREATE INDEX IF NOT EXISTS manual_gps_batch_state_idx
                    ON manual_gps_batch(state, queued_at, id);

                CREATE TABLE IF NOT EXISTS manual_gps_batch_item (
                    id INTEGER PRIMARY KEY,
                    batch_id INTEGER NOT NULL REFERENCES manual_gps_batch(id) ON DELETE CASCADE,
                    media_id INTEGER NOT NULL REFERENCES media_index(id) ON DELETE CASCADE,
                    root_path TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    replace_existing INTEGER NOT NULL DEFAULT 0,
                    expected_latitude REAL,
                    expected_longitude REAL,
                    pre_size INTEGER NOT NULL,
                    pre_mtime_ns INTEGER NOT NULL,
                    backup_path TEXT,
                    pre_image_data_hash TEXT,
                    state TEXT NOT NULL DEFAULT 'draft',
                    error TEXT,
                    written_at TEXT,
                    verified_at TEXT,
                    UNIQUE(batch_id, media_id)
                );

                CREATE INDEX IF NOT EXISTS manual_gps_batch_item_state_idx
                    ON manual_gps_batch_item(batch_id, state, id);

                CREATE TABLE IF NOT EXISTS manual_gps_draft (
                    media_id INTEGER PRIMARY KEY REFERENCES media_index(id) ON DELETE CASCADE,
                    batch_id INTEGER REFERENCES manual_gps_batch(id) ON DELETE SET NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    source_kind TEXT NOT NULL,
                    source_media_id INTEGER REFERENCES media_index(id) ON DELETE SET NULL,
                    location_label TEXT,
                    location_detail TEXT,
                    replace_existing INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS manual_gps_draft_updated_idx
                    ON manual_gps_draft(updated_at DESC, media_id);
                """
            )
            match_run_columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(match_run)")
            }
            if "policy" not in match_run_columns:
                connection.execute(
                    "ALTER TABLE match_run ADD COLUMN policy TEXT NOT NULL DEFAULT 'window'"
                )
            gps_write_columns = {
                str(row["name"]) for row in connection.execute("PRAGMA table_info(gps_write_item)")
            }
            if "pre_image_data_hash" not in gps_write_columns:
                connection.execute(
                    "ALTER TABLE gps_write_item ADD COLUMN pre_image_data_hash TEXT"
                )
            manual_draft_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(manual_gps_draft)")
            }
            if "replace_existing" not in manual_draft_columns:
                connection.execute(
                    "ALTER TABLE manual_gps_draft "
                    "ADD COLUMN replace_existing INTEGER NOT NULL DEFAULT 0"
                )
            if "batch_id" not in manual_draft_columns:
                connection.execute(
                    "ALTER TABLE manual_gps_draft "
                    "ADD COLUMN batch_id INTEGER REFERENCES manual_gps_batch(id) ON DELETE SET NULL"
                )
            for name in ("location_label", "location_detail"):
                if name not in manual_draft_columns:
                    connection.execute(
                        f"ALTER TABLE manual_gps_draft ADD COLUMN {name} TEXT"
                    )
            manual_batch_columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(manual_gps_batch)")
            }
            for name, definition in (
                ("location_label", "TEXT"),
                ("location_detail", "TEXT"),
                ("transfer_key", "TEXT"),
                ("remote_batch_id", "INTEGER"),
                ("remote_writer_url", "TEXT"),
                ("transferred_at", "TEXT"),
            ):
                if name not in manual_batch_columns:
                    connection.execute(
                        f"ALTER TABLE manual_gps_batch ADD COLUMN {name} {definition}"
                    )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS manual_gps_batch_transfer_key_idx "
                "ON manual_gps_batch(transfer_key) WHERE transfer_key IS NOT NULL"
            )
            # Drafts created before schema v8 had no durable batch. Group them
            # by the original apply timestamp/source/coordinates so every
            # legacy apply becomes an independently schedulable batch without
            # touching media files.
            legacy_groups = list(
                connection.execute(
                    """
                    SELECT updated_at, MIN(created_at) AS created_at,
                        source_kind, source_media_id, latitude, longitude,
                        COUNT(*) AS planned_count,
                        SUM(replace_existing) AS replace_existing_count
                    FROM manual_gps_draft
                    WHERE batch_id IS NULL
                    GROUP BY updated_at, source_kind, source_media_id, latitude, longitude
                    ORDER BY updated_at, latitude, longitude
                    """
                )
            )
            for group in legacy_groups:
                cursor = connection.execute(
                    """
                    INSERT INTO manual_gps_batch(
                        state, source_kind, source_media_id, folder_path, created_at,
                        planned_count, replace_existing_count
                    ) VALUES('draft', ?, ?, NULL, ?, ?, ?)
                    """,
                    (
                        str(group["source_kind"]),
                        int(group["source_media_id"])
                        if group["source_media_id"] is not None
                        else None,
                        str(group["created_at"]),
                        int(group["planned_count"]),
                        int(group["replace_existing_count"] or 0),
                    ),
                )
                batch_id = int(cursor.lastrowid)
                parameters = (
                    batch_id,
                    str(group["updated_at"]),
                    str(group["source_kind"]),
                    group["source_media_id"],
                    float(group["latitude"]),
                    float(group["longitude"]),
                )
                connection.execute(
                    """
                    INSERT INTO manual_gps_batch_item(
                        batch_id, media_id, root_path, relative_path, latitude, longitude,
                        replace_existing, expected_latitude, expected_longitude,
                        pre_size, pre_mtime_ns, state
                    )
                    SELECT ?, draft.media_id, root.path, media.relative_path,
                        draft.latitude, draft.longitude, draft.replace_existing,
                        CASE WHEN draft.replace_existing=1 THEN media.latitude END,
                        CASE WHEN draft.replace_existing=1 THEN media.longitude END,
                        media.size, media.mtime_ns, 'draft'
                    FROM manual_gps_draft draft
                    JOIN media_index media ON media.id=draft.media_id
                    JOIN root ON root.id=media.root_id
                    WHERE draft.batch_id IS NULL
                      AND draft.updated_at=? AND draft.source_kind=?
                      AND draft.source_media_id IS ?
                      AND draft.latitude=? AND draft.longitude=?
                    """,
                    parameters,
                )
                connection.execute(
                    """
                    UPDATE manual_gps_draft SET batch_id=?
                    WHERE batch_id IS NULL
                      AND updated_at=? AND source_kind=?
                      AND source_media_id IS ?
                      AND latitude=? AND longitude=?
                    """,
                    parameters,
                )
            connection.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )

    def add_root(self, label: str, path: str | Path, role_hint: str = "mixed") -> int:
        normalized = str(Path(path).expanduser().resolve())
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """
                INSERT INTO root(label, path, role_hint, updated_at)
                VALUES(?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    label=excluded.label,
                    role_hint=excluded.role_hint,
                    updated_at=excluded.updated_at
                """,
                (label, normalized, role_hint, now),
            )
            row = connection.execute("SELECT id FROM root WHERE path = ?", (normalized,)).fetchone()
        assert row is not None
        return int(row["id"])

    def roots(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM root ORDER BY id")]

    def get_root(self, root_id: int) -> dict[str, Any]:
        row = self.connection.execute("SELECT * FROM root WHERE id = ?", (root_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown root id: {root_id}")
        return dict(row)

    def start_scan(self, root_id: int) -> tuple[int, int]:
        now = utc_now()
        with self.transaction() as connection:
            root = connection.execute("SELECT generation FROM root WHERE id = ?", (root_id,)).fetchone()
            if root is None:
                raise KeyError(f"Unknown root id: {root_id}")
            generation = int(root["generation"]) + 1
            connection.execute(
                """
                UPDATE root SET status='scanning', generation=?, started_at=?, completed_at=NULL,
                    last_error=NULL, enumerated_count=0, metadata_count=0, updated_at=?
                WHERE id=?
                """,
                (generation, now, now, root_id),
            )
            cursor = connection.execute(
                """
                INSERT INTO scan_run(root_id, generation, state, started_at)
                VALUES(?, ?, 'running', ?)
                """,
                (root_id, generation, now),
            )
        return int(cursor.lastrowid), generation

    def upsert_inventory_batch(
        self,
        root_id: int,
        generation: int,
        records: Sequence[InventoryRecord],
    ) -> tuple[list[str], int]:
        if not records:
            return [], 0
        existing: dict[str, sqlite3.Row] = {}
        paths = [record.relative_path for record in records]
        for start in range(0, len(paths), 400):
            chunk = paths[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            query = (
                "SELECT relative_path, size, mtime_ns, status FROM media_index "
                f"WHERE root_id=? AND relative_path IN ({placeholders})"
            )
            for row in self.connection.execute(query, (root_id, *chunk)):
                existing[str(row["relative_path"])] = row

        metadata_paths: list[str] = []
        skipped_unchanged = 0
        rows: list[tuple[Any, ...]] = []
        for record in records:
            previous = existing.get(record.relative_path)
            unchanged = bool(
                previous
                and int(previous["size"]) == record.size
                and int(previous["mtime_ns"]) == record.mtime_ns
            )
            if record.category == "supported":
                if unchanged and previous and previous["status"] == "indexed":
                    status = "indexed"
                    skipped_unchanged += 1
                else:
                    status = "pending"
                    metadata_paths.append(record.relative_path)
            else:
                status = record.category
            rows.append(
                (
                    root_id,
                    record.relative_path,
                    record.size,
                    record.mtime_ns,
                    record.declared_extension,
                    generation,
                    status,
                    record.exclusion_reason,
                )
            )

        with self.transaction() as connection:
            connection.executemany(
                """
                INSERT INTO media_index(
                    root_id, relative_path, size, mtime_ns, declared_extension,
                    generation, status, exclusion_reason
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(root_id, relative_path) DO UPDATE SET
                    size=excluded.size,
                    mtime_ns=excluded.mtime_ns,
                    declared_extension=excluded.declared_extension,
                    generation=excluded.generation,
                    status=excluded.status,
                    exclusion_reason=excluded.exclusion_reason,
                    error=CASE WHEN excluded.status='pending' THEN NULL ELSE media_index.error END,
                    indexed_at=CASE WHEN excluded.status='pending' THEN NULL ELSE media_index.indexed_at END
                """,
                rows,
            )
        return metadata_paths, skipped_unchanged

    def update_metadata(self, root_id: int, relative_path: str, metadata: dict[str, Any]) -> None:
        self.update_metadata_batch(root_id, [(relative_path, metadata)])

    def update_metadata_batch(
        self,
        root_id: int,
        items: Sequence[tuple[str, dict[str, Any]]],
    ) -> None:
        if not items:
            return
        now = utc_now()
        rows: list[tuple[Any, ...]] = []
        for relative_path, metadata in items:
            rows.append(
                (
                    metadata.get("status", "indexed"),
                    metadata.get("detected_file_type"),
                    metadata.get("mime_type"),
                    metadata.get("media_kind"),
                    metadata.get("make"),
                    metadata.get("model"),
                    metadata.get("software"),
                    metadata.get("capture_time_raw"),
                    metadata.get("capture_time_normalized"),
                    metadata.get("capture_time_source"),
                    metadata.get("timezone_source"),
                    metadata.get("offset_time_original"),
                    metadata.get("latitude"),
                    metadata.get("longitude"),
                    metadata.get("altitude"),
                    int(bool(metadata.get("has_gps"))),
                    metadata.get("screenshot_state", "unknown"),
                    metadata.get("screenshot_reason"),
                    metadata.get("image_width"),
                    metadata.get("image_height"),
                    metadata.get("duration_seconds"),
                    metadata.get("content_identifier"),
                    json.dumps(metadata.get("raw", {}), ensure_ascii=False, sort_keys=True),
                    metadata.get("error"),
                    now,
                    now,
                    root_id,
                    relative_path,
                )
            )
        with self.transaction() as connection:
            connection.executemany(
                """
                UPDATE media_index SET
                    status=?, detected_file_type=?, mime_type=?, media_kind=?,
                    make=?, model=?, software=?, capture_time_raw=?, capture_time_normalized=?,
                    capture_time_source=?, timezone_source=?, offset_time_original=?,
                    latitude=?, longitude=?, altitude=?, has_gps=?, screenshot_state=?,
                    screenshot_reason=?, image_width=?, image_height=?, duration_seconds=?,
                    content_identifier=?, metadata_json=?, error=?, indexed_at=?, verified_at=?
                WHERE root_id=? AND relative_path=?
                """,
                rows,
            )

    def mark_error(self, root_id: int, relative_path: str, error: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE media_index SET status='unreadable', error=?, indexed_at=?
                WHERE root_id=? AND relative_path=?
                """,
                (error[:4000], utc_now(), root_id, relative_path),
            )

    def update_scan_progress(
        self,
        scan_run_id: int,
        root_id: int,
        *,
        enumerated: int,
        metadata: int,
        skipped_unchanged: int,
        errors: int,
        last_path: str | None,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE scan_run SET enumerated_count=?, metadata_count=?,
                    skipped_unchanged_count=?, error_count=?, last_path=? WHERE id=?
                """,
                (enumerated, metadata, skipped_unchanged, errors, last_path, scan_run_id),
            )
            connection.execute(
                """
                UPDATE root SET enumerated_count=?, metadata_count=?, updated_at=? WHERE id=?
                """,
                (enumerated, metadata, utc_now(), root_id),
            )

    def finish_scan(self, scan_run_id: int, root_id: int, generation: int) -> None:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE media_index SET status='missing', error='Not seen in latest complete scan'
                WHERE root_id=? AND generation<>? AND status<>'missing'
                """,
                (root_id, generation),
            )
            connection.execute(
                "UPDATE scan_run SET state='complete', completed_at=? WHERE id=?",
                (now, scan_run_id),
            )
            connection.execute(
                """
                UPDATE root SET status='complete', completed_at=?, updated_at=? WHERE id=?
                """,
                (now, now, root_id),
            )

    def fail_scan(self, scan_run_id: int, root_id: int, error: str) -> None:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                "UPDATE scan_run SET state='failed', completed_at=?, error=? WHERE id=?",
                (now, error[:4000], scan_run_id),
            )
            connection.execute(
                "UPDATE root SET status='failed', last_error=?, updated_at=? WHERE id=?",
                (error[:4000], now, root_id),
            )

    def cancel_scan(self, scan_run_id: int, root_id: int) -> None:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                "UPDATE scan_run SET state='cancelled', completed_at=? WHERE id=?",
                (now, scan_run_id),
            )
            connection.execute(
                "UPDATE root SET status='cancelled', updated_at=? WHERE id=?",
                (now, root_id),
            )

    def summary(self) -> dict[str, Any]:
        roots = self.roots()
        totals = {
            "files": 0,
            "indexed": 0,
            "pending": 0,
            "excluded": 0,
            "unsupported": 0,
            "unreadable": 0,
            "missing": 0,
            "gps": 0,
            "screenshots": 0,
            "screenshot_unknown": 0,
        }
        root_summaries: list[dict[str, Any]] = []
        for root in roots:
            counts = {
                str(row["status"]): int(row["count"])
                for row in self.connection.execute(
                    "SELECT status, COUNT(*) AS count FROM media_index WHERE root_id=? GROUP BY status",
                    (root["id"],),
                )
            }
            gps = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM media_index WHERE root_id=? AND status='indexed' AND has_gps=1",
                    (root["id"],),
                ).fetchone()[0]
            )
            screenshots = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM media_index WHERE root_id=? AND status='indexed' AND screenshot_state='yes'",
                    (root["id"],),
                ).fetchone()[0]
            )
            screenshot_unknown = int(
                self.connection.execute(
                    "SELECT COUNT(*) FROM media_index WHERE root_id=? AND status='indexed' AND screenshot_state='unknown'",
                    (root["id"],),
                ).fetchone()[0]
            )
            files = sum(counts.values())
            item = {
                **root,
                "counts": counts,
                "files": files,
                "gps": gps,
                "screenshots": screenshots,
                "screenshot_unknown": screenshot_unknown,
            }
            root_summaries.append(item)
            totals["files"] += files
            for key in ("indexed", "pending", "excluded", "unsupported", "unreadable", "missing"):
                totals[key] += counts.get(key, 0)
            totals["gps"] += gps
            totals["screenshots"] += screenshots
            totals["screenshot_unknown"] += screenshot_unknown
        accounted = sum(
            totals[key] for key in ("indexed", "pending", "excluded", "unsupported", "unreadable", "missing")
        )
        return {
            "schema_version": SCHEMA_VERSION,
            "database_path": str(self.path),
            "roots": root_summaries,
            "totals": totals,
            "accounted": accounted,
            "balanced": accounted == totals["files"],
        }

    def device_counts(self, limit: int = 500) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """
            SELECT COALESCE(make, '') AS make, COALESCE(model, '') AS model,
                COUNT(*) AS count,
                SUM(CASE WHEN has_gps=1 THEN 1 ELSE 0 END) AS gps_count,
                SUM(CASE WHEN screenshot_state='yes' THEN 1 ELSE 0 END) AS screenshot_count,
                SUM(CASE WHEN status='unreadable' THEN 1 ELSE 0 END) AS unreadable_count
            FROM media_index
            WHERE status IN ('indexed', 'unreadable')
            GROUP BY COALESCE(make, ''), COALESCE(model, '')
            ORDER BY count DESC, make, model
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]

    def errors(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """
            SELECT m.id, r.label AS root_label, m.relative_path, m.status, m.error
            FROM media_index m JOIN root r ON r.id=m.root_id
            WHERE m.status IN ('unreadable', 'missing')
            ORDER BY m.id DESC LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in rows]

    def media_page(
        self,
        *,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("m.status=?")
            params.append(status)
        if query:
            where.append("(m.relative_path LIKE ? OR m.make LIKE ? OR m.model LIKE ?)")
            pattern = f"%{query}%"
            params.extend((pattern, pattern, pattern))
        clause = " WHERE " + " AND ".join(where) if where else ""
        count = int(
            self.connection.execute(
                "SELECT COUNT(*) FROM media_index m" + clause,
                params,
            ).fetchone()[0]
        )
        rows = self.connection.execute(
            """
            SELECT m.id, r.label AS root_label, m.relative_path, m.status,
                m.detected_file_type, m.make, m.model, m.capture_time_normalized,
                m.has_gps, m.screenshot_state, m.error
            FROM media_index m JOIN root r ON r.id=m.root_id
            """
            + clause
            + " ORDER BY m.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return {"total": count, "items": [dict(row) for row in rows]}

    @staticmethod
    def _manual_media_filters(
        *,
        gps: str,
        query: str | None,
        folder: str | None,
    ) -> tuple[str, list[Any]]:
        if gps not in {"missing", "has", "draft", "all"}:
            raise ValueError("Unknown GPS filter")
        where = [
            "m.status='indexed'",
            "m.media_kind='image'",
            "lower(m.declared_extension) IN ('.jpg', '.jpeg')",
            "m.screenshot_state='no'",
            "r.role_hint='camera'",
        ]
        params: list[Any] = []
        if gps == "missing":
            where.append("m.has_gps=0 AND d.media_id IS NULL")
        elif gps == "has":
            where.append("m.has_gps=1")
        elif gps == "draft":
            where.append("d.media_id IS NOT NULL")
        if query:
            where.append("(m.relative_path LIKE ? OR m.make LIKE ? OR m.model LIKE ?)")
            pattern = f"%{query}%"
            params.extend((pattern, pattern, pattern))
        if folder:
            normalized = str(PurePosixPath(folder))
            where.append("parent_path(m.relative_path)=?")
            params.append(normalized)
        return " WHERE " + " AND ".join(where), params

    def manual_media_page(
        self,
        *,
        limit: int = 72,
        offset: int = 0,
        gps: str = "missing",
        query: str | None = None,
        folder: str | None = None,
    ) -> dict[str, Any]:
        clause, params = self._manual_media_filters(
            gps=gps,
            query=query,
            folder=folder,
        )
        joins = (
            " FROM media_index m JOIN root r ON r.id=m.root_id "
            "LEFT JOIN manual_gps_draft d ON d.media_id=m.id"
        )
        total = int(
            self.connection.execute("SELECT COUNT(*)" + joins + clause, params).fetchone()[0]
        )
        rows = self.connection.execute(
            """
            SELECT m.id, m.relative_path, r.label AS root_label,
                m.capture_time_normalized, m.make, m.model,
                m.latitude, m.longitude, m.has_gps,
                d.latitude AS draft_latitude, d.longitude AS draft_longitude,
                d.source_kind AS draft_source_kind, d.source_media_id,
                d.location_label AS draft_location_label,
                d.location_detail AS draft_location_detail,
                d.replace_existing AS draft_replace_existing,
                d.batch_id AS draft_batch_id,
                d.updated_at AS draft_updated_at,
                parent_path(m.relative_path) AS folder_path
            """
            + joins
            + clause
            + " ORDER BY m.capture_time_normalized DESC, m.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return {"total": total, "items": [dict(row) for row in rows]}

    def manual_folders(
        self,
        *,
        gps: str = "missing",
        query: str | None = None,
    ) -> dict[str, Any]:
        clause, params = self._manual_media_filters(
            gps=gps,
            query=query,
            folder=None,
        )
        joins = (
            " FROM media_index m JOIN root r ON r.id=m.root_id "
            "LEFT JOIN manual_gps_draft d ON d.media_id=m.id"
        )
        rows = self.connection.execute(
            """
            SELECT parent_path(m.relative_path) AS folder_path,
                COUNT(*) AS count,
                SUM(CASE WHEN m.has_gps=1 THEN 1 ELSE 0 END) AS gps_count,
                SUM(CASE WHEN d.media_id IS NOT NULL THEN 1 ELSE 0 END) AS draft_count,
                MAX(m.capture_time_normalized) AS latest_capture_time
            """
            + joins
            + clause
            + " GROUP BY folder_path ORDER BY latest_capture_time DESC, folder_path",
            params,
        )
        items: list[dict[str, Any]] = []
        total = 0
        for row in rows:
            item = dict(row)
            folder_path = str(item["folder_path"])
            item["folder_name"] = PurePosixPath(folder_path).name or folder_path
            item["count"] = int(item["count"] or 0)
            item["gps_count"] = int(item["gps_count"] or 0)
            item["draft_count"] = int(item["draft_count"] or 0)
            total += item["count"]
            items.append(item)
        return {"total": total, "folder_count": len(items), "items": items}

    def _create_manual_gps_batch(
        self,
        connection: sqlite3.Connection,
        rows: Sequence[sqlite3.Row],
        *,
        latitude: float,
        longitude: float,
        source_kind: str,
        source_media_id: int | None,
        location_label: str | None,
        location_detail: str | None,
        folder_path: str | None,
        allow_replace_existing: bool,
    ) -> int:
        if not rows:
            raise ValueError("沒有可建立草稿的相機 JPEG")
        now = utc_now()
        replace_count = sum(
            1 for row in rows if allow_replace_existing and bool(row["has_gps"])
        )
        invalid_existing = [
            row
            for row in rows
            if allow_replace_existing
            and bool(row["has_gps"])
            and (row["latitude"] is None or row["longitude"] is None)
        ]
        if invalid_existing:
            raise ValueError("已有 GPS 的照片缺少可驗證座標，不能建立改寫草稿")

        media_ids = [int(row["id"]) for row in rows]
        immutable_conflicts = 0
        for start in range(0, len(media_ids), 400):
            chunk = media_ids[start : start + 400]
            placeholders = ",".join("?" for _ in chunk)
            immutable_conflicts += int(
                connection.execute(
                    f"""
                    SELECT COUNT(*) FROM manual_gps_batch_item
                    WHERE media_id IN ({placeholders})
                      AND state IN ('queued', 'writing', 'written')
                    """,
                    chunk,
                ).fetchone()[0]
            )
        if immutable_conflicts:
            raise ValueError("選取內容已有排程中的寫入批次；完成或處理失敗後才能建立新草稿")

        # A newer draft supersedes only the affected items from older draft batches.
        # Queued/running batches are immutable and cannot be silently changed here.
        connection.executemany(
            """
            UPDATE manual_gps_batch_item SET state='superseded'
            WHERE media_id=? AND state='draft'
              AND batch_id=(SELECT batch_id FROM manual_gps_draft WHERE media_id=?)
            """,
            [(int(row["id"]), int(row["id"])) for row in rows],
        )
        connection.execute(
            """
            UPDATE manual_gps_batch SET state='superseded', completed_at=?
            WHERE state='draft'
              AND NOT EXISTS (
                SELECT 1 FROM manual_gps_batch_item item
                WHERE item.batch_id=manual_gps_batch.id AND item.state='draft'
              )
            """,
            (now,),
        )

        normalized_label = str(location_label or "").strip()[:200] or None
        normalized_detail = str(location_detail or "").strip()[:1000] or None
        cursor = connection.execute(
            """
            INSERT INTO manual_gps_batch(
                state, source_kind, source_media_id, location_label, location_detail,
                folder_path, created_at,
                planned_count, replace_existing_count
            ) VALUES('draft', ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                source_kind,
                source_media_id,
                normalized_label,
                normalized_detail,
                folder_path,
                now,
                len(rows),
                replace_count,
            ),
        )
        batch_id = int(cursor.lastrowid)
        connection.executemany(
            """
            INSERT INTO manual_gps_batch_item(
                batch_id, media_id, root_path, relative_path, latitude, longitude,
                replace_existing, expected_latitude, expected_longitude,
                pre_size, pre_mtime_ns, state
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft')
            """,
            [
                (
                    batch_id,
                    int(row["id"]),
                    str(row["root_path"]),
                    str(row["relative_path"]),
                    latitude,
                    longitude,
                    int(allow_replace_existing and bool(row["has_gps"])),
                    float(row["latitude"]) if row["latitude"] is not None else None,
                    float(row["longitude"]) if row["longitude"] is not None else None,
                    int(row["size"]),
                    int(row["mtime_ns"]),
                )
                for row in rows
            ],
        )
        connection.executemany(
            """
            INSERT INTO manual_gps_draft(
                media_id, batch_id, latitude, longitude, source_kind, source_media_id,
                location_label, location_detail, replace_existing, created_at, updated_at
            ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(media_id) DO UPDATE SET
                batch_id=excluded.batch_id,
                latitude=excluded.latitude,
                longitude=excluded.longitude,
                source_kind=excluded.source_kind,
                source_media_id=excluded.source_media_id,
                location_label=excluded.location_label,
                location_detail=excluded.location_detail,
                replace_existing=excluded.replace_existing,
                updated_at=excluded.updated_at
            """,
            [
                (
                    int(row["id"]),
                    batch_id,
                    latitude,
                    longitude,
                    source_kind,
                    source_media_id,
                    normalized_label,
                    normalized_detail,
                    int(allow_replace_existing and bool(row["has_gps"])),
                    now,
                    now,
                )
                for row in rows
            ],
        )
        return batch_id

    def apply_manual_gps_drafts(
        self,
        media_ids: Sequence[int],
        *,
        latitude: float,
        longitude: float,
        source_kind: str,
        source_media_id: int | None = None,
        location_label: str | None = None,
        location_detail: str | None = None,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(int(value) for value in media_ids))
        if not unique_ids:
            raise ValueError("請先選擇至少一張照片")
        if len(unique_ids) > 5000:
            raise ValueError("單次最多可套用 5,000 張照片")
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("GPS 經緯度超出有效範圍")
        if source_kind not in {"copied", "map", "coordinates"}:
            raise ValueError("Unknown GPS draft source")
        if source_kind == "copied" and source_media_id is None:
            raise ValueError("複製照片位置時必須指定 GPS 來源")
        if source_kind != "copied":
            source_media_id = None
        gps_clause = "" if replace_existing else " AND m.has_gps=0"
        with self.transaction() as connection:
            rows: list[sqlite3.Row] = []
            for start in range(0, len(unique_ids), 400):
                chunk = unique_ids[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(
                    connection.execute(
                        f"""
                        SELECT m.id, m.has_gps, m.latitude, m.longitude,
                            m.size, m.mtime_ns, m.relative_path, r.path AS root_path
                        FROM media_index m JOIN root r ON r.id=m.root_id
                        WHERE m.id IN ({placeholders})
                          AND m.status='indexed'
                          AND m.media_kind='image'
                          AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
                          AND m.screenshot_state='no'
                          AND r.role_hint='camera'
                          {gps_clause}
                        """,
                        chunk,
                    )
                )
            eligible_rows = {int(row["id"]): row for row in rows}
            eligible = set(eligible_rows)
            if eligible != set(unique_ids):
                raise ValueError("選取內容包含截圖、非相機 JPEG、無法索引或已有 GPS 的照片")
            if source_media_id is not None:
                source = connection.execute(
                    """
                    SELECT id, latitude, longitude FROM media_index
                    WHERE id=? AND status='indexed' AND has_gps=1
                      AND latitude IS NOT NULL AND longitude IS NOT NULL
                      AND screenshot_state='no'
                    """,
                    (source_media_id,),
                ).fetchone()
                if source is None:
                    raise ValueError("複製來源已不存在、沒有 GPS，或是截圖")
                latitude = float(source["latitude"])
                longitude = float(source["longitude"])
            ordered_rows = [eligible_rows[media_id] for media_id in unique_ids]
            batch_id = self._create_manual_gps_batch(
                connection,
                ordered_rows,
                latitude=latitude,
                longitude=longitude,
                source_kind=source_kind,
                source_media_id=source_media_id,
                location_label=location_label,
                location_detail=location_detail,
                folder_path=None,
                allow_replace_existing=replace_existing,
            )
        return {
            "updated": len(unique_ids),
            "batch": self.manual_gps_batch(batch_id),
            "drafts": self.manual_gps_draft_summary(),
        }

    def apply_manual_gps_drafts_to_folder(
        self,
        folder: str,
        *,
        latitude: float,
        longitude: float,
        source_kind: str,
        source_media_id: int | None = None,
        location_label: str | None = None,
        location_detail: str | None = None,
        include_descendants: bool = False,
    ) -> dict[str, Any]:
        if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("GPS 經緯度超出有效範圍")
        if source_kind not in {"copied", "map", "coordinates"}:
            raise ValueError("Unknown GPS draft source")
        if source_kind == "copied" and source_media_id is None:
            raise ValueError("複製照片位置時必須指定 GPS 來源")
        if source_kind != "copied":
            source_media_id = None
        folder_path = PurePosixPath(folder)
        normalized = str(folder_path)
        if not folder or folder_path.is_absolute() or ".." in folder_path.parts:
            raise ValueError("請指定有效的相片資料夾")
        clause, params = self._manual_media_filters(
            gps="all",
            query=None,
            folder=None if include_descendants else normalized,
        )
        if include_descendants and normalized != ".":
            escaped = normalized.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clause += (
                " AND (parent_path(m.relative_path)=? "
                "OR parent_path(m.relative_path) LIKE ? ESCAPE '\\')"
            )
            params.extend((normalized, f"{escaped}/%"))
        joins = " FROM media_index m JOIN root r ON r.id=m.root_id"
        with self.transaction() as connection:
            rows = list(
                connection.execute(
                    """
                    SELECT m.id, m.has_gps, m.latitude, m.longitude,
                        m.size, m.mtime_ns, m.relative_path, r.path AS root_path
                    """
                    + joins
                    + clause
                    + " ORDER BY m.id",
                    params,
                )
            )
            if not rows:
                raise ValueError("這個資料夾沒有可建立草稿的相機 JPEG")
            if source_media_id is not None:
                source = connection.execute(
                    """
                    SELECT id, latitude, longitude FROM media_index
                    WHERE id=? AND status='indexed' AND has_gps=1
                      AND latitude IS NOT NULL AND longitude IS NOT NULL
                      AND screenshot_state='no'
                    """,
                    (source_media_id,),
                ).fetchone()
                if source is None:
                    raise ValueError("複製來源已不存在、沒有 GPS，或是截圖")
                latitude = float(source["latitude"])
                longitude = float(source["longitude"])
            batch_id = self._create_manual_gps_batch(
                connection,
                rows,
                latitude=latitude,
                longitude=longitude,
                source_kind=source_kind,
                source_media_id=source_media_id,
                location_label=location_label,
                location_detail=location_detail,
                folder_path=normalized,
                allow_replace_existing=True,
            )
        replaced = sum(1 for row in rows if row["has_gps"])
        return {
            "updated": len(rows),
            "replace_existing": replaced,
            "folder": normalized,
            "include_descendants": include_descendants,
            "batch": self.manual_gps_batch(batch_id),
            "drafts": self.manual_gps_draft_summary(),
        }

    @staticmethod
    def _manual_transfer_key(payload: dict[str, Any]) -> str:
        canonical = {
            "source_batch_id": int(payload["source_batch_id"]),
            "source_created_at": str(payload["source_created_at"]),
            "folder_path": payload.get("folder_path"),
            "items": sorted(
                [
                    {
                        "relative_path": str(item["relative_path"]),
                        "latitude": float(item["latitude"]),
                        "longitude": float(item["longitude"]),
                    }
                    for item in payload["items"]
                ],
                key=lambda item: item["relative_path"],
            ),
        }
        # Labels are display metadata.  Keep the v0.8.8 checksum shape so a
        # newer controller can still hand a batch to an older NAS writer
        # during a rolling upgrade; paths and write coordinates remain bound.
        encoded = json.dumps(
            canonical,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def export_manual_gps_batch(self, batch_id: int) -> dict[str, Any]:
        batch = self.manual_gps_batch(batch_id)
        if batch["state"] != "draft":
            raise ValueError("只有尚未排程的草稿批次可以移交 NAS")
        rows = list(
            self.connection.execute(
                """
                SELECT item.relative_path, item.latitude, item.longitude
                FROM manual_gps_batch_item item
                JOIN manual_gps_draft draft
                  ON draft.media_id=item.media_id AND draft.batch_id=item.batch_id
                WHERE item.batch_id=? AND item.state='draft'
                ORDER BY item.relative_path
                """,
                (batch_id,),
            )
        )
        if not rows:
            raise ValueError("這個批次已沒有可移交的有效草稿")
        payload: dict[str, Any] = {
            "source_batch_id": batch_id,
            "source_created_at": str(batch["created_at"]),
            "location_label": batch.get("location_label"),
            "location_detail": batch.get("location_detail"),
            "folder_path": batch.get("folder_path"),
            "items": [
                {
                    "relative_path": str(row["relative_path"]),
                    "latitude": float(row["latitude"]),
                    "longitude": float(row["longitude"]),
                }
                for row in rows
            ],
        }
        payload["transfer_key"] = self._manual_transfer_key(payload)
        return payload

    def import_manual_gps_batch(self, payload: dict[str, Any]) -> dict[str, Any]:
        items = payload.get("items")
        if not isinstance(items, list) or not items or len(items) > 5000:
            raise ValueError("移交批次必須包含 1 到 5,000 張照片")
        try:
            transfer_key = str(payload["transfer_key"])
            computed_key = self._manual_transfer_key(payload)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("移交批次格式不完整") from error
        if transfer_key != computed_key:
            raise ValueError("移交批次驗證碼不一致")

        normalized_items: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("移交批次包含無效照片資料")
            path = PurePosixPath(str(item.get("relative_path") or ""))
            relative_path = str(path)
            if not relative_path or path.is_absolute() or ".." in path.parts:
                raise ValueError("移交批次包含無效照片路徑")
            if relative_path in seen_paths:
                raise ValueError("移交批次包含重複照片路徑")
            seen_paths.add(relative_path)
            try:
                latitude = float(item["latitude"])
                longitude = float(item["longitude"])
            except (KeyError, TypeError, ValueError) as error:
                raise ValueError("移交批次包含無效 GPS") from error
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError("移交批次 GPS 超出有效範圍")
            normalized_items.append(
                {
                    "relative_path": relative_path,
                    "latitude": latitude,
                    "longitude": longitude,
                }
            )
        latitude = normalized_items[0]["latitude"]
        longitude = normalized_items[0]["longitude"]
        if any(
            item["latitude"] != latitude or item["longitude"] != longitude
            for item in normalized_items[1:]
        ):
            raise ValueError("同一個移交批次必須使用相同 GPS")

        folder_value = payload.get("folder_path")
        folder_path = str(folder_value) if folder_value else None
        with self.transaction() as connection:
            existing = connection.execute(
                "SELECT id FROM manual_gps_batch WHERE transfer_key=?",
                (transfer_key,),
            ).fetchone()
            if existing is not None:
                return self.manual_gps_batch(int(existing["id"]))

            rows_by_path: dict[str, list[sqlite3.Row]] = {}
            paths = [item["relative_path"] for item in normalized_items]
            for start in range(0, len(paths), 400):
                chunk = paths[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                for row in connection.execute(
                    f"""
                    SELECT m.id, m.has_gps, m.latitude, m.longitude,
                        m.size, m.mtime_ns, m.relative_path, r.path AS root_path
                    FROM media_index m JOIN root r ON r.id=m.root_id
                    WHERE m.relative_path IN ({placeholders})
                      AND m.status='indexed'
                      AND m.media_kind='image'
                      AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
                      AND m.screenshot_state='no'
                      AND r.role_hint='camera'
                    """,
                    chunk,
                ):
                    rows_by_path.setdefault(str(row["relative_path"]), []).append(row)
            invalid_paths = [path for path in paths if len(rows_by_path.get(path, [])) != 1]
            if invalid_paths:
                raise ValueError(
                    f"NAS 找不到或無法唯一辨識 {len(invalid_paths)} 張相機 JPEG"
                )
            rows = [rows_by_path[path][0] for path in paths]
            batch_id = self._create_manual_gps_batch(
                connection,
                rows,
                latitude=latitude,
                longitude=longitude,
                source_kind="coordinates",
                source_media_id=None,
                location_label=str(payload.get("location_label") or "").strip() or None,
                location_detail=str(payload.get("location_detail") or "").strip() or None,
                folder_path=folder_path,
                allow_replace_existing=True,
            )
            connection.execute(
                "UPDATE manual_gps_batch SET transfer_key=? WHERE id=?",
                (transfer_key, batch_id),
            )
        return self.manual_gps_batch(batch_id)

    def mark_manual_gps_batch_transferred(
        self,
        batch_id: int,
        *,
        transfer_key: str,
        remote_batch_id: int,
        writer_url: str,
    ) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as connection:
            batch = connection.execute(
                "SELECT state, transfer_key, remote_batch_id FROM manual_gps_batch WHERE id=?",
                (batch_id,),
            ).fetchone()
            if batch is None:
                raise KeyError(f"Unknown manual GPS batch: {batch_id}")
            if batch["state"] == "transferred":
                if (
                    str(batch["transfer_key"] or "") == transfer_key
                    and int(batch["remote_batch_id"] or 0) == remote_batch_id
                ):
                    return self.manual_gps_batch(batch_id)
                raise ValueError("這個批次已移交到另一個 NAS 寫入工作")
            if batch["state"] != "draft":
                raise ValueError("只有尚未排程的草稿批次可以標記為已移交")
            connection.execute(
                "DELETE FROM manual_gps_draft WHERE batch_id=?",
                (batch_id,),
            )
            connection.execute(
                "UPDATE manual_gps_batch_item SET state='transferred' "
                "WHERE batch_id=? AND state='draft'",
                (batch_id,),
            )
            connection.execute(
                """
                UPDATE manual_gps_batch SET state='transferred', transfer_key=?,
                    remote_batch_id=?, remote_writer_url=?, transferred_at=?, completed_at=?
                WHERE id=? AND state='draft'
                """,
                (transfer_key, remote_batch_id, writer_url, now, now, batch_id),
            )
        return self.manual_gps_batch(batch_id)

    def clear_manual_gps_drafts(self, media_ids: Sequence[int]) -> dict[str, Any]:
        unique_ids = list(dict.fromkeys(int(value) for value in media_ids))
        if not unique_ids:
            raise ValueError("請先選擇至少一張照片")
        if len(unique_ids) > 5000:
            raise ValueError("單次最多可清除 5,000 張草稿")
        cleared = 0
        with self.transaction() as connection:
            for start in range(0, len(unique_ids), 400):
                chunk = unique_ids[start : start + 400]
                placeholders = ",".join("?" for _ in chunk)
                cursor = connection.execute(
                    f"DELETE FROM manual_gps_draft WHERE media_id IN ({placeholders})",
                    chunk,
                )
                cleared += int(cursor.rowcount)
            self._mark_orphaned_manual_batch_items_cleared(connection)
        return {"cleared": cleared, "drafts": self.manual_gps_draft_summary()}

    @staticmethod
    def _mark_orphaned_manual_batch_items_cleared(
        connection: sqlite3.Connection,
    ) -> None:
        now = utc_now()
        connection.execute(
            """
            UPDATE manual_gps_batch_item SET state='cleared'
            WHERE state='draft'
              AND NOT EXISTS (
                SELECT 1 FROM manual_gps_draft draft
                WHERE draft.media_id=manual_gps_batch_item.media_id
                  AND draft.batch_id=manual_gps_batch_item.batch_id
              )
            """
        )
        connection.execute(
            """
            UPDATE manual_gps_batch SET state='cleared', completed_at=?
            WHERE state='draft'
              AND NOT EXISTS (
                SELECT 1 FROM manual_gps_batch_item item
                WHERE item.batch_id=manual_gps_batch.id AND item.state='draft'
              )
            """,
            (now,),
        )

    def clear_manual_gps_drafts_for_folder(
        self,
        folder: str,
        *,
        include_descendants: bool = False,
    ) -> dict[str, Any]:
        folder_path = PurePosixPath(folder)
        normalized = str(folder_path)
        if not folder or folder_path.is_absolute() or ".." in folder_path.parts:
            raise ValueError("請指定有效的相片資料夾")
        if include_descendants and normalized != ".":
            escaped = normalized.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            folder_clause = (
                "(parent_path(m.relative_path)=? "
                "OR parent_path(m.relative_path) LIKE ? ESCAPE '\\')"
            )
            folder_params: tuple[Any, ...] = (normalized, f"{escaped}/%")
        elif include_descendants:
            folder_clause = "1=1"
            folder_params = ()
        else:
            folder_clause = "parent_path(m.relative_path)=?"
            folder_params = (normalized,)
        with self.transaction() as connection:
            cursor = connection.execute(
                f"""
                DELETE FROM manual_gps_draft
                WHERE media_id IN (
                    SELECT m.id FROM media_index m JOIN root r ON r.id=m.root_id
                    WHERE r.role_hint='camera'
                      AND m.status='indexed'
                      AND m.media_kind='image'
                      AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
                      AND m.screenshot_state='no'
                      AND {folder_clause}
                )
                """,
                folder_params,
            )
            self._mark_orphaned_manual_batch_items_cleared(connection)
        return {
            "cleared": int(cursor.rowcount),
            "folder": normalized,
            "include_descendants": include_descendants,
            "drafts": self.manual_gps_draft_summary(),
        }

    def manual_gps_draft_summary(self) -> dict[str, int]:
        row = self.connection.execute(
            """
            SELECT
                (SELECT COUNT(*) FROM manual_gps_draft) AS count,
                (SELECT COUNT(*) FROM manual_gps_draft WHERE replace_existing=1) AS replace_existing_count,
                (SELECT COUNT(*) FROM manual_gps_draft draft
                 JOIN manual_gps_batch batch ON batch.id=draft.batch_id
                 WHERE batch.state='draft') AS queueable_count,
                (SELECT COUNT(*) FROM manual_gps_draft draft
                 JOIN manual_gps_batch batch ON batch.id=draft.batch_id
                 WHERE batch.state='draft' AND draft.replace_existing=1) AS queueable_replace_existing_count,
                (SELECT COUNT(*) FROM manual_gps_batch batch
                 WHERE batch.state='draft' AND EXISTS(
                    SELECT 1 FROM manual_gps_draft draft WHERE draft.batch_id=batch.id
                 )) AS batch_count
            """
        ).fetchone()
        return {
            "count": int(row["count"] or 0),
            "batch_count": int(row["batch_count"] or 0),
            "replace_existing_count": int(row["replace_existing_count"] or 0),
            "queueable_count": int(row["queueable_count"] or 0),
            "queueable_replace_existing_count": int(row["queueable_replace_existing_count"] or 0),
        }

    @staticmethod
    def _normalize_manual_batch(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in (
            "planned_count",
            "processed_count",
            "verified_count",
            "failed_count",
            "replace_existing_count",
            "draft_count",
            "queued_count",
            "writing_count",
            "superseded_count",
            "cleared_count",
            "cancelled_count",
            "backup_count",
        ):
            item[key] = int(item.get(key) or 0)
        return item

    def manual_gps_batch(self, batch_id: int) -> dict[str, Any]:
        row = self.connection.execute(
            """
            SELECT batch.*, source.relative_path AS source_relative_path,
                MIN(item.latitude) AS latitude, MIN(item.longitude) AS longitude,
                SUM(CASE WHEN item.state='draft' THEN 1 ELSE 0 END) AS draft_count,
                SUM(CASE WHEN item.state='queued' THEN 1 ELSE 0 END) AS queued_count,
                SUM(CASE WHEN item.state IN ('writing', 'written') THEN 1 ELSE 0 END) AS writing_count,
                SUM(CASE WHEN item.state='superseded' THEN 1 ELSE 0 END) AS superseded_count,
                SUM(CASE WHEN item.state='cleared' THEN 1 ELSE 0 END) AS cleared_count,
                SUM(CASE WHEN item.state='cancelled' THEN 1 ELSE 0 END) AS cancelled_count,
                SUM(CASE WHEN item.backup_path IS NOT NULL THEN 1 ELSE 0 END) AS backup_count
            FROM manual_gps_batch batch
            LEFT JOIN manual_gps_batch_item item ON item.batch_id=batch.id
            LEFT JOIN media_index source ON source.id=batch.source_media_id
            WHERE batch.id=?
            GROUP BY batch.id
            """,
            (batch_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown manual GPS batch: {batch_id}")
        return self._normalize_manual_batch(row)

    def manual_gps_batches(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """
            SELECT batch.*, source.relative_path AS source_relative_path,
                MIN(item.latitude) AS latitude, MIN(item.longitude) AS longitude,
                SUM(CASE WHEN item.state='draft' THEN 1 ELSE 0 END) AS draft_count,
                SUM(CASE WHEN item.state='queued' THEN 1 ELSE 0 END) AS queued_count,
                SUM(CASE WHEN item.state IN ('writing', 'written') THEN 1 ELSE 0 END) AS writing_count,
                SUM(CASE WHEN item.state='superseded' THEN 1 ELSE 0 END) AS superseded_count,
                SUM(CASE WHEN item.state='cleared' THEN 1 ELSE 0 END) AS cleared_count,
                SUM(CASE WHEN item.state='cancelled' THEN 1 ELSE 0 END) AS cancelled_count,
                SUM(CASE WHEN item.backup_path IS NOT NULL THEN 1 ELSE 0 END) AS backup_count
            FROM manual_gps_batch batch
            LEFT JOIN manual_gps_batch_item item ON item.batch_id=batch.id
            LEFT JOIN media_index source ON source.id=batch.source_media_id
            WHERE batch.state!='cancelled'
            GROUP BY batch.id
            ORDER BY batch.id DESC LIMIT ?
            """,
            (max(1, min(limit, 100)),),
        )
        return [self._normalize_manual_batch(row) for row in rows]

    def queue_manual_gps_batch(self, batch_id: int) -> dict[str, Any]:
        now = utc_now()
        with self.transaction() as connection:
            batch = connection.execute(
                "SELECT state FROM manual_gps_batch WHERE id=?",
                (batch_id,),
            ).fetchone()
            if batch is None:
                raise KeyError(f"Unknown manual GPS batch: {batch_id}")
            if batch["state"] != "draft":
                raise ValueError("這個草稿批次已排程、完成或失效，不能重複加入佇列")
            rows = list(
                connection.execute(
                    """
                    SELECT item.id, item.replace_existing
                    FROM manual_gps_batch_item item
                    JOIN manual_gps_draft draft
                      ON draft.media_id=item.media_id AND draft.batch_id=item.batch_id
                    WHERE item.batch_id=? AND item.state='draft'
                    ORDER BY item.id
                    """,
                    (batch_id,),
                )
            )
            if not rows:
                raise ValueError("這個批次已沒有可寫入的有效草稿")
            replace_count = sum(1 for row in rows if row["replace_existing"])
            connection.execute(
                """
                UPDATE manual_gps_batch SET state='queued', queued_at=?,
                    planned_count=?, replace_existing_count=?, completed_at=NULL,
                    processed_count=0, verified_count=0, failed_count=0, error=NULL
                WHERE id=? AND state='draft'
                """,
                (now, len(rows), replace_count, batch_id),
            )
            connection.executemany(
                "UPDATE manual_gps_batch_item SET state='queued', error=NULL WHERE id=?",
                [(int(row["id"]),) for row in rows],
            )
        return self.manual_gps_batch(batch_id)

    def queue_all_manual_gps_batches(self) -> dict[str, Any]:
        """Atomically queue every batch that still owns live manual drafts."""

        now = utc_now()
        queued_ids: list[int] = []
        planned_count = 0
        replace_existing_count = 0
        with self.transaction() as connection:
            blocker = connection.execute(
                "SELECT id FROM manual_gps_batch WHERE state='failed' ORDER BY completed_at DESC, id DESC LIMIT 1"
            ).fetchone()
            if blocker is not None:
                raise ValueError(
                    f"人工 GPS 批次 #{int(blocker['id'])} 曾失敗；後續佇列保持停止，請先檢查"
                )
            batches = list(
                connection.execute(
                    """
                    SELECT batch.id
                    FROM manual_gps_batch batch
                    WHERE batch.state='draft' AND EXISTS(
                        SELECT 1 FROM manual_gps_draft draft WHERE draft.batch_id=batch.id
                    )
                    ORDER BY batch.id
                    """
                )
            )
            for batch_row in batches:
                batch_id = int(batch_row["id"])
                rows = list(
                    connection.execute(
                        """
                        SELECT item.id, item.replace_existing
                        FROM manual_gps_batch_item item
                        JOIN manual_gps_draft draft
                          ON draft.media_id=item.media_id AND draft.batch_id=item.batch_id
                        WHERE item.batch_id=? AND item.state='draft'
                        ORDER BY item.id
                        """,
                        (batch_id,),
                    )
                )
                if not rows:
                    continue
                batch_replace_count = sum(1 for row in rows if row["replace_existing"])
                connection.execute(
                    """
                    UPDATE manual_gps_batch SET state='queued', queued_at=?,
                        planned_count=?, replace_existing_count=?, completed_at=NULL,
                        processed_count=0, verified_count=0, failed_count=0, error=NULL
                    WHERE id=? AND state='draft'
                    """,
                    (now, len(rows), batch_replace_count, batch_id),
                )
                connection.executemany(
                    "UPDATE manual_gps_batch_item SET state='queued', error=NULL WHERE id=?",
                    [(int(row["id"]),) for row in rows],
                )
                queued_ids.append(batch_id)
                planned_count += len(rows)
                replace_existing_count += batch_replace_count
        return {
            "batch_ids": queued_ids,
            "batch_count": len(queued_ids),
            "planned_count": planned_count,
            "replace_existing_count": replace_existing_count,
        }

    def next_queued_manual_gps_batch(self) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT id FROM manual_gps_batch
            WHERE state='queued' ORDER BY queued_at, id LIMIT 1
            """
        ).fetchone()
        return self.manual_gps_batch(int(row["id"])) if row else None

    def failed_manual_gps_batch(self) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT id FROM manual_gps_batch WHERE state='failed' ORDER BY completed_at DESC, id DESC LIMIT 1"
        ).fetchone()
        return self.manual_gps_batch(int(row["id"])) if row else None

    def retry_failed_manual_gps_batch(self, batch_id: int) -> dict[str, Any]:
        """Refresh untouched files and requeue the unfinished portion of a failed batch."""

        batch = self.connection.execute(
            "SELECT state FROM manual_gps_batch WHERE id=?",
            (batch_id,),
        ).fetchone()
        if batch is None:
            raise KeyError(f"Unknown manual GPS batch: {batch_id}")
        if str(batch["state"]) != "failed":
            raise ValueError("只有已停止的失敗批次可以重新驗證並繼續")

        rows = list(
            self.connection.execute(
                """
                SELECT id, root_path, relative_path, backup_path
                FROM manual_gps_batch_item
                WHERE batch_id=? AND state IN ('queued', 'failed')
                ORDER BY id
                """,
                (batch_id,),
            )
        )
        if not rows:
            raise ValueError("這個失敗批次沒有可繼續的照片")
        if any(row["backup_path"] for row in rows):
            raise ValueError("批次仍保留暫存原檔，必須先人工檢查，不能自動重試")

        snapshots: list[tuple[int, int, int]] = []
        for row in rows:
            root = Path(str(row["root_path"])).resolve()
            target = (root / str(row["relative_path"])).resolve()
            if root not in target.parents or not target.is_file():
                raise ValueError(f"無法重新驗證照片：{row['relative_path']}")
            stat = target.stat()
            snapshots.append((stat.st_size, stat.st_mtime_ns, int(row["id"])))

        now = utc_now()
        with self.transaction() as connection:
            current = connection.execute(
                "SELECT state FROM manual_gps_batch WHERE id=?",
                (batch_id,),
            ).fetchone()
            if current is None or str(current["state"]) != "failed":
                raise ValueError("批次狀態已改變，請重新載入")
            connection.executemany(
                """
                UPDATE manual_gps_batch_item
                SET state='queued', pre_size=?, pre_mtime_ns=?, error=NULL,
                    backup_path=NULL
                WHERE id=? AND batch_id=? AND state IN ('queued', 'failed')
                """,
                [(size, mtime_ns, item_id, batch_id) for size, mtime_ns, item_id in snapshots],
            )
            counts = connection.execute(
                """
                SELECT
                    SUM(CASE WHEN state IN ('verified', 'failed') THEN 1 ELSE 0 END) AS processed,
                    SUM(CASE WHEN state='verified' THEN 1 ELSE 0 END) AS verified,
                    SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END) AS failed
                FROM manual_gps_batch_item WHERE batch_id=?
                """,
                (batch_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE manual_gps_batch SET state='queued', queued_at=?, completed_at=NULL,
                    processed_count=?, verified_count=?, failed_count=?, error=NULL
                WHERE id=?
                """,
                (
                    now,
                    int(counts["processed"] or 0),
                    int(counts["verified"] or 0),
                    int(counts["failed"] or 0),
                    batch_id,
                ),
            )
        return self.manual_gps_batch(batch_id)

    def discard_manual_gps_batch(self, batch_id: int) -> dict[str, Any]:
        """Discard a draft, queued, or failed batch without touching media files."""

        now = utc_now()
        with self.transaction() as connection:
            batch = connection.execute(
                "SELECT state FROM manual_gps_batch WHERE id=?",
                (batch_id,),
            ).fetchone()
            if batch is None:
                raise KeyError(f"Unknown manual GPS batch: {batch_id}")
            previous_state = str(batch["state"])
            if previous_state not in {"draft", "queued", "failed"}:
                if previous_state == "running":
                    raise ValueError("這個批次正在寫入，不能刪除或取消")
                raise ValueError("這個批次已完成、取消或失效，不能刪除")
            connection.execute(
                "DELETE FROM manual_gps_draft WHERE batch_id=?",
                (batch_id,),
            )
            connection.execute(
                """
                UPDATE manual_gps_batch_item SET state='cancelled'
                WHERE batch_id=? AND state IN ('draft', 'queued', 'failed')
                """,
                (batch_id,),
            )
            connection.execute(
                """
                UPDATE manual_gps_batch SET state='cancelled', completed_at=?
                WHERE id=? AND state=?
                """,
                (now, batch_id, previous_state),
            )
        return {
            **self.manual_gps_batch(batch_id),
            "discarded_from": previous_state,
        }

    def start_manual_gps_batch(self, batch_id: int) -> None:
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE manual_gps_batch SET state='running', started_at=?,
                    completed_at=NULL, error=NULL
                WHERE id=? AND state='queued'
                """,
                (utc_now(), batch_id),
            )
        if cursor.rowcount != 1:
            raise ValueError("這個人工 GPS 批次目前不能開始寫入")

    def manual_gps_batch_items(
        self,
        batch_id: int,
        state: str = "queued",
    ) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection.execute(
                """
                SELECT * FROM manual_gps_batch_item
                WHERE batch_id=? AND state=? ORDER BY id
                """,
                (batch_id, state),
            )
        ]

    def update_manual_gps_batch_item(
        self,
        item_id: int,
        *,
        state: str,
        backup_path: str | None = None,
        image_data_hash: str | None = None,
        error: str | None = None,
    ) -> None:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE manual_gps_batch_item SET state=?,
                    backup_path=COALESCE(?, backup_path),
                    pre_image_data_hash=COALESCE(?, pre_image_data_hash),
                    error=?,
                    written_at=CASE WHEN ? IN ('written', 'verified')
                        THEN COALESCE(written_at, ?) ELSE written_at END,
                    verified_at=CASE WHEN ?='verified' THEN ? ELSE verified_at END
                WHERE id=?
                """,
                (state, backup_path, image_data_hash, error, state, now, state, now, item_id),
            )
            self._refresh_manual_batch_counts(connection, item_id)

    @staticmethod
    def _refresh_manual_batch_counts(
        connection: sqlite3.Connection,
        item_id: int,
    ) -> None:
        counts = connection.execute(
            """
            SELECT SUM(CASE WHEN state IN ('verified', 'failed') THEN 1 ELSE 0 END) AS processed,
                SUM(CASE WHEN state='verified' THEN 1 ELSE 0 END) AS verified,
                SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END) AS failed
            FROM manual_gps_batch_item
            WHERE batch_id=(SELECT batch_id FROM manual_gps_batch_item WHERE id=?)
            """,
            (item_id,),
        ).fetchone()
        connection.execute(
            """
            UPDATE manual_gps_batch SET processed_count=?, verified_count=?, failed_count=?
            WHERE id=(SELECT batch_id FROM manual_gps_batch_item WHERE id=?)
            """,
            (
                int(counts["processed"] or 0),
                int(counts["verified"] or 0),
                int(counts["failed"] or 0),
                item_id,
            ),
        )

    def verify_manual_gps_batch_item(
        self,
        item_id: int,
        *,
        size: int,
        mtime_ns: int,
    ) -> None:
        now = utc_now()
        with self.transaction() as connection:
            item = connection.execute(
                """
                SELECT batch_id, media_id, latitude, longitude
                FROM manual_gps_batch_item WHERE id=?
                """,
                (item_id,),
            ).fetchone()
            if item is None:
                raise KeyError(f"Unknown manual GPS batch item: {item_id}")
            connection.execute(
                """
                UPDATE media_index SET latitude=?, longitude=?, has_gps=1,
                    size=?, mtime_ns=?, verified_at=?
                WHERE id=? AND status='indexed'
                """,
                (
                    float(item["latitude"]),
                    float(item["longitude"]),
                    size,
                    mtime_ns,
                    now,
                    int(item["media_id"]),
                ),
            )
            connection.execute(
                """
                UPDATE manual_gps_batch_item SET state='verified', error=NULL,
                    written_at=COALESCE(written_at, ?), verified_at=?
                WHERE id=?
                """,
                (now, now, item_id),
            )
            connection.execute(
                """
                DELETE FROM manual_gps_draft
                WHERE media_id=? AND batch_id=?
                """,
                (int(item["media_id"]), int(item["batch_id"])),
            )
            self._refresh_manual_batch_counts(connection, item_id)

    def clear_manual_gps_batch_item_backup(self, item_id: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE manual_gps_batch_item SET backup_path=NULL WHERE id=?",
                (item_id,),
            )

    def finish_manual_gps_batch(
        self,
        batch_id: int,
        error: str | None = None,
    ) -> dict[str, Any]:
        batch = self.manual_gps_batch(batch_id)
        state = (
            "complete"
            if not batch["failed_count"]
            and int(batch["verified_count"]) == int(batch["planned_count"])
            and not error
            else "failed"
        )
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE manual_gps_batch SET state=?, completed_at=?, error=?
                WHERE id=?
                """,
                (state, utc_now(), error[:4000] if error else None, batch_id),
            )
        return self.manual_gps_batch(batch_id)

    def match_candidates(self) -> dict[str, list[dict[str, Any]]]:
        anchors = self.connection.execute(
            """
            SELECT m.id, m.capture_time_normalized, m.latitude, m.longitude,
                m.altitude, m.make, m.model, m.media_kind, m.relative_path,
                r.label AS root_label, r.role_hint
            FROM media_index m JOIN root r ON r.id=m.root_id
            WHERE m.status='indexed' AND m.has_gps=1
              AND m.capture_time_normalized IS NOT NULL
              AND m.screenshot_state='no'
              AND m.media_kind IN ('image', 'video')
            """
        )
        targets = self.connection.execute(
            """
            SELECT m.id, m.capture_time_normalized, m.make, m.model,
                m.relative_path, r.label AS root_label
            FROM media_index m JOIN root r ON r.id=m.root_id
            WHERE m.status='indexed' AND m.has_gps=0
              AND m.capture_time_normalized IS NOT NULL
              AND m.screenshot_state='no'
              AND m.media_kind='image'
              AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
              AND r.role_hint='camera'
            """
        )
        return {"anchors": [dict(row) for row in anchors], "targets": [dict(row) for row in targets]}

    def matching_role_summary(self) -> dict[str, int]:
        row = self.connection.execute(
            """
            SELECT
              SUM(CASE WHEN r.role_hint='camera' AND m.status='indexed'
                    AND m.media_kind='image' AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
                    AND m.has_gps=0 AND m.screenshot_state='no'
                    AND m.capture_time_normalized IS NOT NULL THEN 1 ELSE 0 END) AS raw_targets,
              SUM(CASE WHEN r.role_hint='camera' AND m.status='indexed'
                    AND m.media_kind='image' AND lower(m.declared_extension) IN ('.jpg', '.jpeg')
                    AND m.has_gps=0 AND m.screenshot_state='no'
                    AND m.capture_time_normalized IS NULL THEN 1 ELSE 0 END) AS missing_time,
              SUM(CASE WHEN r.role_hint='phone' AND m.status='indexed'
                    AND m.has_gps=1 AND m.screenshot_state='no'
                    AND m.capture_time_normalized IS NOT NULL
                    AND m.media_kind IN ('image', 'video') THEN 1 ELSE 0 END) AS anchors,
              SUM(CASE WHEN m.status='indexed' AND m.screenshot_state='yes' THEN 1 ELSE 0 END) AS screenshots,
              SUM(CASE WHEN m.status='indexed' AND m.screenshot_state='unknown' THEN 1 ELSE 0 END) AS screenshot_unknown
            FROM media_index m JOIN root r ON r.id=m.root_id
            """
        ).fetchone()
        return {key: int(row[key] or 0) for key in row.keys()}

    def start_match_run(
        self,
        *,
        policy: str,
        window_seconds: int,
        inventory_signature: str,
        target_count: int,
        anchor_count: int,
    ) -> int:
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO match_run(
                    state, policy, window_seconds, inventory_signature, started_at,
                    target_count, anchor_count
                ) VALUES('running', ?, ?, ?, ?, ?, ?)
                """,
                (policy, window_seconds, inventory_signature, utc_now(), target_count, anchor_count),
            )
        return int(cursor.lastrowid)

    def append_match_suggestions(self, run_id: int, rows: Sequence[tuple[object, ...]]) -> None:
        if not rows:
            return
        now = utc_now()
        with self.transaction() as connection:
            connection.executemany(
                """
                INSERT INTO match_suggestion(
                    run_id, target_media_id, anchor_media_id, delta_seconds, state, created_at
                ) VALUES(?, ?, ?, ?, ?, ?)
                """,
                [(run_id, *row, now) for row in rows],
            )

    def update_match_progress(
        self, run_id: int, processed: int, suggested: int, outside_window: int
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE match_run SET processed_count=?, suggested_count=?, outside_window_count=?
                WHERE id=?
                """,
                (processed, suggested, outside_window, run_id),
            )

    def finish_match_run(
        self, run_id: int, processed: int, suggested: int, outside_window: int
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE match_run SET state='complete', completed_at=?, processed_count=?,
                    suggested_count=?, outside_window_count=? WHERE id=?
                """,
                (utc_now(), processed, suggested, outside_window, run_id),
            )

    def fail_match_run(self, run_id: int, error: str) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE match_run SET state='failed', completed_at=?, error=? WHERE id=?",
                (utc_now(), error[:4000], run_id),
            )

    def latest_match_run(self) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT id FROM match_run ORDER BY id DESC LIMIT 1").fetchone()
        return self.match_run_summary(int(row["id"])) if row else None

    def match_run_summary(self, run_id: int) -> dict[str, Any] | None:
        row = self.connection.execute("SELECT * FROM match_run WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        coverage = self.connection.execute(
            """
            SELECT
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 900 THEN 1 ELSE 0 END) AS within_15,
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 1800 THEN 1 ELSE 0 END) AS within_30,
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 3600 THEN 1 ELSE 0 END) AS within_60,
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 7200 THEN 1 ELSE 0 END) AS within_120,
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 10800 THEN 1 ELSE 0 END) AS within_180,
              SUM(CASE WHEN state='suggested' AND delta_seconds <= 21600 THEN 1 ELSE 0 END) AS within_360,
              SUM(CASE WHEN state='suggested' THEN 1 ELSE 0 END) AS same_day,
              SUM(CASE WHEN state='no_same_day_anchor' THEN 1 ELSE 0 END) AS no_same_day,
              SUM(CASE WHEN delta_seconds IS NULL THEN 1 ELSE 0 END) AS no_anchor
            FROM match_suggestion WHERE run_id=?
            """,
            (run_id,),
        ).fetchone()
        result = dict(row)
        result["unmatched_count"] = int(result["outside_window_count"] or 0)
        result["coverage"] = {key: int(coverage[key] or 0) for key in coverage.keys()}
        return result

    def match_page(
        self,
        *,
        run_id: int | None = None,
        limit: int = 100,
        offset: int = 0,
        state: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        if run_id is None:
            row = self.connection.execute(
                "SELECT id FROM match_run WHERE state='complete' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row is None:
                return {"run_id": None, "total": 0, "items": []}
            run_id = int(row["id"])
        where = ["s.run_id=?"]
        params: list[Any] = [run_id]
        if state:
            where.append("s.state=?")
            params.append(state)
        if query:
            where.append("(target.relative_path LIKE ? OR anchor.relative_path LIKE ?)")
            pattern = f"%{query}%"
            params.extend((pattern, pattern))
        clause = " WHERE " + " AND ".join(where)
        total = int(
            self.connection.execute(
                """
                SELECT COUNT(*) FROM match_suggestion s
                JOIN media_index target ON target.id=s.target_media_id
                LEFT JOIN media_index anchor ON anchor.id=s.anchor_media_id
                """ + clause,
                params,
            ).fetchone()[0]
        )
        rows = self.connection.execute(
            """
            SELECT s.id, s.state, s.delta_seconds,
                target.id AS target_media_id, anchor.id AS anchor_media_id,
                target.relative_path AS target_path,
                target.capture_time_normalized AS target_time,
                target.make AS target_make, target.model AS target_model,
                anchor.relative_path AS anchor_path,
                anchor.capture_time_normalized AS anchor_time,
                anchor.make AS anchor_make, anchor.model AS anchor_model,
                anchor.media_kind AS anchor_kind,
                anchor.latitude, anchor.longitude
            FROM match_suggestion s
            JOIN media_index target ON target.id=s.target_media_id
            LEFT JOIN media_index anchor ON anchor.id=s.anchor_media_id
            """
            + clause
            + " ORDER BY target.capture_time_normalized, target.id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return {"run_id": run_id, "total": total, "items": [dict(row) for row in rows]}

    def media_file(self, media_id: int) -> dict[str, Any]:
        row = self.connection.execute(
            """
            SELECT m.id, m.relative_path, m.mtime_ns, m.size, m.media_kind,
                m.detected_file_type, r.path AS root_path
            FROM media_index m JOIN root r ON r.id=m.root_id
            WHERE m.id=? AND m.status='indexed'
            """,
            (media_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown indexed media id: {media_id}")
        return dict(row)

    def create_gps_write_run(
        self,
        *,
        match_run_id: int,
        backup_dir: str | Path,
        limit: int | None = None,
    ) -> dict[str, Any]:
        if limit is not None and limit < 1:
            raise ValueError("寫入測試數量至少必須為 1")
        match_run = self.match_run_summary(match_run_id)
        if not match_run or match_run["state"] != "complete":
            raise ValueError("指定的配對預覽尚未完成")
        if match_run.get("policy") != "same_day_nearest":
            raise ValueError("只能寫入同日最近 GPS 配對結果")
        inventory = self.summary()
        signature = ",".join(f"{root['id']}:{root['generation']}" for root in inventory["roots"])
        if match_run["inventory_signature"] != signature:
            raise ValueError("配對預覽已過期，必須先重新建立")
        ready = bool(
            inventory["roots"]
            and all(root["status"] == "complete" for root in inventory["roots"])
            and inventory["totals"]["pending"] == 0
            and inventory["balanced"]
        )
        if not ready:
            raise ValueError("正式資料庫尚未完成，不能準備寫入")

        query = """
            SELECT s.id AS match_suggestion_id,
                target.id AS target_media_id, anchor.id AS anchor_media_id,
                root.path AS root_path, target.relative_path,
                anchor.latitude, anchor.longitude,
                target.size AS pre_size, target.mtime_ns AS pre_mtime_ns
            FROM match_suggestion s
            JOIN media_index target ON target.id=s.target_media_id
            JOIN media_index anchor ON anchor.id=s.anchor_media_id
            JOIN root ON root.id=target.root_id
            WHERE s.run_id=? AND s.state='suggested'
              AND root.role_hint='camera'
              AND target.status='indexed' AND target.has_gps=0
              AND target.screenshot_state='no'
              AND lower(target.declared_extension) IN ('.jpg', '.jpeg')
              AND anchor.latitude IS NOT NULL AND anchor.longitude IS NOT NULL
        """
        params: list[object] = [match_run_id]
        if limit is not None:
            query += " ORDER BY s.delta_seconds, target.capture_time_normalized, target.id LIMIT ?"
            params.append(limit)
        else:
            query += " ORDER BY target.capture_time_normalized, target.id"
        items = [dict(row) for row in self.connection.execute(query, params)]
        mode = "canary" if limit is not None else "full"
        backup_path = str(Path(backup_dir).expanduser().resolve())
        now = utc_now()
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                INSERT INTO gps_write_run(
                    match_run_id, state, mode, backup_dir, created_at, planned_count
                ) VALUES(?, 'prepared', ?, ?, ?, ?)
                """,
                (match_run_id, mode, backup_path, now, len(items)),
            )
            write_run_id = int(cursor.lastrowid)
            connection.executemany(
                """
                INSERT INTO gps_write_item(
                    write_run_id, match_suggestion_id, target_media_id, anchor_media_id,
                    root_path, relative_path, latitude, longitude, pre_size, pre_mtime_ns
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        write_run_id,
                        item["match_suggestion_id"],
                        item["target_media_id"],
                        item["anchor_media_id"],
                        item["root_path"],
                        item["relative_path"],
                        item["latitude"],
                        item["longitude"],
                        item["pre_size"],
                        item["pre_mtime_ns"],
                    )
                    for item in items
                ],
            )
        return self.gps_write_run(write_run_id)

    def gps_write_run(self, write_run_id: int) -> dict[str, Any]:
        row = self.connection.execute(
            "SELECT * FROM gps_write_run WHERE id=?", (write_run_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown GPS write run: {write_run_id}")
        return dict(row)

    def gps_write_items(self, write_run_id: int, state: str = "pending") -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection.execute(
                "SELECT * FROM gps_write_item WHERE write_run_id=? AND state=? ORDER BY id",
                (write_run_id, state),
            )
        ]

    def start_gps_write_run(self, write_run_id: int) -> None:
        with self.transaction() as connection:
            cursor = connection.execute(
                """
                UPDATE gps_write_run SET state='running', started_at=COALESCE(started_at, ?),
                    completed_at=NULL, error=NULL
                WHERE id=? AND state IN ('prepared', 'completed_with_errors')
                """,
                (utc_now(), write_run_id),
            )
        if cursor.rowcount != 1:
            raise ValueError("這個 GPS 寫入批次目前不能執行")

    def update_gps_write_item(
        self,
        item_id: int,
        *,
        state: str,
        backup_path: str | None = None,
        image_data_hash: str | None = None,
        error: str | None = None,
    ) -> None:
        now = utc_now()
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE gps_write_item SET state=?, backup_path=COALESCE(?, backup_path),
                    pre_image_data_hash=COALESCE(?, pre_image_data_hash),
                    error=?, written_at=CASE WHEN ? IN ('written', 'verified')
                        THEN COALESCE(written_at, ?) ELSE written_at END,
                    verified_at=CASE WHEN ?='verified' THEN ? ELSE verified_at END
                WHERE id=?
                """,
                (state, backup_path, image_data_hash, error, state, now, state, now, item_id),
            )
            counts = connection.execute(
                """
                SELECT COUNT(*) AS processed,
                    SUM(CASE WHEN state='verified' THEN 1 ELSE 0 END) AS verified,
                    SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END) AS failed
                FROM gps_write_item WHERE write_run_id=(
                    SELECT write_run_id FROM gps_write_item WHERE id=?
                ) AND state<>'pending'
                """,
                (item_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE gps_write_run SET processed_count=?, verified_count=?, failed_count=?
                WHERE id=(SELECT write_run_id FROM gps_write_item WHERE id=?)
                """,
                (int(counts["processed"] or 0), int(counts["verified"] or 0), int(counts["failed"] or 0), item_id),
            )

    def clear_gps_write_item_backup(self, item_id: int) -> None:
        with self.transaction() as connection:
            connection.execute(
                "UPDATE gps_write_item SET backup_path=NULL WHERE id=?",
                (item_id,),
            )

    def finish_gps_write_run(self, write_run_id: int, error: str | None = None) -> dict[str, Any]:
        run = self.gps_write_run(write_run_id)
        state = "complete" if not run["failed_count"] and not error else "completed_with_errors"
        with self.transaction() as connection:
            connection.execute(
                "UPDATE gps_write_run SET state=?, completed_at=?, error=? WHERE id=?",
                (state, utc_now(), error[:4000] if error else None, write_run_id),
            )
        return self.gps_write_run(write_run_id)

    def mark_media_gps_written(
        self,
        media_id: int,
        *,
        latitude: float,
        longitude: float,
        size: int,
        mtime_ns: int,
    ) -> None:
        with self.transaction() as connection:
            connection.execute(
                """
                UPDATE media_index SET latitude=?, longitude=?, has_gps=1,
                    size=?, mtime_ns=?, verified_at=?
                WHERE id=? AND status='indexed'
                """,
                (latitude, longitude, size, mtime_ns, utc_now(), media_id),
            )

    def gps_write_summary(self) -> dict[str, Any]:
        totals = self.connection.execute(
            """
            SELECT COUNT(DISTINCT CASE WHEN state='verified' THEN target_media_id END) AS verified,
                SUM(CASE WHEN state='failed' THEN 1 ELSE 0 END) AS failed,
                COUNT(DISTINCT CASE WHEN backup_path IS NOT NULL THEN target_media_id END) AS backups
            FROM gps_write_item
            """
        ).fetchone()
        latest = self.connection.execute(
            "SELECT * FROM gps_write_run ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return {
            "verified": int(totals["verified"] or 0),
            "failed": int(totals["failed"] or 0),
            "backups": int(totals["backups"] or 0),
            "latest": dict(latest) if latest else None,
        }

    def gps_write_eligible_count(self, match_run_id: int) -> int:
        row = self.connection.execute(
            """
            SELECT COUNT(*) AS eligible
            FROM match_suggestion s
            JOIN media_index target ON target.id=s.target_media_id
            JOIN media_index anchor ON anchor.id=s.anchor_media_id
            JOIN root ON root.id=target.root_id
            WHERE s.run_id=? AND s.state='suggested'
              AND root.role_hint='camera'
              AND target.status='indexed' AND target.has_gps=0
              AND target.screenshot_state='no'
              AND lower(target.declared_extension) IN ('.jpg', '.jpeg')
              AND anchor.latitude IS NOT NULL AND anchor.longitude IS NOT NULL
            """,
            (match_run_id,),
        ).fetchone()
        return int(row["eligible"] or 0)
