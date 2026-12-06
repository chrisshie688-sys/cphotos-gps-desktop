"""HTTPS trust that remains available outside the Python build machine."""
import ssl
import urllib.request

import certifi


def https_context():
    context = ssl.create_default_context()
    # Preserve OS trust, and also include Mozilla roots inside portable builds.
    context.load_verify_locations(cafile=certifi.where())
    return context


def https_urlopen(request, *, timeout):
    return urllib.request.urlopen(request, timeout=timeout, context=https_context())
