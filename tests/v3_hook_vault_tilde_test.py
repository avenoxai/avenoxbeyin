"""Expand ~ before checking state boundaries and looking up the receipt gate."""
import json
from pathlib import Path
import tempfile
import unittest

from v3_hook_test import HOOK
from v3_package_helpers import isolated_env, run_python


class HookVaultTildeTest(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = isolated_env(self.cwd / 'home')
        self.vault = self.cwd / 'home/kasa-user'
        self.vault.mkdir()

    def hook(self, state, client, event, *flags):
        args = ['--vault', '~/kasa-user', '--state', state, '--harness', client, '--event', event, *flags]
        done = run_python(HOOK, args, self.cwd, self.env, {'session_id': 'test-session-1'})
        self.assertFalse((self.cwd / '~').exists())
        return done

    def test_state_inside_tilde_vault_is_refused(self):
        (self.vault / 'state').mkdir()
        done = self.hook('~/kasa-user/state', 'claude', 'SessionStart')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(b'Runtime state must be outside vault', done.stderr)

    def test_hermes_receipt_gate_expands_tilde_vault(self):
        (self.vault.parent / 'state-user').mkdir()
        (self.vault / '.beyin-preferences.json').write_bytes(b'{"receipt_gate":true}')
        done = self.hook('~/state-user', 'hermes', 'Stop', '--hermes-receipt-gate')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(json.loads(done.stdout)['receipt_gate'])


if __name__ == '__main__':
    unittest.main()
