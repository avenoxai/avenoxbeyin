"""installed_vault preserves the last-update owner when v3-install.json cannot be read."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_managed as managed  # noqa: E402


class ManagedInstalledVaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.state = root / 'state'
        self.state.mkdir()
        self.vault_a = root / 'vault-a'
        self.vault_b = root / 'vault-b'
        self.vault_a.mkdir()
        self.vault_b.mkdir()

    def write_owner(self, vault):
        (self.state / 'last-update.json').write_text(
            json.dumps({'vault': str(vault)}), encoding='utf-8'
        )

    def test_preserves_owner_when_v3_install_json_missing_corrupt_or_nondict(self):
        self.write_owner(self.vault_a)
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))
        for raw in ('{bad', '[]', '"text"'):
            with self.subTest(raw=raw):
                (self.state / 'v3-install.json').write_text(raw, encoding='utf-8')
                self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))

    def test_preserves_owner_and_reads_repointed_command_with_utf8_bom(self):
        self.write_owner(self.vault_a)
        install_file = self.state / 'v3-install.json'
        install_file.write_text(json.dumps({'commands': []}), encoding='utf-8-sig')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_a))

        repointed = managed.hook_commands(['python3', 'hook.py', '--vault', str(self.vault_b)])[0]
        install_file.write_text(json.dumps({'commands': [repointed]}), encoding='utf-8-sig')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_b))

    def test_preserved_behavior_without_owner_or_plain_utf8_repoint(self):
        self.assertIsNone(managed.installed_vault(self.state, self.vault_b))
        (self.state / 'last-update.json').write_text('{broken', encoding='utf-8')
        self.assertIsNone(managed.installed_vault(self.state, self.vault_b))

        self.write_owner(self.vault_a)
        repointed = managed.hook_commands(['python3', 'hook.py', '--vault', str(self.vault_b)])[0]
        (self.state / 'v3-install.json').write_text(json.dumps({'commands': [repointed]}), encoding='utf-8')
        self.assertEqual(managed.installed_vault(self.state, self.vault_b), str(self.vault_b))

    def test_windows_encoded_command_unescapes_typographic_single_quotes(self):
        vault_quote = self.vault_a.parent / 'O\u2019Connor'
        vault_quote.mkdir()
        self.write_owner(self.vault_a)
        _, win_cmd = managed.hook_commands(
            ['python.exe', str(vault_quote / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(vault_quote)]
        )
        (self.state / 'v3-install.json').write_text(json.dumps({'commands': [win_cmd]}), encoding='utf-8')
        self.assertEqual(managed.installed_vault(self.state, vault_quote), str(vault_quote))


if __name__ == '__main__':
    unittest.main()
