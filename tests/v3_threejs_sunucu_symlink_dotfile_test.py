import http.client
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest


def _load_sunucu():
    path = Path(__file__).resolve().parent.parent / 'extras' / 'threejs-motoru' / 'arac' / 'sunucu.py'
    spec = importlib.util.spec_from_file_location('sunucu_under_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_dir_link(link_path: Path, target_path: Path) -> bool:
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True
    except OSError:
        if os.name == 'nt':
            res = subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(link_path), str(target_path)],
                capture_output=True, check=False,
            )
            return res.returncode == 0
    return False


class ThreejsSunucuSymlinkDotfileTest(unittest.TestCase):
    def setUp(self):
        self.sunucu = _load_sunucu()
        self.tmp = tempfile.TemporaryDirectory(prefix='threejs-dot-')
        self.root = Path(self.tmp.name) / 'scene'
        self.root.mkdir()
        (self.root / 'index.html').write_text('<h1>scene</h1>', encoding='utf-8')
        self.git_dir = self.root / '.git'
        self.git_dir.mkdir()
        (self.git_dir / 'config').write_text('secret=1\n', encoding='utf-8')
        (self.root / '.env').write_text('TOKEN=synthetic\n', encoding='utf-8')
        self.server = self.sunucu.sunucu_kur(self.root, port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _get(self, path):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', path, headers={'Host': f'127.0.0.1:{self.port}'})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, body
        finally:
            conn.close()

    def test_regular_file_served_and_direct_dotfile_blocked(self):
        status, body = self._get('/index.html')
        self.assertEqual(status, 200)
        self.assertIn(b'scene', body)
        self.assertEqual(self._get('/.env')[0], 404)
        self.assertEqual(self._get('/.git/config')[0], 404)

    def test_dir_link_to_dotdir_blocked(self):
        alias = self.root / 'assets'
        if not _make_dir_link(alias, self.git_dir):
            self.skipTest('Cannot create directory symlink or junction on this system')
        status, _ = self._get('/assets/config')
        self.assertEqual(status, 404)

    def test_file_symlink_to_dotfile_blocked(self):
        alias = self.root / 'public.txt'
        try:
            os.symlink(self.root / '.env', alias)
        except OSError:
            self.skipTest('Cannot create file symlink on this system')
        status, _ = self._get('/public.txt')
        self.assertEqual(status, 404)

    def test_cross_drive_or_outside_yol_uygun_false(self):
        handler = self.sunucu.Sessiz.__new__(self.sunucu.Sessiz)
        handler.directory = str(self.root.resolve())
        outside = Path(self.tmp.name) / 'outside.txt'
        outside.write_text('no', encoding='utf-8')
        self.assertFalse(handler._yol_uygun(str(outside)))
        if os.name == 'nt':
            self.assertFalse(handler._yol_uygun(r'Z:\other-drive\file.txt'))


if __name__ == '__main__':
    unittest.main()
