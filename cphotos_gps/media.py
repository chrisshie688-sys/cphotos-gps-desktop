from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


EXCLUDED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini"}
EXCLUDED_SUFFIXES = {
    ".aae",
    ".db",
    ".db-shm",
    ".db-wal",
    ".ini",
    ".json",
    ".log",
    ".modd",
    ".sqlite",
    ".sqlite3",
    ".txt",
}
# NAS, sync-tool and operating-system folders. Drive roots such as E:\ or a USB
# disk contain the recycle bin and index folders, which are unreadable or hold deleted files.
EXCLUDED_DIRECTORIES = {
    "@eaDir", "#recycle", "#snapshot", ".stversions",
    "$RECYCLE.BIN", "System Volume Information", ".Trashes", ".Spotlight-V100", ".fseventsd",
}
_EXCLUDED_FOLDED = {name.casefold() for name in EXCLUDED_DIRECTORIES}


def excluded_directory(name: str) -> bool:
    """Windows names ignore case ($Recycle.Bin); Linux trash folders are .Trash-<uid>."""
    folded = name.casefold()
    return folded in _EXCLUDED_FOLDED or folded.startswith(".trash-")

SCREENSHOT_FILENAME = re.compile(
    r"(?:screenshot|screen[ _-]?shot|screen[ _-]?capture|螢幕快照|螢幕截圖|截圖)",
    re.IGNORECASE,
)
SCREENSHOT_TEXT = re.compile(r"(?:screenshot|screen\s*capture|螢幕快照|螢幕截圖|截圖)", re.IGNORECASE)


@dataclass(frozen=True)
class PathClassification:
    category: str
    reason: str | None = None


def classify_inventory_path(path: Path) -> PathClassification:
    if path.name.startswith('.cphotos-save-'):
        return PathClassification('excluded', 'workbench_transaction_artifact')
    if path.name in EXCLUDED_NAMES:
        return PathClassification("excluded", "known_system_file")
    if path.name.startswith("._"):
        return PathClassification("excluded", "appledouble")
    if path.name.endswith("_original"):
        return PathClassification("excluded", "exiftool_backup")
    if any(excluded_directory(part) for part in path.parts):
        return PathClassification("excluded", "known_system_directory")
    lower_name = path.name.lower()
    if any(lower_name.endswith(suffix) for suffix in EXCLUDED_SUFFIXES):
        return PathClassification("unsupported", "known_non_media_extension")
    # Unknown extensions are deliberately sent to ExifTool. The real file type,
    # not the suffix, decides whether a file is media.
    return PathClassification("supported")


def _text_values(raw: dict[str, Any]) -> str:
    keys = (
        "ImageDescription",
        "UserComment",
        "Title",
        "Subject",
        "Keywords",
        "SpecialType",
        "ScreenCaptureType",
    )
    values: list[str] = []
    for key in keys:
        value = raw.get(key)
        if isinstance(value, list):
            values.extend(str(item) for item in value)
        elif value is not None:
            values.append(str(value))
    return " ".join(values)


def classify_screenshot(raw: dict[str, Any], source_path: str) -> tuple[str, str | None]:
    text = _text_values(raw)
    if SCREENSHOT_TEXT.search(text):
        return "yes", "metadata_marker"
    if SCREENSHOT_FILENAME.search(Path(source_path).name):
        return "yes", "filename_marker"
    file_type = str(raw.get("FileType", "")).upper()
    make = str(raw.get("Make", "")).strip()
    model = str(raw.get("Model", "")).strip()
    if file_type == "PNG" and not (make or model):
        return "unknown", "unmarked_png"
    return "no", None


def _normalize_exif_time(value: str, offset: str | None = None) -> str | None:
    value = value.strip()
    if len(value) < 19:
        return None
    normalized = value[:4] + "-" + value[5:7] + "-" + value[8:10] + "T" + value[11:]
    if offset and not re.search(r"(?:Z|[+-]\d\d:\d\d)$", normalized):
        normalized += offset
    try:
        datetime.fromisoformat(normalized.replace("Z", "+00:00"))
    except ValueError:
        return None
    return normalized


def select_capture_time(raw: dict[str, Any], media_kind: str) -> tuple[str | None, str | None, str | None, str]:
    offset = raw.get("OffsetTimeOriginal")
    offset_text = str(offset) if offset else None
    priorities = ["SubSecDateTimeOriginal", "DateTimeOriginal"]
    if media_kind == "video":
        priorities.extend(["CreationDate", "CreateDate", "MediaCreateDate"])
    else:
        priorities.extend(["CreateDate", "CreationDate", "MediaCreateDate"])
    for key in priorities:
        value = raw.get(key)
        if not isinstance(value, str):
            continue
        normalized = _normalize_exif_time(value, offset_text if "DateTimeOriginal" in key else None)
        if not normalized:
            continue
        if re.search(r"(?:Z|[+-]\d\d:\d\d)$", normalized):
            timezone_source = "embedded_offset"
        elif media_kind == "video" and key in {"CreateDate", "MediaCreateDate"}:
            timezone_source = "quicktime_utc"
        else:
            timezone_source = "floating"
        return value, normalized, key, timezone_source
    return None, None, None, "unknown"


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def normalize_exiftool_record(raw: dict[str, Any]) -> dict[str, Any]:
    file_type = str(raw.get("FileType", "") or "").upper() or None
    mime_type = str(raw.get("MIMEType", "") or "") or None
    if mime_type and mime_type.startswith("image/"):
        media_kind = "image"
    elif mime_type and mime_type.startswith("video/"):
        media_kind = "video"
    elif file_type == "XMP":
        media_kind = "sidecar"
    else:
        media_kind = "unsupported"

    error = str(raw.get("Error", "") or "").strip() or None
    status = "indexed" if media_kind != "unsupported" and not error else "unsupported"
    if error and "error opening" in error.lower():
        status = "unreadable"

    latitude = _number(raw.get("GPSLatitude"))
    longitude = _number(raw.get("GPSLongitude"))
    has_gps = bool(
        latitude is not None
        and longitude is not None
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    )
    if not has_gps:
        latitude = None
        longitude = None

    source_path = str(raw.get("SourceFile", ""))
    screenshot_state, screenshot_reason = classify_screenshot(raw, source_path)
    capture_raw, capture_normalized, capture_source, timezone_source = select_capture_time(raw, media_kind)
    content_identifier = raw.get("ContentIdentifier") or raw.get("MediaGroupUUID")

    return {
        "status": status,
        "detected_file_type": file_type,
        "mime_type": mime_type,
        "media_kind": media_kind,
        "make": raw.get("Make"),
        "model": raw.get("Model"),
        "software": raw.get("Software"),
        "capture_time_raw": capture_raw,
        "capture_time_normalized": capture_normalized,
        "capture_time_source": capture_source,
        "timezone_source": timezone_source,
        "offset_time_original": raw.get("OffsetTimeOriginal"),
        "latitude": latitude,
        "longitude": longitude,
        "altitude": _number(raw.get("GPSAltitude")),
        "has_gps": has_gps,
        "screenshot_state": screenshot_state,
        "screenshot_reason": screenshot_reason,
        "image_width": raw.get("ImageWidth") if isinstance(raw.get("ImageWidth"), int) else None,
        "image_height": raw.get("ImageHeight") if isinstance(raw.get("ImageHeight"), int) else None,
        "duration_seconds": _number(raw.get("Duration")),
        "content_identifier": str(content_identifier) if content_identifier else None,
        "error": error,
        "raw": raw,
    }
