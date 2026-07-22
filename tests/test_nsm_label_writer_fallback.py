from __future__ import annotations

import unittest
from unittest.mock import patch

from core.netbox.writer import _write_custom_object_via_http


class _DummyApi:
    def __init__(self, *, base_url: str, token: str, session: object | None = None) -> None:
        self.base_url = base_url
        self.token = token
        self.http_session = session


class TestNsmLabelWriterFallback(unittest.TestCase):
    def test_write_uses_underscore_endpoint_for_custom_object(self) -> None:
        api = _DummyApi(base_url="https://netbox.example", token="secret")

        with patch("core.netbox.writer.urllib.request.urlopen") as mocked_urlopen:
            mocked_urlopen.return_value.__enter__.return_value = object()
            _write_custom_object_via_http(api=api, slug="nsm_label", payload={"name": "demo"}, method="post")

        self.assertEqual(mocked_urlopen.call_count, 1)
        request = mocked_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://netbox.example/api/plugins/custom-objects/nsm_label/")
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.get_header("Authorization"), "Token secret")
        self.assertIn(("Content-type", "application/json"), request.header_items())
