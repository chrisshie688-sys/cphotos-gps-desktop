import ssl
import unittest
from unittest.mock import patch

from cphotos_gps.workbench.network import https_context, https_urlopen


class HttpsTrustTests(unittest.TestCase):
    def test_roots_available_without_build_machine_certificate_store(self):
        # Model a relocated bundle with no usable OS/build-machine root path.
        context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(context.cert_store_stats()['x509_ca'],0)
        with patch('cphotos_gps.workbench.network.ssl.create_default_context',return_value=context):
            configured=https_context()
        self.assertGreater(configured.cert_store_stats()['x509_ca'],100)
        self.assertTrue(configured.check_hostname)
        self.assertEqual(configured.verify_mode,ssl.CERT_REQUIRED)

    def test_urlopen_keeps_certificate_validation_and_timeout(self):
        with patch('cphotos_gps.workbench.network.urllib.request.urlopen') as opener:
            https_urlopen('https://geocode.googleapis.com/',timeout=12)
        kwargs=opener.call_args.kwargs
        self.assertEqual(kwargs['timeout'],12)
        self.assertTrue(kwargs['context'].check_hostname)
        self.assertEqual(kwargs['context'].verify_mode,ssl.CERT_REQUIRED)
