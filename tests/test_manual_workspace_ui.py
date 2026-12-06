from pathlib import Path
import unittest


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STATIC_ROOT = PROJECT_ROOT / "cphotos_gps" / "static"


class ManualWorkspaceUITests(unittest.TestCase):
    def test_map_does_not_capture_vertical_wheel_scrolling(self) -> None:
        script = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")

        self.assertNotIn('element.addEventListener("wheel"', script)
        self.assertNotIn("updateManualInspectorDocked", script)
        self.assertNotIn("scrollManualInspectorTo", script)

    def test_inspector_has_a_clear_three_step_flow_without_nested_scroll(self) -> None:
        markup = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        styles = (STATIC_ROOT / "app.css").read_text(encoding="utf-8")

        self.assertIn('id="map-inspector-body"', markup)
        self.assertIn('id="current-photo-step-title"', markup)
        self.assertIn('id="destination-step-title"', markup)
        self.assertIn('class="step-number">3</span>', markup)
        self.assertNotIn('id="jump-to-preview"', markup)
        self.assertIn(".map-inspector.docked .map-inspector-body{padding:0;overflow:visible}", styles)

    def test_gallery_uses_progressive_dom_chunks_and_event_delegation(self) -> None:
        markup = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        script = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")
        styles = (STATIC_ROOT / "app.css").read_text(encoding="utf-8")

        self.assertIn('id="manual-gallery"', markup)
        self.assertIn("manualRenderChunk: 120", script)
        self.assertIn("function appendManualGalleryChunk()", script)
        self.assertIn('$("#manual-gallery").addEventListener("click"', script)
        self.assertIn("content-visibility:auto", styles)

    def test_all_drafts_have_one_primary_schedule_action(self) -> None:
        markup = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        script = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="schedule-all-manual"', markup)
        self.assertIn('"/api/manual/batches/schedule-all"', script)
        self.assertIn('confirmation: "QUEUE_ALL_MANUAL_GPS_BATCHES"', script)

    def test_current_photo_and_pending_destination_are_separate_states(self) -> None:
        markup = (STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        script = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="manual-destination"', markup)
        self.assertIn('id="manual-destination-label"', markup)
        self.assertIn('id="clear-manual-location"', markup)
        self.assertIn("Selecting a photo is preview-only", script)
        self.assertIn("location_label: state.manualLocation.label", script)
        self.assertIn("location_detail: state.manualLocation.detail", script)
        self.assertIn('addressdetails: "1", namedetails: "1"', script)
        self.assertIn('locationLabel: addressResultLabel(item, query)', script)
        self.assertNotIn('id="open-google-maps"', markup)
        self.assertNotIn("updateGoogleMapsLink", script)
        self.assertNotIn("maps.google.com", script)
        self.assertNotIn("if (!state.manualLocation?.pinned)", script)

    def test_every_draft_confirmation_names_destination_and_coordinates(self) -> None:
        script = (STATIC_ROOT / "app.js").read_text(encoding="utf-8")

        self.assertIn('確認把「${location.label}」套用到${target}', script)
        self.assertIn("location.latitude.toFixed(6)", script)
        self.assertIn("location.longitude.toFixed(6)", script)


if __name__ == "__main__":
    unittest.main()
