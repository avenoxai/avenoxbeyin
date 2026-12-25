import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_devices as devices

GIT = shutil.which('git')


def _git_env(base):
    home = base / 'home'
    appdata = base / 'appdata'
    home.mkdir(parents=True, exist_ok=True)
    appdata.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.update({
        'HOME': str(home),
        'USERPROFILE': str(home),
        'APPDATA': str(appdata),
        'GIT_AUTHOR_NAME': 'user',
        'GIT_AUTHOR_EMAIL': 'user@example.invalid',
        'GIT_COMMITTER_NAME': 'user',
        'GIT_COMMITTER_EMAIL': 'user@example.invalid',
    })
    return env


def _git(folder, env, *args, check=True):
    return subprocess.run(
        [GIT, '-C', str(folder), '-c', 'core.quotePath=false', *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
        check=check,
    )


@unittest.skipUnless(GIT, 'git is required')
class DevicesCherryPickRevertHeadTest(unittest.TestCase):
    def _make_repo(self, base):
        remote = base / 'remote.git'
        vault = base / 'kasa-a'
        state = base / 'state-a'
        env = _git_env(base)
        _git(base, env, 'init', '--bare', str(remote))
        _git(base, env, 'clone', str(remote), str(vault))
        note = vault / 'notes' / 'Şule.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('base\n', encoding='utf-8')
        _git(vault, env, 'add', '-A')
        _git(vault, env, 'commit', '-m', 'init')
        _git(vault, env, 'push', '-u', 'origin', 'HEAD:main')
        branch = _git(vault, env, 'symbolic-ref', '--short', 'HEAD').stdout.strip()
        if branch != 'main':
            _git(vault, env, 'checkout', '-B', 'main')
            _git(vault, env, 'branch', '--set-upstream-to=origin/main')
        devices.apply(vault, state, {'level': 'computers'})
        return vault, state, env, note

    def test_staged_revert_in_progress_is_detected_as_conflict(self):
        with tempfile.TemporaryDirectory(prefix='avx-swarm-revert-head-') as tmp:
            vault, state, env, note = self._make_repo(Path(tmp))
            note.write_text('second\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'second')
            second_sha = _git(vault, env, 'rev-parse', 'HEAD').stdout.strip()

            note.write_text('third\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'third')

            reverted = _git(vault, env, 'revert', '--no-edit', second_sha, check=False)
            self.assertNotEqual(reverted.returncode, 0)
            self.assertTrue((vault / '.git' / 'REVERT_HEAD').exists())

            # Stage the resolved content without running `git revert --continue`.
            note.write_text('resolved\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')

            self.assertTrue(devices._in_progress_conflict(vault))
            self.assertTrue(devices.detect(vault, state)['computers']['in_progress_conflict'])
            result = devices.sync_once(vault, state)
            self.assertEqual(result['status'], 'conflict')
            self.assertEqual(result['phase'], 'preflight')
            self.assertIn('git revert', ' '.join(result['recovery_steps']))

            _git(vault, env, 'revert', '--abort')

    def test_staged_cherry_pick_in_progress_is_detected_as_conflict(self):
        with tempfile.TemporaryDirectory(prefix='avx-swarm-cherry-pick-head-') as tmp:
            vault, state, env, note = self._make_repo(Path(tmp))
            _git(vault, env, 'checkout', '-b', 'side')
            note.write_text('side edit\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'side edit')
            side_sha = _git(vault, env, 'rev-parse', 'HEAD').stdout.strip()

            _git(vault, env, 'checkout', 'main')
            note.write_text('main edit\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'main edit')

            picked = _git(vault, env, 'cherry-pick', side_sha, check=False)
            self.assertNotEqual(picked.returncode, 0)
            self.assertTrue((vault / '.git' / 'CHERRY_PICK_HEAD').exists())

            # Stage the resolved content without running `git cherry-pick --continue`.
            note.write_text('resolved\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')

            self.assertTrue(devices._in_progress_conflict(vault))
            self.assertTrue(devices.detect(vault, state)['computers']['in_progress_conflict'])
            result = devices.sync_once(vault, state)
            self.assertEqual(result['status'], 'conflict')
            self.assertEqual(result['phase'], 'preflight')
            self.assertIn('git cherry-pick', ' '.join(result['recovery_steps']))

            _git(vault, env, 'cherry-pick', '--abort')


if __name__ == '__main__':
    unittest.main()
