"""A damaged settings or state file is named with its repair instead of breaking doctor, hooks and receipts.

Doctor is the command every hook notice points at. One unreadable file (a hand edit with a trailing
comma, git conflict markers from two machines, a cut-short copy of the state folder) must show up
there by name with the way out, and the rest of doctor must still run. The hook keeps failing closed
for vault context but says which file is at fault, and a damaged preferences file can be replaced
with a profile without losing the old bytes.
"""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

from v3_package_helpers import (ROOT, ScratchDirectory, changed_runtime_release, install, isolated_env,
                                    patient_hook, run_python, snapshot)

MARKER = 'KAHVE-MARKER-S63'
# Runs beyin.py with os.replace wrapped: records what .beyin-preferences.json holds at the moment it is
# swapped (None: the file was missing), and with "fail" refuses the swap like a full disk would.
SWAP_DRIVER = r"""
import json, os, runpy, sys
mode, record, script = sys.argv[1:4]
seen, real = [], os.replace
def replace(src, dst, *args, **kwargs):
    if os.path.basename(os.fspath(dst)) == '.beyin-preferences.json':
        try:
            with open(dst, 'rb') as handle:
                seen.append(handle.read().decode('utf-8', 'replace'))
        except FileNotFoundError:
            seen.append(None)
        with open(record, 'w', encoding='utf-8') as out:
            json.dump(seen, out)
        if mode == 'fail':
            raise OSError(28, 'No space left on device')
    return real(src, dst, *args, **kwargs)
os.replace = replace
sys.argv = [script] + sys.argv[4:]
runpy.run_path(script, run_name='__main__')
"""
CONFLICT = b'<<<<<<< HEAD\n{"schema_version": 1, "workspaces": {}}\n=======\n{}\n>>>>>>> other\n'


class DamagedSettingsDiagnosticsTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-damaged-settings-')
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
        done = run_python(patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py'),
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                          self.vault, self.env, payload=payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        output = json.loads(done.stdout.decode('utf-8'))
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_damaged_release_preferences_are_readable_and_reported(self):
        path = self.state / 'release-preferences.json'
        path.write_bytes(b'{broken')
        with self.subTest(command='preferences'):
            code, out = self.beyin('--json', 'preferences')
            self.assertEqual(code, 0, out)
            self.assertIn(path.name, json.loads(out)['update_notifications_notice'])
            code, out = self.beyin('--human', 'preferences')
            self.assertEqual(code, 0, out)
            self.assertIn(path.name, out)
        with self.subTest(command='doctor'):
            report = self.doctor()
            self.damaged(report, path.name)
            human = self.human_doctor()
            self.assertIn(path.name, human)
            # Without the file notifications are on again: the repair names the way to keep them off.
            self.assertIn('--update-notifications off', human)
        for flags in (('--update-notifications', 'on'), ('--interval-minutes', '0')):
            with self.subTest(flags=flags):
                code, out = self.beyin('--json', 'preferences', *flags)
                self.assertEqual(code, 1, out)
                self.assertIn(path.name, out)
        self.assertEqual(path.read_bytes(), b'{broken')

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

    def test_an_update_names_the_damaged_state_file_and_the_repair_works(self):
        package = changed_runtime_release()
        (self.root / 'next.zip').write_bytes(package)
        update = ('--json', 'update', '--package', self.root / 'next.zip')

        def stops(name, damage):
            path = self.state / name
            whole = path.read_bytes()
            path.write_bytes(damage)
            before = snapshot(self.vault)
            code, out = self.beyin(*update)
            self.assertEqual(code, 1, out)
            message = json.loads(out)['message']
            self.assertIn(name, message)
            self.assertNotIn('busy', message)
            self.assertEqual(snapshot(self.vault), before)
            return path, whole, message

        path, whole, message = stops('update-lock.sqlite3', b'not a database' * 40)
        self.assertIn('move it out', message)
        os.replace(path, self.root / 'lock.old')

        path, whole, message = stops('v2-migration.json', b'{"status": ')
        self.assertIn('doctor', message)
        self.damaged(self.doctor(), 'v2-migration.json')
        path.write_bytes(whole)

        path, whole, message = stops('memory.sqlite3', b'not a database' * 40)
        self.assertIn('doctor', message)
        self.damaged(self.doctor(), 'memory.sqlite3')
        path.write_bytes(whole)

        # The install record without a backup: set it aside, then the same release's installer.
        path, whole, message = stops('v3-install.json', b'{"files": ')
        self.assertIn('başka bir yere taşıyın', self.damaged(self.doctor(), 'v3-install.json')['repair'])
        os.replace(path, self.root / 'record.old')
        again = install(self.vault, self.state, self.env)
        self.assertEqual(again.returncode, 0, again.stderr.decode('utf-8', errors='replace'))
        self.assertEqual(path.read_bytes(), whole)  # from the backup: uninstall still knows its files
        self.assertNotIn('damaged_files', self.doctor())
        code, out = self.beyin(*update)
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)['status'], 'updated')

    def test_a_full_state_disk_is_not_called_busy(self):
        spec = importlib.util.spec_from_file_location('beyin_full_disk_updater',
                                                      ROOT / 'template/.claude/scripts/beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        for code, said in ((sqlite3.SQLITE_FULL, 'full'), (sqlite3.SQLITE_BUSY, 'busy')):
            error = sqlite3.OperationalError('synthetic')
            error.sqlite_errorcode = code
            with self.assertRaisesRegex(ValueError, said):
                with updater.locked(self.vault, self.state):
                    raise error

    def damage_chosen_preferences(self):
        """The user chose no automatic context and the secret filter on; a hand edit then breaks the file."""
        code, out = self.beyin('--json', 'preferences', '--profile', 'manual', '--secret-filter', 'on')
        self.assertEqual(code, 0, out)
        prefs = self.vault / '.beyin-preferences.json'
        damaged = prefs.read_text(encoding='utf-8').rstrip().rstrip('}').rstrip() + ',\n}\n'
        # Exactly these bytes: the swap driver compares the raw file, and Windows text mode would write CRLF.
        prefs.write_text(damaged, encoding='utf-8', newline='\n')
        self.assertNotIn(MARKER, self.prompt_hook())
        return prefs, damaged

    def kept_copies(self):
        return sorted(path.name for path in self.vault.glob('.beyin-preferences.json.invalid-*'))

    def test_refused_profile_value_leaves_the_damaged_preferences_in_place(self):
        prefs, damaged = self.damage_chosen_preferences()
        for extra in (['--context-chars', '500'], ['--interval-minutes', '5000']):
            with self.subTest(extra[0]):
                code, out = self.beyin('--json', 'preferences', '--profile', 'economical', *extra)
                self.assertNotEqual(code, 0, out)
                self.assertIn('--profile', json.loads(out).get('hint', ''))  # the file is still damaged
                self.assertEqual(prefs.read_text(encoding='utf-8'), damaged)
                self.assertEqual(self.kept_copies(), [])
                # The defaults (context on, filter off) never replace the user's unknown choice.
                self.assertNotIn(MARKER, self.prompt_hook())
                self.damaged(self.doctor(), '.beyin-preferences.json')

    def run_with_swap(self, mode, *args):
        driver, record = self.root / 'swap_driver.py', self.root / 'swap_record.json'
        driver.write_text(SWAP_DRIVER, encoding='utf-8')
        record.unlink(missing_ok=True)
        done = run_python(driver, [mode, record, self.vault / 'beyin.py', *args], self.vault, self.env)
        out = (done.stdout + done.stderr).decode('utf-8', errors='replace')
        return done.returncode, out, json.loads(record.read_text(encoding='utf-8'))

    def test_profile_replacement_never_leaves_the_vault_without_preferences(self):
        prefs, damaged = self.damage_chosen_preferences()
        # The swap itself fails: the damaged file stays exactly as it was and no copy is left behind.
        code, out, seen = self.run_with_swap('fail', '--json', 'preferences', '--profile', 'normal')
        self.assertNotEqual(code, 0, out)
        self.assertEqual(seen, [damaged])
        self.assertEqual(prefs.read_text(encoding='utf-8'), damaged)
        self.assertEqual(self.kept_copies(), [])
        self.assertNotIn(MARKER, self.prompt_hook())
        # The swap succeeds: up to that moment a hook still found the damaged file, never no file.
        code, out, seen = self.run_with_swap('pass', '--json', 'preferences', '--profile', 'normal')
        self.assertEqual(code, 0, out)
        self.assertEqual(seen, [damaged])
        result = json.loads(out)
        self.assertEqual(self.kept_copies(), [result['preferences_set_aside']])
        self.assertEqual((self.vault / result['preferences_set_aside']).read_text(encoding='utf-8'), damaged)
        self.assertTrue(json.loads(prefs.read_text(encoding='utf-8'))['secret_filter'])

    def test_deeply_nested_vault_settings_do_not_stop_doctor_or_preferences(self):
        # A parser gives up on deep nesting with RecursionError on some Python versions.
        cases = (('.beyin-workspaces.json', b'{"a":' * 50000), ('.beyin-person-template.json', b'[' * 1000),
                 ('.beyin-daily-layout.json', b'{"a":' * 50000))
        for name, damage in cases:
            with self.subTest(name):
                path = self.vault / name
                path.write_bytes(damage)
                try:
                    item = self.damaged(self.doctor(), name)
                    self.assertEqual(item['location'], 'vault')
                    self.assertIn(name, self.human_doctor())
                    code, out = self.beyin('--json', 'preferences', '--context-mode', 'session')
                    self.assertEqual(code, 0, out)
                finally:
                    path.unlink()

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
        self.assertIn('sync --full', item['repair'])
        for self.env['BEYIN_V3_NO_SPAWN'] in '10':  # also when the sync worker is the one that meets the damage
            context = self.prompt_hook()
            self.assertIn('memory.sqlite3', context)
            self.assertNotIn('sync failed', context)

    def test_sync_rebuilds_a_damaged_index_and_keeps_every_text(self):
        receipt = self.root / 'receipt.json'
        receipt.write_text(json.dumps({'event_id': 'ozet-1', 'summary': 'Kahve makinesi onarildi',
                                       'refs': ['notes/coffee.md']}), encoding='utf-8')
        self.assertEqual(self.beyin('--json', 'receipt', '--file', str(receipt))[0], 0)
        (self.vault / 'notes/private.md').write_text('---\nvisibility: private\n---\n' + MARKER + ' gizli\n', encoding='utf-8')
        self.assertEqual(self.beyin('--json', 'sync')[0], 0)

        def texts():
            return {path.relative_to(self.vault).as_posix(): path.read_bytes() for path in self.vault.rglob('*.md')}

        before, database = texts(), self.state / 'memory.sqlite3'
        healthy = database.read_bytes()
        for damaged in (healthy[:len(healthy) // 2], b'not a database' * 40):
            with self.subTest(size=len(damaged)):
                database.write_bytes(damaged)
                self.assertNotEqual(self.beyin('--json', 'context', MARKER, '--no-sync')[0], 0)
                self.assertEqual(database.read_bytes(), damaged, 'only sync repairs')
                code, out = self.beyin('--human', 'sync')
                self.assertEqual(code, 0, out)
                self.assertIn('memory.sqlite3.bozuk', out)
                kept = [path for path in self.state.glob('memory.sqlite3.bozuk*') if path.read_bytes() == damaged]
                self.assertEqual(len(kept), 1, 'an earlier damaged file is not overwritten')
                self.assertEqual(texts(), before)
                found = json.loads(self.beyin('--json', 'context', MARKER, '--no-sync')[1])
                self.assertEqual([record['source'] for record in found['records']], ['notes/coffee.md'])
                self.assertEqual(self.doctor().get('damaged_files') or [], [])
                self.assertNotIn('bozuk', self.beyin('--human', 'sync')[1])

    def test_a_rebuild_never_lets_an_excluded_folder_in(self):
        (self.vault / 'hobi').mkdir()
        (self.vault / 'hobi/uc.md').write_text('---\ntitle: Hobi\n---\nHARICSIR\n', encoding='utf-8')
        self.assertEqual(self.beyin('--json', 'preferences', '--index-exclude-dir', 'hobi')[0], 0)
        self.assertEqual(self.beyin('--json', 'sync')[0], 0)
        settings, database = self.state / 'index.json', self.state / 'memory.sqlite3'
        good = settings.read_bytes()
        settings.write_bytes(b'{')
        database.write_bytes(b'not a database' * 40)
        code, out = self.beyin('--json', 'sync')
        self.assertNotEqual(code, 0)
        self.assertIn('index.json', out)
        self.assertEqual(database.read_bytes(), b'not a database' * 40, 'only this file knows what was kept out')
        settings.write_bytes(good)
        self.assertEqual(self.beyin('--json', 'sync')[0], 0)
        self.assertEqual(json.loads(self.beyin('--json', 'context', 'HARICSIR', '--no-sync')[1])['records'], [])

    def test_the_named_step_also_repairs_damage_that_a_plain_sync_never_reads(self):
        database = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(database)) as db:
            size = db.execute('PRAGMA page_size').fetchone()[0]
            page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='events_record_sequence'").fetchone()[0]
        data = bytearray(database.read_bytes())
        data[(page - 1) * size:page * size] = b'\xff' * size
        database.write_bytes(data)
        self.assertNotIn('index_rebuilt', json.loads(self.beyin('--json', 'sync')[1]))
        code, out = self.beyin('--json', 'sync', '--full')
        self.assertEqual((code, json.loads(out).get('index_rebuilt')), (0, 'memory.sqlite3.bozuk'))
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_only_a_damaged_index_of_this_vault_is_set_aside(self):
        spec = importlib.util.spec_from_file_location('set_aside_cli', ROOT / 'scripts/beyin_v3.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertIsNone(cli.set_index_aside(self.state, self.vault), 'another sync was faster')
        database = self.state / 'memory.sqlite3'
        database.write_bytes(b'not a database' * 40)
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaises(OSError):
            cli.set_index_aside(self.state, other)
        self.assertTrue(database.exists())
        self.assertEqual(list(self.state.glob('memory.sqlite3.bozuk*')), [])

    def test_a_rebuild_that_fails_reports_only_the_error(self):
        (self.state / 'memory.sqlite3').write_bytes(b'not a database' * 40)
        moved = self.vault.rename(self.root / 'Taşınan')
        done = run_python(moved / 'beyin.py', ['--json', 'sync'], moved, self.env)
        self.assertEqual((done.returncode, done.stdout), (1, b''))
        error = json.loads(done.stderr)
        self.assertIn('--rebind-state', error['hint'])
        self.assertNotIn('index_rebuilt', error)

    def test_sync_leaves_a_busy_index_alone(self):
        database = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(database, timeout=0, isolation_level=None)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.assertNotEqual(self.beyin('--json', 'sync')[0], 0)
            db.execute('ROLLBACK')
        self.assertFalse((self.state / 'memory.sqlite3.bozuk').exists())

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

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_pipe_under_a_vault_settings_name_never_stops_doctor_or_the_hooks(self):
        # Opening a FIFO waits for a writer. doctor (s63 reads every vault settings file), the hooks,
        # sync and context used to wait forever; now the file is named as damaged at once.
        def bounded(script, args, payload=None):
            try:
                done = subprocess.run([sys.executable, str(script), *map(str, args)], cwd=self.vault,
                                      env=self.env, capture_output=True, timeout=30,
                                      input=json.dumps(payload).encode('utf-8') if payload is not None else None)
            except subprocess.TimeoutExpired:
                self.fail(f'{Path(script).name} {" ".join(map(str, args))} waited on the pipe')
            return done.returncode, (done.stdout + done.stderr).decode('utf-8', errors='replace')

        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 's63', 'cwd': str(self.vault),
                   'prompt': 'where is the espresso machine ' + MARKER}
        hook = (self.vault / '.claude/scripts/beyin_v3_hook.py',
                ['--vault', self.vault, '--state', self.state, '--harness', 'claude'])
        for name in ('.beyin-workspaces.json', '.beyin-daily-layout.json', '.beyin-preferences.json',
                     '.beyin-projects.json', '.beyin-exclusions.json'):
            with self.subTest(name):
                path = self.vault / name
                os.mkfifo(path)
                try:
                    code, out = bounded(self.vault / 'beyin.py', ['--json', 'doctor'])
                    self.assertEqual(code, 0, out)
                    report = json.loads(out)
                    self.assertEqual(report['status'], 'needs_attention')
                    if name == '.beyin-projects.json':
                        self.assertEqual(report['project_scopes']['status'], 'error')
                        self.assertIn(name, report['project_scopes']['error'])
                    elif name == '.beyin-exclusions.json':
                        self.assertIn(name, report['exclusions_error'])
                    else:
                        self.assertIn('regular', self.damaged(report, name)['reason'])
                    code, out = bounded(*hook, payload=payload)
                    self.assertEqual(code, 0, out)
                    json.loads(out)  # the client still gets a valid hook answer
                    if name == '.beyin-preferences.json':
                        self.assertIn(name, out)
                        self.assertNotIn(MARKER, out)
                    for args in (['--json', 'sync'], ['--json', 'context', 'espresso'],
                                 ['--json', 'preferences'], ['--json', 'parts']):
                        bounded(self.vault / 'beyin.py', args)  # an answer or a named error, never a wait
                finally:
                    path.unlink()
        self.assertEqual(self.beyin('--json', 'doctor')[0], 0)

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
