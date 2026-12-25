"""Claude Code uses PreCompact output as instructions for the summary, so the hooks print nothing there."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import install, isolated_env

ROOT = Path(__file__).resolve().parents[1]


class PreCompactOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-precompact-')
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        cls.vault, cls.state, cls.project = root / 'vault', root / 'state', root / 'projects'
        cls.vault.mkdir()
        cls.project.mkdir()
        cls.env = dict(isolated_env(root / 'home'), BEYIN_V3_NO_SPAWN='1')
        cls.env.pop('BEYIN_V3_SKIP', None)
        install(cls.vault, cls.state, cls.env).check_returncode()

    def run_hook(self, script, harness, cwd, *options, session='synthetic-compact', **env):
        payload = {'hook_event_name': 'PreCompact', 'session_id': session, 'cwd': str(cwd), 'trigger': 'manual'}
        done = subprocess.run([sys.executable, str(self.vault / '.claude/scripts' / script), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', harness, *options],
                              input=json.dumps(payload).encode(), capture_output=True, cwd=cwd, env=dict(self.env, **env),
                              timeout=60)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        return done.stdout.decode().strip()

    def test_claude_gets_no_text_and_codex_still_gets_json(self):
        bridge = ('--project-root', str(self.project))
        for env in ({}, {'BEYIN_V3_SKIP': '1'}):
            for harness, expected in (('claude', ''), ('codex', '{}')):
                with self.subTest(harness=harness, env=env):
                    self.assertEqual(self.run_hook('beyin_v3_hook.py', harness, self.vault, **env), expected)
                    self.assertEqual(self.run_hook('beyin_v3_bridge.py', harness, self.project, *bridge, **env), expected)

    def test_the_event_is_still_recorded(self):
        before = len(list((self.state / 'hook-queue').glob('*.json')))
        self.run_hook('beyin_v3_hook.py', 'claude', self.vault, session='synthetic-recorded')
        self.assertGreater(len(list((self.state / 'hook-queue').glob('*.json'))), before)


if __name__ == '__main__':
    unittest.main()
