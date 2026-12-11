"""An interrupted update or rollback leaves modules of two releases side by side until recover runs.

A module of one release can then import a name the other release's module lacks. Commands must
name the recovery step instead of a bare ImportError, and a hook must answer quietly with exit 0.
Each case plants a pending journal and a module that lacks a name its neighbor imports, the state a
process killed between two file replacements leaves behind."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env, install

RECOVER = 'beyin.py recover'


class PendingJournalEntryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-pending-journal-')
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.vault = base / 'Kasa Ölçüm'
        self.vault.mkdir()
        self.state = base / 'state'
        home = base / 'home'
        home.mkdir()
        self.env = inherited_env(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / 'localappdata'),
                                 XDG_STATE_HOME=str(home / 'xdg-state'), BEYIN_V3_NO_SPAWN='1',
                                 PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8', BROWSER='true')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        self.scripts = self.vault / '.claude/scripts'

    def drop_name(self, module, name):
        """The module as an older release left it: without a name a newer neighbor imports."""
        path = self.scripts / module
        path.write_text(path.read_text(encoding='utf-8') + '\ndel ' + name + '\n', encoding='utf-8')

    def journal(self):
        (self.state / 'update-journal.json').write_text(json.dumps(
            {'schema': 1, 'vault': str(self.vault), 'direction': 'rollback', 'operations': []}), encoding='utf-8')

    def beyin(self, *args):
        return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], cwd=self.vault, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=300)

    def hook(self, event):
        payload = {'hook_event_name': event, 'session_id': 'pending-journal', 'cwd': str(self.vault),
                   'prompt': 'proje durumu nedir'}
        env = dict(self.env)
        env.pop('BEYIN_V3_SKIP', None)
        env.pop('BEYIN_V3_INTERNAL', None)
        return subprocess.run([sys.executable, str(self.scripts / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(self.state), '--harness', 'claude'],
                              cwd=self.vault, env=env, input=json.dumps(payload).encode('utf-8'),
                              capture_output=True, timeout=300)

    def error(self, result):
        return json.loads(result.stderr.decode('utf-8').strip().splitlines()[-1])

    def test_cli_commands_name_recover_for_a_mixed_runtime(self):
        self.drop_name('beyin_v3.py', 'normalize_trust_metadata')  # an older engine next to a newer sync
        self.journal()
        for command in (['sync'], ['context', 'proje'], ['doctor']):
            with self.subTest(command=command):
                result = self.beyin(*command, '--json')
                self.assertEqual(result.returncode, 1, result.stderr)
                error = self.error(result)
                self.assertEqual(error['error'], 'ImportError')
                self.assertEqual(error.get('status'), 'recovery_required', error)
                self.assertEqual(error.get('command'), RECOVER)
                self.assertIn(RECOVER, error.get('hint', ''))
        human = self.beyin('sync', '--human')
        self.assertEqual(human.returncode, 1)
        self.assertIn(RECOVER, human.stderr.decode('utf-8'))

    def test_entry_imports_name_recover_for_a_mixed_runtime(self):
        # beyin.py imports the capture module itself, before any CLI code runs.
        path = self.scripts / 'beyin_v3_yakala.py'
        path.write_text('from beyin_v3 import name_of_a_later_release\n' + path.read_text(encoding='utf-8'),
                        encoding='utf-8')
        self.journal()
        result = self.beyin('yakala', 'durum', '--json')
        self.assertEqual(result.returncode, 1, result.stderr)
        error = self.error(result)
        self.assertEqual(error['error'], 'ImportError')
        self.assertEqual(error.get('status'), 'recovery_required', error)
        self.assertIn(RECOVER, error.get('hint', ''))
        human = self.beyin('yakala', 'durum', '--human')
        self.assertEqual(human.returncode, 1)
        self.assertIn(RECOVER, human.stderr.decode('utf-8'))

    def test_entry_finds_the_journal_through_a_bom_pin(self):
        # The entry reads the pin the way every reader does (s64): a BOM from Notepad still locates the state.
        pin = self.vault / '.beyin-runtime.json'
        pin.write_bytes(b'\xef\xbb\xbf' + pin.read_bytes())
        path = self.scripts / 'beyin_v3_yakala.py'
        path.write_text('from beyin_v3 import name_of_a_later_release\n' + path.read_text(encoding='utf-8'),
                        encoding='utf-8')
        self.journal()
        result = self.beyin('yakala', 'durum', '--json')
        self.assertEqual(result.returncode, 1, result.stderr)
        error = self.error(result)
        self.assertEqual(error['error'], 'ImportError')
        self.assertEqual(error.get('status'), 'recovery_required', error)
        self.assertIn(RECOVER, error.get('hint', ''))

    def test_hook_stays_quiet_for_a_mixed_runtime(self):
        self.drop_name('beyin_v3_preferences.py', 'SKIP_REFUSED')  # a name the hook imports before its own handler
        self.journal()
        for event in ('SessionStart', 'UserPromptSubmit', 'Stop'):
            with self.subTest(event=event):
                result = self.hook(event)
                self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
                self.assertEqual(result.stdout.decode('utf-8').strip(), '{}')
                self.assertNotIn(b'Traceback', result.stderr)
        self.assertEqual(json.loads((self.state / 'hook-error.json').read_text(encoding='utf-8'))['error'], 'ImportError')

    def test_without_a_journal_the_error_is_unchanged(self):
        self.drop_name('beyin_v3.py', 'normalize_trust_metadata')
        result = self.beyin('sync', '--json')
        self.assertEqual(result.returncode, 1)
        error = self.error(result)
        self.assertEqual(error['error'], 'ImportError')
        self.assertNotIn('status', error)
        self.assertNotIn('hint', error)


if __name__ == '__main__':
    unittest.main()
