from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .db import InventoryDatabase


MOBILE_MAKES = {
    "apple",
    "google",
    "huawei",
    "honor",
    "htc",
    "lg",
    "motorola",
    "oneplus",
    "oppo",
    "realme",
    "sharp",
    "vivo",
    "xiaomi",
    "zte",
}


def is_mobile_device(make: str | None, model: str | None) -> bool:
    """Conservatively identify phones from embedded camera metadata.

    Folder names are deliberately ignored. The camera root contains historical
    iPhone folders, so Make/Model is the safer boundary for automatic work.
    """

    make_text = (make or "").strip().casefold()
    model_text = (model or "").strip().casefold()
    combined = f"{make_text} {model_text}"
    if make_text == "apple":
        return model_text.startswith("iphone")
    if make_text in {"samsung", "samsung techwin"}:
        return model_text.startswith(("sm-", "gt-", "sch-", "sgh-"))
    if make_text == "sony":
        return "xperia" in model_text
    if make_text == "asus":
        return any(marker in model_text for marker in ("zenfone", "rog phone"))
    if make_text in MOBILE_MAKES:
        return True
    return any(marker in combined for marker in ("pixel ", "redmi ", "poco "))


def wall_clock_seconds(value: str) -> float:
    """Return local wall-clock seconds, intentionally ignoring an offset.

    Professional cameras usually store a floating local time. Comparing the
    phone's displayed local time against that wall clock keeps travel photos in
    the same local timeline instead of incorrectly forcing the camera to UTC.
    """

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    local = parsed.replace(tzinfo=None)
    return local.replace(tzinfo=timezone.utc).timestamp()


def wall_clock_date(value: str) -> str:
    """Return the embedded local calendar date, intentionally ignoring offsets."""

    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=None).date().isoformat()


@dataclass(frozen=True)
class MatchProgress:
    state: str
    run_id: int
    processed: int
    total: int
    suggested: int
    unmatched: int

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state,
            "run_id": self.run_id,
            "processed": self.processed,
            "total": self.total,
            "suggested": self.suggested,
            "unmatched": self.unmatched,
        }


class MatchPreviewBuilder:
    """Build nearest-GPS suggestions in local SQLite without touching media."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        batch_size: int = 1000,
        progress_callback: Callable[[MatchProgress], None] | None = None,
    ) -> None:
        self.database_path = Path(database_path)
        self.batch_size = batch_size
        self.progress_callback = progress_callback

    def build(self) -> dict[str, object]:
        with InventoryDatabase(self.database_path) as database:
            inventory = database.summary()
            ready = bool(
                inventory["roots"]
                and all(root["status"] == "complete" for root in inventory["roots"])
                and inventory["totals"]["pending"] == 0
                and inventory["balanced"]
            )
            if not ready:
                raise RuntimeError("正式資料庫尚未完成，不能建立配對預覽")

            candidates = database.match_candidates()
            anchors = [
                item
                for item in candidates["anchors"]
                if item["capture_time_normalized"]
                and (
                    item.get("role_hint") == "phone"
                    or is_mobile_device(item.get("make"), item.get("model"))
                )
            ]
            targets = [
                item
                for item in candidates["targets"]
                if not is_mobile_device(item.get("make"), item.get("model"))
            ]
            inventory_signature = ",".join(
                f"{root['id']}:{root['generation']}" for root in inventory["roots"]
            )
            run_id = database.start_match_run(
                policy="same_day_nearest",
                window_seconds=0,
                inventory_signature=inventory_signature,
                target_count=len(targets),
                anchor_count=len(anchors),
            )

            try:
                anchors_by_date: dict[str, list[tuple[float, dict[str, object]]]] = {}
                for item in anchors:
                    capture_time = str(item["capture_time_normalized"])
                    anchors_by_date.setdefault(wall_clock_date(capture_time), []).append(
                        (wall_clock_seconds(capture_time), item)
                    )
                anchor_times_by_date: dict[str, list[float]] = {}
                for date_key, date_anchors in anchors_by_date.items():
                    date_anchors.sort(key=lambda pair: (pair[0], int(pair[1]["id"])))
                    anchor_times_by_date[date_key] = [pair[0] for pair in date_anchors]
                rows: list[tuple[object, ...]] = []
                suggested = 0
                unmatched = 0
                processed = 0
                for target in targets:
                    capture_time = str(target["capture_time_normalized"])
                    date_key = wall_clock_date(capture_time)
                    target_time = wall_clock_seconds(capture_time)
                    ordered_anchors = anchors_by_date.get(date_key, [])
                    anchor_times = anchor_times_by_date.get(date_key, [])
                    position = bisect_left(anchor_times, target_time)
                    nearby = ordered_anchors[max(0, position - 1) : min(len(ordered_anchors), position + 1)]
                    if nearby:
                        anchor_time, anchor = min(
                            nearby,
                            key=lambda pair: (abs(pair[0] - target_time), int(pair[1]["id"])),
                        )
                        delta = abs(anchor_time - target_time)
                        state = "suggested"
                        suggested += 1
                        anchor_id: int | None = int(anchor["id"])
                    else:
                        delta = None
                        state = "no_same_day_anchor"
                        anchor_id = None
                        unmatched += 1
                    rows.append((int(target["id"]), anchor_id, delta, state))
                    processed += 1
                    if len(rows) >= self.batch_size:
                        database.append_match_suggestions(run_id, rows)
                        rows.clear()
                        database.update_match_progress(run_id, processed, suggested, unmatched)
                        self._progress(run_id, processed, len(targets), suggested, unmatched)
                if rows:
                    database.append_match_suggestions(run_id, rows)
                database.finish_match_run(run_id, processed, suggested, unmatched)
                self._progress(run_id, processed, len(targets), suggested, unmatched, state="complete")
            except Exception as error:
                database.fail_match_run(run_id, str(error))
                raise
            result = database.match_run_summary(run_id)
            assert result is not None
            return result

    def _progress(
        self,
        run_id: int,
        processed: int,
        total: int,
        suggested: int,
        unmatched: int,
        *,
        state: str = "running",
    ) -> None:
        if self.progress_callback:
            self.progress_callback(
                MatchProgress(
                    state=state,
                    run_id=run_id,
                    processed=processed,
                    total=total,
                    suggested=suggested,
                    unmatched=unmatched,
                )
            )
