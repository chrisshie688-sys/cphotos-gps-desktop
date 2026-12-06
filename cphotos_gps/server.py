from __future__ import annotations

import json
import mimetypes
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from .config import AppConfig
from .db import InventoryDatabase
from .indexer import MediaIndexer, ScanProgress
from .locations import CityLocationResolver
from .manual_writer import ManualGPSWriter
from .matching import MatchPreviewBuilder, MatchProgress
from .thumbnails import ThumbnailService
from .writer import GPSWriter


STATIC_ROOT = Path(__file__).with_name("static")


def post_json(url: str, payload: dict[str, object], *, timeout: float = 30) -> dict[str, object]:
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        try:
            message = str(json.loads(detail).get("error") or detail)
        except json.JSONDecodeError:
            message = detail or str(error)
        raise ValueError(f"NAS 寫入端拒絕移交：{message}") from error
    except (URLError, TimeoutError) as error:
        raise ConnectionError(f"無法連線 NAS 寫入端：{error}") from error
    try:
        result = json.loads(body)
    except json.JSONDecodeError as error:
        raise ValueError("NAS 寫入端回傳無效資料") from error
    if not isinstance(result, dict):
        raise ValueError("NAS 寫入端回傳格式不正確")
    return result


def get_json(url: str, *, timeout: float = 3) -> dict[str, object]:
    request = Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except (HTTPError, URLError, TimeoutError) as error:
        raise ConnectionError(f"無法連線 NAS 寫入器：{error}") from error
    try:
        result = json.loads(body)
    except json.JSONDecodeError as error:
        raise ValueError("NAS 寫入器回傳無效資料") from error
    if not isinstance(result, dict):
        raise ValueError("NAS 寫入器回傳格式不正確")
    return result


def attach_remote_manual_status(
    payload: dict[str, object],
    remote: dict[str, object],
) -> dict[str, object]:
    remote_items = remote.get("items")
    if not isinstance(remote_items, list):
        raise ValueError("NAS 寫入器沒有回傳批次清單")
    by_id = {
        int(item["id"]): item
        for item in remote_items
        if isinstance(item, dict) and item.get("id") is not None
    }
    items = payload.get("items")
    if isinstance(items, list):
        for item in items:
            if not isinstance(item, dict) or item.get("state") != "transferred":
                continue
            remote_id = item.get("remote_batch_id")
            if remote_id is not None and int(remote_id) in by_id:
                item["remote_batch"] = by_id[int(remote_id)]
    payload["writer_status"] = {
        "state": "connected",
        "write_enabled": bool(remote.get("write_enabled")),
        "queue_blocker": remote.get("queue_blocker"),
    }
    return payload


class ScanManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._progress: dict[str, object] = {"state": "idle"}

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._progress)

    def _on_progress(self, value: ScanProgress) -> None:
        with self._lock:
            self._progress = value.to_dict()

    def start(self, root_id: int) -> bool:
        return self.start_many([root_id])

    def start_many(self, root_ids: list[int]) -> bool:
        if not root_ids:
            return False
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._cancel = threading.Event()
            self._progress = {"state": "starting", "root_id": root_ids[0], "queue_remaining": len(root_ids)}
            self._thread = threading.Thread(target=self._run_many, args=(root_ids,), daemon=True)
            self._thread.start()
            return True

    def _run_many(self, root_ids: list[int]) -> None:
        total = len(root_ids)
        for index, root_id in enumerate(root_ids):
            if self._cancel.is_set():
                break
            indexer = MediaIndexer(
                self.config.database_path,
                exiftool_path=self.config.exiftool_path,
                inventory_batch_size=self.config.inventory_batch_size,
                metadata_batch_size=self.config.metadata_batch_size,
                progress_callback=lambda value, remaining=total - index - 1: self._on_progress_with_queue(value, remaining),
            )
            try:
                result = indexer.scan_root(root_id, self._cancel)
                if result.state != "complete":
                    return
            except Exception as error:
                with self._lock:
                    self._progress = {"state": "failed", "root_id": root_id, "message": str(error)}
                return
        if not self._cancel.is_set():
            with self._lock:
                self._progress = {"state": "complete_all", "message": "所有正式資料來源已完成唯讀建庫"}

    def _on_progress_with_queue(self, value: ScanProgress, remaining: int) -> None:
        payload = value.to_dict()
        payload["queue_remaining"] = remaining
        with self._lock:
            self._progress = payload

    def cancel(self) -> bool:
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                return False
            self._cancel.set()
            self._progress = {**self._progress, "state": "cancelling"}
            return True


class MatchManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._progress: dict[str, object] = {"state": "idle"}

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._progress)

    def _on_progress(self, value: MatchProgress) -> None:
        with self._lock:
            self._progress = value.to_dict()

    def start(self) -> bool:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._progress = {"state": "starting", "policy": "same_day_nearest"}
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
            )
            self._thread.start()
            return True

    def _run(self) -> None:
        builder = MatchPreviewBuilder(
            self.config.database_path,
            progress_callback=self._on_progress,
        )
        try:
            result = builder.build()
            with self._lock:
                self._progress = {
                    "state": "complete",
                    "run_id": result["id"],
                    "processed": result["processed_count"],
                    "total": result["target_count"],
                    "suggested": result["suggested_count"],
                    "unmatched": result["unmatched_count"],
                }
        except Exception as error:
            with self._lock:
                self._progress = {"state": "failed", "message": str(error)}


class WriteManager:
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._progress: dict[str, object] = {
            "state": "idle",
            "enabled": config.enable_writes,
        }

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._progress)

    def busy(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def start(self, match_run_id: int) -> bool:
        if not self.config.enable_writes:
            return False
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._progress = {
                "state": "starting",
                "enabled": True,
                "match_run_id": match_run_id,
                "message": "正在準備安全寫入清單",
            }
            self._thread = threading.Thread(
                target=self._run,
                args=(match_run_id,),
                daemon=True,
            )
            self._thread.start()
            return True

    def schedule_manual(self, batch_id: int) -> dict[str, object]:
        if not self.config.enable_writes:
            raise PermissionError("這個執行環境未開放 GPS 寫入")
        with InventoryDatabase(self.config.database_path) as database:
            blocker = database.failed_manual_gps_batch()
            if blocker is not None:
                raise ValueError(
                    f"人工 GPS 批次 #{int(blocker['id'])} 曾失敗；後續佇列保持停止，請先檢查"
                )
            batch = database.queue_manual_gps_batch(batch_id)
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                self._progress = {
                    "kind": "manual",
                    "state": "starting",
                    "enabled": True,
                    "batch_id": batch_id,
                    "processed": 0,
                    "total": int(batch["planned_count"]),
                    "message": f"人工 GPS 批次 #{batch_id} 已加入寫入佇列",
                }
                self._thread = threading.Thread(target=self._run_manual_queue, daemon=True)
                self._thread.start()
        return batch

    def schedule_all_manual(self) -> dict[str, object]:
        if not self.config.enable_writes:
            raise PermissionError("這個執行環境未開放 GPS 寫入")
        with InventoryDatabase(self.config.database_path) as database:
            result = database.queue_all_manual_gps_batches()
        if not int(result["batch_count"]):
            raise ValueError("目前沒有可排程的人工 GPS 草稿")
        first_batch_id = int(result["batch_ids"][0])
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                self._progress = {
                    "kind": "manual",
                    "state": "starting",
                    "enabled": True,
                    "batch_id": first_batch_id,
                    "processed": 0,
                    "total": int(result["planned_count"]),
                    "message": f"已將 {int(result['batch_count'])} 個人工 GPS 批次加入寫入佇列",
                }
                self._thread = threading.Thread(target=self._run_manual_queue, daemon=True)
                self._thread.start()
        return result

    def discard_manual(self, batch_id: int) -> dict[str, object]:
        with InventoryDatabase(self.config.database_path) as database:
            batch = database.discard_manual_gps_batch(batch_id)
        if batch.get("discarded_from") == "failed":
            self.resume_manual_queue()
        return batch

    def retry_manual(self, batch_id: int) -> dict[str, object]:
        if not self.config.enable_writes:
            raise PermissionError("這個執行環境未開放 GPS 寫入")
        if self.busy():
            raise ValueError("GPS 寫入仍在執行，請稍後再試")
        with InventoryDatabase(self.config.database_path) as database:
            blocker = database.failed_manual_gps_batch()
            if blocker is None or int(blocker["id"]) != batch_id:
                raise ValueError("這個批次目前不是阻擋佇列的失敗批次")
            batch = database.retry_failed_manual_gps_batch(batch_id)
        if not self.resume_manual_queue():
            raise RuntimeError("批次已重新排程，但寫入執行緒未能啟動")
        return batch

    def resume_manual_queue(self) -> bool:
        if not self.config.enable_writes:
            return False
        with InventoryDatabase(self.config.database_path, read_only=True) as database:
            if database.failed_manual_gps_batch() is not None:
                return False
            queued = database.next_queued_manual_gps_batch()
        if queued is None:
            return False
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            self._progress = {
                "kind": "manual",
                "state": "starting",
                "enabled": True,
                "batch_id": int(queued["id"]),
                "processed": int(queued["processed_count"]),
                "total": int(queued["planned_count"]),
                "message": "正在恢復已排程的人工 GPS 佇列",
            }
            self._thread = threading.Thread(target=self._run_manual_queue, daemon=True)
            self._thread.start()
            return True

    def _on_progress(self, value: dict[str, object]) -> None:
        with self._lock:
            self._progress = {**value, "enabled": True}

    def _run(self, match_run_id: int) -> None:
        should_drain_manual_queue = False
        writer = GPSWriter(
            self.config.database_path,
            exiftool_path=self.config.exiftool_path,
            progress_callback=self._on_progress,
        )
        try:
            plan = writer.prepare(
                match_run_id,
                self.config.database_path.parent / "transactional-backups-unused",
                None,
            )
            with self._lock:
                self._progress = {
                    **self._progress,
                    "write_run_id": int(plan["id"]),
                    "total": int(plan["planned_count"]),
                }
            result = writer.execute(int(plan["id"]))
            should_drain_manual_queue = result["state"] == "complete"
            with self._lock:
                self._progress = {
                    **self._progress,
                    "state": "complete" if result["state"] == "complete" else "failed",
                    "processed": int(result["processed_count"]),
                    "verified": int(result["verified_count"]),
                    "failed": int(result["failed_count"]),
                    "eta_seconds": 0 if result["state"] == "complete" else None,
                    "message": "GPS 批次已完成" if result["state"] == "complete" else "批次遇到錯誤並已停止",
                }
        except Exception as error:
            with self._lock:
                self._progress = {
                    **self._progress,
                    "state": "failed",
                    "message": str(error),
                    "eta_seconds": None,
                }
        if should_drain_manual_queue:
            self._run_manual_queue()
        else:
            with self._lock:
                self._thread = None

    def _run_manual_queue(self) -> None:
        while True:
            with InventoryDatabase(self.config.database_path) as database:
                blocker = database.failed_manual_gps_batch()
                if blocker is not None:
                    with self._lock:
                        self._progress = {
                            "kind": "manual",
                            "state": "failed",
                            "enabled": True,
                            "batch_id": int(blocker["id"]),
                            "processed": int(blocker["processed_count"]),
                            "total": int(blocker["planned_count"]),
                            "verified": int(blocker["verified_count"]),
                            "failed": int(blocker["failed_count"]),
                            "message": f"人工 GPS 批次 #{int(blocker['id'])} 失敗，後續佇列保持停止",
                        }
                        self._thread = None
                    return
                batch = database.next_queued_manual_gps_batch()
            if batch is None:
                # Close the race with a request that queues work while this
                # worker is about to exit. The scheduler queues in SQLite
                # before waiting for this lock.
                with self._lock:
                    with InventoryDatabase(self.config.database_path) as database:
                        batch = database.next_queued_manual_gps_batch()
                    if batch is None:
                        self._thread = None
                        return
            batch_id = int(batch["id"])
            with self._lock:
                self._progress = {
                    "kind": "manual",
                    "state": "starting",
                    "enabled": True,
                    "batch_id": batch_id,
                    "processed": int(batch["processed_count"]),
                    "total": int(batch["planned_count"]),
                    "message": f"正在準備人工 GPS 批次 #{batch_id}",
                }
            writer = ManualGPSWriter(
                self.config.database_path,
                exiftool_path=self.config.exiftool_path,
                progress_callback=self._on_progress,
            )
            try:
                result = writer.execute_batch(batch_id)
            except Exception as error:
                with InventoryDatabase(self.config.database_path, read_only=True) as database:
                    current = database.manual_gps_batch(batch_id)
                if current["state"] == "cancelled":
                    continue
                try:
                    with InventoryDatabase(self.config.database_path) as database:
                        result = database.finish_manual_gps_batch(batch_id, str(error))
                except Exception:
                    result = {
                        "id": batch_id,
                        "state": "failed",
                        "processed_count": 0,
                        "verified_count": 0,
                        "failed_count": 0,
                    }
                with self._lock:
                    self._progress = {
                        "kind": "manual",
                        "state": "failed",
                        "enabled": True,
                        "batch_id": batch_id,
                        "processed": int(result["processed_count"]),
                        "total": int(result.get("planned_count") or batch["planned_count"]),
                        "verified": int(result["verified_count"]),
                        "failed": int(result["failed_count"]),
                        "message": str(error),
                        "eta_seconds": None,
                    }
                with self._lock:
                    self._thread = None
                # If the failed batch was closed while this worker was
                # finishing its error path, pick up any later queued batch.
                self.resume_manual_queue()
                return
            with self._lock:
                self._progress = {
                    "kind": "manual",
                    "state": "complete" if result["state"] == "complete" else "failed",
                    "enabled": True,
                    "batch_id": batch_id,
                    "processed": int(result["processed_count"]),
                    "total": int(result["planned_count"]),
                    "verified": int(result["verified_count"]),
                    "failed": int(result["failed_count"]),
                    "eta_seconds": 0 if result["state"] == "complete" else None,
                    "message": (
                        f"人工 GPS 批次 #{batch_id} 已完成"
                        if result["state"] == "complete"
                        else f"人工 GPS 批次 #{batch_id} 失敗，後續佇列已停止"
                    ),
                }
            if result["state"] != "complete":
                with self._lock:
                    self._thread = None
                return

class CPhotosServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], config: AppConfig) -> None:
        self.config = config
        self.scans = ScanManager(config)
        self.matches = MatchManager(config)
        self.writes = WriteManager(config)
        self.thumbnails = ThumbnailService(
            config.database_path,
            exiftool_path=config.exiftool_path,
        )
        self.locations = CityLocationResolver()
        super().__init__(address, CPhotosHandler)
        self.writes.resume_manual_queue()


class CPhotosHandler(BaseHTTPRequestHandler):
    server: CPhotosServer

    def log_message(self, format: str, *args: object) -> None:
        print(f"[{self.log_date_time_string()}] {format % args}")

    def _json(self, payload: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0"))
        # Folder-level handoffs can legitimately include thousands of JPEG
        # records. Keep a finite ceiling without rejecting normal bulk work.
        if length > 8 * 1024 * 1024:
            raise ValueError("Request body too large")
        value = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    def _thumbnail(self, media_id: int, variant: str) -> None:
        try:
            result = self.server.thumbnails.get(media_id, variant)
        except (KeyError, ValueError, FileNotFoundError):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self.headers.get("If-None-Match") == result.etag:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", result.etag)
            self.end_headers()
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", result.content_type)
        self.send_header("Content-Length", str(len(result.body)))
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("ETag", result.etag)
        self.send_header("X-Thumbnail-Cache", "hit" if result.cache_hit else "miss")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(result.body)

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed = urlsplit(origin)
        return parsed.netloc == self.headers.get("Host")

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        thumbnail_parts = parsed.path.strip("/").split("/")
        if (
            len(thumbnail_parts) == 4
            and thumbnail_parts[:2] == ["api", "media"]
            and thumbnail_parts[3] == "thumbnail"
        ):
            query = parse_qs(parsed.query)
            variant = query.get("variant", ["grid"])[0]
            try:
                media_id = int(thumbnail_parts[2])
            except ValueError:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            self._thumbnail(media_id, variant)
            return
        if parsed.path == "/api/status":
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                self._json(
                    {
                        "inventory": database.summary(),
                        "scan": self.server.scans.snapshot(),
                        "matching": self.server.matches.snapshot(),
                        "phase": "inventory",
                    }
                )
            return
        if parsed.path == "/api/match/status":
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                roles = database.matching_role_summary()
                roles["targets"] = roles.pop("raw_targets")
                latest = database.latest_match_run()
                inventory = database.summary()
                signature = ",".join(
                    f"{root['id']}:{root['generation']}" for root in inventory["roots"]
                )
                if latest:
                    latest["stale"] = latest["inventory_signature"] != signature
                    latest["eligible_write_count"] = database.gps_write_eligible_count(
                        int(latest["id"])
                    )
                self._json(
                    {
                        "progress": self.server.matches.snapshot(),
                        "roles": roles,
                        "latest": latest,
                        "writes": database.gps_write_summary(),
                        "write_progress": self.server.writes.snapshot(),
                    }
                )
            return
        if parsed.path == "/api/matches":
            query = parse_qs(parsed.query)
            limit = min(max(int(query.get("limit", [100])[0]), 1), 250)
            offset = max(int(query.get("offset", [0])[0]), 0)
            state = query.get("state", [None])[0] or None
            search = query.get("q", [None])[0] or None
            run_value = query.get("run_id", [None])[0]
            run_id = int(run_value) if run_value else None
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                self._json(
                    database.match_page(
                        run_id=run_id,
                        limit=limit,
                        offset=offset,
                        state=state,
                        query=search,
                    )
                )
            return
        if parsed.path == "/api/devices":
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                self._json({"items": database.device_counts()})
            return
        if parsed.path == "/api/errors":
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                self._json({"items": database.errors()})
            return
        if parsed.path == "/api/media":
            query = parse_qs(parsed.query)
            limit = min(max(int(query.get("limit", [100])[0]), 1), 250)
            offset = max(int(query.get("offset", [0])[0]), 0)
            status = query.get("status", [None])[0] or None
            search = query.get("q", [None])[0] or None
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                self._json(database.media_page(limit=limit, offset=offset, status=status, query=search))
            return
        if parsed.path == "/api/manual/media":
            query = parse_qs(parsed.query)
            limit = min(max(int(query.get("limit", [5000])[0]), 1), 5000)
            offset = max(int(query.get("offset", [0])[0]), 0)
            gps = query.get("gps", ["missing"])[0]
            search = query.get("q", [None])[0] or None
            folder = query.get("folder", [None])[0] or None
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                payload = database.manual_media_page(
                    limit=limit,
                    offset=offset,
                    gps=gps,
                    query=search,
                    folder=folder,
                )
                self.server.locations.annotate(payload["items"])
                payload["location_labels"] = {
                    "source": (
                        "GeoNames nearest city (Traditional Chinese / English)"
                        if self.server.locations.available
                        else "coordinates"
                    ),
                    "available": self.server.locations.available,
                }
                payload["drafts"] = database.manual_gps_draft_summary()
                self._json(payload)
            return
        if parsed.path == "/api/manual/folders":
            query = parse_qs(parsed.query)
            search = query.get("q", [None])[0] or None
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                payload = database.manual_folders(gps="all", query=search)
                payload["drafts"] = database.manual_gps_draft_summary()
                self._json(payload)
            return
        if parsed.path == "/api/manual/batches":
            query = parse_qs(parsed.query)
            limit = min(max(int(query.get("limit", [20])[0]), 1), 100)
            with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                payload: dict[str, object] = {
                    "items": database.manual_gps_batches(limit=limit),
                    "drafts": database.manual_gps_draft_summary(),
                    "queue_blocker": database.failed_manual_gps_batch(),
                    "write_enabled": self.server.config.enable_writes,
                    "writer_url": self.server.config.writer_url,
                    "write_progress": self.server.writes.snapshot(),
                }
            if self.server.config.enable_writes:
                payload["writer_status"] = {"state": "local", "write_enabled": True}
            elif self.server.config.writer_url:
                try:
                    remote = get_json(
                        f"{self.server.config.writer_url.rstrip('/')}/api/manual/batches?limit=100"
                    )
                    attach_remote_manual_status(payload, remote)
                except (ConnectionError, ValueError) as error:
                    payload["writer_status"] = {
                        "state": "unreachable",
                        "write_enabled": False,
                        "message": str(error),
                    }
            else:
                payload["writer_status"] = {"state": "not_configured", "write_enabled": False}
            self._json(payload)
            return
        self._static(parsed.path)

    def do_POST(self) -> None:  # noqa: N802
        if not self._same_origin():
            self._json({"error": "Origin rejected"}, HTTPStatus.FORBIDDEN)
            return
        try:
            if self.path == "/api/scan":
                if self.server.writes.busy():
                    self._json({"error": "GPS 寫入進行中，不能同時掃描"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                root_id = int(body["root_id"])
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    database.get_root(root_id)
                if not self.server.scans.start(root_id):
                    self._json({"error": "已有掃描正在執行"}, HTTPStatus.CONFLICT)
                    return
                self._json({"ok": True}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/scan/all":
                if self.server.writes.busy():
                    self._json({"error": "GPS 寫入進行中，不能同時掃描"}, HTTPStatus.CONFLICT)
                    return
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    root_ids = [int(root["id"]) for root in database.roots()]
                if not self.server.scans.start_many(root_ids):
                    self._json({"error": "已有掃描正在執行"}, HTTPStatus.CONFLICT)
                    return
                self._json({"ok": True, "roots": len(root_ids)}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/scan/cancel":
                if not self.server.scans.cancel():
                    self._json({"error": "目前沒有掃描"}, HTTPStatus.CONFLICT)
                    return
                self._json({"ok": True}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/match/preview":
                if self.server.writes.busy():
                    self._json({"error": "GPS 寫入進行中，不能重建配對"}, HTTPStatus.CONFLICT)
                    return
                self._body()
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    inventory = database.summary()
                ready = bool(
                    inventory["roots"]
                    and all(root["status"] == "complete" for root in inventory["roots"])
                    and inventory["totals"]["pending"] == 0
                    and inventory["balanced"]
                )
                if not ready:
                    self._json({"error": "正式資料庫尚未完成"}, HTTPStatus.CONFLICT)
                    return
                if not self.server.matches.start():
                    self._json({"error": "已有配對預覽正在建立"}, HTTPStatus.CONFLICT)
                    return
                self._json({"ok": True}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/write/start":
                if not self.server.config.enable_writes:
                    self._json({"error": "這個執行環境未開放 GPS 寫入"}, HTTPStatus.FORBIDDEN)
                    return
                if self.server.scans.snapshot().get("state") in {"starting", "running", "cancelling"}:
                    self._json({"error": "掃描進行中，不能開始寫入"}, HTTPStatus.CONFLICT)
                    return
                if self.server.matches.snapshot().get("state") in {"starting", "running"}:
                    self._json({"error": "配對預覽建立中，不能開始寫入"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                if body.get("confirmation") != "WRITE_SAME_DAY_GPS":
                    self._json({"error": "缺少本次寫入確認"}, HTTPStatus.BAD_REQUEST)
                    return
                match_run_id = int(body["match_run_id"])
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    latest = database.latest_match_run()
                    eligible = (
                        database.gps_write_eligible_count(match_run_id)
                        if latest is not None and int(latest["id"]) == match_run_id
                        else 0
                    )
                if latest is None or int(latest["id"]) != match_run_id:
                    self._json({"error": "只能執行最新的配對預覽"}, HTTPStatus.CONFLICT)
                    return
                if eligible == 0:
                    self._json(
                        {"error": "這個配對批次已完成，沒有尚待寫入 GPS 的 JPEG"},
                        HTTPStatus.CONFLICT,
                    )
                    return
                if not self.server.writes.start(match_run_id):
                    self._json({"error": "GPS 寫入已在執行"}, HTTPStatus.CONFLICT)
                    return
                self._json({"ok": True}, HTTPStatus.ACCEPTED)
                return
            manual_schedule_parts = self.path.strip("/").split("/")
            if self.path == "/api/manual/batches/schedule-all":
                if not self.server.config.enable_writes:
                    self._json({"error": "這個執行環境未開放 GPS 寫入"}, HTTPStatus.FORBIDDEN)
                    return
                if self.server.scans.snapshot().get("state") in {"starting", "running", "cancelling"}:
                    self._json({"error": "掃描進行中，不能排程 GPS 寫入"}, HTTPStatus.CONFLICT)
                    return
                if self.server.matches.snapshot().get("state") in {"starting", "running"}:
                    self._json({"error": "配對預覽建立中，不能排程 GPS 寫入"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                if body.get("confirmation") != "QUEUE_ALL_MANUAL_GPS_BATCHES":
                    self._json({"error": "缺少全部人工 GPS 草稿寫入確認"}, HTTPStatus.BAD_REQUEST)
                    return
                result = self.server.writes.schedule_all_manual()
                self._json({"ok": True, **result}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/manual/batches/import":
                if not self.server.config.enable_writes:
                    self._json({"error": "只有 NAS 寫入端可以接收草稿批次"}, HTTPStatus.FORBIDDEN)
                    return
                if self.server.scans.snapshot().get("state") in {"starting", "running", "cancelling"}:
                    self._json({"error": "NAS 掃描進行中，不能接收 GPS 寫入批次"}, HTTPStatus.CONFLICT)
                    return
                if self.server.matches.snapshot().get("state") in {"starting", "running"}:
                    self._json({"error": "NAS 配對預覽建立中，不能接收 GPS 寫入批次"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                if body.get("confirmation") != "IMPORT_AND_QUEUE_MANUAL_GPS_BATCH":
                    self._json({"error": "缺少 NAS 草稿移交與排程確認"}, HTTPStatus.BAD_REQUEST)
                    return
                batch_payload = body.get("batch")
                if not isinstance(batch_payload, dict):
                    self._json({"error": "缺少可移交的草稿批次"}, HTTPStatus.BAD_REQUEST)
                    return
                with InventoryDatabase(self.server.config.database_path) as database:
                    batch = database.import_manual_gps_batch(batch_payload)
                if batch["state"] == "draft":
                    batch = self.server.writes.schedule_manual(int(batch["id"]))
                elif batch["state"] not in {"queued", "running", "complete"}:
                    self._json(
                        {"error": f"NAS 上的對應批次目前是 {batch['state']}，不能重新排程"},
                        HTTPStatus.CONFLICT,
                    )
                    return
                self._json({"ok": True, "batch": batch}, HTTPStatus.ACCEPTED)
                return
            if (
                len(manual_schedule_parts) == 5
                and manual_schedule_parts[:3] == ["api", "manual", "batches"]
                and manual_schedule_parts[4] == "handoff"
            ):
                if self.server.config.enable_writes:
                    self._json({"error": "NAS 寫入端請直接使用排程寫入本批"}, HTTPStatus.CONFLICT)
                    return
                writer_url = self.server.config.writer_url
                if not writer_url:
                    self._json({"error": "尚未設定 NAS 寫入端網址"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                if body.get("confirmation") != "HANDOFF_AND_QUEUE_MANUAL_GPS_BATCH":
                    self._json({"error": "缺少移交 NAS 並排程寫入確認"}, HTTPStatus.BAD_REQUEST)
                    return
                batch_id = int(manual_schedule_parts[3])
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    exported = database.export_manual_gps_batch(batch_id)
                remote = post_json(
                    f"{writer_url.rstrip('/')}/api/manual/batches/import",
                    {
                        "confirmation": "IMPORT_AND_QUEUE_MANUAL_GPS_BATCH",
                        "batch": exported,
                    },
                )
                remote_batch = remote.get("batch")
                if not isinstance(remote_batch, dict) or remote_batch.get("id") is None:
                    raise ValueError("NAS 寫入端沒有回傳批次編號")
                with InventoryDatabase(self.server.config.database_path) as database:
                    local_batch = database.mark_manual_gps_batch_transferred(
                        batch_id,
                        transfer_key=str(exported["transfer_key"]),
                        remote_batch_id=int(remote_batch["id"]),
                        writer_url=writer_url,
                    )
                self._json(
                    {"ok": True, "batch": local_batch, "remote_batch": remote_batch},
                    HTTPStatus.ACCEPTED,
                )
                return
            if (
                len(manual_schedule_parts) == 5
                and manual_schedule_parts[:3] == ["api", "manual", "batches"]
                and manual_schedule_parts[4] == "schedule"
            ):
                if not self.server.config.enable_writes:
                    self._json({"error": "這個執行環境未開放 GPS 寫入"}, HTTPStatus.FORBIDDEN)
                    return
                if self.server.scans.snapshot().get("state") in {"starting", "running", "cancelling"}:
                    self._json({"error": "掃描進行中，不能排程 GPS 寫入"}, HTTPStatus.CONFLICT)
                    return
                if self.server.matches.snapshot().get("state") in {"starting", "running"}:
                    self._json({"error": "配對預覽建立中，不能排程 GPS 寫入"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                if body.get("confirmation") != "QUEUE_MANUAL_GPS_BATCH":
                    self._json({"error": "缺少本批人工 GPS 寫入確認"}, HTTPStatus.BAD_REQUEST)
                    return
                batch_id = int(manual_schedule_parts[3])
                batch = self.server.writes.schedule_manual(batch_id)
                self._json({"ok": True, "batch": batch}, HTTPStatus.ACCEPTED)
                return
            if (
                len(manual_schedule_parts) == 5
                and manual_schedule_parts[:3] == ["api", "manual", "batches"]
                and manual_schedule_parts[4] == "discard"
            ):
                body = self._body()
                if body.get("confirmation") != "DISCARD_MANUAL_GPS_BATCH":
                    self._json({"error": "缺少刪除本批 GPS 草稿確認"}, HTTPStatus.BAD_REQUEST)
                    return
                batch_id = int(manual_schedule_parts[3])
                batch = self.server.writes.discard_manual(batch_id)
                self._json({"ok": True, "batch": batch})
                return
            if (
                len(manual_schedule_parts) == 5
                and manual_schedule_parts[:3] == ["api", "manual", "batches"]
                and manual_schedule_parts[4] == "retry"
            ):
                body = self._body()
                if body.get("confirmation") != "RETRY_FAILED_MANUAL_GPS_BATCH":
                    self._json({"error": "缺少重新驗證失敗批次確認"}, HTTPStatus.BAD_REQUEST)
                    return
                batch_id = int(manual_schedule_parts[3])
                if self.server.config.enable_writes:
                    batch = self.server.writes.retry_manual(batch_id)
                    self._json({"ok": True, "batch": batch}, HTTPStatus.ACCEPTED)
                    return
                writer_url = self.server.config.writer_url
                if not writer_url:
                    self._json({"error": "尚未設定 NAS 寫入端網址"}, HTTPStatus.CONFLICT)
                    return
                with InventoryDatabase(self.server.config.database_path, read_only=True) as database:
                    local_batch = database.manual_gps_batch(batch_id)
                remote_batch_id = local_batch.get("remote_batch_id")
                if local_batch.get("state") != "transferred" or remote_batch_id is None:
                    self._json({"error": "這個本機批次尚未移交 NAS"}, HTTPStatus.CONFLICT)
                    return
                remote = post_json(
                    f"{writer_url.rstrip('/')}/api/manual/batches/{int(remote_batch_id)}/retry",
                    {"confirmation": "RETRY_FAILED_MANUAL_GPS_BATCH"},
                )
                self._json({"ok": True, "remote_batch": remote.get("batch")}, HTTPStatus.ACCEPTED)
                return
            if self.path == "/api/manual/drafts/apply":
                if self.server.writes.busy():
                    self._json({"error": "GPS 寫入進行中，不能同時修改人工草稿"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                source_value = body.get("source_media_id")
                source_media_id = int(source_value) if source_value is not None else None
                with InventoryDatabase(self.server.config.database_path) as database:
                    if body.get("selection_mode") == "folder":
                        if body.get("confirmation") != "DRAFT_REPLACE_FOLDER_GPS":
                            raise ValueError("缺少整個資料夾 GPS 草稿確認")
                        result = database.apply_manual_gps_drafts_to_folder(
                            str(body.get("folder") or ""),
                            latitude=float(body["latitude"]),
                            longitude=float(body["longitude"]),
                            source_kind=str(body.get("source_kind") or "coordinates"),
                            source_media_id=source_media_id,
                            location_label=str(body.get("location_label") or "").strip() or None,
                            location_detail=str(body.get("location_detail") or "").strip() or None,
                            include_descendants=bool(body.get("include_descendants")),
                        )
                    else:
                        media_ids = body.get("media_ids")
                        if not isinstance(media_ids, list):
                            raise ValueError("media_ids must be an array")
                        replace_existing = bool(body.get("replace_existing"))
                        if (
                            replace_existing
                            and body.get("confirmation") != "DRAFT_REPLACE_SELECTED_GPS"
                        ):
                            raise ValueError("缺少所選照片 GPS 改寫確認")
                        result = database.apply_manual_gps_drafts(
                            [int(value) for value in media_ids],
                            latitude=float(body["latitude"]),
                            longitude=float(body["longitude"]),
                            source_kind=str(body.get("source_kind") or "coordinates"),
                            source_media_id=source_media_id,
                            location_label=str(body.get("location_label") or "").strip() or None,
                            location_detail=str(body.get("location_detail") or "").strip() or None,
                            replace_existing=replace_existing,
                        )
                self._json({"ok": True, **result})
                return
            if self.path == "/api/manual/drafts/clear":
                if self.server.writes.busy():
                    self._json({"error": "GPS 寫入進行中，不能同時修改人工草稿"}, HTTPStatus.CONFLICT)
                    return
                body = self._body()
                with InventoryDatabase(self.server.config.database_path) as database:
                    if body.get("selection_mode") == "folder":
                        if body.get("confirmation") != "CLEAR_FOLDER_GPS_DRAFTS":
                            raise ValueError("缺少整個資料夾草稿清除確認")
                        result = database.clear_manual_gps_drafts_for_folder(
                            str(body.get("folder") or ""),
                            include_descendants=bool(body.get("include_descendants")),
                        )
                    else:
                        media_ids = body.get("media_ids")
                        if not isinstance(media_ids, list):
                            raise ValueError("media_ids must be an array")
                        result = database.clear_manual_gps_drafts(
                            [int(value) for value in media_ids]
                        )
                self._json({"ok": True, **result})
                return
            self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except (ConnectionError, KeyError, PermissionError, ValueError, json.JSONDecodeError) as error:
            self._json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    def _static(self, request_path: str) -> None:
        relative = "index.html" if request_path in {"", "/"} else request_path.lstrip("/")
        target = (STATIC_ROOT / relative).resolve()
        if STATIC_ROOT.resolve() not in target.parents and target != STATIC_ROOT.resolve():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if not target.is_file():
            target = STATIC_ROOT / "index.html"
        body = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type + ("; charset=utf-8" if content_type.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "connect-src 'self' https://nominatim.openstreetmap.org; "
            "img-src 'self' data: https://tile.openstreetmap.org",
        )
        self.end_headers()
        self.wfile.write(body)


def prepare_database(config: AppConfig) -> None:
    with InventoryDatabase(config.database_path) as database:
        for root in config.roots:
            database.add_root(root.label, root.path, root.role_hint)


def serve(config: AppConfig) -> None:
    prepare_database(config)
    server = CPhotosServer((config.bind, config.port), config)
    print(f"CPhotos GPS: http://{config.bind}:{config.port}")
    if config.enable_writes:
        print("此環境已啟用 NAS 端逐張交易式 GPS 寫入。")
    else:
        print("此環境只提供唯讀建庫與配對預覽；GPS 寫入功能未啟用。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
