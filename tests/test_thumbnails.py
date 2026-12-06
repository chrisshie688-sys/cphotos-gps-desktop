from __future__ import annotations

import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageOps

from cphotos_gps.db import InventoryDatabase, InventoryRecord
from cphotos_gps.thumbnails import ThumbnailService


class ThumbnailTests(unittest.TestCase):
    def test_grid_thumbnail_is_generated_only_once_and_cached_locally(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root_path = base / "photos"
            root_path.mkdir()
            source = root_path / "a.jpg"
            source.write_bytes(b"not-a-real-jpeg")
            database_path = base / "index.sqlite3"
            with InventoryDatabase(database_path) as database:
                root = database.add_root("camera", root_path, "camera")
                run, generation = database.start_scan(root)
                database.upsert_inventory_batch(
                    root,
                    generation,
                    [InventoryRecord("a.jpg", source.stat().st_size, 123, ".jpg", "supported")],
                )
                database.update_metadata(
                    root,
                    "a.jpg",
                    {
                        "status": "indexed",
                        "media_kind": "image",
                        "screenshot_state": "no",
                        "raw": {},
                    },
                )
                database.finish_scan(run, root, generation)
                media_id = int(database.connection.execute("SELECT id FROM media_index").fetchone()[0])

            service = ThumbnailService(
                database_path,
                exiftool_path="/fake/exiftool",
                cache_root=base / "cache",
            )
            jpeg = b"\xff\xd8preview\xff\xd9"
            with patch.object(service, "_with_sips", return_value=jpeg) as sips, patch.object(
                service, "_with_pillow", return_value=None
            ) as pillow:
                first = service.get(media_id, "grid")
                second = service.get(media_id, "grid")
            self.assertEqual(first.body, jpeg)
            self.assertFalse(first.cache_hit)
            self.assertTrue(second.cache_hit)
            sips.assert_called_once_with(source.resolve(), 960)
            pillow.assert_not_called()
            self.assertEqual(len(list((base / "cache").glob("*.jpg"))), 1)

            source.unlink()
            unavailable = service.get(media_id, "grid")
            self.assertEqual(unavailable.content_type, 'image/svg+xml; charset=utf-8')
            self.assertIn('找不到照片'.encode(), unavailable.body)

    def test_source_path_cannot_escape_configured_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            root.mkdir()
            outside = base / "outside.jpg"
            outside.write_bytes(b"x")
            with self.assertRaises(ValueError):
                ThumbnailService._safe_source(
                    {"root_path": str(root), "relative_path": "../outside.jpg"}
                )

    def test_tile_variant_limits_gallery_thumbnail_to_360_pixels(self) -> None:
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_embedded_preview", return_value=None), patch.object(
            service,
            "_with_sips",
            return_value=b"jpeg",
        ) as sips, patch.object(service, "_with_pillow", return_value=None) as pillow:
            result = service._generate(Path("photo.jpg"), "image", "tile")
        self.assertEqual(result, b"jpeg")
        sips.assert_called_once_with(Path("photo.jpg"), 360)
        pillow.assert_not_called()

    def test_embedded_tile_preview_is_resized_before_cache_and_transfer(self) -> None:
        source = BytesIO()
        Image.new("RGB", (1200, 600), "#336699").save(source, format="JPEG")
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_embedded_preview", return_value=source.getvalue()), patch.object(
            service, "_with_sips", return_value=None
        ) as sips:
            result = service._generate(Path("photo.jpg"), "image", "tile")
        self.assertIsNotNone(result)
        with Image.open(BytesIO(result or b"")) as thumbnail:
            self.assertEqual(thumbnail.size, (360, 180))
        sips.assert_not_called()

    def test_grid_uses_pillow_when_sips_is_unavailable(self) -> None:
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_with_sips", return_value=None) as sips, patch.object(
            service, "_with_pillow", return_value=b"linux-jpeg"
        ) as pillow, patch.object(service, "_embedded_preview", return_value=None) as embedded:
            result = service._generate(Path("photo.jpg"), "image", "grid")
        self.assertEqual(result, b"linux-jpeg")
        sips.assert_called_once_with(Path("photo.jpg"), 960)
        pillow.assert_called_once_with(Path("photo.jpg"), 960)
        embedded.assert_not_called()

    def test_grid_falls_back_to_embedded_preview(self) -> None:
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_with_sips", return_value=None), patch.object(
            service, "_with_pillow", return_value=None
        ), patch.object(service, "_embedded_preview", return_value=b"embedded") as embedded:
            result = service._generate(Path("photo.jpg"), "image", "grid")
        self.assertEqual(result, b"embedded")
        embedded.assert_called_once_with(Path("photo.jpg"))

    def test_video_prefers_quick_look_frame(self) -> None:
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_with_ffmpeg", return_value=b"ffmpeg") as ffmpeg, patch.object(
            service, "_with_qlmanage", return_value=b"frame"
        ) as quick_look:
            result = service._generate(Path("clip.mov"), "video", "tile")
        self.assertEqual(result, b"frame")
        quick_look.assert_called_once_with(Path("clip.mov"), 360)
        ffmpeg.assert_not_called()

    def test_video_falls_back_to_ffmpeg_when_quick_look_is_unavailable(self) -> None:
        service = object.__new__(ThumbnailService)
        with patch.object(service, "_with_ffmpeg", return_value=b"ffmpeg") as ffmpeg, patch.object(
            service, "_with_qlmanage", return_value=None
        ) as quick_look:
            result = service._generate(Path("clip.mp4"), "video", "detail")
        self.assertEqual(result, b"ffmpeg")
        quick_look.assert_called_once_with(Path("clip.mp4"), 1280)
        ffmpeg.assert_called_once_with(Path("clip.mp4"), 1280)

    def test_find_tool_checks_homebrew_when_path_is_minimal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            fake = Path(temporary) / "ffmpeg"
            fake.write_text("#!/bin/sh\n")
            fake.chmod(0o755)
            with patch("cphotos_gps.thumbnails.shutil.which", return_value=None), patch(
                "cphotos_gps.thumbnails.Path", wraps=Path
            ) as path_class:
                path_class.side_effect = lambda value: Path(temporary) if value == "/opt/homebrew/bin" else Path(value)
                self.assertEqual(ThumbnailService._find_tool("ffmpeg"), str(fake))
            with patch("cphotos_gps.thumbnails.shutil.which", return_value="/usr/bin/ffmpeg"):
                self.assertEqual(ThumbnailService._find_tool("ffmpeg"), "/usr/bin/ffmpeg")

    def test_pillow_generates_bounded_jpeg_for_linux(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "large.png"
            Image.new("RGB", (1200, 600), "#336699").save(source)
            generated = ThumbnailService._with_pillow(source, 960)
        self.assertIsNotNone(generated)
        with Image.open(BytesIO(generated or b"")) as thumbnail:
            self.assertEqual(thumbnail.format, "JPEG")
            self.assertEqual(thumbnail.size, (960, 480))

    def test_large_jpeg_is_scaled_while_decoding(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "large.jpg"
            Image.new("RGB", (4000, 3000), "#336699").save(source, quality=70)
            decoded = []
            original = ImageOps.exif_transpose

            def transpose(image):
                decoded.append(image.size)
                return original(image)

            with patch("cphotos_gps.thumbnails.ImageOps.exif_transpose", transpose):
                generated = ThumbnailService._with_pillow(source, 360)
        # The decoder reads 1/8 scale (500 x 375) instead of all 12 megapixels.
        self.assertEqual(decoded, [(500, 375)])
        with Image.open(BytesIO(generated or b"")) as thumbnail:
            self.assertEqual(thumbnail.size, (360, 270))

    def test_embedded_preview_runs_the_resolved_exiftool_command(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "index.sqlite3"
            InventoryDatabase(database).close()
            service = ThumbnailService(database, exiftool_path=("perl", "/bundle/exiftool"),
                                       cache_root=Path(temporary) / "cache")
            completed = type("Completed", (), {"returncode": 0, "stdout": b"\xff\xd8jpeg"})()
            with patch("cphotos_gps.thumbnails.subprocess.run", return_value=completed) as run:
                self.assertEqual(service._embedded_preview(Path("photo.heic")), b"\xff\xd8jpeg")
        self.assertEqual(run.call_args.args[0][:2], ["perl", "/bundle/exiftool"])
        self.assertEqual(service.exiftool_path, "/bundle/exiftool")

    def test_workbench_thumbnails_use_the_bundled_exiftool(self) -> None:
        from cphotos_gps.workbench import server
        with patch.object(server, "resolve_exiftool", return_value=("C:/App/_internal/exiftool/exiftool.exe",)):
            self.assertEqual(server.thumbnail_exiftool(None), ("C:/App/_internal/exiftool/exiftool.exe",))
        with patch.object(server, "resolve_exiftool", side_effect=FileNotFoundError):
            self.assertIsNone(server.thumbnail_exiftool(None))

    def test_find_tool_checks_next_to_the_frozen_app_first(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            app = Path(temporary) / "CPhotos GPS"
            app.mkdir()
            # On Windows, shutil.which only finds a file whose name ends in a PATHEXT suffix.
            fake = app / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            fake.write_text("#!/bin/sh\n")
            fake.chmod(0o755)
            with patch("cphotos_gps.thumbnails.sys.frozen", True, create=True), patch(
                "cphotos_gps.thumbnails.sys.executable", str(app / "CPhotos GPS")
            ):
                self.assertEqual(Path(ThumbnailService._find_tool("ffmpeg")), fake)

    def test_ffmpeg_runs_without_a_console_window(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            service = object.__new__(ThumbnailService)
            service.ffmpeg_path = "ffmpeg"
            service.cache_root = Path(temporary)
            completed = type("Completed", (), {"returncode": 1})()
            with patch("cphotos_gps.thumbnails.subprocess.run", return_value=completed) as run, patch(
                "cphotos_gps.thumbnails.NO_WINDOW", 0x08000000
            ):
                self.assertIsNone(service._with_ffmpeg(Path("clip.mp4"), 360))
        self.assertEqual(run.call_args.kwargs["creationflags"], 0x08000000)


if __name__ == "__main__":
    unittest.main()
