"""Regression tests for egress header smuggling and duplicate Content-Encoding/Length in beyin_v3_yakala.py."""
from __future__ import annotations

from email.message import Message
from pathlib import Path
import socket
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala  # noqa: E402


class _FakeResponse:
    def __init__(self, headers: list[tuple[str, str]], body: bytes = b"ok", status: int = 200):
        self.status = status
        self.headers = Message()
        for k, v in headers:
            self.headers.add_header(k, v)
        self._body = body
        self._sent = False

    def getheader(self, name: str, default=None):
        return self.headers.get(name, default)

    def read1(self, n: int):
        if self._sent:
            return b""
        self._sent = True
        return self._body[:n]

    def close(self):
        pass


class _FakeConn:
    def __init__(self, response: _FakeResponse):
        self._response = response

    def request(self, *args, **kwargs):
        pass

    def getresponse(self):
        return self._response

    def close(self):
        pass


class YakalaEgressDupHeadersTest(unittest.TestCase):
    def test_egress_guard_rejects_bare_lf_in_header(self):
        guard = yakala._EgressGuard()
        try:
            head = (
                "GET http://example.com/ HTTP/1.1\r\n"
                "Host: example.com\r\n"
                "X-Test: ok\nX-Injected: bad"
            )
            with mock.patch.object(yakala, "_public_connection") as connect_mock:
                with self.assertRaises(ValueError):
                    guard._open(head)
                connect_mock.assert_not_called()
        finally:
            guard.close()

    def test_egress_guard_rejects_duplicate_content_length(self):
        guard = yakala._EgressGuard()
        try:
            head = (
                "GET http://example.com/ HTTP/1.1\r\n"
                "Host: example.com\r\n"
                "Content-Length: 0\r\n"
                "Content-Length: 10"
            )
            with mock.patch.object(yakala, "_public_connection") as connect_mock:
                with self.assertRaises(ValueError):
                    guard._open(head)
                connect_mock.assert_not_called()
        finally:
            guard.close()

    def test_agent_public_get_rejects_duplicate_content_encoding_gzip(self):
        resp = _FakeResponse([
            ("Content-Type", "text/plain"),
            ("Content-Encoding", "identity"),
            ("Content-Encoding", "gzip"),
            ("Content-Length", "2"),
        ])
        with (
            mock.patch.object(
                yakala,
                "_agent_public_addresses_until",
                return_value=(yakala.urlparse("https://example.com/"), [(socket.AF_INET, "93.184.216.34", 443)]),
            ),
            mock.patch("http.client.HTTPConnection.connect", return_value=None),
            mock.patch("http.client.HTTPConnection.request", return_value=None),
            mock.patch("http.client.HTTPConnection.getresponse", return_value=resp),
            mock.patch("http.client.HTTPConnection.close", return_value=None),
        ):
            with self.assertRaises(ValueError):
                yakala._agent_public_get("https://example.com/")

    def test_agent_public_get_rejects_duplicate_content_length(self):
        resp = _FakeResponse([
            ("Content-Type", "text/plain"),
            ("Content-Length", "2"),
            ("Content-Length", "99999999"),
        ])
        with (
            mock.patch.object(
                yakala,
                "_agent_public_addresses_until",
                return_value=(yakala.urlparse("https://example.com/"), [(socket.AF_INET, "93.184.216.34", 443)]),
            ),
            mock.patch("http.client.HTTPConnection.connect", return_value=None),
            mock.patch("http.client.HTTPConnection.request", return_value=None),
            mock.patch("http.client.HTTPConnection.getresponse", return_value=resp),
            mock.patch("http.client.HTTPConnection.close", return_value=None),
        ):
            with self.assertRaises(ValueError):
                yakala._agent_public_get("https://example.com/")

    def test_agent_public_get_rejects_non_ascii_content_length(self):
        resp = _FakeResponse([
            ("Content-Type", "text/plain"),
            ("Content-Length", "\u0662"),
        ])
        with (
            mock.patch.object(
                yakala,
                "_agent_public_addresses_until",
                return_value=(yakala.urlparse("https://example.com/"), [(socket.AF_INET, "93.184.216.34", 443)]),
            ),
            mock.patch("http.client.HTTPConnection.connect", return_value=None),
            mock.patch("http.client.HTTPConnection.request", return_value=None),
            mock.patch("http.client.HTTPConnection.getresponse", return_value=resp),
            mock.patch("http.client.HTTPConnection.close", return_value=None),
        ):
            with self.assertRaises(ValueError):
                yakala._agent_public_get("https://example.com/")

    def test_agent_music_http_rejects_duplicate_content_encoding_gzip(self):
        resp = _FakeResponse([
            ("Content-Type", "application/json"),
            ("Content-Encoding", "identity"),
            ("Content-Encoding", "gzip"),
            ("Content-Length", "2"),
        ])
        with (
            mock.patch.object(yakala, "_agent_music_connect", return_value=mock.MagicMock()),
            mock.patch("http.client.HTTPConnection", return_value=_FakeConn(resp)),
        ):
            with self.assertRaises(ValueError):
                yakala._agent_music_http(
                    "https://api.audd.io/",
                    deadline=yakala.time.monotonic() + 10,
                    limit=1024,
                    body=b"{}",
                    content_type="application/json",
                )

    def test_agent_music_http_rejects_duplicate_content_length(self):
        resp = _FakeResponse([
            ("Content-Type", "application/json"),
            ("Content-Length", "2"),
            ("Content-Length", "99999999"),
        ])
        with (
            mock.patch.object(yakala, "_agent_music_connect", return_value=mock.MagicMock()),
            mock.patch("http.client.HTTPConnection", return_value=_FakeConn(resp)),
        ):
            with self.assertRaises(ValueError):
                yakala._agent_music_http(
                    "https://api.audd.io/",
                    deadline=yakala.time.monotonic() + 10,
                    limit=1024,
                    body=b"{}",
                    content_type="application/json",
                )


if __name__ == "__main__":
    unittest.main()
