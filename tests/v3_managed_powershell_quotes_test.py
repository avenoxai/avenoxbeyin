"""_command_words unescapes all five PowerShell single-quote delimiters doubled by hook_commands."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_managed as managed  # noqa: E402


class ManagedPowerShellQuotesTest(unittest.TestCase):
    def test_command_words_unescapes_all_five_powershell_quotes(self):
        for quote in "'‘’‚‛":
            with self.subTest(quote=quote):
                vault = f'C:/Users/Ali{quote}s Vault'
                script = f'{vault}/.claude/scripts/beyin_v3_hook.py'
                _, win_cmd = managed.hook_commands(['python.exe', script, '--vault', vault], guard=True)
                words = managed._command_words(win_cmd)
                self.assertIn(vault, words)
                self.assertIn(script, words)

    def test_installed_vault_and_beyin_handler_accept_typographic_quote_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            old_vault = root / 'Old Vault'
            new_vault = root / 'Ali’s Vault'
            for folder in (state, old_vault, new_vault):
                folder.mkdir()
            script = str(new_vault / '.claude/scripts/beyin_v3_hook.py')
            _, win_cmd = managed.hook_commands(['python.exe', script, '--vault', str(new_vault)], guard=True)
            (state / 'last-update.json').write_text(json.dumps({'vault': str(old_vault)}), encoding='utf-8')
            (state / 'v3-install.json').write_text(json.dumps({'commands': [win_cmd]}), encoding='utf-8')

            self.assertEqual(managed.installed_vault(state, new_vault), str(new_vault))
            self.assertTrue(managed._beyin_handler({'command': win_cmd}, set(), ()))


if __name__ == '__main__':
    unittest.main()
