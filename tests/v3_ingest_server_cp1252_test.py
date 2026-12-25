"""Regression test: ingest_server.run_server() must not fail under cp1252 stdout."""
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_ingest_server as ingest_server


class _FakeServer:
    class RequestHandlerClass:
        token = None

    def serve_forever(self):
        raise KeyboardInterrupt()

    def server_close(self):
        pass


class IngestServerCp1252Test(unittest.TestCase):
    def test_run_server_survives_cp1252_stdout(self):
        with tempfile.TemporaryDirectory(prefix="avx-ing-") as tmp:
            vault = Path(tmp) / "kasa-Şule"
            vault.mkdir(parents=True)
            raw = io.BytesIO()
            stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
            with patch.object(ingest_server, "create_server", return_value=_FakeServer()), \
                 patch.object(sys, "stdout", stream):
                ingest_server.run_server(vault, host="127.0.0.1", port=0)
            stream.flush()
            output = raw.getvalue().decode("cp1252")
            self.assertIn("Ingest", output)
            self.assertIn("127.0.0.1", output)


if __name__ == "__main__":
    unittest.main()
