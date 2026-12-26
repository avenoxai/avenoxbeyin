"""Preferences and what the hooks do with them: saved values, damaged files, budgets and clients."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import unittest

from v3_in_process import as_text, run_here
from v3_package_helpers import (HANG_GUARD, ROOT, ScratchDirectory, inherited_env, patient_hook, run_installer,
                                run_python)

SCRIPTS = ROOT / 'template/.claude/scripts'
SOURCE = ROOT / 'scripts/beyin_v3.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_companion as companion
import beyin_v3_context_fill as cf
import beyin_v3_preferences as prefs

BOM = b'\xef\xbb\xbf'
COMPANION = '🔮 850-Companion'


def script_module(name):
    spec = importlib.util.spec_from_file_location('preferences_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


entry = script_module('beyin_entry')


def human(result):
    return entry.human_result(result, 'preferences')


class PreferencesCase(unittest.TestCase):
    started = set()  # commands and hook events that ran in a process of their own

    def setUp(self):
        tmp = ScratchDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'Örnek Vault', self.root / 'state'
        self.vault.mkdir()
        self.settings = self.vault / '.beyin-preferences.json'
        self.layout = self.vault / '.beyin-daily-layout.json'

    def run_script(self, script, args, name, payload=None, **env):
        """The first call of each command or hook event is a real process, the later ones run in this one."""
        run = run_here if name in self.started else run_python
        self.started.add(name)
        return as_text(run(script, args, self.root, inherited_env(BEYIN_V3_NO_SPAWN='1', **env), payload))

    def run_cli(self, *args, **env):
        return self.run_script(SOURCE, ['--vault', self.vault, '--state', self.state, *args], args[0], **env)

    def cli(self, *args, **env):
        done = self.run_cli(*args, **env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def saved_files(self):
        """Every settings file: a file's bytes, or what stands in its place with its mode and identity."""
        return {path.name: path.read_bytes() if path.is_file() and os.access(path, os.R_OK) and not path.is_symlink()
                else os.lstat(path)[:4]
                for folder in (self.vault, self.state) if folder.is_dir() for path in folder.iterdir()
                if path.suffix in ('.json', '.enabled') or '.invalid-' in path.name}

    def refused(self, *args):
        """The error text of a preferences command that stops before it saves anything."""
        before = self.saved_files()
        done = self.run_cli('preferences', *args)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertEqual(self.saved_files(), before)
        return done.stdout + done.stderr

    def hook(self, event, harness='codex', *extra, prompt=None):
        payload = {'hook_event_name': event, 'session_id': 'synthetic-' + harness, 'event_id': event + harness,
                   'conversationId': 'synthetic', 'invocationNum': 0, 'fullyIdle': True}
        if prompt:
            payload['prompt'] = prompt
        done = self.run_script(patient_hook(self.root, SCRIPTS / 'beyin_v3_hook.py'),
                               ['--vault', self.vault, '--state', self.state, '--harness', harness, *extra],
                               event, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def opening(self, harness='codex', event='SessionStart', prompt=None):
        return self.hook(event, harness, prompt=prompt)['hookSpecificOutput']['additionalContext']

    def write_companion(self, **files):
        folder = self.vault / COMPANION
        folder.mkdir(exist_ok=True)
        for name, text in files.items():
            (folder / (name.replace('_', '-') + '.md')).write_text(text, encoding='utf-8')
        self.cli('sync')


class SettingsTest(PreferencesCase):
    def test_profiles_and_custom_values_round_trip(self):
        self.assertEqual(prefs.read(self.vault), prefs.PROFILES['normal'])
        self.cli('preferences', '--profile', 'economical', '--interval-minutes', '30')
        result = self.cli('preferences')
        self.assertEqual(result['preferences']['interval_minutes'], 30)
        self.assertEqual(result['preferences']['context_chars'], 2000)
        self.assertFalse(result['model_calls'])
        self.assertFalse(result['timer_installed'])
        self.cli('preferences', '--profile', 'manual')
        summary = self.cli('doctor')['setup_summary']
        self.assertEqual((summary['profile'], summary['context_mode']), ('manual', 'off'))
        self.cli('preferences', '--context-chars', '4000')
        self.assertEqual(self.cli('doctor')['setup_summary']['profile'], 'custom')

    def test_secret_filter_is_explicit_and_survives_profile_changes(self):
        for args, expected in (((), False), (('--secret-filter', 'on'), True), (('--profile', 'economical'), True),
                               (('--secret-filter', 'off'), False)):
            with self.subTest(args):
                self.assertEqual(self.cli('preferences', *args)['preferences']['secret_filter'], expected)

    def test_daily_layout_is_vault_owned_independent_and_survives_profiles(self):
        self.assertEqual(self.cli('preferences')['daily_layout'], 'v3')
        self.assertFalse(self.layout.exists())
        self.cli('preferences', '--profile', 'normal')
        before = self.settings.read_bytes()
        for layout, shown in (('off', 'receipt görünümleri kapalı'), ('v3', 'daily/v3/YYYY-MM-DD.md'),
                              ('flat', 'daily/YYYY-MM-DD.md')):
            with self.subTest(layout):
                saved = self.cli('preferences', '--daily-layout', layout)
                self.assertEqual(saved['daily_layout'], layout)
                self.assertIn(f'Daily düzeni: {layout} ({shown})', human(saved))
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(self.cli('preferences', '--profile', 'manual')['daily_layout'], 'flat')
        self.assertEqual(json.loads(self.layout.read_text()), {'schema': 1, 'daily_layout': 'flat'})

    def test_invalid_values_replace_no_saved_setting(self):
        prefs.save(self.vault, {}, 'economical')
        prefs.save_daily_layout(self.vault, 'flat')
        before = self.saved_files()
        for changes in ({'interval_minutes': -1}, {'interval_minutes': True}, {'context_chars': 999},
                        {'context_chars': 12001}, {'context_mode': 'unknown'}, {'unknown': 1},
                        {'auto_sync': 'false'}, {'secret_filter': 'true'}):
            with self.subTest(changes), self.assertRaises(ValueError):
                prefs.save(self.vault, changes)
        with self.assertRaises(ValueError):
            prefs.save_daily_layout(self.vault, 'unknown')
        self.assertEqual(self.saved_files(), before)

    def test_a_refused_command_saves_nothing_at_all(self):
        # Each command also asks for changes that would be fine on their own.
        self.state.mkdir()
        exclude = ('--exclude-component', 'skills/beyin-doktor')
        for path, damage, args, named in (
                (self.settings, None, (*exclude, '--context-chars', '50'), ''),
                (self.settings, '{broken', (*exclude, '--context-chars', '4000'), self.settings.name),
                *((self.layout, raw, ('--daily-layout', 'v3', '--profile', 'manual'), '') for raw in (
                    '{broken', '{"schema": 1, "daily_layout": "unknown"}',
                    '{"schema": true, "daily_layout": "flat"}', '[]')),
                (self.state / 'receipt-notice.enabled', 'not empty', (*exclude, '--receipt-notice', 'on'),
                 'receipt-notice.enabled'),
                (self.state / 'release-preferences.json', '{"schema":1,"notifications":"yes"}',
                 (*exclude, '--context-chars', '4600', '--update-notifications', 'on'), 'invalid_update_preferences'),
                (self.state / 'release-preferences.json', '{"schema":1,"notifications":"yes"}',
                 (*exclude, '--context-chars', '4600'), 'invalid_update_preferences'),
                (self.state / 'context-fill.json', '{broken', ('--profile', 'economical', '--context-fill', 'on'),
                 'context-fill.json'),
                (self.state / 'hygiene.json', '{"promotion": true}', ('--max-words', '5', '--promotion', 'off'), ''),
                (self.state / 'companion-context.json', '{"schema": 1, "context_chars": 24000}',
                 ('--context-chars', '3000', '--companion-context-chars', '999'), ''),
                (self.state / 'companion-context.json', '{"schema": 1, "context_chars": 24000}',
                 ('--context-chars', '3000', '--companion-context-chars', '24001'), '')):
            with self.subTest(path=path.name, damage=damage, args=args):
                if damage is not None:
                    path.write_text(damage, encoding='utf-8')
                self.assertIn(named, self.refused(*args))
                path.unlink(missing_ok=True)

    def test_note_language_save_reports_saved_status(self):
        saved, current = self.cli('preferences', '--note-language', 'tr'), self.cli('preferences')
        self.assertEqual((saved['status'], saved['note_language']), ('saved', 'tr'))
        self.assertEqual((current['status'], current['note_language']), ('current', 'tr'))

    def test_install_preserves_preferences_and_ships_working_command(self):
        prefs.save(self.vault, {}, 'economical')
        prefs.save_daily_layout(self.vault, 'flat')
        before = self.settings.read_bytes(), self.layout.read_bytes()
        run_installer(self.vault, self.state, inherited_env()).check_returncode()
        self.assertEqual((self.settings.read_bytes(), self.layout.read_bytes()), before)

        def installed(*args):
            done = self.run_script(self.vault / 'beyin.py', ['preferences', *args], 'installed')
            self.assertEqual((done.returncode, done.stderr), (0, ''))
            return done.stdout

        self.assertEqual(json.loads(installed('--daily-layout', 'v3', '--json'))['daily_layout'], 'v3')
        self.assertEqual(self.settings.read_bytes(), before[0])
        self.assertIn('2000 karakter', installed('--human'))
        self.assertIn('BEYIN_V3_SKIP', installed('--help'))
        self.assertIn('preferences', self.cli('doctor'))

    def test_machine_local_switches_are_rollback_safe(self):
        # An older release refuses a key it does not know in the vault's own file.
        for name in ('project_context', 'context_dedupe'):
            with self.subTest(name):
                flag = '--' + name.replace('_', '-')
                self.assertEqual(self.cli('preferences')[name], 'off')
                saved = self.cli('preferences', flag, 'on')
                self.assertEqual((saved['status'], saved[name]), ('saved', 'on'))
                self.assertFalse(self.settings.exists())
                self.assertTrue((self.state / (flag[2:] + '.json')).exists())
                self.cli('preferences', flag, 'off')
                self.assertEqual(self.cli('preferences')[name], 'off')

    def test_hygiene_opt_ins_are_machine_local_and_rollback_safe(self):
        self.assertEqual(self.cli('preferences')['hygiene'], {'word_cap_warning': False, 'max_words': 500,
                                                              'folder_questions': False, 'promotion': False})
        saved = self.cli('preferences', '--word-cap-warning', 'on', '--max-words', '800',
                         '--folder-questions', 'on', '--promotion', 'on')
        self.assertEqual(saved['status'], 'saved')
        self.assertEqual(saved['hygiene'], {'word_cap_warning': True, 'max_words': 800,
                                            'folder_questions': True, 'promotion': True})
        self.assertFalse(self.settings.exists())
        self.cli('preferences', '--profile', 'economical', '--context-chars', '3000')
        self.assertEqual(set(json.loads(self.settings.read_text(encoding='utf-8'))),
                         {'auto_sync', 'interval_minutes', 'context_mode', 'context_chars', 'secret_filter'})
        self.assertTrue(self.cli('preferences')['hygiene']['word_cap_warning'], 'a profile switch leaves hygiene alone')
        (self.state / 'hygiene.json').write_text('{"word_cap_warning": "yes"}', encoding='utf-8')
        damaged = self.cli('preferences')
        self.assertFalse(damaged['hygiene']['word_cap_warning'])
        self.assertIn('hygiene_notice', damaged)
        self.assertNotIn('Soru sirasi', json.dumps(self.hook('SessionStart', 'claude')))


class DamagedSwitchTest(PreferencesCase):
    # The machine-local switches whose own flag may replace a damaged file (#1770).
    SWITCHES = {
        'parallel-sessions.json': (('--parallel-sessions', 'on'), {'schema': 1, 'enabled': True}),
        'context-dedupe.json': (('--context-dedupe', 'off'), {'schema': 1, 'enabled': False}),
        'project-context.json': (('--project-context', 'on'), {'schema': 1, 'enabled': True}),
        'hermes-platforms.json': (('--hermes-attended-platform', 'slack'),
                                  {'schema': 1, 'attended': ['slack'], 'unattended': []}),
    }

    def setUp(self):
        super().setUp()
        self.state.mkdir()

    def kept(self, name):
        return list(self.state.glob(name + '.invalid-*'))

    def test_a_damaged_switch_is_kept_beside_and_named_before_its_flag_replaces_it(self):
        flags = []
        for name, (flag, _) in self.SWITCHES.items():
            (self.state / name).write_bytes(b'{broken ' + name.encode())
            os.chmod(self.state / name, 0o644)
            flags += flag
        saved = self.cli('preferences', *flags)
        for name, (_, value) in self.SWITCHES.items():
            with self.subTest(name):
                self.assertEqual(json.loads((self.state / name).read_text(encoding='utf-8')), value)
                (kept,) = self.kept(name)
                self.assertEqual(kept.read_bytes(), b'{broken ' + name.encode())
                if os.name != 'nt':
                    self.assertEqual(kept.stat().st_mode & 0o777, 0o600)
                self.assertEqual(len([line for line in saved['settings_notices'] if kept.name in line]), 1)
                self.assertIn(kept.name, human(saved))
        # A sound file is written as before: no copy, no notice.
        listing = sorted(os.listdir(self.state))
        self.assertNotIn('settings_notices', self.cli('preferences', *flags))
        self.assertEqual(sorted(os.listdir(self.state)), listing)

    def test_a_reset_and_the_dedupe_variable_do_not_lose_a_damaged_switch(self):
        reset, dedupe = self.state / 'hermes-platforms.json', self.state / 'context-dedupe.json'
        reset.write_bytes(b'{broken')
        self.cli('preferences', '--hermes-reset-platforms')
        self.assertFalse(reset.exists())
        # The variable answers for the switch without reading its file; the file is still damaged.
        # The nesting is too deep to parse, which is not a ValueError.
        deep = b'[' * 200000
        dedupe.write_bytes(deep)
        self.cli('preferences', '--context-dedupe', 'off', BEYIN_V3_CONTEXT_DEDUPE='1')
        self.assertEqual([path.read_bytes() for path in self.kept(reset.name) + self.kept(dedupe.name)],
                         [b'{broken', deep])

    def test_a_switch_that_cannot_be_kept_refuses_before_anything_is_saved(self):
        target = self.root / 'elsewhere.json'
        target.write_text('{"schema": 1, "enabled": true}', encoding='utf-8')
        for name, (flag, _) in self.SWITCHES.items():
            path = self.state / name
            for kind in ('folder', 'link', 'dangling link', 'unreadable', 'refused value'):
                with self.subTest(name=name, kind=kind):
                    if kind == 'unreadable' and (os.name == 'nt' or os.geteuid() == 0):
                        continue
                    if kind == 'folder':
                        path.mkdir()
                    elif kind.endswith('link'):
                        try:
                            path.symlink_to(target if kind == 'link' else self.root / 'missing.json')
                        except OSError:
                            continue  # Windows without the symlink privilege
                    else:
                        path.write_bytes(b'{broken')
                        path.chmod(0 if kind == 'unreadable' else 0o600)
                    if kind == 'refused value':
                        self.refused(*flag, '--context-chars', '50')
                    else:
                        self.assertIn(name, self.refused(*flag, '--auto-sync', 'off'))
                    self.assertFalse(self.settings.exists())
                    path.rmdir() if kind == 'folder' else path.unlink()
        self.assertEqual(target.read_text(encoding='utf-8'), '{"schema": 1, "enabled": true}')

    def test_a_damaged_project_context_switch_is_named_like_the_others(self):
        path = self.state / 'project-context.json'
        for raw in (b'{broken', b'[true]', b'{"schema": 1, "enabled": "yes"}'):
            with self.subTest(raw):
                path.write_bytes(raw)
                current = self.cli('preferences')
                self.assertEqual(current['project_context'], 'off')
                self.assertIn(path.name, current.get('project_context_notice', ''))
                self.assertIn(path.name, human(current))
                self.assertEqual(path.read_bytes(), raw)
        path.write_bytes(b'{"enabled": true}')
        self.assertNotIn('project_context_notice', self.cli('preferences'))


class EncodingTest(PreferencesCase):
    def test_settings_files_with_a_byte_order_mark_are_accepted(self):
        self.state.mkdir()
        for path, raw in ((self.settings, b'{"auto_sync": false, "context_chars": 3000}'),
                          (self.layout, b'{"schema": 1, "daily_layout": "flat"}'),
                          (self.vault / '.beyin-note-language.json', b'"en"'),
                          (self.vault / '.beyin-person-template.json', b'{"schema": 1, "person_template": "off"}'),
                          (self.state / 'context-share.json', b'{"schema": 1, "context_share": "balanced"}')):
            path.write_bytes(BOM + raw + b'\n')
        self.assertEqual(prefs.read_context_share(self.state), ('balanced', True))
        shown = self.cli('preferences')
        self.assertEqual((shown['preferences']['auto_sync'], shown['preferences']['context_chars']), (False, 3000))
        self.assertEqual([shown[key] for key in ('daily_layout', 'note_language', 'person_template', 'context_share')],
                         ['flat', 'en', 'off', 'balanced'])
        self.assertNotIn('context_share_notice', shown)
        self.assertEqual(prefs.save(self.vault, {'interval_minutes': 10})['interval_minutes'], 10)
        self.assertEqual(prefs.read(self.vault)['context_chars'], 3000)
        self.assertFalse(self.settings.read_bytes().startswith(BOM))

    def test_a_damaged_file_keeps_its_name_and_the_kind_of_its_error(self):
        self.state.mkdir()
        nested = b'[' * 1200  # Malformed even on interpreters with a deeper JSON decoder.
        language, template = self.vault / '.beyin-note-language.json', self.vault / '.beyin-person-template.json'
        syntax, encoding = json.JSONDecodeError, UnicodeDecodeError
        for path, read, rows in (
                (self.settings, prefs.read, ((BOM + b'{"auto_sync": }', syntax),
                                             (BOM + BOM + b'{"auto_sync": false}', syntax),
                                             (b'\xff\xfe{', encoding), (b'\xef', encoding), (b'\xef\xbb', encoding),
                                             (nested, syntax), (BOM + nested, syntax))),
                (self.layout, prefs.read_daily_layout, ((b'\xef', encoding), (b'\xef\xbb', encoding),
                                                        (nested, syntax), (BOM + nested, syntax))),
                (language, prefs.read_note_language, ((b'\xef', encoding), (b'\xef\xbb', encoding))),
                (template, prefs.read_person_template, (
                    (BOM + BOM + b'{"schema": 1, "person_template": "off"}', ValueError), (b'\xff\xfe{', ValueError)))):
            for raw, kind in rows:
                with self.subTest(name=path.name, raw=raw[:30]):
                    path.write_bytes(raw)
                    with self.assertRaises(kind) as caught:
                        read(self.vault)
                    self.assertIn(path.name, str(caught.exception))
                    self.assertEqual(path.read_bytes(), raw)
        for raw in (BOM + BOM + b'{"schema": 1, "context_share": "balanced"}', nested, BOM + nested):
            with self.subTest(name='context-share.json', raw=raw[:30]):
                (self.state / 'context-share.json').write_bytes(raw)
                self.assertEqual(prefs.read_context_share(self.state), ('top', False))

    def test_help_is_written_as_utf8_on_a_legacy_code_page(self):
        # A piped Windows console uses the ANSI code page: the emoji in the --person-template help raised
        # UnicodeEncodeError. argparse also takes -h and any unambiguous prefix of --help.
        for encoding, flag in (('cp1252', '--help'), ('cp1254', '--help'), ('cp1254', '-h'), ('cp1254', '--hel')):
            with self.subTest(encoding=encoding, flag=flag):
                done = run_python(SOURCE, ['preferences', flag], self.root, inherited_env(PYTHONIOENCODING=encoding))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn('📋', done.stdout.decode('utf-8'))

    @unittest.skipIf(os.name == 'nt', 'requires a POSIX pseudo-terminal')
    def test_help_keeps_the_encoding_of_an_interactive_terminal(self):
        # A terminal on a legacy code page still gets its own bytes, and a character it cannot show is
        # replaced instead of raising.
        import errno
        import pty

        reader, writer = pty.openpty()
        with subprocess.Popen([sys.executable, str(SOURCE), 'preferences', '--help'],
                              env=inherited_env(PYTHONIOENCODING='cp1254'),
                              stdout=writer, stderr=subprocess.PIPE) as process:
            os.close(writer)
            chunks = []
            try:
                while chunk := os.read(reader, 65536):
                    chunks.append(chunk)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
            finally:
                os.close(reader)
            _, stderr = process.communicate(timeout=HANG_GUARD)
        shown = b''.join(chunks)
        self.assertEqual(process.returncode, 0, stderr.decode('utf-8', 'replace'))
        self.assertIn(b'--person-template', shown)
        self.assertNotIn('📋'.encode('utf-8'), shown)


class EnvironmentTest(PreferencesCase):
    # Read by the runtime yet never shown: a session identity and a file marker, not behavior toggles.
    NOT_TOGGLES = frozenset(('BEYIN_V3_SESSION_ID', 'BEYIN_V3_LEGACY_RETIRED'))

    def test_help_and_allowlist_name_exactly_the_toggles_the_runtime_reads(self):
        cli = script_module('beyin_v3')
        allowlisted = [name for name, _ in cli.ENV_OVERRIDE_VARS]
        quoted = re.compile(r"""['"](BEYIN_V3_[A-Z0-9_]+)['"]""")
        read = set()
        for folder in (ROOT / 'scripts', SCRIPTS):
            for path in sorted(folder.glob('*.py')):
                text = path.read_text(encoding='utf-8')
                if path == SOURCE:
                    head, _, rest = text.partition('ENV_OVERRIDE_VARS = (')
                    self.assertTrue(rest, 'allowlist definition moved')
                    text = head + rest.partition('\n)\n')[2]  # the allowlist itself reads nothing
                read.update(quoted.findall(text))
        # A new toggle must be added to the allowlist (and its help line); a removed one must leave it.
        self.assertEqual(sorted(allowlisted), sorted(read - self.NOT_TOGGLES))
        shown = self.run_cli('preferences', '--help').stdout
        self.assertEqual([name for name in allowlisted if name not in shown], [])
        self.assertIn('doctor', shown)
        self.assertNotRegex(shown, 'BEYIN_V3_SESSION_ID|BEYIN_INGEST_TOKEN')

    def test_preferences_reports_env_overrides_only_when_active(self):
        def shown(**env):
            args = ['--vault', self.vault, '--state', self.state, 'preferences']
            return json.loads(as_text(run_here(SOURCE, args, self.root, inherited_env(**env))).stdout)

        plain = shown()
        self.assertNotIn('env_overrides', plain)
        self.assertNotIn('Ortam ayarları (bilgi): ', human(plain))
        active = shown(BEYIN_V3_ABSTAIN_COVERAGE='0.6', BEYIN_V3_SECRET_TOKEN='should-not-appear')
        self.assertEqual(active['env_overrides'], {'BEYIN_V3_ABSTAIN_COVERAGE': '0.6'})
        self.assertIn('Ortam ayarları (bilgi): ', human(active))
        self.assertIn('ABSTAIN_COVERAGE=0.6', human(active))
        self.assertNotIn('should-not-appear', human(active))


class OpeningBudgetTest(PreferencesCase):
    def test_larger_opening_budget_is_machine_local_and_rollback_safe(self):
        # #140: the opening may use up to 24000 characters, but the vault preference range stays
        # 1000..12000: an older release would reject a wider value in every hook and command.
        threads = ''.join(f'- Konu {i}: açık iş maddesi ve bir sonraki adım burada duruyor.\n' for i in range(220))
        self.write_companion(Core='# Kimlik\nIDENTITY_CANARY\n', Threads='# Threads\n## Active Threads\n' + threads +
                             '- THREADS_TAIL_CANARY\n## Closed Threads\n')
        self.cli('preferences', '--context-mode', 'session', '--context-chars', '12000')
        short = self.opening()
        self.assertLessEqual(len(short), 12000)
        self.assertNotIn('THREADS_TAIL_CANARY', short)
        saved = self.cli('preferences', '--companion-context-chars', '24000')
        self.assertEqual(saved['companion_context'], {'context_chars': 24000})
        path = self.state / 'companion-context.json'
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'schema': 1, 'context_chars': 24000})
        stored = json.loads(self.settings.read_text(encoding='utf-8'))
        self.assertEqual(set(stored), set(prefs.PROFILES['normal']), 'no new vault preference field')
        self.assertEqual(stored['context_chars'], 12000, 'vault range unchanged for older releases')
        # A client without a known cut-off receives the larger opening; Codex stays below its own (#175).
        text = self.opening('opencode')
        self.assertGreater(len(text), 12000)
        self.assertLessEqual(len(text), 24000)
        self.assertIn('THREADS_TAIL_CANARY', text)
        self.assertLessEqual(len(self.opening().encode('utf-8')), 10000)
        # A damaged file falls back to context_chars; the opening is never lost.
        path.write_text('{broken', encoding='utf-8')
        fallback = self.opening()
        self.assertLessEqual(len(fallback), 12000)
        self.assertIn('IDENTITY_CANARY', fallback)
        self.assertIn('companion_context_notice', self.cli('preferences'))

    def full_companion(self, text):
        cards = '\n'.join(f'## 2026-12-{day:02d} 10:00 · iş · {day:08x}\n{text * 12}\n' for day in range(20, 10, -1))
        topics = '\n'.join(f'### Konu {number}\n- {text * 4}\n- Sıradaki adım: {text * 3}\n' for number in range(30))
        self.write_companion(Core='# Kimlik\n' + f'- {text}\n' * 200, Kurallar='# Kurallar\n' + f'- {text}\n' * 90,
                             Last_Session='# Son oturum\n' + cards, Threads='# Threads\n## Active Threads\n' + topics)

    def test_where_no_size_was_chosen_known_clients_open_with_more_room(self):
        # #1239: 8000 characters for the clients whose own limit is known. No file records the
        # default, and any saved size (0 and a saved default included) keeps what it gave before.
        self.full_companion('kısa ve somut bir madde ')
        for harness in ('claude', 'codex'):
            self.assertTrue(7000 < len(self.opening(harness)) <= 8000, harness)
        self.assertLessEqual(len(self.opening('opencode')), 5000)
        self.assertEqual(self.cli('doctor')['companion_opening']['budget'], 8000)
        shown = self.cli('preferences')
        self.assertEqual((shown['companion_context'], shown['companion_context_default']), ({'context_chars': 0}, 8000))
        chosen = self.state / 'companion-context.json'
        self.assertFalse(chosen.exists() or self.settings.exists())
        self.cli('preferences', '--companion-context-chars', '0')
        self.assertLessEqual(len(self.opening('claude')), 5000)
        chosen.unlink()
        saved = self.cli('preferences', '--secret-filter', 'on')  # stores context_chars 5000 as well
        self.assertIn('--companion-context-chars 8000', saved['companion_context_notice'])
        self.assertLessEqual(len(self.opening('claude')), 5000)
        again = self.cli('preferences', '--secret-filter', 'off')
        self.assertNotIn('companion_context_notice', again)
        self.assertNotIn('companion_context_default', again)

    def test_the_wider_opening_stays_below_the_client_cutoff_in_any_script(self):
        for text, harness, encoding, unit in (('🎯🧪 ', 'claude', 'utf-16-le', 2), ('決定資料', 'codex', 'utf-8', 1)):
            self.full_companion(text)
            shown = self.opening(harness)
            self.assertLessEqual(len(shown.encode(encoding)) // unit, 10000, harness)
            self.assertIn('Threads.md]', shown)

    def test_a_context_stays_below_the_cutoff_of_its_client(self):
        # #175: Claude Code files an additionalContext over 10,000 characters away and shows only a
        # ~2,000 character preview, so a 24000 opening hid Last-Session, Threads and Journal.
        def fill(head, line, size):
            return head + line * ((size - len(head)) // len(line))

        self.write_companion(
            Core=fill('# Kimlik\nMARK-CORE\n', 'Kısa ve somut konuşuruz.\n', 900),
            Kurallar=fill('# Kurallar\nMARK-KURALLAR\n', '- Önce sonucu söyle, sonra kaynağı.\n', 2700),
            Last_Session=fill('# Son oturum\n## 2026-09-30 18:30 · Deneme\nMARK-LAST\n',
                              'Etiket taslağı bitti; ambalaj ölçüsü açık.\n', 2600),
            Threads=fill('# Threads\n## Active Threads\nMARK-THREADS\n',
                         'Sonraki adım ölçüm; açık soru süre ve malzeme payı.\n', 6000),
            Journal=fill('# Journal\n## 2026-09-30 18:00 Gözlem\nMARK-JOURNAL\n',
                         'Küçük partide takip çizelgesi işe yaradı.\n', 6000))
        (self.vault / 'Ambalaj.md').write_text('# Ambalaj\n' + 'ambalaj ölçüsü etiket taslağı kutu. ' * 300,
                                               encoding='utf-8')
        self.cli('sync')
        self.cli('preferences', '--context-mode', 'turn', '--context-chars', '12000')
        saved = self.cli('preferences', '--companion-context-chars', '24000')
        self.assertIn('9500', saved['client_context_notice'])
        for event, prompt in (('SessionStart', None), ('UserPromptSubmit', 'nerede kalmıştık')):
            # Claude Code measures JavaScript string length (the folder emoji counts twice);
            # Codex measures UTF-8 bytes (2,500 tokens of 4 bytes), where ş and ı take two.
            for harness, encoding, unit in (('claude', 'utf-16-le', 2), ('codex', 'utf-8', 1)):
                with self.subTest(event=event, harness=harness):
                    text = self.opening(harness, event, prompt)
                    size = len(text.encode(encoding)) // unit
                    self.assertLessEqual(size, 10000)
                    self.assertGreater(size, 9000, 'the room under the cut-off is still used')
                    for mark in ('CORE', 'KURALLAR', 'LAST', 'THREADS', 'JOURNAL'):
                        self.assertIn('MARK-' + mark, text)
            # Other clients keep the budget the user chose.
            self.assertGreater(len(self.opening('opencode', event, prompt)), 10000)
        # An ordinary turn uses the same ceiling (context_chars may be 12000).
        text = self.opening('claude', 'UserPromptSubmit', 'ambalaj ölçüsü etiket taslağı')
        self.assertIn('Ambalaj.md', text)
        self.assertLessEqual(len(text), 9500)
        self.assertNotIn('client_context_notice', self.cli('preferences', '--context-chars', '5000',
                                                           '--companion-context-chars', '9000'))

    def test_client_budget_and_fit(self):
        for harness, budget, expected in (('claude', 24000, 9500), ('codex', 24000, 9500), ('codex', 5000, 5000)):
            self.assertEqual(companion.client_budget(harness, budget), expected)
        for harness in ('antigravity', 'hermes', 'opencode', 'omp'):
            self.assertEqual(companion.client_budget(harness, 24000), 24000)
            self.assertEqual(companion.fit_client(harness, '🔮' * 9500), '🔮' * 9500)
        for harness, tail, encoding, unit, room in (
                ('claude', '🔮' * 600, 'utf-16-le', 2, 1), ('codex', '🔮' * 600, 'utf-8', 1, 3),
                ('codex', 'ş' * 1200, 'utf-8', 1, 3), ('codex', 'ı' * 501, 'utf-8', 1, 3)):
            with self.subTest(harness=harness, tail=tail[0]):
                fitted = companion.fit_client(harness, 'a' * 9000 + tail)
                self.assertIn(len(fitted.encode(encoding)) // unit, range(10000 - room, 10001))
                self.assertTrue(fitted.startswith('a' * 9000))
        self.assertEqual(companion.fit_client('codex', 'ş' * 5000), 'ş' * 5000)


class AutomaticWorkTest(PreferencesCase):
    """What a profile lets the hooks do by themselves."""

    def claim(self, event, now, settings=prefs.PROFILES['economical'], state=None, **options):
        return prefs.claim_check(state or self.state, settings, event, now=now, **options)

    def queue(self):
        return list((self.state / 'hook-queue').glob('*.json'))

    def test_manual_hooks_do_not_enqueue_or_inject_across_clients(self):
        prefs.save(self.vault, {}, 'manual')
        for harness in ('codex', 'claude', 'antigravity'):
            result = self.hook('PreInvocation' if harness == 'antigravity' else 'SessionStart', harness)
            self.assertEqual({'hookSpecificOutput', 'injectSteps'} & set(result), set())
            self.hook('Stop', harness)
        self.assertEqual(self.queue(), [])

    def test_economical_injects_only_start_and_caps_entire_context(self):
        prefs.save(self.vault, {}, 'economical')
        self.assertEqual(self.hook('UserPromptSubmit'), {})
        text = self.opening()
        self.assertIn('Receipt session=', text)
        self.assertLessEqual(len(text), 2000)

    def test_manual_explicit_context_still_refreshes_current_source(self):
        prefs.save(self.vault, {}, 'manual')
        note = self.vault / 'choice.md'
        note.write_text('Synthetic project format CSV.', encoding='utf-8')
        self.cli('sync')
        note.write_text('Synthetic project format JSON.', encoding='utf-8')
        result = json.dumps(self.cli('context', 'Synthetic project format'))
        self.assertIn('JSON', result)
        self.assertNotIn('CSV', result)

    def test_started_worker_respects_disable_but_explicit_drain_is_available(self):
        self.hook('Stop')
        prefs.save(self.vault, {}, 'manual')
        self.assertTrue(self.hook('Stop', 'codex', '--worker')['paused'])
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.hook('Stop', 'codex', '--drain-queue')['pending'], 0)

    def test_interval_atomic_and_new_session_or_failure_refreshes(self):
        reason = []
        self.assertTrue(self.claim('Stop', 1000, skip_reason=reason))
        self.assertEqual(reason, [])
        self.assertFalse(self.claim('Stop', 1899, skip_reason=reason))
        self.assertEqual(reason, [prefs.SKIP_INTERVAL])
        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed = list(pool.map(lambda _: self.claim('Stop', 1900), range(4)))
        self.assertEqual(sum(claimed), 1)
        self.assertTrue(self.claim('SessionStart', 1901))
        (self.state / 'hook-error.json').write_text('{}')
        self.assertTrue(self.claim('Stop', 1902))
        self.assertFalse(self.claim('SessionStart', 2900, prefs.PROFILES['manual']))

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'a read-only directory needs POSIX permissions and a non-root user')
    def test_unwritable_state_skips_the_check_instead_of_failing(self):
        # No automatic check this turn, and the previous index still answers the turn (#417).
        parent = self.root / 'locked'
        parent.mkdir()
        self.state.mkdir()
        for folder in (self.state, parent):
            folder.chmod(0o555)
            self.addCleanup(folder.chmod, 0o755)
        self.assertFalse(self.claim('Stop', 1000))
        # A runtime directory that cannot be created at all is the same refusal, not a crash.
        self.assertFalse(self.claim('Stop', 1000, state=parent / 'state'))
        self.assertFalse((parent / 'state').exists())

    def test_locked_cadence_record_skips_the_check_and_says_that_it_is_a_refusal(self):
        # Another client holds the shared record. A permanent refusal must not read as the user's own interval.
        self.assertTrue(self.claim('SessionStart', 1000))
        reason = []
        with closing(sqlite3.connect(self.state / 'check-cadence.sqlite3', timeout=0)) as holder, holder:
            holder.execute('BEGIN IMMEDIATE')
            self.assertFalse(self.claim('Stop', 1001, skip_reason=reason))
        self.assertEqual(reason, [prefs.SKIP_REFUSED])
        # The released lock leaves a usable record: the next due check still claims it.
        self.assertTrue(self.claim('Stop', 1900))

    def test_a_broken_cadence_record_stays_visible(self):
        # Only locks and write refusals are skipped; anything else would disable the interval for good.
        self.state.mkdir()
        with closing(sqlite3.connect(self.state / 'check-cadence.sqlite3')) as db, db:
            db.execute('CREATE TABLE cadence (id INTEGER PRIMARY KEY, other REAL)')
        with self.assertRaises(sqlite3.OperationalError):
            self.claim('Stop', 1000)
        path = self.root / 'state-file'
        path.write_text('not a directory', encoding='utf-8')
        with self.assertRaises(OSError):
            self.claim('Stop', 1000, state=path)


class ContextFillTest(PreferencesCase):
    def setUp(self):
        super().setUp()
        self.path = self.state / 'context-fill.json'
        self.state.mkdir()

    def test_context_fill_is_saved_shown_and_fails_open_when_damaged(self):
        def config(enabled, first, repeat):
            return {'enabled': enabled, 'first_threshold': first, 'repeat_threshold': repeat}

        current = self.cli('preferences')
        self.assertEqual((current['status'], current['context_fill']), ('current', config(False, 150000, 75000)))
        self.assertNotIn('context_fill_notice', current)
        self.assertFalse(self.path.exists())
        for line in ('Kişi şablonu: otomatik (seed)', 'Oturum hedefi: kapalı', 'Receipt hatırlatma bildirimi: kapalı',
                     'Bağlam doluluk hatırlatması: kapalı'):
            self.assertIn(line, human(current))

        saved = self.cli('preferences', '--context-fill', 'on',
                         '--context-fill-first', '120000', '--context-fill-repeat', '60000',
                         '--person-template', 'off', '--session-goal', 'on', '--receipt-notice', 'on')
        self.assertEqual((saved['status'], saved['context_fill']), ('saved', config(True, 120000, 60000)))
        reloaded = self.cli('preferences')
        self.assertEqual((reloaded['status'], reloaded['context_fill']), ('current', saved['context_fill']))
        for line in ('Kişi şablonu: kapalı (off)', 'Oturum hedefi: açık', 'Receipt hatırlatma bildirimi: açık',
                     'Bağlam doluluk hatırlatması: açık (ilk eşik 120000, tekrar 60000 token)'):
            self.assertIn(line, human(reloaded))

        self.path.write_bytes(BOM + json.dumps(config(True, 140000, 70000)).encode())
        with_bom = self.cli('preferences')
        self.assertEqual(with_bom['context_fill'], config(True, 140000, 70000))
        self.assertNotIn('context_fill_notice', with_bom)

        self.path.write_bytes(b'{broken context-fill')
        damaged = self.cli('preferences')
        self.assertFalse(damaged['context_fill']['enabled'])
        self.assertIn(self.path.name, damaged.get('context_fill_notice', ''))
        self.assertIn(self.path.name, human(damaged))
        self.assertEqual(self.path.read_bytes(), b'{broken context-fill')
        self.assertFalse(cf.load_config(self.state)['enabled'])
        self.assertEqual(self.cli('doctor').get('context_fill', {}).get('status'), 'invalid')

    def assert_neither_read_nor_replaced(self, state=None):
        enabled = dict(cf.DEFAULT_CONFIG, enabled=True)
        self.assertEqual(cf.read_config(self.state), (cf.DEFAULT_CONFIG, False))
        with self.assertRaises(ValueError):
            cf.save_config(state or self.state, enabled)

    def test_context_fill_rejects_out_of_contract_oversized_and_redirected_files(self):
        for label, raw in {'unknown key': b'{"enabled": true, "extra": 1}',
                           'above range': b'{"enabled": true, "first_threshold": 1000001}',
                           'oversized': b'{"enabled": true}' + b' ' * 4096,
                           'below range': b'{"enabled": true, "first_threshold": 999}',
                           'float threshold': b'{"enabled": true, "repeat_threshold": 75000.0}'}.items():
            with self.subTest(label):
                self.path.write_bytes(raw)
                self.assert_neither_read_nor_replaced()
                self.assertFalse(cf.load_config(self.state)['enabled'])
                self.assertEqual(cf.get_doctor_status(self.state)['status'], 'invalid')
                self.assertEqual(self.path.read_bytes(), raw)
        self.path.unlink()
        self.path.mkdir()
        self.assert_neither_read_nor_replaced()
        self.assertTrue(self.path.is_dir())
        self.path.rmdir()
        outside, redirected = self.root / 'outside', self.root / 'redirected-state'
        outside.mkdir()
        target = outside / 'fill.json'
        target.write_text('{"enabled": true, "first_threshold": 120000}', encoding='utf-8')
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest('symlinks unavailable')
        self.assert_neither_read_nor_replaced()
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_text(encoding='utf-8'), '{"enabled": true, "first_threshold": 120000}')
        # A redirected runtime state folder is never written through.
        redirected.symlink_to(outside, target_is_directory=True)
        self.assert_neither_read_nor_replaced(redirected)
        self.assertEqual(list(outside.iterdir()), [target])

    def test_session_progress_with_a_byte_order_mark_is_kept(self):
        digest = cf._session_digest('session-kasa-Sule')
        progress = {'tokens': 165000, 'last_reminded_at': 1700000000.0, 'last_reminded_tokens': 160000,
                    'reminders_sent': 2, 'checkpoint_step': 42}
        folder = self.state / cf.CONTEXT_FILL_DIR
        folder.mkdir()
        (folder / f'{digest}.json').write_text(json.dumps(progress), encoding='utf-8-sig')
        loaded = cf.load_session_state(self.state, digest)
        self.assertEqual({key: loaded[key] for key in progress}, progress)


if __name__ == '__main__':
    unittest.main()
