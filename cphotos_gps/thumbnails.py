from __future__ import annotations

import os
import stat
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Sequence

try:
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - package installs Pillow in production
    Image = None
    ImageOps = None

from .db import InventoryDatabase


THUMBNAIL_CACHE_VERSIONS = {"tile": 3, "grid": 2, "detail": 2}
# Helper tools must not flash a console window from the windowed Windows app.
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class SourceOffline(FileNotFoundError):
    pass


@dataclass(frozen=True)
class ThumbnailResult:
    body: bytes
    content_type: str
    etag: str
    cache_hit: bool


class ThumbnailService:
    """Generate only requested previews and keep them off the read-only NAS."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        exiftool_path: str | Sequence[str] | None = None,
        cache_root: str | Path | None = None,
        max_workers: int = 2,
    ) -> None:
        self.database_path = Path(database_path).expanduser().resolve()
        # resolve_exiftool() returns a command such as ("perl", ".../exiftool").
        if isinstance(exiftool_path, (tuple, list)):
            self.exiftool_command: tuple[str, ...] | None = tuple(exiftool_path) or None
        else:
            found = exiftool_path or shutil.which("exiftool")
            self.exiftool_command = (found,) if found else None
        self.exiftool_path = self.exiftool_command[-1] if self.exiftool_command else None
        self.cache_root = (
            Path(cache_root).expanduser().resolve()
            if cache_root
            else self.database_path.parent / "thumbnail-cache"
        )
        self.cache_root.mkdir(parents=True, exist_ok=True)
        self.sips_path = shutil.which("sips")
        self.ffmpeg_path = self._find_tool("ffmpeg")
        self.qlmanage_path = shutil.which("qlmanage") or (
            "/usr/bin/qlmanage" if Path("/usr/bin/qlmanage").is_file() else None
        )
        self._workers = threading.BoundedSemaphore(max_workers)
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def get(self, media_id: int, variant: str = "grid") -> ThumbnailResult:
        if variant not in {"tile", "grid", "detail"}:
            raise ValueError("Unknown thumbnail variant")
        with InventoryDatabase(self.database_path, read_only=True) as database:
            media = database.media_file(media_id)
        try:
            source = self._safe_source(media)
        except OSError as error:
            reason = 'offline' if isinstance(error, SourceOffline) else 'missing' if isinstance(error, FileNotFoundError) else 'unreadable'
            return ThumbnailResult(
                self._placeholder(reason), 'image/svg+xml; charset=utf-8',
                f'"{reason}-{media_id}"', False,
            )
        cache_key = f'{media_id}-{media["mtime_ns"]}-{variant}-v{THUMBNAIL_CACHE_VERSIONS[variant]}'
        etag = f'"{cache_key}"'
        cache = self.cache_root / f'{cache_key}.jpg'
        if cache.is_file():
            return ThumbnailResult(cache.read_bytes(), "image/jpeg", etag, True)

        lock = self._item_lock(cache.name)
        with lock:
            if cache.is_file():
                return ThumbnailResult(cache.read_bytes(), "image/jpeg", etag, True)
            with self._workers:
                generated = self._generate(source, str(media.get("media_kind") or ""), variant)
            if generated:
                temporary = cache.with_suffix(".tmp")
                temporary.write_bytes(generated)
                temporary.replace(cache)
                return ThumbnailResult(generated, "image/jpeg", etag, False)
        return ThumbnailResult(
            self._placeholder(str(media.get("media_kind") or "")),
            "image/svg+xml; charset=utf-8",
            etag,
            False,
        )

    @staticmethod
    def _find_tool(name: str) -> str | None:
        """Find a helper next to the frozen app, on PATH, then in the Homebrew folders.

        A packaged app launched from Finder or the Start menu has a minimal PATH.
        """
        folders = []
        if getattr(sys, "frozen", False):
            # A Windows user can drop ffmpeg.exe next to "CPhotos GPS.exe".
            folders.append(Path(sys.executable).parent)
        for folder in folders:
            found = shutil.which(name, path=str(folder))
            if found:
                return found
        found = shutil.which(name)
        if found:
            return found
        for folder in ("/opt/homebrew/bin", "/usr/local/bin"):
            candidate = Path(folder) / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def _item_lock(self, key: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    @staticmethod
    def _safe_source(media: dict[str, object]) -> Path:
        root = Path(str(media["root_path"])).expanduser().resolve()
        try:
            if not stat.S_ISDIR(root.stat().st_mode):
                raise SourceOffline(root)
        except FileNotFoundError as error:
            raise SourceOffline(root) from error
        source = (root / str(media["relative_path"])).resolve()
        if source != root and root not in source.parents:
            raise ValueError("Media path escaped its configured root")
        if not stat.S_ISREG(source.stat().st_mode):
            raise FileNotFoundError(source)
        return source

    def _generate(self, source: Path, media_kind: str, variant: str) -> bytes | None:
        if media_kind == "image":
            if variant == "tile":
                embedded = self._embedded_preview(source)
                if embedded:
                    bounded = self._with_pillow_bytes(embedded, 360, quality=78)
                    if bounded:
                        return bounded
            maximum = {"tile": 360, "grid": 960, "detail": 1600}[variant]
            rendered = self._with_sips(source, maximum)
            if rendered:
                return rendered
            rendered = self._with_pillow(source, maximum)
            if rendered:
                return rendered
            # Linux installations without a native decoder can still show the
            # camera's embedded JPEG instead of a placeholder.
            if variant != "tile":
                return self._embedded_preview(source)
            return None
        if media_kind == "video":
            maximum = {"tile": 360, "grid": 720, "detail": 1280}[variant]
            # Quick Look uses the system decoder and reads only what it needs, so it
            # finishes in well under a second on a NAS where ffmpeg can wait minutes.
            rendered = self._with_qlmanage(source, maximum)
            if rendered:
                return rendered
            return self._with_ffmpeg(source, maximum)
        return None

    def _embedded_preview(self, source: Path) -> bytes | None:
        if not self.exiftool_command:
            return None
        for tag in ("-PreviewImage", "-ThumbnailImage"):
            try:
                result = subprocess.run(
                    [*self.exiftool_command, "-b", tag, str(source)],
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=12,
                    creationflags=NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                return None
            if result.returncode == 0 and result.stdout.startswith(b"\xff\xd8"):
                return result.stdout
        return None

    def _with_sips(self, source: Path, maximum: int) -> bytes | None:
        if not self.sips_path:
            return None
        descriptor, temporary_name = tempfile.mkstemp(
            prefix="cphotos-thumb-", suffix=".jpg", dir=self.cache_root
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            result = subprocess.run(
                [
                    self.sips_path,
                    "-s",
                    "format",
                    "jpeg",
                    "-s",
                    "formatOptions",
                    "82",
                    "-Z",
                    str(maximum),
                    str(source),
                    "--out",
                    str(temporary),
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            if result.returncode == 0 and temporary.stat().st_size > 0:
                return temporary.read_bytes()
        except (OSError, subprocess.TimeoutExpired):
            return None
        finally:
            temporary.unlink(missing_ok=True)
        return None

    @staticmethod
    def _with_pillow(source: Path, maximum: int) -> bytes | None:
        if Image is None or ImageOps is None:
            return None
        try:
            with Image.open(source) as opened:
                # Let the JPEG decoder scale down while reading; a 50 MP photo then
                # decodes at a fraction of the memory and time. Other formats ignore it.
                opened.draft("RGB", (maximum, maximum))
                image = ImageOps.exif_transpose(opened)
                image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
                if image.mode in {"RGBA", "LA"}:
                    background = Image.new("RGB", image.size, "white")
                    background.paste(image, mask=image.getchannel("A"))
                    image = background
                elif image.mode != "RGB":
                    image = image.convert("RGB")
                output = BytesIO()
                image.save(output, format="JPEG", quality=82)
                return output.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    @staticmethod
    def _with_pillow_bytes(source: bytes, maximum: int, *, quality: int) -> bytes | None:
        if Image is None or ImageOps is None:
            return None
        try:
            with Image.open(BytesIO(source)) as opened:
                opened.draft("RGB", (maximum, maximum))
                image = ImageOps.exif_transpose(opened)
                image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
                if image.mode in {"RGBA", "LA"}:
                    background = Image.new("RGB", image.size, "white")
                    background.paste(image, mask=image.getchannel("A"))
                    image = background
                elif image.mode != "RGB":
                    image = image.convert("RGB")
                output = BytesIO()
                image.save(output, format="JPEG", quality=quality, optimize=True)
                return output.getvalue()
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    def _with_ffmpeg(self, source: Path, maximum: int) -> bytes | None:
        if not self.ffmpeg_path:
            return None
        descriptor, temporary_name = tempfile.mkstemp(
            prefix="cphotos-video-", suffix=".jpg", dir=self.cache_root
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            result = subprocess.run(
                [
                    self.ffmpeg_path,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-ss",
                    "0.5",
                    "-i",
                    str(source),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale='min({maximum},iw)':-2",
                    "-q:v",
                    "5",
                    "-y",
                    str(temporary),
                ],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
                creationflags=NO_WINDOW,
            )
            if result.returncode == 0 and temporary.stat().st_size > 0:
                return temporary.read_bytes()
        except (OSError, subprocess.TimeoutExpired):
            return None
        finally:
            temporary.unlink(missing_ok=True)
        return None

    def _with_qlmanage(self, source: Path, maximum: int) -> bytes | None:
        if not self.qlmanage_path:
            return None
        folder = Path(tempfile.mkdtemp(prefix="cphotos-ql-", dir=self.cache_root))
        try:
            result = subprocess.run(
                [self.qlmanage_path, "-t", "-s", str(maximum), "-o", str(folder), str(source)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            if result.returncode != 0:
                return None
            produced = next(folder.glob("*.png"), None)
            if produced is None or produced.stat().st_size == 0:
                return None
            return self._with_pillow_bytes(produced.read_bytes(), maximum, quality=82)
        except (OSError, subprocess.TimeoutExpired):
            return None
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _placeholder(media_kind: str) -> bytes:
        label = {'video':'VIDEO', 'missing':'找不到照片，請更新此來源索引',
                 'offline':'來源未連接，請先連接資料夾',
                 'unreadable':'無法讀取照片，請檢查連線與權限'}.get(media_kind, 'PREVIEW')
        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="720" height="480" viewBox="0 0 720 480">
<rect width="720" height="480" fill="#e2e8f0"/><path d="M230 325l80-94 55 60 43-45 82 79H230Z" fill="#94a3b8"/><circle cx="430" cy="175" r="34" fill="#cbd5e1"/><text x="360" y="390" text-anchor="middle" font-family="sans-serif" font-size="24" fill="#475569">{label}</text></svg>"""
        return svg.encode("utf-8")
