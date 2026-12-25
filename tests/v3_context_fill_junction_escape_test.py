"""Regression tests for NTFS junction/symlink escape in beyin_v3_context_fill."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_context_fill as cf  # noqa: E402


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


class ContextFillJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-cf-junc-')
        self.base = Path(self._tmp.name)
        self.state = self.base / 'state'
        self.state.mkdir()
        self.outside = self.base / 'outside'
        self.outside.mkdir()
        self.link = self.state / cf.CONTEXT_FILL_DIR
        _make_dir_link(self.link, self.outside)

    def tearDown(self):
        _remove_dir_link(self.link)
        self._tmp.cleanup()

    def test_cleanup_old_states_does_not_unlink_external_expired_json(self):
        victim = self.outside / ('a' * 24 + '.json')
        victim.write_text('{"tokens": 100}', encoding='utf-8')
        old_time = time.time() - cf.STATE_TTL_SECONDS - 3600
        os.utime(victim, (old_time, old_time))

        cf._cleanup_old_states(self.state)

        self.assertTrue(
            victim.exists(),
            '_cleanup_old_states deleted expired external file through NTFS junction',
        )

    def test_cleanup_old_states_does_not_prune_external_count_overflow(self):
        now = time.time()
        created = []
        for idx in range(cf.MAX_STATE_FILES + 5):
            path = self.outside / f'{idx:024x}.json'
            path.write_text('{"tokens": 1}', encoding='utf-8')
            os.utime(path, (now - idx, now - idx))
            created.append(path)

        cf._cleanup_old_states(self.state)

        remaining = [p for p in created if p.exists()]
        self.assertEqual(
            len(remaining),
            len(created),
            '_cleanup_old_states pruned external files through NTFS junction',
        )

    def test_normal_cleanup_still_removes_expired_state(self):
        normal_state = self.base / 'normal-state'
        folder = normal_state / cf.CONTEXT_FILL_DIR
        folder.mkdir(parents=True)
        expired = folder / ('b' * 24 + '.json')
        expired.write_text('{"tokens": 10}', encoding='utf-8')
        old_time = time.time() - cf.STATE_TTL_SECONDS - 60
        os.utime(expired, (old_time, old_time))
        fresh = folder / ('c' * 24 + '.json')
        fresh.write_text('{"tokens": 20}', encoding='utf-8')

        cf._cleanup_old_states(normal_state)

        self.assertFalse(expired.exists())
        self.assertTrue(fresh.exists())


if __name__ == '__main__':
    unittest.main()
