"""A damaged settings or state file is named with its repair instead of breaking doctor, hooks and receipts.

Doctor is the command every hook notice points at. One unreadable file (a hand edit with a trailing
comma, git conflict markers from two machines, a cut-short copy of the state folder) must show up
there by name with the way out, and the rest of doctor must still run. The hook keeps failing closed
for vault context but says which file is at fault, and a damaged preferences file can be replaced
with a profile without losing the old bytes.
"""
import json
from pathlib import Path
import tempfile
import unittest

from v3_package_helpers import install, isolated_env, run_python

MARKER = 'KAHVE-MARKER-S63'
CONFLICT = b'<<<<<<< HEAD\n{"schema_version": 1, "workspaces": {}}\n=======\n{}\n>>>>>>> other\n'


class DamagedSettingsDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-damaged-settings-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/coffee.md').write_text(
            '---\ntitle: Coffee\n---\n' + MARKER + ' the espresso machine lives in room 4.\n', encoding='utf-8')
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(self.beyin('--json', 'sync')[0], 0)

    def beyin(self, *args):
        done = run_python(self.vault / 'beyin.py', list(args), self.vault, self.env)
        return done.returncode, (done.stdout + done.stderr).decode('utf-8', errors='replace')

    def doctor(self):
        code, out = self.beyin('--json', 'doctor')
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def human_doctor(self):
        code, out = self.beyin('--human', 'doctor')
        self.assertEqual(code, 0, out)
        return out

    def damaged(self, report, name):
        found = [item for item in report.get('damaged_files', []) if item.get('file') == name]
        self.assertEqual(len(found), 1, report.get('damaged_files'))
        self.assertTrue(found[0].get('reason'))
        self.assertTrue(found[0].get('repair'))
        self.assertEqual(report['status'], 'needs_attention')
        return found[0]

    def prompt_hook(self):
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 's63', 'cwd': str(self.vault),
                   'prompt': 'where is the espresso machine ' + MARKER}
        done = run_python(self.vault / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                          self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        output = json.loads(done.stdout.decode('utf-8'))
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_damaged_preferences_are_named_and_a_profile_replaces_them(self):
        self.assertEqual(self.beyin('--json', 'preferences', '--profile', 'normal')[0], 0)
        self.assertIn(MARKER, self.prompt_hook())
        prefs = self.vault / '.beyin-preferences.json'
        damaged = prefs.read_text(encoding='utf-8').rstrip().rstrip('}').rstrip() + ',\n}\n'
        prefs.write_text(damaged, encoding='utf-8')

        # The hook still withholds vault context (the user's choices are unknown) but names the file.
        context = self.prompt_hook()
        self.assertNotIn(MARKER, context)
        self.assertIn('.beyin-preferences.json', context)
        self.assertNotIn('sync failed', context)

        report = self.doctor()
        self.damaged(report, '.beyin-preferences.json')
        self.assertIn('.beyin-preferences.json', self.human_doctor())
        self.assertNotIn('Her şey yolunda', self.human_doctor())

        # Receipts do not depend on the settings file; an unknown filter choice screens.
        code, out = self.beyin('--json', 'receipt', '--event-id', 'e-s63', '--summary', 'kept working',
                               '--ref', 'notes/coffee.md')
        self.assertEqual(code, 0, out)

        # A partial change cannot merge into unknown values: it still refuses, and says how to recover.
        code, out = self.beyin('--json', 'preferences', '--context-mode', 'turn')
        self.assertNotEqual(code, 0)
        self.assertIn('--profile', out)
        self.assertEqual(prefs.read_text(encoding='utf-8'), damaged)

        # A whole profile replaces the file; the damaged bytes are kept next to it.
        code, out = self.beyin('--json', 'preferences', '--profile', 'normal')
        self.assertEqual(code, 0, out)
        result = json.loads(out)
        kept = self.vault / result['preferences_set_aside']
        self.assertEqual(kept.parent, self.vault)
        self.assertEqual(kept.read_text(encoding='utf-8'), damaged)
        self.assertTrue(result['preferences']['secret_filter'])  # unknown choice: the safe side
        self.assertIn(MARKER, self.prompt_hook())
        self.assertNotIn('damaged_files', self.doctor())

    def test_doctor_names_damaged_state_files_and_keeps_going(self):
        cases = (('hook-health.json', b''), ('hook-error.json', b'{"at": '), ('receipt-gaps.json', b'[]'),
                 ('v3-install.json', b'\xff\xfe'), ('v2-migration.json', b'{"historical_receipts": ['))
        for name, damage in cases:
            with self.subTest(name):
                path = self.state / name
                original = path.read_bytes() if path.exists() else None
                path.write_bytes(damage)
                try:
                    report = self.doctor()
                    item = self.damaged(report, name)
                    self.assertEqual(item['location'], 'state')
                    self.assertIn('preferences', report)  # later sections still ran
                    self.assertIn(name, self.human_doctor())
                finally:
                    if original is None:
                        path.unlink()
                    else:
                        path.write_bytes(original)

    def test_damaged_index_is_named_with_the_rebuild_step(self):
        database = self.state / 'memory.sqlite3'
        data = database.read_bytes()
        database.write_bytes(data[:len(data) // 2])
        report = self.doctor()
        item = self.damaged(report, 'memory.sqlite3')
        self.assertIn('sync', item['repair'])
        code, out = self.beyin('--json', 'sync')
        self.assertNotEqual(code, 0)
        self.assertIn('memory.sqlite3', out)
        context = self.prompt_hook()
        self.assertIn('memory.sqlite3', context)
        self.assertNotIn('sync failed', context)

    def test_version_stamp_with_a_bad_byte_does_not_stop_commands(self):
        stamp = self.vault / '.beyin-version'
        stamp.write_bytes(stamp.read_bytes().strip() + b'\xff\n')
        self.doctor()
        self.assertEqual(self.beyin('--json', 'sync')[0], 0)

    def test_damaged_vault_settings_files_are_named_by_doctor(self):
        cases = (('.beyin-workspaces.json', CONFLICT), ('.beyin-person-template.json', b'{"schema": 1,'),
                 ('.beyin-daily-layout.json', CONFLICT))
        for name, damage in cases:
            with self.subTest(name):
                path = self.vault / name
                path.write_bytes(damage)
                try:
                    item = self.damaged(self.doctor(), name)
                    self.assertEqual(item['location'], 'vault')
                    if damage is CONFLICT:
                        self.assertIn('git', item['repair'])
                    human = self.human_doctor()
                    self.assertIn(name, human)
                    self.assertNotIn('Her şey yolunda', human)
                finally:
                    path.unlink()

    def test_damaged_sibling_setting_does_not_block_an_unrelated_change(self):
        (self.vault / '.beyin-person-template.json').write_bytes(b'{"schema": 1,')
        code, out = self.beyin('--json', 'preferences', '--context-mode', 'session')
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)['preferences']['context_mode'], 'session')
        # Changing that very setting still refuses to overwrite the damaged file.
        code, out = self.beyin('--json', 'preferences', '--person-template', 'off')
        self.assertNotEqual(code, 0, out)

    def test_damaged_migration_marker_leaves_views_alone_and_keeps_receipts_working(self):
        marker = self.state / 'v2-migration.json'
        self.assertTrue(marker.is_file())
        marker.write_bytes(marker.read_bytes()[:len(marker.read_bytes()) // 2])
        code, out = self.beyin('--json', 'sync')
        self.assertEqual(code, 0, out)
        self.assertIn('v2-migration.json', out)
        code, out = self.beyin('--json', 'receipt', '--event-id', 'e-s63-marker', '--summary', 'still recorded',
                               '--ref', 'notes/coffee.md')
        self.assertEqual(code, 0, out)
        code, out = self.beyin('--json', 'context', 'espresso')
        self.assertEqual(code, 0, out)
        self.damaged(self.doctor(), 'v2-migration.json')


if __name__ == '__main__':
    unittest.main()
