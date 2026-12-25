"""Regression tests for HTTP framing and duplicate header guards in beyin_v3_web.py."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_web as web  # noqa: E402


class _FakeCore:
    def __init__(self, vault: Path, state: Path):
        self.vault = vault
        self.state = state
        self.started_version = "test"

    def version(self):
        return "test"

    def runtime_changed(self):
        return False

    def sync(self):
        return {"durum": "succeeded", "dizinlenen": 0, "uyari": 0, "cakisma": 0}

    def doctor(self):
        return {"durum": "observed_metadata"}


def _send_raw(port: int, payload: bytes) -> tuple[int, str]:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(payload)
        chunks = []
        while True:
            try:
                data = sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
    raw = b"".join(chunks).decode("latin-1", "replace")
    status_line = raw.split("\r\n", 1)[0]
    code = int(status_line.split(" ")[1])
    return code, raw


class WebRequestSmugglingHeadersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="beyin-web-smuggle-")
        self.root = Path(self.tmp.name)
        self.vault = self.root / "vault"
        self.state = self.root / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.core = _FakeCore(self.vault, self.state)
        self.server = web.WebServer(0, self.core, read_only=False, token="tok-secret-123456")
        self.port = self.server.port
        self.cookie = self.server.new_session()
        self.csrf = self.server.sessions[self.cookie]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _base_post_headers(self) -> str:
        return (
            f"POST /api/etkinlik HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Origin: http://127.0.0.1:{self.port}\r\n"
            f"Cookie: beyin_web_{self.port}={self.cookie}\r\n"
            f"Connection: close\r\n"
        )

    def test_duplicate_content_length_rejected(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Content-Length: 2\r\n"
            + "Content-Length: 10\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_identical_duplicate_content_length_rejected(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Content-Length: 2\r\n"
            + "Content-Length: 2\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_empty_first_transfer_encoding_rejected(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Transfer-Encoding:\r\n"
            + "Transfer-Encoding: chunked\r\n"
            + "Content-Length: 2\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_non_ascii_content_length_rejected(self):
        # Arabic-Indic digit ٢ passes str.isdecimal() in Python but is not valid HTTP Content-Length.
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Content-Length: \u0662\r\n\r\n{}"
        ).encode("utf-8")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_duplicate_authorization_bearer_rejected(self):
        raw = (
            f"GET /api/durum HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Authorization: Bearer {self.server.token}\r\n"
            f"Authorization: Bearer wrong\r\n"
            f"Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 401)

    def test_duplicate_csrf_header_rejected(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "X-Beyin-CSRF: bogus\r\n"
            + "Content-Length: 2\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 403)

    def test_duplicate_content_type_rejected(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + "Content-Type: text/plain\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Content-Length: 2\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 415)

    def test_valid_post_still_succeeds(self):
        raw = (
            self._base_post_headers()
            + "Content-Type: application/json\r\n"
            + f"X-Beyin-CSRF: {self.csrf}\r\n"
            + "Content-Length: 2\r\n\r\n{}"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 200)


if __name__ == "__main__":
    unittest.main()
