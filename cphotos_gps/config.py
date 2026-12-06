from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RootConfig:
    label: str
    path: Path
    role_hint: str = "mixed"


@dataclass(frozen=True)
class AppConfig:
    source_path: Path
    database_path: Path
    exiftool_path: str | None
    bind: str
    port: int
    inventory_batch_size: int
    metadata_batch_size: int
    enable_writes: bool
    writer_url: str | None
    roots: tuple[RootConfig, ...]

    @staticmethod
    def _resolve(base: Path, value: str) -> Path:
        path = Path(value).expanduser()
        return (base / path).resolve() if not path.is_absolute() else path.resolve()

    @classmethod
    def load(cls, source: str | Path) -> AppConfig:
        source_path = Path(source).expanduser().resolve()
        raw: dict[str, Any] = json.loads(source_path.read_text(encoding="utf-8"))
        base = source_path.parent
        roots = tuple(
            RootConfig(
                label=str(item["label"]),
                path=cls._resolve(base, str(item["path"])),
                role_hint=str(item.get("role_hint", "mixed")),
            )
            for item in raw.get("roots", [])
        )
        exiftool_value = raw.get("exiftool_path")
        exiftool_path = str(cls._resolve(base, str(exiftool_value))) if exiftool_value else None
        port = int(raw.get("port", 8765))
        if not 1 <= port <= 65_535:
            raise ValueError("port must be between 1 and 65535")
        writer_value = str(raw.get("writer_url") or "").strip().rstrip("/")
        if writer_value:
            writer_parts = urlsplit(writer_value)
            if writer_parts.scheme not in {"http", "https"} or not writer_parts.netloc:
                raise ValueError("writer_url must be an absolute HTTP(S) URL")
        return cls(
            source_path=source_path,
            database_path=cls._resolve(base, str(raw.get("database_path", "cphotos-gps.sqlite3"))),
            exiftool_path=exiftool_path,
            bind=str(raw.get("bind", "127.0.0.1")),
            port=port,
            inventory_batch_size=max(10, min(int(raw.get("inventory_batch_size", 250)), 1000)),
            metadata_batch_size=max(10, min(int(raw.get("metadata_batch_size", 100)), 500)),
            enable_writes=bool(raw.get("enable_writes", False)),
            writer_url=writer_value or None,
            roots=roots,
        )
