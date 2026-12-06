from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, reset_tzpath

from cphotos_gps.workbench.geocode_usage import GeocodeUsage


class GeocodeUsageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'usage.sqlite3'
        self.now = datetime.fromisoformat('2026-09-30T23:59:59-07:00')
        self.usage = GeocodeUsage(self.path, clock=lambda:self.now)

    def test_persistence_and_pacific_month_boundary(self):
        self.usage.set_limit(2)
        self.usage.reserve()
        reopened = GeocodeUsage(self.path, clock=lambda:self.now)
        self.assertEqual(reopened.snapshot()['used'], 1)
        self.assertEqual(reopened.snapshot()['limit'], 2)
        self.assertEqual(reopened.snapshot()['period'], '2026-09')
        self.now = datetime.fromisoformat('2026-10-01T15:00:00+08:00')
        self.assertEqual(reopened.snapshot()['used'], 0)
        self.assertEqual(reopened.snapshot()['period'], '2026-10')
        self.assertEqual(reopened.snapshot()['limit'], 2)
        self.usage.reserve()
        self.now = datetime.fromisoformat('2026-09-30T23:59:59-07:00')
        self.assertEqual(reopened.snapshot()['used'], 1)

    def test_dst_and_year_rollover(self):
        for stamp, expected in [
            ('2026-11-02T00:00:00-08:00', '2026-12-01T00:00:00-08:00'),
            ('2026-12-31T23:59:59-08:00', '2027-01-01T00:00:00-08:00'),
            ('2026-03-01T00:00:00-08:00', '2026-04-01T00:00:00-07:00'),
        ]:
            self.now = datetime.fromisoformat(stamp)
            self.assertEqual(self.usage.snapshot()['resets_at'], expected)

    def test_atomic_parallel_reservations(self):
        self.usage.set_limit(7)
        def reserve(_):
            try:self.usage.reserve();return True
            except ValueError:return False
        with ThreadPoolExecutor(max_workers=12) as pool:
            self.assertEqual(sum(pool.map(reserve, range(30))), 7)
        result = self.usage.snapshot()
        self.assertEqual(result['used'], 7)
        self.assertEqual(result['remaining'], 0)
        self.assertTrue(result['blocked'])
        self.assertTrue(result['warning'])

    def test_limits_validate_and_lowering_never_resets_usage(self):
        for value in [0, -1, 10001, 1.5, True, '5', None]:
            with self.assertRaises(ValueError):self.usage.set_limit(value)
        self.usage.reserve();self.usage.reserve()
        result = self.usage.set_limit(1)
        self.assertEqual(result['used'], 2)
        self.assertTrue(result['blocked'])
        self.assertEqual(result['remaining'], 0)
        self.usage.set_limit(3)
        self.usage.reserve()
        self.assertEqual(self.usage.snapshot()['used'], 3)

    def test_timezone_available_without_os_timezone_database(self):
        try:
            reset_tzpath(())
            zone = ZoneInfo.no_cache('America/Los_Angeles')
            self.assertEqual(datetime(2026, 7, 1, tzinfo=zone).utcoffset().total_seconds(), -7*3600)
        finally:
            reset_tzpath()


if __name__ == '__main__':unittest.main()
