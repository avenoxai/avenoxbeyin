"""extras/kullanim-paneli/panel.py: saat Unicode crash, contended ingest zamani, cift Content-Length ve negatif --days."""
import contextlib
import http.client
import io
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'kullanim-paneli'
sys.path.insert(0, str(PACK))

import panel  # noqa: E402


class PanelQueryAndIngestGuardsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='panel-guards-')
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.projects = Path(tmp.name) / 'projects'
        self.projects.mkdir(parents=True, exist_ok=True)
        self.core = panel.PanelCore(self.state, projects_dir=self.projects)

    def test_unicode_digit_hour_does_not_crash_usage_or_jev_summary(self):
        for bad_hour in ('²', '١', '٣', '24', '-1', 'abc'):
            with self.subTest(hour=bad_hour):
                u = self.core.usage_summary({'saat': [bad_hour]})
                self.assertIsNone(u['suzgec']['saat'])
                j = self.core.jev_summary({'saat': [bad_hour]})
                self.assertIsNone(j['suzgec']['saat'])
        self.assertEqual(self.core.usage_summary({'saat': ['9']})['suzgec']['saat'], 9)
        self.assertEqual(self.core.jev_summary({'saat': ['23']})['suzgec']['saat'], 23)

    def test_contended_ingest_does_not_advance_last_ingest_timestamp(self):
        calls = []

        def fake_ingest(state, projects_dir=None):
            calls.append(len(calls))
            if len(calls) == 1:
                return {'durum': 'zaten_calisiyor'}
            return {'durum': 'tamam', 'taranan': 0, 'guncellenen': 0}

        with mock.patch.object(panel.usage, 'ingest', side_effect=fake_ingest):
            self.core.usage_summary({})
            self.assertEqual(self.core._last_ingest, 0.0)
            self.core.usage_summary({})
            self.assertGreater(self.core._last_ingest, 0.0)
        self.assertEqual(len(calls), 2)

    def test_ozet_rejects_negative_days(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                panel.main(['ozet', '--state', str(self.state), '--days', '-5'])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn('--days', err.getvalue())

    def test_duplicate_content_length_headers_are_rejected(self):
        server = panel.PanelServer(0, self.core)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            import socket
            with socket.create_connection(('127.0.0.1', server.port), timeout=5) as sock:
                raw = (
                    f'POST /api/ac HTTP/1.1\r\n'
                    f'Host: 127.0.0.1:{server.port}\r\n'
                    f'Authorization: Bearer {server.token}\r\n'
                    f'Content-Type: application/json\r\n'
                    f'Content-Length: 2\r\n'
                    f'Content-Length: 20\r\n'
                    f'Connection: close\r\n'
                    f'\r\n{{}}'
                ).encode('ascii')
                sock.sendall(raw)
                resp = sock.recv(4096).decode('utf-8', 'replace')
            self.assertTrue(resp.startswith('HTTP/1.1 400 '), msg=resp)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    unittest.main()
