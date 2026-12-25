"""Regression tests for NTFS junction/symlink escape in beyin_v3_web state lifecycle."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_web as web  # noqa: E402


def _make_dir_link(link_path, target_path):
    if os.name == 'nt':
        res = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link_path), str(target_path)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f'mklink /J failed: {res.stderr or res.stdout}')
    else:
        os.symlink(target_path, link_path, target_is_directory=True)


def _remove_dir_link(link_path):
    if not os.path.lexists(link_path):
        return
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'rmdir', str(link_path)], capture_output=True, check=False)
    else:
        os.unlink(link_path)


class WebStateJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-web-junc-')
        self.base = Path(self._tmp.name)
        self.state = self.base / 'state'
        self.state.mkdir()
        self.outside = self.base / 'outside'
        self.outside.mkdir()
        self.link = self.state / 'web'
        _make_dir_link(self.link, self.outside)

    def tearDown(self):
        _remove_dir_link(self.link)
        self._tmp.cleanup()

    def test_clear_launch_files_does_not_unlink_outside_target(self):
        victim = self.outside / 'ac-0123456789abcdef.html'
        victim.write_text('outside-sentinel', encoding='utf-8')
        web.clear_launch_files(self.state)
        self.assertTrue(victim.exists(), 'clear_launch_files deleted external file through junction')
        self.assertEqual(victim.read_text(encoding='utf-8'), 'outside-sentinel')

    def test_write_launch_file_rejects_junction_dir(self):
        victim = self.outside / 'ac-fedcba9876543210.html'
        victim.write_text('keep-me', encoding='utf-8')
        with self.assertRaises((OSError, ValueError)):
            web.write_launch_file(self.state, 'http://127.0.0.1:12345/?t=secret-token')
        self.assertTrue(victim.exists(), 'write_launch_file deleted external file through junction')
        self.assertEqual(
            [p.name for p in self.outside.iterdir()],
            ['ac-fedcba9876543210.html'],
            'write_launch_file wrote into external directory through junction',
        )

    def test_write_running_rejects_junction_dir(self):
        server = SimpleNamespace(port=12345, token='tok-secret', read_only=True)
        with self.assertRaises((OSError, ValueError)):
            web.write_running(self.state, server)
        self.assertFalse(
            (self.outside / 'running.json').exists(),
            'write_running wrote running.json into external directory through junction',
        )

    def test_read_and_clear_running_ignore_junction_dir(self):
        external = self.outside / 'running.json'
        external.write_text('{"schema":1,"port":12345,"token":"ext-tok"}', encoding='utf-8')
        self.assertIsNone(web.read_running(self.state))
        web.clear_running(self.state)
        self.assertTrue(external.exists(), 'clear_running deleted external running.json through junction')

    def test_normal_state_dir_lifecycle_still_works(self):
        normal_state = self.base / 'normal-state'
        normal_state.mkdir()
        server = SimpleNamespace(port=23456, token='normal-tok', read_only=True)
        web.write_running(normal_state, server)
        data = web.read_running(normal_state)
        self.assertIsNotNone(data)
        self.assertEqual(data['port'], 23456)
        self.assertEqual(data['token'], 'normal-tok')
        uri = web.write_launch_file(normal_state, 'http://127.0.0.1:23456/?t=abc')
        self.assertTrue(uri.startswith('file:'))
        self.assertEqual(len(list((normal_state / 'web').glob('ac-*.html'))), 1)
        web.clear_launch_files(normal_state)
        self.assertEqual(list((normal_state / 'web').glob('ac-*.html')), [])
        web.clear_running(normal_state, token='normal-tok')
        self.assertIsNone(web.read_running(normal_state))


if __name__ == '__main__':
    unittest.main()
