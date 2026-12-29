"""Regression tests for PowerShell EncodedCommand quote unescaping in managed/install."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'scripts'))
import beyin_v3_managed as managed  # noqa: E402
import install_v3 as installer  # noqa: E402


class EncodedCommandQuotesTest(unittest.TestCase):
    def test_command_words_unescapes_ascii_and_typographic_powershell_quotes(self):
        for label, name in (
            ('ascii', "Ayse'nin Kasasi"),
            ('right-single', 'Ay\u015fe\u2019nin Kasas\u0131'),
            ('left-single', '\u2018Notlar\u2019'),
            ('low-9-high-reversed', '\u201aKasa\u201b'),
            ('doubled-adjacent', "A''B\u2019\u2019C"),
        ):
            vault = Path(r'C:\Users\Ornek') / name
            hook = vault / '.claude/scripts/beyin_v3_hook.py'
            for guard in (False, True):
                with self.subTest(label=label, guard=guard):
                    _, win = managed.hook_commands(
                        [r'C:\Python312\python.exe', hook, '--vault', vault, '--state', Path(r'C:\Users\Ornek\state')],
                        guard=guard,
                    )
                    words = managed._command_words(win)
                    expected_vault = str(vault).replace('\\', '/')
                    expected_hook = str(hook).replace('\\', '/')
                    self.assertIn(expected_vault, words)
                    self.assertIn(expected_hook, words)

    def test_installed_vault_matches_repointed_encoded_command_with_typographic_quote(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / 'state'
            state.mkdir()
            old_vault = root / 'eski-kasa'
            new_vault = root / 'Ay\u015fe\u2019nin Kasas\u0131'
            old_vault.mkdir()
            new_vault.mkdir()
            (state / 'last-update.json').write_text(json.dumps({'vault': str(old_vault)}), encoding='utf-8')
            _, win = managed.hook_commands(
                [sys.executable, new_vault / '.claude/scripts/beyin_v3_hook.py', '--vault', new_vault, '--state', state],
                guard=True,
            )
            (state / 'v3-install.json').write_text(json.dumps({'commands': [win]}), encoding='utf-8')
            self.assertEqual(managed.installed_vault(state, new_vault), str(new_vault))
            # Negative control: an unrelated vault path is not adopted as installed_vault.
            other_vault = root / 'Baska\u2019nin Kasas\u0131'
            other_vault.mkdir()
            self.assertEqual(managed.installed_vault(state, other_vault), str(old_vault))

    def test_managed_handler_encoded_recognizes_own_vault_with_quotes_and_flags_foreign(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("Ayse'nin Kasasi", 'Ay\u015fe\u2019nin Kasas\u0131'):
                vault = root / name
                vault.mkdir()
                other = root / 'Diger Kasa'
                other.mkdir(exist_ok=True)
                state = root / 'state'
                _, own_win = managed.hook_commands(
                    [sys.executable, vault / '.claude/scripts/beyin_v3_hook.py', '--vault', vault, '--state', state],
                    guard=True,
                )
                foreign = []
                self.assertTrue(
                    installer.managed_handler({'command': own_win}, [], vault=vault, foreign=foreign.append, encoded=True)
                )
                self.assertEqual(foreign, [], f'own hook wrongly flagged as foreign for {name}')

                # Negative control: a different vault's EncodedCommand hook IS still flagged as foreign.
                _, other_win = managed.hook_commands(
                    [sys.executable, other / '.claude/scripts/beyin_v3_hook.py', '--vault', other, '--state', state],
                    guard=True,
                )
                foreign_other = []
                self.assertTrue(
                    installer.managed_handler({'command': other_win}, [], vault=vault, foreign=foreign_other.append, encoded=True)
                )
                self.assertEqual(len(foreign_other), 1)
                self.assertTrue(foreign_other[0].endswith('/.claude/scripts/beyin_v3_hook.py'))


if __name__ == '__main__':
    unittest.main()
