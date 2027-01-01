"""Regression tests for indented/quoted/commented .codex/config.toml install, rollback, and uninstall."""
from pathlib import Path
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'scripts'))
import beyin_v3_managed as managed  # noqa: E402
import beyin_v3_update as updater  # noqa: E402
import install_v3 as installer  # noqa: E402


class CodexTomlInstallRollbackTest(unittest.TestCase):
    def test_indented_hooks_in_features_table_installs_and_uninstalls(self):
        original = '[features]\n  hooks = false\n  other = true\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            installer.install(vault, state)
            installed = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(installed), {'features': {'hooks': True, 'other': True}})
            self.assertIn('  hooks = true', installed)

            installer.install(vault, state, uninstall=True)
            self.assertEqual(cfg.read_text(encoding='utf-8'), original)

    def test_single_quoted_dotted_features_hooks_installs_and_rolls_back(self):
        original = "'features'.hooks = false\n'features'.other = true\n"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            installer.install(vault, state)
            self.assertEqual(tomllib.loads(cfg.read_text(encoding='utf-8')), {'features': {'hooks': True, 'other': True}})

            # Add an inline comment after install, then roll back: comment stays, hooks reverts.
            commented = cfg.read_text(encoding='utf-8').replace('features.hooks = true', 'features.hooks = true # codex note')
            cfg.write_text(commented, encoding='utf-8')
            result = updater.rollback(vault, state)
            self.assertEqual(result['status'], 'uninstalled')
            reverted = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(reverted), {'features': {'hooks': False, 'other': True}})
            self.assertIn('# codex note', reverted)

    def test_quoted_hooks_survive_install_and_restore_with_later_edits(self):
        for original in ('[features]\n  "hooks" = false # local\nother = true\n',
                         "features.'hooks' = false # local\nfeatures.other = true\n"):
            with self.subTest(config=original), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                vault, state = root / 'vault', root / 'state'
                cfg = vault / '.codex/config.toml'
                cfg.parent.mkdir(parents=True)
                cfg.write_text(original, encoding='utf-8')
                installer.install(vault, state)
                installed = cfg.read_text(encoding='utf-8')
                self.assertEqual(tomllib.loads(installed), {'features': {'hooks': True, 'other': True}})
                extra = '[project]\nhooks = false\n'
                edited = installed.replace('hooks = true', '"hooks" = true')
                cfg.write_text(edited + extra, encoding='utf-8')
                if original.startswith('['):
                    installer.install(vault, state, uninstall=True)
                else:
                    updater.rollback(vault, state)
                self.assertEqual(cfg.read_text(encoding='utf-8'), original + extra)

    def test_indented_hooks_rollback_preserves_user_edits(self):
        original = '[features]\n  other = true\n'
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            cfg = vault / '.codex/config.toml'
            cfg.parent.mkdir(parents=True)
            cfg.write_text(original, encoding='utf-8')

            installer.install(vault, state)
            # User indents hooks = true and adds a new key after install.
            edited = '[features]\n  hooks = true\n  other = true\n  extra = 1\n'
            cfg.write_text(edited, encoding='utf-8')

            installer.install(vault, state, uninstall=True)
            reverted = cfg.read_text(encoding='utf-8')
            self.assertEqual(tomllib.loads(reverted), {'features': {'other': True, 'extra': 1}})

    def test_hooks_true_in_other_table_does_not_mask_features_hooks_false(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vault, state = root / 'vault', root / 'state'
            vault.mkdir()
            installer.install(vault, state)
            cfg = vault / '.codex/config.toml'
            edited = '[features]\nhooks = false\n\n[other]\nhooks = true\n'
            cfg.write_text(edited, encoding='utf-8')
            with self.assertRaises(ValueError):
                installer.install(vault, state)
            self.assertEqual(cfg.read_text(encoding='utf-8'), edited)
            result = installer.install(vault, state, uninstall=True, restore_changed=True)
            self.assertEqual(result['status'], 'uninstalled')
            self.assertEqual(cfg.read_text(encoding='utf-8'), edited)

    def test_negative_control_inline_features_table_still_refused(self):
        inline = 'features = { other = true }\n'
        with self.assertRaises(ValueError):
            installer.codex_hooks_enabled(inline)
        self.assertIsNone(managed.unmanaged_toml('[other]\n  hooks = true\n', '[other]\n'))


if __name__ == '__main__':
    unittest.main()
