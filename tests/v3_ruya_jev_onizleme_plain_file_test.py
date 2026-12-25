"""extras/ruya/jev_onele.py must refuse non-plain preview/result files (symlinks, FIFOs, dirs)."""
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / 'extras' / 'ruya'
SINCE = '2026-01-01T00:00+00:00'
KEY = 'ts-test-key-not-real'


class Stub:
    def __init__(self, test):
        self.hits = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                stub.hits.append(raw.decode('utf-8', 'replace'))
                body = json.dumps({'answers': {'kalici': {'noul': 0.5}}}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}'


class RuyaJevOnizlemePlainFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='avx-ruya-plain-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.projects = self.base / 'projects'
        self.ruya = self.base / 'kasa-ornek' / 'Ruya'
        proj = self.projects / '-home-user-kasa-ornek'
        proj.mkdir(parents=True)
        rows = [
            {'type': 'user', 'timestamp': '2026-12-20T10:00:00Z', 'message': {'content': 'Not alma kurali'}},
            {'type': 'assistant', 'timestamp': '2026-12-20T10:00:30Z',
             'message': {'content': [{'type': 'text', 'text': 'Tamam.'}]}},
        ]
        (proj / 'aaaaaaaa1111.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')

    def _run(self, script, *args, **extra_env):
        env = inherited_env(**extra_env)
        env['NO_PROXY'] = '*'
        return subprocess.run(
            [sys.executable, '-I', str(PACK / script), *args],
            capture_output=True, text=True, encoding='utf-8', env=env, timeout=30,
        )

    def _make_summary(self):
        res = self._run('ozet.py', '--proje=-home-user-kasa-ornek', '--ruya', str(self.ruya),
                        '--projects-dir', str(self.projects), '--since', SINCE)
        self.assertEqual(res.returncode, 0, res.stderr)
        info = json.loads(res.stdout)
        folder = Path(info['yol']).parent
        self.addCleanup(lambda: folder.exists() and shutil.rmtree(folder))
        return info, folder

    def test_gonder_refuses_directory_or_non_plain_preview(self):
        info, folder = self._make_summary()
        preview = folder / 'jev-onizleme.jsonl'
        target = self.base / 'outside-preview.jsonl'
        target.write_text(json.dumps({
            'oturum': 'aaaaaaaa', 'ts': '2026-12-20T10:00',
            'metin': 'EXTERNAL_CANARY_TEXT', 'onceki': '',
        }) + '\n', encoding='utf-8')
        try:
            os.symlink(target, preview)
        except (OSError, NotImplementedError):
            if os.name == 'nt':
                res = subprocess.run(['cmd', '/c', 'mklink', '/J', str(preview), str(self.base)],
                                     capture_output=True, text=True)
                if res.returncode != 0:
                    self.skipTest('OS cannot create symlink or junction')
                self.addCleanup(lambda: subprocess.run(['cmd', '/c', 'rmdir', str(preview)], capture_output=True))
            else:
                self.skipTest('OS cannot create symlink')
        stub = Stub(self)
        res = self._run('jev_onele.py', '--gonder', info['yol'],
                        TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL=stub.url)
        self.assertNotEqual(res.returncode, 0, res.stdout)
        self.assertIn('düz bir dosya değil', res.stderr)
        self.assertEqual(stub.hits, [])

    def test_gonder_refuses_non_plain_result_path_on_resend(self):
        info, folder = self._make_summary()
        res_prev = self._run('jev_onele.py', '--onizle', info['yol'])
        self.assertEqual(res_prev.returncode, 0, res_prev.stderr)
        hedef = folder / 'jev-sonuc.jsonl'
        hedef.mkdir()
        stub = Stub(self)
        res = self._run('jev_onele.py', '--gonder', info['yol'], '--yeniden',
                        TYPESAFE_API_KEY=KEY, TYPESAFE_BASE_URL=stub.url)
        self.assertNotEqual(res.returncode, 0, res.stdout)
        self.assertIn('düz bir dosya değil', res.stderr)
        self.assertEqual(stub.hits, [])


if __name__ == '__main__':
    unittest.main()
