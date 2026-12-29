"""A damaged settings or state file is named with its repair instead of breaking doctor, hooks and receipts."""
from contextlib import closing
import importlib.util, json, os
from pathlib import Path
import sqlite3, unittest
from v3_package_helpers import ROOT, changed_runtime_release, install, patient_hook, run_python, snapshot
from v3_in_process import run_here
MARKER = 'KAHVE-MARKER-S63'
from unittest.mock import patch
from v3_entry_test import InstalledCase
CONFLICT = b'<<<<<<< HEAD\n{"schema_version": 1, "workspaces": {}}\n=======\n{}\n>>>>>>> other\n'

class DamagedSettingsDiagnosticsTest(InstalledCase):
    def setUp(self):
        super().setUp()
        (self.vault / 'notes').mkdir(exist_ok=True)
        (self.vault / 'notes/coffee.md').write_text(
            '---\ntitle: Coffee\n---\n' + MARKER + ' the espresso machine lives in room 4.\n', encoding='utf-8')
        self.beyin('--json', 'sync')
    def run_command(self, *args):
        runner = run_python if 'update' in args else run_here
        done = runner(self.vault / 'beyin.py', args, self.vault, self.env)
        return done.returncode, (done.stdout + done.stderr).decode('utf-8', errors='replace')
    def doctor(self):
        return json.loads(self.beyin('--json', 'doctor'))
    def human_doctor(self):
        return self.beyin('--human', 'doctor')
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
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_access_denied_is_not_damage(self):
        manifest = self.state / 'v3-install.json'
        updates = self.state / 'release-preferences.json'
        updates.write_bytes(b'{"schema":1,"notifications":false}')
        before = {path: path.read_bytes() for path in (manifest, updates)}
        read = Path.open

        def denied(path, *args, **kwargs):
            if path in before:
                raise PermissionError(13, 'Access is denied', str(path), 5)
            return read(path, *args, **kwargs)

        with patch.object(Path, 'open', denied):
            report = self.doctor()
            self.assertEqual(report['status'], 'needs_attention')
            for path in before:
                self.assertNotIn('başka bir yere taşıyın', self.damaged(report, path.name)['repair'])
            self.assertNotIn(self.state.parent.name, json.dumps(report['damaged_files']))
            human = self.human_doctor()
            for path in before:
                self.assertIn(path.name, human)
            self.assertIn('erişim', human.lower())
            self.assertNotIn('Bozuk dosya', human)
            self.assertNotIn(self.state.parent.name, human)

        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertNotIn('damaged_files', self.doctor())

    def test_damaged_release_preferences_are_readable_and_reported(self):
        path = self.state / 'release-preferences.json'
        path.write_bytes(b'{broken')
        self.assertIn(path.name, json.loads(self.beyin('--json', 'preferences'))['update_notifications_notice'])
        self.assertIn(path.name, self.beyin('--human', 'preferences'))
        self.damaged(self.doctor(), path.name)
        human = self.human_doctor()
        for fragment in (path.name, '--update-notifications off'):
            self.assertIn(fragment, human)
        for flags in (('--update-notifications', 'on'), ('--interval-minutes', '0')):
            code, out = self.run_command('--json', 'preferences', *flags)
            self.assertEqual(code, 1, out)
            self.assertIn(path.name, out)
        self.assertEqual(path.read_bytes(), b'{broken')

    def test_damaged_preferences_are_named_and_a_profile_replaces_them(self):
        self.beyin('--json', 'preferences', '--profile', 'normal')
        self.assertIn(MARKER, self.prompt_hook())
        prefs = self.vault / '.beyin-preferences.json'
        damaged = prefs.read_text(encoding='utf-8').rstrip().rstrip('}').rstrip() + ',\n}\n'
        prefs.write_text(damaged, encoding='utf-8')
        context = self.prompt_hook()
        self.assertNotIn(MARKER, context)
        self.assertIn('.beyin-preferences.json', context)
        self.assertNotIn('sync failed', context)
        report = self.doctor()
        self.damaged(report, '.beyin-preferences.json')
        self.assertIn('.beyin-preferences.json', self.human_doctor())
        self.assertNotIn('Her şey yolunda', self.human_doctor())
        code, out = self.run_command('--json', 'receipt', '--event-id', 'e-s63', '--summary', 'kept working',
                               '--ref', 'notes/coffee.md')
        self.assertEqual(code, 0, out)
        code, out = self.run_command('--json', 'preferences', '--context-mode', 'turn')
        self.assertNotEqual(code, 0)
        self.assertIn('--profile', out)
        self.assertEqual(prefs.read_text(encoding='utf-8'), damaged)
        out = self.beyin('--json', 'preferences', '--profile', 'normal')
        result = json.loads(out)
        kept = self.vault / result['preferences_set_aside']
        self.assertEqual((kept.parent, kept.read_text(encoding='utf-8')), (self.vault, damaged))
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
            code, out = self.run_command(*update)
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
        path, whole, message = stops('v3-install.json', b'{"files": ')
        self.assertIn('başka bir yere taşıyın', self.damaged(self.doctor(), 'v3-install.json')['repair'])
        os.replace(path, self.root / 'record.old')
        again = install(self.vault, self.state, self.env)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(path.read_bytes(), whole)  # from the backup: uninstall still knows its files
        self.assertNotIn('damaged_files', self.doctor())
        out = self.beyin(*update)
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
        out = self.beyin('--json', 'preferences', '--profile', 'manual', '--secret-filter', 'on')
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
                code, out = self.run_command('--json', 'preferences', '--profile', 'economical', *extra)
                self.assertNotEqual(code, 0, out)
                self.assertIn('--profile', json.loads(out).get('hint', ''))  # the file is still damaged
                self.assertEqual(prefs.read_text(encoding='utf-8'), damaged)
                self.assertEqual(self.kept_copies(), [])
                self.assertNotIn(MARKER, self.prompt_hook())
                self.damaged(self.doctor(), '.beyin-preferences.json')

    def run_with_swap(self, mode, *args):
        seen, replace_file = [], os.replace
        def swap(src, dst, *rest, **kwargs):
            path = Path(dst)
            if path.name == '.beyin-preferences.json':
                seen.append(path.read_bytes().decode() if path.exists() else None)
                if mode == 'fail':
                    raise OSError(28, 'No space left on device')
            return replace_file(src, dst, *rest, **kwargs)
        with patch.object(os, 'replace', swap):
            return *self.run_command(*args), seen

    def test_profile_replacement_never_leaves_the_vault_without_preferences(self):
        prefs, damaged = self.damage_chosen_preferences()
        code, out, seen = self.run_with_swap('fail', '--json', 'preferences', '--profile', 'normal')
        self.assertNotEqual(code, 0, out)
        self.assertEqual((seen, prefs.read_text(encoding='utf-8')), ([damaged], damaged))
        self.assertEqual(self.kept_copies(), [])
        self.assertNotIn(MARKER, self.prompt_hook())
        code, out, seen = self.run_with_swap('pass', '--json', 'preferences', '--profile', 'normal')
        self.assertEqual(code, 0, out)
        self.assertEqual(seen, [damaged])
        result = json.loads(out)
        self.assertEqual(self.kept_copies(), [result['preferences_set_aside']])
        self.assertEqual((self.vault / result['preferences_set_aside']).read_text(encoding='utf-8'), damaged)
        self.assertTrue(json.loads(prefs.read_text(encoding='utf-8'))['secret_filter'])
    def test_doctor_names_each_damaged_file_and_keeps_going(self):
        state = {'hook-health.json': b'', 'hook-error.json': b'{"at": ', 'receipt-gaps.json': b'[]',
                 'v3-install.json': b'\xff\xfe', 'v2-migration.json': b'{"historical_receipts": ['}
        for name, raw in state.items():
            (self.state / name).write_bytes(raw)
        report, human = self.doctor(), self.human_doctor()
        self.assertIn('preferences', report)
        for name in state:
            self.assertEqual(self.damaged(report, name)['location'], 'state')
            self.assertIn(name, human)
    def test_damaged_vault_settings_leave_other_preferences_writable(self):
        names = ['.beyin-workspaces.json', '.beyin-person-template.json', '.beyin-daily-layout.json']
        for cases in [(b'{"a":' * 50000, b'[' * 1000, b'{"a":' * 50000), (CONFLICT, b'{"schema": 1,', CONFLICT)]:
            for name, raw in zip(names, cases):
                (self.vault / name).write_bytes(raw)
            report, human = self.doctor(), self.human_doctor()
            for name, raw in zip(names, cases):
                item = self.damaged(report, name)
                self.assertEqual(item['location'], 'vault')
                if raw == CONFLICT:
                    self.assertIn('git', item['repair'])
                self.assertIn(name, human)
            out = self.beyin('--json', 'preferences', '--context-mode', 'session')
            self.assertEqual(json.loads(out)['preferences']['context_mode'], 'session')
            self.assertNotEqual(self.run_command('--json', 'preferences', '--person-template', 'off')[0], 0)
            for name, raw in zip(names, cases):
                self.assertEqual((self.vault / name).read_bytes(), raw)
    def test_damaged_index_is_named_with_the_rebuild_step(self):
        database = self.state / 'memory.sqlite3'
        data = database.read_bytes()
        database.write_bytes(data[:len(data) // 2])
        report = self.doctor()
        self.assertIn('sync --full', self.damaged(report, 'memory.sqlite3')['repair'])
        for self.env['BEYIN_V3_NO_SPAWN'] in '10':  # also when the sync worker is the one that meets the damage
            context = self.prompt_hook()
            self.assertIn('memory.sqlite3', context)
            self.assertNotIn('sync failed', context)

    def test_sync_rebuilds_a_damaged_index_and_keeps_every_text(self):
        receipt = self.root / 'receipt.json'
        receipt.write_text(json.dumps({'event_id': 'ozet-1', 'summary': 'Kahve makinesi onarildi',
                                       'refs': ['notes/coffee.md']}), encoding='utf-8')
        self.beyin('--json', 'receipt', '--file', str(receipt))
        (self.vault / 'notes/private.md').write_text('---\nvisibility: private\n---\n' + MARKER + ' gizli\n', encoding='utf-8')
        self.beyin('--json', 'sync')

        def texts():
            return {path.relative_to(self.vault).as_posix(): path.read_bytes() for path in self.vault.rglob('*.md')}
        before, database = texts(), self.state / 'memory.sqlite3'
        healthy = database.read_bytes()
        for damaged in (healthy[:len(healthy) // 2], b'not a database' * 40):
            with self.subTest(size=len(damaged)):
                database.write_bytes(damaged)
                self.assertNotEqual(self.run_command('--json', 'context', MARKER, '--no-sync')[0], 0)
                self.assertEqual(database.read_bytes(), damaged, 'only sync repairs')
                out = self.beyin('--human', 'sync')
                self.assertIn('memory.sqlite3.bozuk', out)
                kept = [path for path in self.state.glob('memory.sqlite3.bozuk*') if path.read_bytes() == damaged]
                self.assertEqual(len(kept), 1, 'an earlier damaged file is not overwritten')
                self.assertEqual(texts(), before)
                found = json.loads(self.run_command('--json', 'context', MARKER, '--no-sync')[1])
                self.assertEqual([record['source'] for record in found['records']], ['notes/coffee.md'])
                self.assertEqual(self.doctor().get('damaged_files') or [], [])
                self.assertNotIn('bozuk', self.run_command('--human', 'sync')[1])

    def test_a_rebuild_never_lets_an_excluded_folder_in(self):
        (self.vault / 'hobi').mkdir()
        (self.vault / 'hobi/uc.md').write_text('---\ntitle: Hobi\n---\nHARICSIR\n', encoding='utf-8')
        self.beyin('--json', 'preferences', '--index-exclude-dir', 'hobi')
        self.beyin('--json', 'sync')
        settings, database = self.state / 'index.json', self.state / 'memory.sqlite3'
        good = settings.read_bytes()
        settings.write_bytes(b'{')
        database.write_bytes(b'not a database' * 40)
        code, out = self.run_command('--json', 'sync')
        self.assertNotEqual(code, 0)
        self.assertIn('index.json', out)
        self.assertEqual(database.read_bytes(), b'not a database' * 40, 'only this file knows what was kept out')
        settings.write_bytes(good)
        self.beyin('--json', 'sync')
        self.assertEqual(json.loads(self.run_command('--json', 'context', 'HARICSIR', '--no-sync')[1])['records'], [])
    def test_the_named_step_also_repairs_damage_that_a_plain_sync_never_reads(self):
        database = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(database)) as db:
            size = db.execute('PRAGMA page_size').fetchone()[0]
            page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='events_record_sequence'").fetchone()[0]
        data = bytearray(database.read_bytes())
        data[(page - 1) * size:page * size] = b'\xff' * size
        database.write_bytes(data)
        self.assertNotIn('index_rebuilt', json.loads(self.run_command('--json', 'sync')[1]))
        code, out = self.run_command('--json', 'sync', '--full')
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
        self.assertTrue((self.state / 'memory.sqlite3').exists())
        self.assertEqual(list(self.state.glob('memory.sqlite3.bozuk*')), [])
    def test_set_index_aside_refuses_moved_missing_owner_and_rebuilds_own_vault(self):
        spec = importlib.util.spec_from_file_location('set_aside_moved_cli', ROOT / 'scripts/beyin_v3.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        database = self.state / 'memory.sqlite3'
        database.write_bytes(b'not a database' * 40)
        moved = self.vault.rename(self.root / 'Tasindi')
        with self.assertRaises(OSError):
            cli.set_index_aside(self.state, moved)
        self.assertTrue(database.exists())
        self.assertEqual(list(self.state.glob('memory.sqlite3.bozuk*')), [])
        # Negative control: when the vault is back at its recorded path, set_index_aside succeeds.
        moved.rename(self.vault)
        aside = cli.set_index_aside(self.state, self.vault)
        self.assertEqual(aside, 'memory.sqlite3.bozuk')
        self.assertTrue((self.state / aside).exists())
    def test_sync_leaves_a_busy_index_alone(self):
        database = self.state / 'memory.sqlite3'
        with closing(sqlite3.connect(database, timeout=0, isolation_level=None)) as db:
            db.execute('BEGIN EXCLUSIVE')
            self.assertNotEqual(self.run_command('--json', 'sync')[0], 0)
            db.execute('ROLLBACK')
        self.assertFalse((self.state / 'memory.sqlite3.bozuk').exists())
    def test_version_stamp_with_a_bad_byte_does_not_stop_commands(self):
        stamp = self.vault / '.beyin-version'
        stamp.write_bytes(stamp.read_bytes().strip() + b'\xff\n')
        self.doctor()
        self.beyin('--json', 'sync')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_pipe_under_a_vault_settings_name_never_stops_doctor_or_the_hooks(self):
        def bounded(script, args, payload=None):
            done = run_python(script, args, self.vault, self.env, payload, timeout=30)
            return done.returncode, (done.stdout + done.stderr).decode('utf-8', errors='replace')
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 's63', 'cwd': str(self.vault),
                   'prompt': 'where is the espresso machine ' + MARKER}
        hook = (self.vault / '.claude/scripts/beyin_v3_hook.py',
                ['--vault', self.vault, '--state', self.state, '--harness', 'claude'])
        settings = ('.beyin-workspaces.json', '.beyin-daily-layout.json', '.beyin-preferences.json')
        for name in (*settings, '.beyin-projects.json', '.beyin-exclusions.json'):
            os.mkfifo(self.vault / name)
        entry = self.vault / 'beyin.py'
        code, out = bounded(entry, ['--json', 'doctor'])
        self.assertEqual(code, 0, out)
        report = json.loads(out)
        self.assertIn('.beyin-projects.json', report['project_scopes']['error'])
        self.assertIn('.beyin-exclusions.json', report['exclusions_error'])
        for name in settings:
            self.assertIn('regular', self.damaged(report, name)['reason'])
        code, out = bounded(*hook, payload=payload)
        self.assertEqual(code, 0, out)
        self.assertIn('.beyin-preferences.json', str(json.loads(out)))
        self.assertNotIn(MARKER, out)
        for args in (['sync'], ['context', 'espresso'], ['preferences'], ['parts']):
            bounded(entry, ['--json', *args])

    def test_damaged_migration_marker_leaves_views_alone_and_keeps_receipts_working(self):
        marker = self.state / 'v2-migration.json'
        self.assertTrue(marker.is_file())
        marker.write_bytes(marker.read_bytes()[:len(marker.read_bytes()) // 2])
        self.assertIn('v2-migration.json', self.beyin('--json', 'sync'))
        self.beyin('--json', 'receipt', '--event-id', 'e-s63-marker', '--summary', 'still recorded',
                      '--ref', 'notes/coffee.md')
        self.beyin('--json', 'context', 'espresso')
        self.damaged(self.doctor(), 'v2-migration.json')
