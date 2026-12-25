"""Regression tests for HTTP framing, duplicate headers, and loopback Host guard in beyin_v3_ingest_server.py."""
from __future__ import annotations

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

import beyin_v3_ingest_server as ingest  # noqa: E402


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


class IngestFramingHostGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="beyin-ingest-guard-")
        self.vault = Path(self.tmp.name) / "vault"
        self.vault.mkdir()
        self.server = ingest.create_server(self.vault, host="127.0.0.1", port=0, token=None)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.token = "tok-ingest-test-1234567890"
        self.auth_server = ingest.create_server(self.vault, host="127.0.0.1", port=0, token=self.token)
        self.auth_port = self.auth_server.server_address[1]
        self.auth_thread = threading.Thread(target=self.auth_server.serve_forever, daemon=True)
        self.auth_thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.auth_server.shutdown()
        self.auth_server.server_close()
        self.auth_thread.join(timeout=5)
        self.tmp.cleanup()

    def test_loopback_rejects_dns_rebinding_host_on_get(self):
        raw = (
            "GET /health HTTP/1.1\r\n"
            f"Host: evil.example:{self.port}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 403)

    def test_loopback_rejects_dns_rebinding_host_on_post(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: evil.example:{self.port}\r\n"
            "Content-Length: 5\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 403)

    def test_loopback_rejects_duplicate_host_headers(self):
        raw = (
            "GET /health HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            f"Host: evil.example:{self.port}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 403)

    def test_duplicate_sec_fetch_site_cross_site_rejected(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Sec-Fetch-Site: same-origin\r\n"
            "Sec-Fetch-Site: cross-site\r\n"
            "Content-Length: 5\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 403)

    def test_transfer_encoding_with_content_length_rejected(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Transfer-Encoding: chunked\r\n"
            "Content-Length: 0\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_duplicate_content_length_rejected(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Content-Length: 5\r\n"
            "Content-Length: 9\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 400)

    def test_python_underscore_and_plus_content_length_rejected(self):
        for bad_cl in ("+5", "1_0"):
            raw = (
                "POST /ingest HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.port}\r\n"
                f"Content-Length: {bad_cl}\r\n"
                "Connection: close\r\n\r\nhello"
            ).encode("ascii")
            code, _ = _send_raw(self.port, raw)
            self.assertEqual(code, 400, f"expected 400 for Content-Length: {bad_cl}")

    def test_duplicate_authorization_header_rejected(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.auth_port}\r\n"
            f"Authorization: Bearer {self.token}\r\n"
            "Authorization: Bearer wrong\r\n"
            "Content-Length: 5\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.auth_port, raw)
        self.assertEqual(code, 401)

    def test_valid_loopback_post_succeeds(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.port}\r\n"
            "Content-Length: 5\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.port, raw)
        self.assertEqual(code, 201)

    def test_valid_auth_post_succeeds(self):
        raw = (
            "POST /ingest HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.auth_port}\r\n"
            f"Authorization: Bearer {self.token}\r\n"
            "Content-Length: 5\r\n"
            "Connection: close\r\n\r\nhello"
        ).encode("ascii")
        code, _ = _send_raw(self.auth_port, raw)
        self.assertEqual(code, 201)


if __name__ == "__main__":
    unittest.main()
