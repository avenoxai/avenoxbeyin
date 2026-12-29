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

    def test_refuse_unscanned_copy_honors_pending_update_journal_without_last_update(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            'unscanned_journal_cli', Path(__file__).resolve().parents[1] / 'scripts/beyin_v3.py'
        )
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        # Interrupted first install: only update-journal.json exists, no last-update.json or memory.sqlite3.
        (self.state / 'update-journal.json').write_text(
            json.dumps({'vault': str(self.vault_a), 'operations': []}), encoding='utf-8'
        )
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            cli.refuse_unscanned_copy(self.state, self.vault_b)
        result, code = cli.main(
            ['--vault', str(self.vault_b), '--state', str(self.state), 'init'],
            return_result=True,
        )
        self.assertEqual(code, 1)
        self.assertEqual(result['message'], 'runtime belongs to another vault')
        self.assertIn('beyin.py recover', result.get('hint', ''))
        self.assertFalse((self.state / 'memory.sqlite3').exists())
        # Negative controls: the journal's own vault and an unbound state are allowed.
        cli.refuse_unscanned_copy(self.state, self.vault_a)
        (self.state / 'update-journal.json').unlink()
        cli.refuse_unscanned_copy(self.state, self.vault_b)


if __name__ == '__main__':
    unittest.main()
