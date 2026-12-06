from __future__ import annotations

import unittest

from cphotos_gps.server import attach_remote_manual_status


class RemoteWriterStatusTests(unittest.TestCase):
    def test_attaches_matching_remote_batch_without_changing_local_state(self) -> None:
        payload: dict[str, object] = {
            "items": [
                {"id": 4, "state": "transferred", "remote_batch_id": 17},
                {"id": 5, "state": "draft", "remote_batch_id": None},
            ]
        }
        remote: dict[str, object] = {
            "items": [
                {
                    "id": 17,
                    "state": "running",
                    "planned_count": 100,
                    "processed_count": 42,
                    "verified_count": 42,
                }
            ],
            "write_enabled": True,
            "queue_blocker": None,
        }

        result = attach_remote_manual_status(payload, remote)

        items = result["items"]
        self.assertIsInstance(items, list)
        self.assertEqual(items[0]["state"], "transferred")
        self.assertEqual(items[0]["remote_batch"]["state"], "running")
        self.assertNotIn("remote_batch", items[1])
        self.assertEqual(result["writer_status"]["state"], "connected")
        self.assertTrue(result["writer_status"]["write_enabled"])

    def test_rejects_invalid_remote_batch_list(self) -> None:
        with self.assertRaisesRegex(ValueError, "批次清單"):
            attach_remote_manual_status({"items": []}, {"items": "invalid"})


if __name__ == "__main__":
    unittest.main()
