"""Regression tests for NTFS junction/symlink escape in beyin_v3_hook.drain_queue."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hook as hook  # noqa: E402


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


class HookQueueJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-hookq-junc-')
        self.base = Path(self._tmp.name)
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.state = self.base / 'state'
        self.state.mkdir()
        self.outside_q = self.base / 'outside_q'
        self.outside_q.mkdir()
        self.outside_done = self.base / 'outside_done'
        self.outside_done.mkdir()
        self.links = []

    def tearDown(self):
        for link in self.links:
            _remove_dir_link(link)
        self._tmp.cleanup()

    def _link(self, name, target):
        link = self.state / name
        _make_dir_link(link, target)
        self.links.append(link)
        return link

    def test_drain_queue_refuses_hook_queue_junction(self):
        bad = self.outside_q / 'user-data.json'
        bad.write_text('{not valid json', encoding='utf-8')
        valid = self.outside_q / 'evt.json'
        valid.write_text(json.dumps({
            'event': 'SessionStart', 'harness': 'claude', 'session': 's1', 'at': 1700000000,
        }), encoding='utf-8')
        self._link('hook-queue', self.outside_q)
        self._link('hook-done', self.outside_done)

        with self.assertRaises((OSError, ValueError)):
            hook.drain_queue(self.vault, self.state)

        self.assertTrue(bad.exists(), 'drain_queue renamed external file through hook-queue junction')
        self.assertTrue(valid.exists(), 'drain_queue moved external file through hook-queue junction')
        self.assertEqual(
            sorted(p.name for p in self.outside_q.iterdir()),
            ['evt.json', 'user-data.json'],
        )
        self.assertEqual(list(self.outside_done.iterdir()), [])

    def test_drain_queue_refuses_hook_done_junction(self):
        queue = self.state / 'hook-queue'
        queue.mkdir()
        valid = queue / 'evt.json'
        valid.write_text(json.dumps({
            'event': 'SessionStart', 'harness': 'claude', 'session': 's2', 'at': 1700000001,
        }), encoding='utf-8')
        self._link('hook-done', self.outside_done)

        with self.assertRaises((OSError, ValueError)):
            hook.drain_queue(self.vault, self.state)

        self.assertTrue(valid.exists(), 'queued event should remain when hook-done is a junction')
        self.assertEqual(list(self.outside_done.iterdir()), [])

    def test_drain_queue_normal_dirs_still_work(self):
        queue = self.state / 'hook-queue'
        queue.mkdir()
        (queue / 'evt.json').write_text(json.dumps({
            'event': 'SessionStart', 'harness': 'claude', 'session': 's3', 'at': 1700000002,
        }), encoding='utf-8')

        result = hook.drain_queue(self.vault, self.state)

        self.assertEqual(result['processed'], 1)
        self.assertEqual(result['pending'], 0)
        self.assertTrue((self.state / 'hook-done' / 'evt.json').is_file())


if __name__ == '__main__':
    unittest.main()
