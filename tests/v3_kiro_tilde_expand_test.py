"""Tests for tilde expansion and decoding safety in beyin_v3_kiro."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_kiro as kiro


class KiroTildeExpandTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-kiro-tilde-')
        self.home = Path(self._tmp.name)
        self.vault = self.home / 'kasa-Şule'
        self.state = self.home / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.env = mock.patch.dict(os.environ, {
            'HOME': str(self.home),
            'USERPROFILE': str(self.home),
            'APPDATA': str(self.home / 'appdata'),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_context_expands_tilde_vault_and_state_and_replaces_decode_errors(self):
        captured = {}

        def fake_run(command, **kwargs):
            captured['command'] = command
            captured['kwargs'] = kwargs
            out = json.dumps({'hookSpecificOutput': {'additionalContext': 'ok-Şule'}})
            return subprocess.CompletedProcess(command, 0, stdout=out, stderr='')

        with mock.patch.object(kiro.subprocess, 'run', side_effect=fake_run):
            result = kiro.context('~/kasa-Şule', '~/state', 'SessionStart', {'session_id': 's1'})

        self.assertEqual(result, 'ok-Şule')
        cmd = captured['command']
        vault_arg = cmd[cmd.index('--vault') + 1]
        state_arg = cmd[cmd.index('--state') + 1]
        self.assertEqual(Path(vault_arg), self.vault)
        self.assertEqual(Path(state_arg), self.state)
        self.assertEqual(captured['kwargs'].get('encoding'), 'utf-8')
        self.assertEqual(captured['kwargs'].get('errors'), 'replace')


if __name__ == '__main__':
    unittest.main()
