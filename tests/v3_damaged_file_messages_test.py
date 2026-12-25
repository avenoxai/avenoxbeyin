"""A command that stops on a damaged settings, state or input file names the file, says what is
wrong with it and gives the next step; exit codes and error names stay as they were."""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import INSTALLER, ROOT, install, isolated_env, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_files as files
import beyin_v3_update as updater

PRIVATE = 'GIZLIMETIN'  # stands for note text: no message may repeat what a file holds
BREAKAGES = {  # breakage -> (content, or None for a folder; what the sentence says)
    'empty': (b'', 'boş'),
    'cut off': (b'{"' + PRIVATE.encode() + b'": "' + PRIVATE.encode(), 'geçerli JSON değil (satır 1, sütun '),
    'wrong type': (b'["' + PRIVATE.encode() + b'"]', 'geçersiz ya da eksik bir değer içeriyor'),
    'wrong encoding': (('{"ğ": "' + PRIVATE + '"}').encode('utf-16'), 'UTF-8 kodlamasında değil'),
    'folder': (None, 'bir dosya değil, klasör'),
}


class InstalledVault(unittest.TestCase):
    """One installed vault for the module; every test puts back the file it breaks."""

    @classmethod
    def setUpClass(cls):
        if not hasattr(InstalledVault, 'vault'):
            tmp = tempfile.TemporaryDirectory(prefix='v3-damaged-files-')
            unittest.addModuleCleanup(delattr, InstalledVault, 'vault')
            unittest.addModuleCleanup(tmp.cleanup)
            root = Path(tmp.name).resolve()
            InstalledVault.root, InstalledVault.state = root, root / 'state'
            InstalledVault.home, InstalledVault.vault = root / 'home', root / 'vault'
            root.joinpath('vault').mkdir()
            InstalledVault.env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
            done = install(root / 'vault', root / 'state', InstalledVault.env)
            if done.returncode:
                raise AssertionError(done.stderr.decode('utf-8', errors='replace'))

    def beyin(self, *args, payload=None):
        return run_python(self.vault / 'beyin.py', args, self.vault, self.env, payload)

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


class FolderInPlaceOfAFileTest(unittest.TestCase):
    def test_windows_refuses_a_folder_with_the_code_of_a_missing_permission(self):
        import errno
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        import beyin_v3 as cli
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve() / 'state'
            (state / 'jev.json').mkdir(parents=True)
            refused = PermissionError(errno.EACCES, 'Permission denied', str(state / 'jev.json'))
            self.assertFalse(cli.state_write_refused(refused, state))
            self.assertIn('jev.json bir dosya değil, klasör', files.explain(refused, state)['hint'])
            for name in (state, state / 'kapi.json'):  # the folder itself, a file that is not there: a permission
                self.assertTrue(cli.state_write_refused(PermissionError(errno.EACCES, 'Permission denied', str(name)), state))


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
                   breakages={'folder': BREAKAGES['folder']}, step='başka bir yere taşıyın, sonra')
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
        aside = path.with_name('pin.aside')
        os.replace(path, aside)
        self.addCleanup(os.replace, aside, path)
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
        breakages = {name: BREAKAGES[name] for name in ('empty', 'cut off', 'wrong encoding', 'folder')}
        for args in (('ingest', '--file', str(path)), ('checkpoint', '--dry-run', '--file', str(path)),
                     ('receipt', '--file', str(path)), ('context', '--file', str(path)),
                     ('jev-review', '--project', 'p', '--file', str(path))):
            with self.subTest(args[0]):
                self.check(path, lambda: self.beyin('--json', *args), breakages=breakages, step=files.INPUT)
        self.check(path, lambda: self.beyin('--json', 'receipt', '--event-id', 'x', '--ref', 'a.md', '--summary-file', str(path)),
                   breakages={'wrong encoding': BREAKAGES['wrong encoding'], 'folder': BREAKAGES['folder']}, step=files.INPUT)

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
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), '--json', 'ingest', '--file', '-'], cwd=self.vault,
                              env=self.env, input=b'{"' + PRIVATE.encode(), capture_output=True)
        error = json.loads(done.stderr)
        self.assertEqual((done.returncode, error['error'], error['file']), (1, 'JSONDecodeError', 'standart girdi'))
        self.assertIn('geçerli JSON değil (satır 1, sütun 2)', error['hint'])
        self.assertNotIn(PRIVATE, done.stderr.decode('utf-8'))


class StateFileTest(InstalledVault):
    def test_damaged_chat_trace_setting_is_not_reported_as_plain_off(self):
        write = lambda: self.beyin('--json', 'chat-trace', 'write', '--harness', 'claude', '--session', 'a' * 24, '--text', 'x')
        self.assertEqual(sorted(json.loads(write().stderr)), ['error', 'message'])  # off, nothing damaged
        self.check(self.state / 'chat-trace.json', write, step='beyin.py chat-trace on')

    def test_mutation_queue_and_jev_and_backfill(self):
        self.check(self.state / 'jev.json', lambda: self.beyin('--json', 'jev', 'on'), step=files.DEFAULTS)
        self.assertEqual(self.beyin('--json', 'mutation-queue', '--enable').returncode, 0)
        self.check(self.state / 'mutation-queue.jsonl', lambda: self.beyin('--json', 'mutation-queue', '--list'),
                   breakages={'wrong encoding': BREAKAGES['wrong encoding'],
                              'torn line': (b'{"' + PRIVATE.encode() + b'\n', 'geçersiz ya da eksik bir değer içeriyor')},
                   step=files.RETRY)

    def test_index_that_is_a_folder(self):
        self.check(self.state / 'memory.sqlite3', lambda: self.beyin('--json', 'sync'),
                   breakages={'folder': BREAKAGES['folder']}, step='beyin.py sync')

    def test_selftest_questions(self):
        path = self.vault / 'knowledge/v3/selftest.json'
        run = lambda: self.beyin('--json', 'selftest')
        code = 0
        restore = self.break_file(path, b'')
        try:
            code = run().returncode
        finally:
            restore()
        self.check(path, run, code=code, skip=('folder',))
        self.check(path, lambda: self.beyin('--json', 'selftest', '--add-question', 'x', '--source', 'AGENTS.md'),
                   skip=('folder',))

    def test_ledgers_counters_and_literals(self):
        wrong = {'wrong encoding': BREAKAGES['wrong encoding']}
        self.check(self.state / 'secret-patterns.txt',
                   lambda: self.beyin('--json', 'learn', '--candidate', 'elma'), breakages=wrong)
        self.check(self.state / 'note-usage.sqlite3', lambda: self.beyin('--json', 'feedback', '--list'),
                   breakages={'wrong type': (b'x' * 5000, 'geçersiz ya da eksik bir değer içeriyor')}, step='baştan başlar')
        for name in ('index.json', 'index-root.json'):
            self.check(self.state / name, lambda: self.beyin('--json', 'journey'),
                       breakages={'cut off': BREAKAGES['cut off']}, step=files.RETRY)

    def test_a_hook_group_without_a_list_is_passed_over(self):
        self.addCleanup(self.break_file(self.vault / '.codex/hooks.json', b'{"hooks": {"Stop": [{"hooks": null}]}}'))
        for command in ('hook-reconcile', 'doctor'):
            done = self.beyin('--json', command)
            self.assertEqual(done.returncode, 0, done.stderr)

    def test_hook_reconcile_and_doctor_with_wrong_types(self):
        wrong = {'wrong type': BREAKAGES['wrong type']}
        for path in (self.vault / '.codex/hooks.json', self.state / 'v3-install.json'):
            self.check(path, lambda: self.beyin('--json', 'hook-reconcile'), breakages=wrong)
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
        restore = self.break_file(self.state / 'kapi.json', b'{"schema": 9}')
        self.addCleanup(restore)
        done = self.beyin('ayir', str(project), '--human')
        self.assertIn('kapi.json daha yeni bir Beyin sürümünden (şema 9). ' + files.UPDATE, done.stderr.decode('utf-8'))

    def test_client_settings_of_the_bridge(self):
        project = self.root / 'proje'
        project.mkdir(exist_ok=True)
        self.check(self.home / '.claude/settings.json',
                   lambda: self.beyin('--json', 'bridge', '--harness', 'claude', '--install', '--project-root', project),
                   breakages=dict(BREAKAGES, hooks=(b'{"hooks": []}', 'geçersiz ya da eksik bir değer içeriyor')))

    def test_launcher_settings(self):
        config = self.home / ('AppData/Local/Beyin' if os.name == 'nt' else '.local') / 'beyin-launcher.json'
        config.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(self.break_file(config, b'{'))
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'launcher', 'status'], cwd=self.vault,
                              env=self.env, capture_output=True)
        self.assertEqual(done.returncode, 1)
        self.assertIn(config.name + ' geçerli JSON değil', done.stderr.decode('utf-8'))

    def test_launcher_settings_in_process(self):
        import beyin_v3_user_launcher as launcher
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
        return run_python(INSTALLER, ('--vault', self.vault, '--state', self.state, *args), self.root, self.env)

    def test_settings_the_installer_reads(self):
        for name, step in (('.beyin-exclusions.json', files.RETRY), ('.beyin-person-template.json', files.DEFAULTS),
                           ('.claude/settings.local.json', files.RETRY), ('.codex/hooks.json', files.RETRY)):
            self.check(self.vault / name, lambda: self.installer('--plan'), step=step)
        self.check(self.state / 'v3-install.json', lambda: self.installer('--plan'), step=files.REINSTALL)
        self.check(self.vault / '.codex/hooks.json', lambda: self.installer('--plan'), breakages={
            'no command': (b'{"hooks": {"Stop": [{"hooks": [{"command": null}]}]}}', 'geçersiz ya da eksik bir değer içeriyor')})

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
                   breakages={'cut off': (b'PK\x03\x04' + PRIVATE.encode(), 'geçersiz ya da eksik bir değer içeriyor')},
                   step='Paketi yeniden indirip')
        self.check(self.state / 'update-journal.json', lambda: self.beyin('--json', 'recover'),
                   step='yarım kalan sürümün kurucusunu')

    def test_version_stamp(self):
        self.check(self.vault / '.beyin-version', lambda: self.beyin('--json', 'recover'),
                   breakages={'wrong encoding': BREAKAGES['wrong encoding'],
                              'wrong type': (b'elma', 'geçersiz ya da eksik bir değer içeriyor')}, step=files.REINSTALL)

    def test_a_refusal_with_its_own_step_shows_it(self):
        error = ValueError('rollback conflict: changed managed file x.py (content differs)')
        error.beyin_hint = updater.CHANGED_HINT.format('x.py')
        self.assertIn('x.py son guncellemeden sonra degismis', files.explain(error)['hint'])


if __name__ == '__main__':
    unittest.main()
