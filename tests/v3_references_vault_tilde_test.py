"""Ensure beyin_v3_references.check expands ~ in the vault path."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_references as references  # noqa: E402


class ReferencesVaultTildeTest(unittest.TestCase):
    def test_check_expands_tilde_in_vault_path(self):
        with tempfile.TemporaryDirectory(prefix='v3-ref-tilde-') as tmp:
            home = Path(tmp) / 'home'
            vault = home / 'kasa-Şule'
            vault.mkdir(parents=True)
            (vault / 'AGENTS.md').write_text('Bak [[Silinmis Not]].\n', encoding='utf-8')
            env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
            with mock.patch.dict(os.environ, env, clear=False):
                result = references.check('~/kasa-Şule')
            self.assertEqual(result['checked_files'], 1)
            self.assertEqual(result['dead_count'], 1)
            self.assertEqual(result['dead'][0]['target'], 'Silinmis Not')


if __name__ == '__main__':
    unittest.main()
