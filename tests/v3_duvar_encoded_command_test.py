import base64
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest


def _load_duvar():
    root = Path(__file__).resolve().parents[1]
    path = root / 'extras' / 'kesin-sinirlar' / 'duvar.py'
    spec = importlib.util.spec_from_file_location('duvar_enc_test', path)
    module = importlib.util.module_from_spec(spec)
    sys.modules['duvar_enc_test'] = module
    spec.loader.exec_module(module)
    return module


def _enc(command, bom=False):
    text = ('\ufeff' + command) if bom else command
    return base64.b64encode(text.encode('utf-16le')).decode('ascii')


class DuvarEncodedCommandTest(unittest.TestCase):
    def setUp(self):
        self.duvar = _load_duvar()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.other = Path(self.tmp.name) / 'project'
        self.other.mkdir()

    def _decide(self, command, guards=('git-destructive', 'no-code-in-vault'), tool='Bash', cwd=None):
        event = {'tool_name': tool, 'tool_input': {'command': command}, 'cwd': str(cwd or self.other)}
        return self.duvar.karar(event, set(guards), str(self.vault))

    def test_blocks_git_destructive_via_encoded_command(self):
        for flag in ('-EncodedCommand', '-ec', '-e', '-enc'):
            cmd = f'powershell -NoProfile {flag} {_enc("git push --force")}'
            with self.subTest(flag=flag):
                self.assertEqual(self._decide(cmd), ('git-destructive', 'zorla push'))

        colon_cmd = f'pwsh -EncodedCommand:{_enc("git reset --hard")}'
        self.assertEqual(self._decide(colon_cmd), ('git-destructive', 'git reset --hard'))

    def test_blocks_no_code_in_vault_via_encoded_command(self):
        target = self.vault / 'helper.py'
        payload = f"Set-Content '{target}' 'print(1)'"
        cmd = f'pwsh -NoProfile -ec {_enc(payload, bom=True)}'
        self.assertEqual(self._decide(cmd), ('no-code-in-vault', str(target)))

        redirect_payload = "'x' > a.py"
        cmd_rel = f'powershell -enc {_enc(redirect_payload)}'
        self.assertEqual(self._decide(cmd_rel, cwd=self.vault), ('no-code-in-vault', 'a.py'))

    def test_blocks_nested_encoded_command_in_cmd_and_bash(self):
        b64 = _enc('git clean -fd')
        self.assertEqual(self._decide(f'cmd /c "powershell -ec {b64}"'), ('git-destructive', 'git clean -f'))
        self.assertEqual(self._decide(f'bash -c "pwsh -EncodedCommand {b64}"'), ('git-destructive', 'git clean -f'))

    def test_allows_safe_encoded_command_and_preserves_exec_policy_and_file_args(self):
        self.assertIsNone(self._decide(f'pwsh -EncodedCommand {_enc("git status")}'))
        self.assertIsNone(self._decide(f'pwsh -ec {_enc("Write-Output hello")}'))
        # -ExecutionPolicy bypass must not be mistaken for -EncodedCommand.
        self.assertIsNone(self._decide('powershell -exec bypass -c "git status"'))
        self.assertEqual(
            self._decide('powershell -exec bypass -c "git push -f"'),
            ('git-destructive', 'zorla push'),
        )
        # Arguments after -File / *.ps1 belong to the script itself.
        self.assertIsNone(self._decide(f'pwsh -File note.ps1 -ec {_enc("git push --force")}'))
        # Invalid base64 / non-UTF16 is ignored (PowerShell cannot execute it).
        self.assertIsNone(self._decide('powershell -ec not-valid-base64!!!'))
        self.assertIsNone(self._decide(f'powershell -EncodedCommand {base64.b64encode(b"abc").decode()}'))

    def test_encoded_command_with_whitespace_in_base64(self):
        b64 = _enc('git filter-repo --force')
        spaced = f'{b64[:8]} {b64[8:]}'
        self.assertEqual(self._decide(f'pwsh -EncodedCommand "{spaced}"'), ('git-destructive', 'git filter-repo'))


if __name__ == '__main__':
    unittest.main()
