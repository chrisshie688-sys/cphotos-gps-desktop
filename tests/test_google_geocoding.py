from __future__ import annotations

import io
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from cphotos_gps.workbench.geocode_usage import GeocodeUsage
import urllib.error

from cphotos_gps.workbench.geocoding import GoogleGeocoder


class Credentials:
    value = None

    def get_password(self, service, account):
        return self.value

    def set_password(self, service, account, value):
        self.value = value

    def delete_password(self, service, account):
        self.value = None


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class GoogleGeocodingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.usage = GeocodeUsage(Path(self.directory.name) / 'usage.sqlite3')

    @patch('cphotos_gps.workbench.geocoding.sys.platform', 'darwin')
    def test_startup_settings_never_read_keychain(self):
        class DeniedCredentials:
            def get_password(self, *_):
                raise AssertionError('Startup must not access Keychain')
        path = Path(self.directory.name) / 'google-key-state.json'
        geocoder = GoogleGeocoder(DeniedCredentials(), settings_path=path)
        self.assertTrue(geocoder.settings()['needs_reconnect'])
        self.assertFalse(geocoder.settings()['configured'])
        path.write_text(json.dumps({'configured': True}))
        self.assertTrue(geocoder.settings()['configured'])
        path.write_text('broken file')
        self.assertTrue(geocoder.settings()['needs_reconnect'])

    @patch('cphotos_gps.workbench.geocoding.sys.platform', 'win32')
    def test_windows_startup_reads_credential_manager_without_a_hint(self):
        credentials = Credentials()
        credentials.value = 'AIza' + 'x'*35
        path = Path(self.directory.name) / 'google-key-state.json'
        settings = GoogleGeocoder(credentials, settings_path=path).settings()
        self.assertEqual(settings, {'provider': 'google', 'configured': True, 'needs_reconnect': False})
        self.assertNotIn(credentials.value, path.read_text())
        # A saved hint still wins, so a removed key is not read again.
        class DeniedCredentials:
            def get_password(self, *_):
                raise AssertionError('A saved hint needs no credential read')
        path.write_text(json.dumps({'configured': False}))
        self.assertFalse(GoogleGeocoder(DeniedCredentials(), settings_path=path).settings()['configured'])

    @patch('cphotos_gps.workbench.geocoding.sys.platform', 'win32')
    def test_windows_startup_offers_reconnect_when_the_store_fails(self):
        class BrokenCredentials:
            def get_password(self, *_):
                raise OSError('Credential Manager unavailable')
        path = Path(self.directory.name) / 'google-key-state.json'
        settings = GoogleGeocoder(BrokenCredentials(), settings_path=path).settings()
        self.assertTrue(settings['needs_reconnect'])
        self.assertFalse(path.exists())

    def test_explicit_reconnect_remembers_only_configured_flag(self):
        credentials = Credentials()
        credentials.value = 'AIza' + 'x'*35
        path = Path(self.directory.name) / 'google-key-state.json'
        geocoder = GoogleGeocoder(credentials, settings_path=path)
        self.assertTrue(geocoder.reconnect()['configured'])
        self.assertNotIn(credentials.value, path.read_text())
        restarted = GoogleGeocoder(credentials, settings_path=path)
        self.assertTrue(restarted.settings()['configured'])
        geocoder.remove()
        self.assertFalse(restarted.settings()['configured'])

    def test_key_stays_in_credential_store_and_request_header(self):
        credentials = Credentials()
        calls = []
        def opener(request, timeout):
            calls.append((request, timeout))
            return Response(json.dumps({'results': [
                {'formattedAddress': '臺中市某路', 'location': {'latitude': 24.1, 'longitude': 120.6},
                 'granularity': 'PREMISE', 'placeId': 'test-place'}]}).encode())
        geocoder = GoogleGeocoder(credentials, opener, usage=self.usage)
        self.assertFalse(geocoder.configured())
        with self.assertRaisesRegex(ValueError, '尚未設定'):
            geocoder.search('某路')
        key = 'AIza' + 'x'*35
        self.assertNotIn(key, str(geocoder.save(key)))
        self.assertTrue(geocoder.configured())
        found = geocoder.search('臺中市某路')
        self.assertEqual(found['results'][0]['latitude'], 24.1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.usage.snapshot()['used'], 1)
        request, timeout = calls[0]
        self.assertEqual(request.get_header('X-goog-api-key'), key)
        self.assertIn('results.location', request.get_header('X-goog-fieldmask'))
        self.assertNotIn(key, request.full_url)
        self.assertEqual(timeout, 12)
        self.assertFalse(geocoder.remove()['configured'])
        geocoder.save(key)
        self.assertEqual(self.usage.snapshot()['used'], 1)

    def test_invalid_key_and_google_failure_do_not_fall_back_or_expose_key(self):
        credentials = Credentials()
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, 'Forbidden', {}, None)
        geocoder = GoogleGeocoder(credentials, opener, usage=self.usage)
        with self.assertRaisesRegex(ValueError, '有效'):
            geocoder.save('bad')
        key = 'AIza' + 'x'*35
        geocoder.save(key)
        with self.assertRaises(ValueError) as caught:
            geocoder.search('某路')
        self.assertIn('Google 拒絕', str(caught.exception))
        self.assertNotIn(key, str(caught.exception))
        self.assertEqual(self.usage.snapshot()['used'], 1)

    def test_budget_blocks_before_dispatch_and_bad_input_is_not_counted(self):
        calls = []
        credentials = Credentials()
        geocoder = GoogleGeocoder(credentials, lambda *a, **k: calls.append(1) or Response(b'{"results":[]}'), usage=self.usage)
        self.usage.set_limit(1)
        with self.assertRaises(ValueError):geocoder.search('no key')
        geocoder.save('AIza' + 'x' * 35)
        with self.assertRaises(ValueError):geocoder.search('')
        self.assertEqual(self.usage.snapshot()['used'], 0)
        geocoder.search('台北101')
        with self.assertRaisesRegex(ValueError, '已達本月'):geocoder.search('台北101')
        self.assertEqual(len(calls), 1)

    def test_timeout_and_failed_commit_cannot_bypass_budget(self):
        from unittest.mock import patch
        credentials = Credentials()
        geocoder = GoogleGeocoder(credentials, usage=self.usage)
        geocoder.save('AIza' + 'x' * 35)
        with patch.object(geocoder, 'opener', side_effect=TimeoutError):
            with self.assertRaisesRegex(ValueError, '無法連接'):geocoder.search('台北101')
        self.assertEqual(self.usage.snapshot()['used'], 1)
        with patch.object(self.usage, 'reserve', side_effect=OSError('disk full')), patch.object(geocoder, 'opener') as network:
            with self.assertRaises(OSError):geocoder.search('台北101')
            network.assert_not_called()


if __name__ == '__main__':
    unittest.main()
