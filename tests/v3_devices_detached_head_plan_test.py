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


def _git(folder, env, *args):
    return subprocess.run(
        [GIT, '-C', str(folder), '-c', 'core.quotePath=false', *args],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
        check=True,
    )


@unittest.skipUnless(GIT, 'git is required')
class DevicesDetachedHeadPlanTest(unittest.TestCase):
    def test_detached_head_does_not_suggest_set_upstream_to(self):
        with tempfile.TemporaryDirectory(prefix='avx-swarm-detached-head-') as tmp:
            base = Path(tmp)
            remote = base / 'remote.git'
            vault = base / 'kasa-a'
            state = base / 'state-a'
            env = _git_env(base)
            _git(base, env, 'init', '--bare', str(remote))
            _git(base, env, 'clone', str(remote), str(vault))
            note = vault / 'notes' / 'Şule.md'
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text('hello\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'init')
            _git(vault, env, 'push', '-u', 'origin', 'HEAD:main')
            _git(vault, env, 'checkout', '--detach', 'HEAD')

            detected = devices.detect(vault, state)
            self.assertIsNone(detected['computers']['branch'])
            needs = ' '.join(detected['levels']['computers']['needs']).lower()
            self.assertIn('detached', needs)
            self.assertNotIn('--set-upstream-to', needs)

            planned = devices.plan(vault, state, {'level': 'computers'})
            manual = ' '.join(planned['manual_steps']).lower()
            self.assertIn('detached', manual)
            self.assertNotIn('--set-upstream-to', manual)

    def test_a_stopped_rebase_does_not_suggest_another_branch(self):
        # A rebase that stopped on a conflict also detaches HEAD; the warning asks to finish it first.
        with tempfile.TemporaryDirectory(prefix='avx-swarm-stopped-rebase-') as tmp:
            base = Path(tmp)
            vault = base / 'kasa-a'
            env = _git_env(base)
            _git(base, env, 'init', str(vault))
            _git(vault, env, 'remote', 'add', 'origin', 'https://example.invalid/kasa.git')
            note = vault / 'not.md'
            note.write_text('ilk\n', encoding='utf-8')
            _git(vault, env, 'add', '-A')
            _git(vault, env, 'commit', '-m', 'init')
            _git(vault, env, 'branch', 'diger')
            note.write_text('burada\n', encoding='utf-8')
            _git(vault, env, 'commit', '-am', 'here')
            _git(vault, env, 'checkout', 'diger')
            note.write_text('orada\n', encoding='utf-8')
            _git(vault, env, 'commit', '-am', 'there')
            with self.assertRaises(subprocess.CalledProcessError):
                _git(vault, env, 'rebase', '-')

            planned = devices.plan(vault, base / 'state-a', {'level': 'computers'})
            self.assertNotIn('checkout', ' '.join(planned['manual_steps']).lower())
            self.assertIn('rebase', ' '.join(planned['warnings']).lower())
            self.assertEqual(devices.detect(vault, base / 'state-a')['levels']['computers']['needs'],
                             ['finish the merge or rebase that stopped (devices --sync-once says how)'])


if __name__ == '__main__':
    unittest.main()
