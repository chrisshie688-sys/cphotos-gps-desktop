from __future__ import annotations

import unittest

from cphotos_gps.media import classify_screenshot, normalize_exiftool_record


class MediaTests(unittest.TestCase):
    def test_metadata_screenshot_marker_wins(self) -> None:
        state, reason = classify_screenshot({"FileType": "PNG", "UserComment": "Screenshot"}, "/tmp/a.png")
        self.assertEqual((state, reason), ("yes", "metadata_marker"))

    def test_unmarked_png_requires_review(self) -> None:
        state, reason = classify_screenshot({"FileType": "PNG"}, "/tmp/a.png")
        self.assertEqual((state, reason), ("unknown", "unmarked_png"))

    def test_phone_video_is_valid_gps_anchor_candidate(self) -> None:
        metadata = normalize_exiftool_record(
            {
                "SourceFile": "/tmp/a.mov",
                "FileType": "MOV",
                "MIMEType": "video/quicktime",
                "Make": "Apple",
                "Model": "iPhone",
                "CreationDate": "2026:08:27 08:00:00+08:00",
                "GPSLatitude": 25.04,
                "GPSLongitude": 121.56,
            }
        )
        self.assertEqual(metadata["media_kind"], "video")
        self.assertTrue(metadata["has_gps"])
        self.assertEqual(metadata["capture_time_normalized"], "2026-08-27T08:00:00+08:00")


if __name__ == "__main__":
    unittest.main()
