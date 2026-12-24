"""First-time users and the installer: a renamed vault, an old Python, an edited AGENTS.md, a removal.

Everything runs against synthetic vaults in a temporary HOME; nothing opens a client.
"""
from contextlib import closing
import base64
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import ROOT, build_package, inherited_env, isolated_env, run_python, snapshot

INSTALLER = ROOT / 'scripts/install_v3.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
NOTE = '---\nid: deneme-notu\nkind: fact\nstatus: active\n---\nMercek kalibrasyonu sal\u0131 g\u00fcn\u00fc yap\u0131l\u0131r.\n'
CLAUDE, CODEX, KIRO, ANTIGRAVITY = ('.claude/settings.local.json', '.codex/hooks.json', '.kiro/hooks/beyin-v3.json',
                                    '.agents/hooks.json')


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


def hook_commands(vault):
    """[(file, event, command)] for every handler Beyin registered in the vault."""
    found = []
    for name in (CLAUDE, CODEX, ANTIGRAVITY):
        data = json.loads((vault / name).read_text(encoding='utf-8'))
        for event, groups in data['beyin-v3' if name == ANTIGRAVITY else 'hooks'].items():
            for group in groups:
                found += [(name, event, handler['command']) for handler in group.get('hooks', [group])]
    data = json.loads((vault / KIRO).read_text(encoding='utf-8'))
    return found + [(KIRO, item['trigger'], item['action']['command']) for item in data['hooks']]


def unguarded(installer):
    """installer.commands as every release up to 3.33.0 wrote it, without the missing-script guard."""
    def commands(argv, current=installer.commands):
        posix, windows = current(argv)
        head, script = windows.split(' -EncodedCommand ')
        script = re.sub(r'^if \(.*?\) \{ exit 0 \}; ', '', base64.b64decode(script).decode('utf-16le'))
        old = head + ' -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()
        return posix.split(' && exec ', 1)[1].removesuffix(' ; exit 0'), old
    return commands


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-ilk-kullanim-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / 'ev'
        self.env = inherited_env(**isolated_env(self.home), BEYIN_UPDATES_OFF='1')
        for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
            self.env.pop(name, None)
        self.old, self.new = self.base / '\u00d6rnek Beyin', self.base / 'Yeni Ad'
        self.state = self.base / 'durum klas\u00f6r\u00fc'
        (self.old / 'notlar').mkdir(parents=True)
        (self.old / 'notlar/mercek.md').write_text(NOTE, encoding='utf-8')

    def run_script(self, script, *args, cwd=None):
        done = run_python(script, args, cwd or self.base, self.env)
        return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')

    def ok(self, script, *args, **options):
        code, out, err = self.run_script(script, *args, **options)
        self.assertEqual(code, 0, err + out)
        return json.loads(out)

    def refused(self, script, *args, **options):
        code, out, err = self.run_script(script, *args, **options)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn('"uninstalled"', out)
        return json.loads(err)['message']

    def install(self, vault=None, *args, state=True):
        return self.ok(INSTALLER, '--vault', vault or self.old, *(('--state', self.state) if state else ()), *args)

    def rename(self):
        os.rename(self.old, self.new)
        return self.new


class HookAfterRenameTest(Case):
    def test_a_missing_hook_script_ends_every_command_quietly(self):
        self.install()
        vault = self.rename()
        commands = hook_commands(vault)
        self.assertEqual({(name, event) for name, event, _ in commands}, {
            *((name, event) for name in (CLAUDE, CODEX) for event in
              ('SessionStart', 'UserPromptSubmit', 'Stop', 'PostToolUse', 'PreCompact', 'SessionEnd')),
            *((KIRO, event) for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')),
            *((ANTIGRAVITY, event) for event in ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'))})
        for name, event, command in commands:
            with self.subTest(file=name, event=event):
                payload = json.dumps({'hook_event_name': event, 'session_id': 's', 'cwd': str(vault), 'prompt': 'merhaba'})
                done = subprocess.run(command, shell=True, input=payload.encode(), cwd=vault, env=self.env,
                                      capture_output=True, timeout=120)
                self.assertEqual((done.returncode, done.stdout), (0, b''))
                if os.name != 'nt':  # PowerShell may write progress records there
                    self.assertEqual(done.stderr, b'')

    def test_a_present_hook_still_runs_and_its_exit_code_comes_back(self):
        self.install()
        (self.old / '.claude/scripts/beyin_v3_hook.py').write_text('import sys\nsys.exit(2)\n', encoding='utf-8')
        command = next(command for name, event, command in hook_commands(self.old) if (name, event) == (CLAUDE, 'Stop'))
        done = subprocess.run(command, shell=True, input=b'{}', cwd=self.old, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_the_shape_is_the_global_bridges(self):
        installer, bridge = load(INSTALLER, 'ilk_installer'), load(SCRIPTS / 'beyin_v3_bridge.py', 'ilk_bridge')
        argv = [sys.executable, self.old / "o'nun kancas\u0131.py", '--vault', self.old]
        posix, windows = installer.commands(argv)
        script = base64.b64decode(windows.split(' -EncodedCommand ')[1]).decode('utf-16le')
        if os.name == 'nt':
            self.assertEqual(windows, bridge.shell_command(argv))
        else:
            self.assertEqual(posix, bridge.shell_command(argv))
        self.assertTrue(script.startswith(bridge._POWERSHELL_GUARD.format(bridge._powershell_literal(argv[1])) + '& '), script)
        self.assertEqual(bridge.hook_arguments(posix), [str(value).replace('\\', '/') if os.name == 'nt' else str(value)
                                                        for value in argv])
        self.assertEqual(bridge.hook_arguments(windows), [str(value) for value in argv])

    def test_an_older_registration_is_recognised_replaced_and_rolled_back(self):
        installer = load(INSTALLER, 'ilk_installer_old_form')
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'commands', unguarded(installer)):
            installer.install(self.old, self.state, version='3.0.0')
        before = {name: (self.old / name).read_bytes() for name in (CLAUDE, CODEX, KIRO, ANTIGRAVITY)}
        self.assertFalse(any('test -f ' in command for _, _, command in hook_commands(self.old)))
        package = build_package(self.base / 'surum.zip', '9.9.9', self.env)
        updated = self.ok(self.old / 'beyin.py', '--json', 'update', '--package', package, cwd=self.old)
        # Codex asks for /hooks once after its definitions change: the result has to name the file.
        self.assertTrue(updated['trust_review_required'])
        self.assertEqual(set(updated['trust_review_files']), set(before))
        commands = hook_commands(self.old)
        self.assertEqual(len(commands), 6 + 6 + 4 + 4)  # replaced in place, no second registration
        for name, event, command in commands:
            self.assertIn('if (-not (Test-Path' if os.name == 'nt' else 'test -f ',
                          installer.encoded_script(command) or command, (name, event))
        paths = self.ok(CLI, '--vault', self.old, '--state', self.state, '--json', 'doctor')['hook_paths']
        self.assertEqual((paths['status'], paths['checked']), ('ok', 6 + 12 + 4 + 4 if os.name != 'nt' else paths['checked']))
        self.ok(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old)
        self.assertEqual({name: (self.old / name).read_bytes() for name in before}, before)


if __name__ == '__main__':
    unittest.main()
