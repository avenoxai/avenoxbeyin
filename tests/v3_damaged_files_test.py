"""One damaged settings, state or input file: the command that needs it names the file, says what is wrong
and gives the next step; doctor names it and goes on, the hook withholds context, and a repair loses nothing."""
from contextlib import closing
import errno
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, changed_runtime_release, install, isolated_env,
                                patient_hook, run_python, snapshot)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_files as files
import beyin_v3_update as updater
import beyin_v3_user_launcher as launcher

PRIVATE = 'GIZLIMETIN'  # stands for note text: no message may repeat what a file holds
WRONG = 'geçersiz ya da eksik bir değer içeriyor'
BREAKAGES = {  # breakage -> (content, or None for a folder; what the sentence says)
    'empty': (b'', 'boş'),
    'cut off': (b'{"' + PRIVATE.encode() + b'": "' + PRIVATE.encode(), 'geçerli JSON değil (satır 1, sütun '),
    'wrong type': (b'["' + PRIVATE.encode() + b'"]', WRONG),
    'wrong encoding': (('{"ğ": "' + PRIVATE + '"}').encode('utf-16'), 'UTF-8 kodlamasında değil'),
    'folder': (None, 'bir dosya değil, klasör'),
}
STARTED = set()  # commands that ran in a process of their own


def beyin(vault, env, *args, payload=None):
    """The first call of each command is a real process, the later ones run in this one."""
    command = next(str(arg) for arg in args if not str(arg).startswith('--'))
    if command not in STARTED:
        STARTED.add(command)
        return run_python(vault / 'beyin.py', args, vault, env, payload)
    if payload is None:
        return beyin_here(vault, env, *args)
    return run_here(vault / 'beyin.py', args, vault, env, payload)


def only(*names):
    return {name: BREAKAGES[name] for name in names}


def cli_module():
    spec = importlib.util.spec_from_file_location('damaged_files_cli', ROOT / 'scripts/beyin_v3.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def setUpModule():
    tmp = tempfile.TemporaryDirectory(prefix='v3-damaged-files-')
    unittest.addModuleCleanup(tmp.cleanup)
    root = InstalledVault.root = Path(tmp.name).resolve()
    InstalledVault.vault, InstalledVault.state, InstalledVault.home = root / 'vault', root / 'state', root / 'home'
    InstalledVault.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
    InstalledVault.vault.mkdir()
    install(InstalledVault.vault, InstalledVault.state, InstalledVault.env).check_returncode()


class InstalledVault(unittest.TestCase):
    """One installed vault for the module; every test puts back the file it breaks."""

    def beyin(self, *args, payload=None):
        return beyin(self.vault, self.env, *args, payload=payload)

    def break_file(self, path, raw):
        """Put raw (None: a folder) in the place of path until the test, or the block, ends."""
        aside = None
        if path.exists():
            aside = path.with_name(path.name + '.aside')
            os.replace(path, aside)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir() if raw is None else path.write_bytes(raw)

        def restore():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
            if aside is not None:
                os.replace(aside, path)
        return restore

    def check(self, path, run, *, breakages=BREAKAGES, step='', code=1, skip=()):
        for name, (raw, problem) in breakages.items():
            if name in skip:
                continue
            with self.subTest(file=path.name, breakage=name):
                restore = self.break_file(path, raw)
                try:
                    done = run()
                finally:
                    restore()
                text = (done.stderr or done.stdout).decode('utf-8')
                self.assertEqual(done.returncode, code, text)
                error = json.loads(text)
                self.assertEqual(Path(error['file']).name, path.name)
                self.assertIn(path.name + ' ' + problem, error['hint'])
                self.assertIn(step, error['hint'])
                self.assertNotIn(PRIVATE, error['hint'])
                self.assertNotIn('Traceback', text)


class ExplainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-explain-')
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'ayar.json'

    def hint(self, exc=None):
        with self.assertRaises(type(exc or ValueError())) as caught, files.about(self.path):
            raise exc or ValueError('refused')
        found = files.explain(caught.exception)
        self.assertEqual(found['file'], str(self.path))
        return found['hint']

    def test_each_breakage_has_its_own_sentence_and_one_step(self):
        self.assertIn('ayar.json bulunamadı. ', self.hint())
        for name, (raw, problem) in BREAKAGES.items():
            with self.subTest(name):
                if self.path.exists():
                    self.path.unlink()
                self.path.mkdir() if raw is None else self.path.write_bytes(raw)
                hint = self.hint()
                self.assertIn('ayar.json ' + problem, hint)
                self.assertTrue(hint.endswith(files.RETRY), hint)
                self.assertNotIn(PRIVATE, hint)

    def test_newer_file_huge_file_and_merge_markers(self):
        for raw, problem in ((b'{"schema": 99}', 'daha yeni bir Beyin sürümünden (şema 99). ' + files.UPDATE),
                             (b' ' * files.LIMIT + b'{}', 'beklenenden çok büyük'),
                             (b'<<<<<<< HEAD\n{}\n=======\n{}\n>>>>>>> x\n', 'git çakışma işaretleri içeriyor'),
                             (b'[' * 200_000, 'geçerli JSON değil')):
            with self.subTest(problem):
                self.path.write_bytes(raw)
                self.assertIn('ayar.json ' + problem, self.hint())

    def test_missing_field_is_named(self):
        self.path.write_bytes(b'{"schema": 1}')
        self.assertIn('ayar.json eksik: "vault" alanı yok', self.hint(KeyError('vault')))

    def test_unreadable_file_asks_for_the_permission(self):
        self.path.write_bytes(b'{}')
        with patch('builtins.open', side_effect=PermissionError(13, 'Permission denied')):
            hint = self.hint()
        self.assertEqual(hint, 'ayar.json okunamadı: okuma izni yok. Dosyanın okuma iznini geri verin, '
                               'sonra komutu yeniden çalıştırın.')

    def test_a_write_that_failed_does_not_blame_a_healthy_file(self):
        self.path.write_bytes(b'{}')
        for code in (errno.ENOSPC, errno.EROFS, errno.EACCES):
            for name in (self.path, self.path.with_name('.beyin-gecici')):
                error = OSError(code, os.strerror(code), str(name))
                error.beyin_file = str(name)
                with self.subTest(code=code, name=name.name):
                    self.assertEqual(files.explain(error), {})
        error = OSError(errno.ENOSPC, 'No space left on device', str(self.path))
        for raw in (b'', b'\xff', b'{'):  # what the file holds did not stop the write
            with self.subTest(raw=raw):
                self.path.write_bytes(raw)
                self.assertEqual(files.explain(error), {})
        error = PermissionError(13, 'in use', str(self.path))
        error.winerror = 32  # held for reading as well: no permission is missing
        with patch('builtins.open', side_effect=PermissionError(13, 'Permission denied')):
            self.assertEqual(files.explain(error), {})
        self.path.unlink()
        self.path.mkdir()  # no wait helps here
        self.assertIn('klasör', files.explain(error)['hint'])

    def test_a_large_record_is_still_read(self):
        path = self.path.with_name('v3-install.json')
        path.write_bytes(b' ' * files.LIMIT + b'{"files":')
        with self.assertRaises(ValueError) as caught, files.about(path):
            raise ValueError('refused')
        self.assertIn('geçerli JSON değil (satır 1', files.explain(caught.exception)['hint'])

    def test_windows_refuses_a_folder_with_the_code_of_a_missing_permission(self):
        cli, state = cli_module(), self.path.parent.resolve() / 'state'
        (state / 'jev.json').mkdir(parents=True)

        def refused(path):
            return PermissionError(errno.EACCES, 'Permission denied', str(path))

        self.assertFalse(cli.state_write_refused(refused(state / 'jev.json'), state))
        self.assertIn('jev.json bir dosya değil, klasör', files.explain(refused(state / 'jev.json'), state)['hint'])
        for path in (state, state / 'kapi.json'):  # the folder itself, a file that is not there: a permission
            self.assertTrue(cli.state_write_refused(refused(path), state))

    def test_dangling_link(self):
        try:
            self.path.symlink_to(self.path.with_name('yok.json'))
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlink unavailable: ' + str(exc))
        self.assertIn('ayar.json olmayan bir dosyayı gösteren bir bağlantı', self.hint())

    def test_an_error_about_no_file_gets_no_sentence(self):
        for exc in (ValueError('invalid note title'), KeyError('x'), OSError(28, 'No space left on device'),
                    PermissionError(13, 'Permission denied', str(self.path.parent))):
            with self.subTest(exc=exc):
                self.assertEqual(files.explain(exc), {})

    def test_the_innermost_reader_names_the_file(self):
        with self.assertRaises(ValueError) as caught, files.about('dis.json'), files.about(self.path):
            raise ValueError('refused')
        self.assertEqual(caught.exception.beyin_file, str(self.path))


class SettingsFileTest(InstalledVault):
    def test_vault_settings(self):
        for name, args, step in (
                ('.beyin-projects.json', ('context', 'elma'), files.RETRY),
                ('.beyin-projects.json', ('project-scope', 'prune'), files.RETRY),
                ('.beyin-projects.json', ('context', 'elma', '--project', 'p'), files.RETRY),
                ('.beyin-workspaces.json', ('context', 'elma'), files.RETRY),
                ('knowledge/v3/query-aliases.json', ('context', 'elma'), files.DEFAULTS)):
            self.check(self.vault / name, lambda: self.beyin('--json', *args), step=step,
                       skip=('wrong encoding',) if name.startswith('knowledge') else ())  # that reader takes UTF-16

    def test_preferences_that_a_profile_cannot_replace(self):
        path = self.vault / '.beyin-preferences.json'
        self.check(path, lambda: self.beyin('--json', 'preferences', '--profile', 'normal'),
                   breakages=only('folder'), step='başka bir yere taşıyın, sonra')
        self.addCleanup(self.break_file(path, b'{'))
        error = json.loads(self.beyin('--json', 'preferences').stderr)
        self.assertEqual(error['file'], str(path))
        self.assertIn('--profile normal', error['hint'])

    def test_runtime_pin(self):
        self.check(self.vault / '.beyin-runtime.json', lambda: self.beyin('--json', 'sync'), step=files.REINSTALL,
                   skip=('wrong type',))  # without a state path the default folder is used, as before

    def test_state_settings_named_only_by_their_message(self):
        for name, args in (('companion-context.json', ('preferences', '--companion-context-chars', '2000')),
                           ('hygiene.json', ('preferences', '--word-cap-warning', 'on')),
                           ('context-share.json', ('preferences', '--context-share', 'top'))):
            self.check(self.state / name, lambda: self.beyin('--json', *args), step=files.DEFAULTS)

    def test_human_output_shows_the_sentence_in_turkish_and_the_place(self):
        path = self.vault / '.beyin-projects.json'
        self.addCleanup(self.break_file(path, b''))
        done = self.beyin('context', 'elma', '--human')
        text = done.stderr.decode('utf-8').replace('\r\n', '\n')
        self.assertEqual(done.returncode, 1, text)
        self.assertIn('\n.beyin-projects.json boş. ' + files.RETRY + '\nDosya: ' + str(path) + '\n', text)

    def test_unfinished_installation_keeps_its_message(self):
        path = self.vault / '.beyin-runtime.json'
        self.addCleanup(self.break_file(path, b''))
        path.unlink()
        error = json.loads(self.beyin('--json', 'sync').stderr)
        self.assertEqual(sorted(error), ['error', 'message'])

    def test_interrupted_update_without_the_shared_module_still_reports(self):
        module = self.vault / '.claude/scripts/beyin_v3_files.py'
        aside = self.root / 'files.aside'
        os.replace(module, aside)
        self.addCleanup(os.replace, aside, module)
        self.addCleanup(self.break_file(self.vault / '.beyin-projects.json', b''))
        done = self.beyin('--json', 'context', 'elma')
        self.assertEqual(done.returncode, 1)
        self.assertIn('invalid project scopes file', json.loads(done.stderr)['message'])


class InputFileTest(InstalledVault):
    def test_json_and_text_inputs(self):
        path = self.root / 'girdi.json'
        breakages = only('empty', 'cut off', 'wrong encoding', 'folder')
        for args in (('ingest', '--file', str(path)), ('checkpoint', '--dry-run', '--file', str(path)),
                     ('receipt', '--file', str(path)), ('context', '--file', str(path)),
                     ('jev-review', '--project', 'p', '--file', str(path))):
            with self.subTest(args[0]):
                self.check(path, lambda: self.beyin('--json', *args), breakages=breakages, step=files.INPUT)
        self.check(path, lambda: self.beyin('--json', 'receipt', '--event-id', 'x', '--ref', 'a.md',
                                            '--summary-file', str(path)),
                   breakages=only('wrong encoding', 'folder'), step=files.INPUT)

    def test_a_refused_request_says_which_file_was_read(self):
        path = self.root / 'girdi.json'
        path.write_text('{"text": "' + PRIVATE + '"}', encoding='utf-8')
        self.addCleanup(path.unlink)
        done = self.beyin('--json', 'ingest', '--file', str(path))
        error = json.loads(done.stderr)
        self.assertEqual((done.returncode, error['message'], error['file']), (1, 'record id required', str(path)))
        self.assertIn('girdi.json', error['hint'])
        self.assertNotIn(PRIVATE, done.stderr.decode('utf-8'))

    def test_standard_input(self):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), '--json', 'ingest', '--file', '-'],
                              cwd=self.vault, env=self.env, input=b'{"' + PRIVATE.encode(), capture_output=True)
        error = json.loads(done.stderr)
        self.assertEqual((done.returncode, error['error'], error['file']), (1, 'JSONDecodeError', 'standart girdi'))
        self.assertIn('geçerli JSON değil (satır 1, sütun 2)', error['hint'])
        self.assertNotIn(PRIVATE, done.stderr.decode('utf-8'))


class StateFileTest(InstalledVault):
    def test_damaged_chat_trace_setting_is_not_reported_as_plain_off(self):
        write = lambda: self.beyin('--json', 'chat-trace', 'write', '--harness', 'claude', '--session', 'a' * 24,
                                   '--text', 'x')
        self.assertEqual(sorted(json.loads(write().stderr)), ['error', 'message'])  # off, nothing damaged
        self.check(self.state / 'chat-trace.json', write, step='beyin.py chat-trace on')

    def test_mutation_queue_and_jev_and_backfill(self):
        self.check(self.state / 'jev.json', lambda: self.beyin('--json', 'jev', 'on'), step=files.DEFAULTS)
        self.assertEqual(self.beyin('--json', 'mutation-queue', '--enable').returncode, 0)
        self.check(self.state / 'mutation-queue.jsonl', lambda: self.beyin('--json', 'mutation-queue', '--list'),
                   breakages=dict(only('wrong encoding'), torn=(b'{"' + PRIVATE.encode() + b'\n', WRONG)),
                   step=files.RETRY)

    def test_index_that_is_a_folder(self):
        self.check(self.state / 'memory.sqlite3', lambda: self.beyin('--json', 'sync'), breakages=only('folder'),
                   step='beyin.py sync')

    def test_selftest_questions(self):
        path = self.vault / 'knowledge/v3/selftest.json'
        self.check(path, lambda: self.beyin('--json', 'selftest'), code=0, skip=('folder',))
        self.check(path, lambda: self.beyin('--json', 'selftest', '--add-question', 'x', '--source', 'AGENTS.md'),
                   skip=('folder',))

    def test_ledgers_counters_and_literals(self):
        self.check(self.state / 'secret-patterns.txt', lambda: self.beyin('--json', 'learn', '--candidate', 'elma'),
                   breakages=only('wrong encoding'))
        self.check(self.state / 'note-usage.sqlite3', lambda: self.beyin('--json', 'feedback', '--list'),
                   breakages={'wrong type': (b'x' * 5000, WRONG)}, step='baştan başlar')
        for name in ('index.json', 'index-root.json'):
            self.check(self.state / name, lambda: self.beyin('--json', 'journey'),
                       breakages=only('cut off'), step=files.RETRY)

    def test_a_hook_group_without_a_list_is_passed_over(self):
        self.addCleanup(self.break_file(self.vault / '.codex/hooks.json', b'{"hooks": {"Stop": [{"hooks": null}]}}'))
        for command in ('hook-reconcile', 'doctor'):
            done = self.beyin('--json', command)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_hook_reconcile_and_doctor_with_wrong_types(self):
        for path in (self.vault / '.codex/hooks.json', self.state / 'v3-install.json'):
            self.check(path, lambda: self.beyin('--json', 'hook-reconcile'), breakages=only('wrong type'))
        self.addCleanup(self.break_file(self.state / 'v3-install.json', b'{"files": "x"}'))
        done = self.beyin('--json', 'doctor')
        self.assertIn('v3-install.json', [item['file'] for item in json.loads(done.stdout)['damaged_files']])


class ClientFileTest(InstalledVault):
    def test_kapi_registry_and_record(self):
        project = self.root / 'proje'
        project.mkdir(exist_ok=True)
        for name, args, step in (('kapi.json', ('ayir', str(project)), 'beyin.py bagla'),
                                 ('kapi.json', ('kapi', 'baglam', str(project)), 'beyin.py bagla'),
                                 ('kapi-kur.json', ('kapi', 'kaldir'), files.RETRY)):
            self.check(self.state / name, lambda: self.beyin('--json', *args), step=step)
        self.addCleanup(self.break_file(self.state / 'kapi.json', b'{"schema": 9}'))
        done = self.beyin('ayir', str(project), '--human')
        self.assertIn('kapi.json daha yeni bir Beyin sürümünden (şema 9). ' + files.UPDATE,
                      done.stderr.decode('utf-8'))

    def test_client_settings_of_the_bridge(self):
        project = self.root / 'proje'
        project.mkdir(exist_ok=True)
        self.check(self.home / '.claude/settings.json',
                   lambda: self.beyin('--json', 'bridge', '--harness', 'claude', '--install',
                                      '--project-root', project),
                   breakages=dict(BREAKAGES, hooks=(b'{"hooks": []}', WRONG)))

    def test_launcher_settings(self):
        config = self.home / ('AppData/Local/Beyin' if os.name == 'nt' else '.local') / 'beyin-launcher.json'
        config.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(self.break_file(config, b'{'))
        done = self.beyin('launcher', 'status')
        self.assertEqual(done.returncode, 1)
        self.assertIn(config.name + ' geçerli JSON değil', done.stderr.decode('utf-8'))

    def test_launcher_settings_in_process(self):
        config = self.root / 'launcher.json'
        with patch.object(launcher, 'directories', return_value=(self.root, config)):
            for name in ('empty', 'cut off', 'wrong type', 'wrong encoding'):
                with self.subTest(name):
                    config.write_bytes(BREAKAGES[name][0])
                    with self.assertRaises(ValueError) as caught:
                        launcher.manage(self.vault, ['status'], report=False)
                    self.assertIn('launcher.json ' + BREAKAGES[name][1], files.explain(caught.exception)['hint'])


class InstallerFileTest(InstalledVault):
    def installer(self, *args):
        run = run_here if 'installer' in STARTED else run_python
        STARTED.add('installer')
        return run(INSTALLER, ('--vault', self.vault, '--state', self.state, *args), self.root, self.env)

    def test_settings_the_installer_reads(self):
        for name, step in (('.beyin-exclusions.json', files.RETRY), ('.beyin-person-template.json', files.DEFAULTS),
                           ('.claude/settings.local.json', files.RETRY), ('.codex/hooks.json', files.RETRY)):
            self.check(self.vault / name, lambda: self.installer('--plan'), step=step)
        self.check(self.state / 'v3-install.json', lambda: self.installer('--plan'), step=files.REINSTALL)
        self.check(self.vault / '.codex/hooks.json', lambda: self.installer('--plan'), breakages={
            'no command': (b'{"hooks": {"Stop": [{"hooks": [{"command": null}]}]}}', WRONG)})

    def test_a_changed_managed_file_comes_with_the_next_step(self):
        path = self.vault / '.beyin-runtime.json'
        restore = self.break_file(path, b'')
        try:
            done, repaired = self.installer(), self.installer('--restore-changed')
            pin = json.loads(path.read_bytes())
        finally:
            restore()
        self.assertEqual(done.returncode, 1)
        self.assertRegex(json.loads(done.stderr)['message'], r'^Reinstall conflict: managed file changed '
                         r'\.beyin-runtime\.json \(content differs\)\. Nothing was changed: .*--restore-changed')
        self.assertEqual((repaired.returncode, pin['state']), (0, str(self.state)), repaired.stderr)

    def test_the_recommended_step_repairs_the_pin_and_the_install_record(self):
        for path in (self.vault / '.beyin-runtime.json', self.vault / '.beyin-version', self.state / 'v3-install.json'):
            with self.subTest(path.name):
                before = path.read_bytes()
                self.addCleanup(self.root.joinpath('kenara').unlink, missing_ok=True)
                os.replace(path, self.root / 'kenara')
                done = self.installer()
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(path.is_file())
                if path.name == '.beyin-runtime.json':
                    self.assertEqual(json.loads(path.read_bytes()), json.loads(before))
                self.assertEqual(self.beyin('--json', 'sync').returncode, 0)


class UpdaterFileTest(InstalledVault):
    def test_package_and_journal(self):
        package = self.root / 'paket.zip'
        self.check(package, lambda: self.beyin('--json', 'update', '--package', str(package)),
                   breakages={'cut off': (b'PK\x03\x04' + PRIVATE.encode(), WRONG)},
                   step='Paketi yeniden indirip')
        self.check(self.state / 'update-journal.json', lambda: self.beyin('--json', 'recover'),
                   step='yarım kalan sürümün kurucusunu')

    def test_version_stamp(self):
        self.check(self.vault / '.beyin-version', lambda: self.beyin('--json', 'recover'),
                   breakages=dict(only('wrong encoding'), other=(b'elma', WRONG)), step=files.REINSTALL)

    def test_a_refusal_with_its_own_step_shows_it(self):
        error = ValueError('rollback conflict: changed managed file x.py (content differs)')
        error.beyin_hint = updater.CHANGED_HINT.format('x.py')
        self.assertIn('x.py son guncellemeden sonra degismis', files.explain(error)['hint'])


MARKER = 'KAHVE-MARKER-S63'
CONFLICT = b'<<<<<<< HEAD\n{"schema_version": 1, "workspaces": {}}\n=======\n{}\n>>>>>>> other\n'
NOT_A_DATABASE = b'not a database' * 40


class DamagedVaultTest(unittest.TestCase):
    """What doctor, the hooks and the repairs do in a vault of each test's own."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-damaged-settings-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.preferences = self.vault / '.beyin-preferences.json'
        self.database = self.state / 'memory.sqlite3'
        self.env = isolated_env(self.root / 'home')
        self.write('notes/coffee.md', f'---\ntitle: Coffee\n---\n{MARKER} the espresso machine lives in room 4.\n')
        install(self.vault, self.state, self.env).check_returncode()
        self.beyin('--json', 'sync')

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def run_beyin(self, *args):
        done = beyin(self.vault, self.env, *args)
        return done.returncode, (done.stdout + done.stderr).decode('utf-8', errors='replace')

    def beyin(self, *args):
        """The output of a command that succeeds."""
        code, out = self.run_beyin(*args)
        self.assertEqual(code, 0, out)
        return json.loads(out) if '--json' in args else out

    def refused(self, *args):
        code, out = self.run_beyin(*args)
        self.assertEqual(code, 1, out)
        return out

    def found(self, text):
        return [record['source'] for record in self.beyin('--json', 'context', text, '--no-sync')['records']]

    def damaged(self, report, name):
        found = [item for item in report.get('damaged_files', []) if item.get('file') == name]
        self.assertEqual(len(found), 1, report.get('damaged_files'))
        self.assertTrue(found[0].get('reason'))
        self.assertTrue(found[0].get('repair'))
        self.assertEqual(report['status'], 'needs_attention')
        return found[0]

    def hook(self, script):
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 's63', 'cwd': str(self.vault),
                   'prompt': 'where is the espresso machine ' + MARKER}
        run = run_here if 'hook' in STARTED else run_python
        STARTED.add('hook')
        done = run(script, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                   self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def prompt_hook(self):
        output = self.hook(patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py'))
        return output.get('hookSpecificOutput', {}).get('additionalContext', '')

    def damage_preferences(self):
        """A hand edit that leaves one comma too many."""
        damaged = self.preferences.read_text(encoding='utf-8').rstrip().rstrip('}').rstrip() + ',\n}\n'
        self.preferences.write_text(damaged, encoding='utf-8', newline='\n')
        return damaged

    def kept_copies(self):
        return sorted(path.name for path in self.vault.glob('.beyin-preferences.json.invalid-*'))

    def test_doctor_names_each_damaged_file_and_goes_on(self):
        # A parser gives up on deep nesting with RecursionError on some Python versions.
        cases = ((self.vault, '.beyin-workspaces.json', b'{"a":' * 50000),
                 (self.vault, '.beyin-person-template.json', b'[' * 1000),
                 (self.vault, '.beyin-daily-layout.json', b'{"a":' * 50000),
                 (self.vault, '.beyin-workspaces.json', CONFLICT),
                 (self.vault, '.beyin-person-template.json', b'{"schema": 1,'),
                 (self.vault, '.beyin-daily-layout.json', CONFLICT),
                 (self.state, 'hook-health.json', b''),
                 (self.state, 'hook-error.json', b'{"at": '),
                 (self.state, 'receipt-gaps.json', b'[]'),
                 (self.state, 'v3-install.json', b'\xff\xfe'),
                 (self.state, 'v2-migration.json', b'{"historical_receipts": ['))
        for folder, name, damage in cases:
            with self.subTest(name, damage=damage[:20]):
                path = folder / name
                original = path.read_bytes() if path.exists() else None
                path.write_bytes(damage)
                report = self.beyin('--json', 'doctor')
                item = self.damaged(report, name)
                self.assertEqual(item['location'], folder.name)
                self.assertIn('preferences', report)  # later sections still ran
                if damage is CONFLICT:
                    self.assertIn('git', item['repair'])
                human = self.beyin('--human', 'doctor')
                self.assertIn(name, human)
                self.assertNotIn('Her şey yolunda', human)
                if folder == self.vault:
                    saved = self.beyin('--json', 'preferences', '--context-mode', 'session')
                    self.assertEqual(saved['preferences']['context_mode'], 'session')
                if name == '.beyin-person-template.json':  # its own flag does not overwrite it
                    self.refused('--json', 'preferences', '--person-template', 'off')
                    self.assertEqual(path.read_bytes(), damage)
                if original is None:
                    path.unlink()
                else:
                    path.write_bytes(original)

    def test_damaged_release_preferences_are_readable_and_reported(self):
        path = self.state / 'release-preferences.json'
        path.write_bytes(b'{broken')
        self.assertIn(path.name, self.beyin('--json', 'preferences')['update_notifications_notice'])
        self.assertIn(path.name, self.beyin('--human', 'preferences'))
        self.damaged(self.beyin('--json', 'doctor'), path.name)
        human = self.beyin('--human', 'doctor')
        self.assertIn(path.name, human)
        # Without the file notifications are on again: the repair names the way to keep them off.
        self.assertIn('--update-notifications off', human)
        for flags in (('--update-notifications', 'on'), ('--interval-minutes', '0')):
            with self.subTest(flags=flags):
                self.assertIn(path.name, self.refused('--json', 'preferences', *flags))
        self.assertEqual(path.read_bytes(), b'{broken')

    def test_damaged_preferences_are_named_and_a_profile_replaces_them(self):
        self.beyin('--json', 'preferences', '--profile', 'normal')
        self.assertIn(MARKER, self.prompt_hook())
        damaged = self.damage_preferences()

        # The hook still withholds vault context (the user's choices are unknown) but names the file.
        context = self.prompt_hook()
        self.assertNotIn(MARKER, context)
        self.assertIn(self.preferences.name, context)
        self.assertNotIn('sync failed', context)
        self.damaged(self.beyin('--json', 'doctor'), self.preferences.name)
        human = self.beyin('--human', 'doctor')
        self.assertIn(self.preferences.name, human)
        self.assertNotIn('Her şey yolunda', human)
        # Receipts do not depend on the settings file; an unknown filter choice screens.
        self.beyin('--json', 'receipt', '--event-id', 'e-s63', '--summary', 'kept working', '--ref', 'notes/coffee.md')
        # A partial change cannot merge into unknown values: it still refuses, and says how to recover.
        self.assertIn('--profile', self.refused('--json', 'preferences', '--context-mode', 'turn'))
        self.assertEqual(self.preferences.read_text(encoding='utf-8'), damaged)

        # A whole profile replaces the file; the damaged bytes are kept next to it.
        result = self.beyin('--json', 'preferences', '--profile', 'normal')
        self.assertEqual(self.kept_copies(), [result['preferences_set_aside']])
        self.assertEqual((self.vault / result['preferences_set_aside']).read_text(encoding='utf-8'), damaged)
        self.assertTrue(result['preferences']['secret_filter'])  # unknown choice: the safe side
        self.assertIn(MARKER, self.prompt_hook())
        self.assertNotIn('damaged_files', self.beyin('--json', 'doctor'))

    def test_a_refused_or_failed_replacement_leaves_the_damaged_preferences_in_place(self):
        # The user chose no automatic context and the secret filter on; a hand edit then breaks the file.
        self.beyin('--json', 'preferences', '--profile', 'manual', '--secret-filter', 'on')
        damaged = self.damage_preferences()
        self.assertNotIn(MARKER, self.prompt_hook())
        for extra in (['--context-chars', '500'], ['--interval-minutes', '5000']):
            with self.subTest(extra[0]):
                out = self.refused('--json', 'preferences', '--profile', 'economical', *extra)
                self.assertIn('--profile', json.loads(out).get('hint', ''))  # the file is still damaged
                self.assertEqual(self.preferences.read_text(encoding='utf-8'), damaged)
                self.assertEqual(self.kept_copies(), [])
                # The defaults (context on, filter off) never replace the user's unknown choice.
                self.assertNotIn(MARKER, self.prompt_hook())
                self.damaged(self.beyin('--json', 'doctor'), self.preferences.name)

        real, seen = os.replace, []

        def swap(source, target, *args, disk_full=False, **options):
            """os.replace that records what the settings file holds at the moment it is swapped."""
            if Path(target).name == self.preferences.name:
                seen.append(self.preferences.read_text(encoding='utf-8'))
                if disk_full:
                    raise OSError(errno.ENOSPC, 'No space left on device')
            return real(source, target, *args, **options)

        with patch.object(os, 'replace', lambda *args, **options: swap(*args, disk_full=True, **options)):
            self.refused('--json', 'preferences', '--profile', 'normal')
        self.assertEqual(seen, [damaged])
        self.assertEqual(self.preferences.read_text(encoding='utf-8'), damaged)
        self.assertEqual(self.kept_copies(), [])
        self.assertNotIn(MARKER, self.prompt_hook())
        # Up to the swap a hook still finds the damaged file, never no file.
        with patch.object(os, 'replace', swap):
            result = self.beyin('--json', 'preferences', '--profile', 'normal')
        self.assertEqual(seen, [damaged, damaged])
        self.assertEqual(self.kept_copies(), [result['preferences_set_aside']])
        self.assertTrue(json.loads(self.preferences.read_text(encoding='utf-8'))['secret_filter'])

    def test_an_update_names_the_damaged_state_file_and_the_repair_works(self):
        package = self.root / 'next.zip'
        package.write_bytes(changed_runtime_release())
        update = ('--json', 'update', '--package', package)

        def stops(name, damage, step):
            path = self.state / name
            whole = path.read_bytes()
            path.write_bytes(damage)
            before = snapshot(self.vault)
            message = json.loads(self.refused(*update))['message']
            self.assertIn(name, message)
            self.assertNotIn('busy', message)
            self.assertIn(step, message)
            self.assertEqual(snapshot(self.vault), before)
            return path, whole

        path, _ = stops('update-lock.sqlite3', NOT_A_DATABASE, 'move it out')
        os.replace(path, self.root / 'lock.old')
        for name, damage in (('v2-migration.json', b'{"status": '), ('memory.sqlite3', NOT_A_DATABASE)):
            path, whole = stops(name, damage, 'doctor')
            self.damaged(self.beyin('--json', 'doctor'), name)
            path.write_bytes(whole)

        # The install record without a backup: set it aside, then the same release's installer.
        path, whole = stops('v3-install.json', b'{"files": ', '')
        self.assertIn('başka bir yere taşıyın', self.damaged(self.beyin('--json', 'doctor'), path.name)['repair'])
        os.replace(path, self.root / 'record.old')
        install(self.vault, self.state, self.env).check_returncode()
        self.assertEqual(path.read_bytes(), whole)  # from the backup: uninstall still knows its files
        self.assertNotIn('damaged_files', self.beyin('--json', 'doctor'))
        self.assertEqual(self.beyin(*update)['status'], 'updated')

    def test_a_full_state_disk_is_not_called_busy(self):
        for code, said in ((sqlite3.SQLITE_FULL, 'full'), (sqlite3.SQLITE_BUSY, 'busy')):
            error = sqlite3.OperationalError('synthetic')
            error.sqlite_errorcode = code
            with self.assertRaisesRegex(ValueError, said), updater.locked(self.vault, self.state):
                raise error

    def test_damaged_index_is_named_and_sync_rebuilds_it_and_keeps_every_text(self):
        receipt = self.root / 'receipt.json'
        receipt.write_text(json.dumps({'event_id': 'ozet-1', 'summary': 'Kahve makinesi onarildi',
                                       'refs': ['notes/coffee.md']}), encoding='utf-8')
        self.beyin('--json', 'receipt', '--file', receipt)
        self.write('notes/private.md', f'---\nvisibility: private\n---\n{MARKER} gizli\n')
        self.beyin('--json', 'sync')

        def texts():
            return {path.relative_to(self.vault).as_posix(): path.read_bytes() for path in self.vault.rglob('*.md')}

        before, healthy = texts(), self.database.read_bytes()
        for damaged in (healthy[:len(healthy) // 2], NOT_A_DATABASE):
            with self.subTest(size=len(damaged)):
                self.database.write_bytes(damaged)
                self.assertIn('sync --full', self.damaged(self.beyin('--json', 'doctor'), self.database.name)['repair'])
                context = self.prompt_hook()
                self.assertIn(self.database.name, context)
                self.assertNotIn('sync failed', context)
                self.refused('--json', 'context', MARKER, '--no-sync')
                self.assertEqual(self.database.read_bytes(), damaged, 'only sync repairs')
                self.assertIn('memory.sqlite3.bozuk', self.beyin('--human', 'sync'))
                kept = [path for path in self.state.glob('memory.sqlite3.bozuk*') if path.read_bytes() == damaged]
                self.assertEqual(len(kept), 1, 'an earlier damaged file is not overwritten')
                self.assertEqual(texts(), before)
                self.assertEqual(self.found(MARKER), ['notes/coffee.md'])
                self.assertEqual(self.beyin('--json', 'doctor').get('damaged_files') or [], [])
                self.assertNotIn('bozuk', self.beyin('--human', 'sync'))

    def test_a_rebuild_never_lets_an_excluded_folder_in(self):
        self.write('hobi/uc.md', '---\ntitle: Hobi\n---\nHARICSIR\n')
        self.beyin('--json', 'preferences', '--index-exclude-dir', 'hobi')
        self.beyin('--json', 'sync')
        settings = self.state / 'index.json'
        good = settings.read_bytes()
        settings.write_bytes(b'{')
        self.database.write_bytes(NOT_A_DATABASE)
        self.assertIn('index.json', self.refused('--json', 'sync'))
        self.assertEqual(self.database.read_bytes(), NOT_A_DATABASE, 'only this file knows what was kept out')
        settings.write_bytes(good)
        self.beyin('--json', 'sync')
        self.assertEqual(self.found('HARICSIR'), [])

    def test_the_named_step_also_repairs_damage_that_a_plain_sync_never_reads(self):
        with closing(sqlite3.connect(self.database)) as db:
            size = db.execute('PRAGMA page_size').fetchone()[0]
            page = db.execute("SELECT rootpage FROM sqlite_master WHERE name='events_record_sequence'").fetchone()[0]
        data = bytearray(self.database.read_bytes())
        data[(page - 1) * size:page * size] = b'\xff' * size
        self.database.write_bytes(data)
        self.assertNotIn('index_rebuilt', self.beyin('--json', 'sync'))
        self.assertEqual(self.beyin('--json', 'sync', '--full').get('index_rebuilt'), 'memory.sqlite3.bozuk')
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute('PRAGMA quick_check').fetchone()[0], 'ok')

    def test_only_a_damaged_index_of_this_vault_is_set_aside(self):
        cli = cli_module()
        self.assertIsNone(cli.set_index_aside(self.state, self.vault), 'another sync was faster')
        self.database.write_bytes(NOT_A_DATABASE)
        other = self.root / 'other'
        other.mkdir()
        with self.assertRaises(OSError):
            cli.set_index_aside(self.state, other)
        self.assertTrue(self.database.exists())
        self.assertEqual(list(self.state.glob('memory.sqlite3.bozuk*')), [])

    def test_sync_leaves_a_busy_index_alone(self):
        connect = sqlite3.connect

        def impatient(*args, **options):
            return connect(*args, **dict(options, timeout=0.1))

        with closing(connect(self.database, timeout=0, isolation_level=None)) as db:
            db.execute('BEGIN EXCLUSIVE')
            with patch.object(sqlite3, 'connect', impatient):
                self.assertNotEqual(self.run_beyin('--json', 'sync')[0], 0)
            db.execute('ROLLBACK')
        self.assertFalse((self.state / 'memory.sqlite3.bozuk').exists())

    def test_version_stamp_with_a_bad_byte_does_not_stop_commands(self):
        stamp = self.vault / '.beyin-version'
        stamp.write_bytes(stamp.read_bytes().strip() + b'\xff\n')
        self.beyin('--json', 'doctor')
        self.beyin('--json', 'sync')

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes are POSIX only')
    def test_a_pipe_under_a_vault_settings_name_never_stops_doctor_or_the_hooks(self):
        # Opening a pipe waits for a writer: no command may open it. A thread lets one that does go on,
        # so that this test fails instead of waiting too.
        def let_readers_go(path, over, waited):
            while not over.wait(5):
                try:
                    os.close(os.open(path, os.O_WRONLY | os.O_NONBLOCK))
                    waited.append(path.name)
                except OSError:
                    pass  # nobody waits

        for name in ('.beyin-workspaces.json', '.beyin-daily-layout.json', '.beyin-preferences.json',
                     '.beyin-projects.json', '.beyin-exclusions.json'):
            with self.subTest(name):
                path, over, waited = self.vault / name, threading.Event(), []
                os.mkfifo(path)
                guard = threading.Thread(target=let_readers_go, args=(path, over, waited))
                guard.start()
                try:
                    report = self.beyin('--json', 'doctor')
                    shown = json.dumps(self.hook(self.vault / '.claude/scripts/beyin_v3_hook.py'))
                    for args in (('sync',), ('context', 'espresso'), ('preferences',), ('parts',)):
                        self.run_beyin('--json', *args)  # an answer or a named error, never a wait
                finally:
                    over.set()
                    guard.join()
                    path.unlink()
                self.assertEqual(waited, [])
                self.assertEqual(report['status'], 'needs_attention')
                if name == '.beyin-projects.json':
                    self.assertEqual(report['project_scopes']['status'], 'error')
                    self.assertIn(name, report['project_scopes']['error'])
                elif name == '.beyin-exclusions.json':
                    self.assertIn(name, report['exclusions_error'])
                else:
                    self.assertIn('regular', self.damaged(report, name)['reason'])
                if name == '.beyin-preferences.json':
                    self.assertIn(name, shown)
                    self.assertNotIn(MARKER, shown)

    def test_damaged_migration_marker_leaves_views_alone_and_keeps_receipts_working(self):
        marker = self.state / 'v2-migration.json'
        whole = marker.read_bytes()
        marker.write_bytes(whole[:len(whole) // 2])
        self.assertIn(marker.name, json.dumps(self.beyin('--json', 'sync')))
        self.beyin('--json', 'receipt', '--event-id', 'e-s63-marker', '--summary', 'still recorded',
                   '--ref', 'notes/coffee.md')
        self.beyin('--json', 'context', 'espresso')
        self.damaged(self.beyin('--json', 'doctor'), marker.name)


if __name__ == '__main__':
    unittest.main()
