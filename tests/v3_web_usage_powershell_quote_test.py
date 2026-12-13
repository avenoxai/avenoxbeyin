"""Usage tab: the PowerShell command shown on Windows keeps every vault path as one literal.

PowerShell ends a single-quoted string at U+0027 and also at the typographic single quotes
U+2018, U+2019, U+201A and U+201B. A vault folder such as `Ayşe’nin Beyni` must not split the
panel path, and a folder name that contains quote, `;` and `&` must never become PowerShell code
in the command the tab tells the user to paste.

The first test selects the Windows branch on every platform by giving `beyin_v3_web` a proxy `os`
whose name is `nt`, then reads the command back with PowerShell's single-quote rules. The second
runs the real command through PowerShell and is skipped where PowerShell is not available.
"""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import beyin_v3_web as web  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402

QUOTES = "'‘’‚‛"
PANEL_FILES = ('panel.py', 'usage.py', 'jev.py', 'static/panel.css', 'static/panel.js')
# Real folder names: a Turkish possessive with a typographic apostrophe, every PowerShell quote,
# and a name that would run a statement if a quote closed the literal early.
VAULT_NAMES = (
    'Ayşe’nin Beyni',
    "q ' ‘ ’ ‚ ‛ q",
    'Ekip’; New-Item -ItemType File PWNED; & ’x',
)


def powershell_arguments(command):
    """Arguments of `& 'a' 'b' ...` as PowerShell reads single-quoted strings; bare text is code."""
    if not command.startswith('& '):
        raise AssertionError(command)
    tokens, i = [], 2
    while i < len(command):
        char = command[i]
        if char == ' ':
            i += 1
            continue
        if char in QUOTES:
            i, text = i + 1, ''
            while i < len(command):
                if command[i] in QUOTES:
                    if i + 1 < len(command) and command[i + 1] in QUOTES:
                        text += command[i]
                        i += 2
                        continue
                    i += 1
                    break
                text += command[i]
                i += 1
            else:
                tokens.append(('unterminated', text))
                break
            tokens.append(('string', text))
        else:
            end = i
            while end < len(command) and command[end] not in ' ' + QUOTES:
                end += 1
            tokens.append(('code', command[i:end]))
            i = end
    return tokens


class UsagePanelPowerShellQuoteTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='beyin-usage-ps-')).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def make_vault(self, name, panel_source='# panel\n'):
        vault = self.root / name
        panel = vault / 'scripts/kullanim-paneli'
        (panel / 'static').mkdir(parents=True)
        for file in PANEL_FILES:
            (panel / file).write_text(panel_source if file == 'panel.py' else '#\n', encoding='utf-8')
        state = self.root / ('state ' + name)
        state.mkdir()
        # usage_panel only reads the vault and state paths; the full Core needs an installed engine.
        core = web.Core.__new__(web.Core)
        core.vault, core.state = vault.resolve(), state.resolve()
        return core

    def windows_command(self, core):
        real_os = web.os
        proxy = types.SimpleNamespace(**{key: getattr(real_os, key) for key in dir(real_os)
                                         if not key.startswith('__')})
        proxy.name = 'nt'
        web.os = proxy
        try:
            result = core.usage_panel()
        finally:
            web.os = real_os
        self.assertTrue(result['kurulu'])
        self.assertEqual(result['kabuk'], 'PowerShell')
        return result['komut']

    def test_windows_command_keeps_every_vault_path_one_powershell_literal(self):
        for name in VAULT_NAMES:
            with self.subTest(name=name):
                core = self.make_vault(name)
                command = self.windows_command(core)
                expected = [sys.executable, '-I', str(core.vault / 'scripts/kullanim-paneli/panel.py'),
                            'ac', '--state', str(core.state)]
                self.assertEqual(powershell_arguments(command), [('string', arg) for arg in expected], command)

    @unittest.skipUnless(os.name == 'nt' and (shutil.which('pwsh') or shutil.which('powershell')),
                         'PowerShell runs only on the Windows CI job')
    def test_powershell_passes_the_shown_command_arguments_intact(self):
        shell = shutil.which('pwsh') or shutil.which('powershell')
        out = self.root / 'argv.json'
        probe = ('import json, sys\n'
                 f'open({str(out)!r}, "w", encoding="utf-8").write(json.dumps(sys.argv))\n')
        for name in VAULT_NAMES:
            with self.subTest(name=name):
                out.unlink(missing_ok=True)
                core = self.make_vault(name, probe)
                command = self.windows_command_native(core)
                encoded = base64.b64encode(command.encode('utf-16-le')).decode('ascii')
                proc = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                                      cwd=self.root, env=inherited_env(), capture_output=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', 'replace'))
                panel = str(core.vault / 'scripts/kullanim-paneli/panel.py')
                self.assertEqual(json.loads(out.read_text(encoding='utf-8')), [panel, 'ac', '--state', str(core.state)])
                self.assertFalse((self.root / 'PWNED').exists())

    def windows_command_native(self, core):
        result = core.usage_panel()
        self.assertEqual(result['kabuk'], 'PowerShell')
        return result['komut']


if __name__ == '__main__':
    unittest.main()
