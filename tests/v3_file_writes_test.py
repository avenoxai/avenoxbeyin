"""One way to write, rename and remove a file (template/.claude/scripts/beyin_v3_files.py).

Windows is simulated: the operation raises the WinError another program causes, and the shared module
sees os.name 'nt'. Everything here is synthetic.
"""
import ast
from contextlib import contextmanager, ExitStack, suppress
import errno
import hashlib
import importlib.util
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_files as files  # noqa: E402

TEMPORARY = r'\.beyin-[0-9a-f]{8}'

class _Windows:
    """The os module as `module` would see it on Windows; every call still goes to the real one."""
    name = 'nt'

    def __getattr__(self, name):
        return getattr(os, name)

def refusal(code, *paths):
    error = PermissionError(errno.EACCES, 'synthetic refusal', *map(str, paths[:1]))
    error.winerror = code
    return error

@contextmanager
def held(times, operation='replace', code=32, module=files, name=None):
    """`os.<operation>` refuses `times` times, as Windows does while another program holds the file
    (only the one called `name`, when given)."""
    real, calls, waits = getattr(os, operation), [], []

    def busy(*paths, **options):
        if name is not None and Path(paths[-1]).name != name:
            return real(*paths, **options)
        calls.append(tuple(map(str, paths)))
        if len(calls) <= times:
            raise refusal(code, *paths)
        return real(*paths, **options)

    with patch.object(os, operation, busy), patch.object(module, 'os', _Windows()), \
            patch.object(module.time, 'sleep', waits.append):
        yield calls, waits

class Folder(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def names(self, folder=None):
        return sorted(entry.name for entry in Path(folder or self.folder).iterdir())

class WriteFileTest(Folder):
    def setUp(self):
        super().setUp()
        self.path = self.folder / 'Günlük notu.md'
        self.path.write_bytes(b'old\r\n')

    def test_a_program_that_lets_go_in_time_costs_only_a_short_wait(self):
        for code in (5, 32, 33):
            with self.subTest(code), held(2, code=code) as (calls, waits):
                files.write_file(self.path, b'new %d\r\n' % code)
            self.assertEqual((len(calls), waits), (3, list(files.WAITS[:2])))
            self.assertEqual((self.path.read_bytes(), self.names()), (b'new %d\r\n' % code, [self.path.name]))

    def test_a_program_that_never_lets_go_leaves_the_old_file_and_a_clear_error(self):
        with held(99) as (calls, waits), self.assertRaises(PermissionError) as caught:
            files.write_file(self.path, b'new')
        self.assertEqual(waits, list(files.WAITS))
        self.assertLess(sum(waits), 1)
        self.assertEqual((self.path.read_bytes(), self.names()), (b'old\r\n', [self.path.name]))
        self.assertIn('başka bir program', str(caught.exception))
        self.assertIn(self.path.name, str(caught.exception))
        self.assertNotIn('.beyin-', str(caught.exception))
        self.assertEqual((caught.exception.errno, caught.exception.winerror), (errno.EACCES, 32))

    def test_a_read_only_file_and_a_real_refusal_are_raised_at_once(self):
        with patch.object(files, '_read_only', return_value=True), held(99, code=5) as (calls, waits), \
                self.assertRaises(PermissionError) as caught:
            files.write_file(self.path, b'new')
        self.assertEqual((len(calls), waits), (1, []))
        self.assertIn('salt okunur', str(caught.exception))
        for name in ('posix', 'nt'):  # without a WinError nothing says that waiting would help
            with self.subTest(name), patch.object(os, 'replace', side_effect=PermissionError(13, 'no')) as replace, \
                    patch.object(files.time, 'sleep') as sleep, self.assertRaises(PermissionError):
                with patch.object(files, 'os', _Windows() if name == 'nt' else os):
                    files.write_file(self.path, b'new')
            self.assertEqual((replace.call_count, sleep.call_count), (1, 0))
        self.assertEqual((self.path.read_bytes(), self.names()), (b'old\r\n', [self.path.name]))

    def test_a_full_disk_leaves_the_old_file_and_names_it(self):
        full = OSError(errno.ENOSPC, 'No space left on device')

        real = os.fdopen

        @contextmanager
        def partial(fd, mode):
            with real(fd, mode) as stream:
                def write(data):
                    stream.write(data[:1])
                    raise full
                yield SimpleNamespace(write=write)

        for step in (patch.object(os, 'fdopen', partial),
                     patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'No space left on device')),
                     patch.object(os, 'open', side_effect=OSError(errno.ENOSPC, 'No space left on device'))):
            with step, self.assertRaises(OSError) as caught:
                files.write_file(self.path, b'new')
            self.assertEqual(caught.exception.errno, errno.ENOSPC)
            self.assertIn(self.path.name, str(caught.exception))
            self.assertEqual((self.path.read_bytes(), self.names()), (b'old\r\n', [self.path.name]))

    @unittest.skipIf(os.name == 'nt', 'POSIX permissions')
    def test_permissions_are_kept_and_a_new_file_is_private(self):
        for mode in (0o600, 0o640, 0o644, 0o755, 0o444):
            self.path.chmod(mode)
            files.write_file(self.path, b'new')
            self.assertEqual(oct(stat.S_IMODE(self.path.stat().st_mode)), oct(mode))
        files.write_file(self.path, b'secret', mode=0o600)
        files.write_file(self.folder / 'yeni.json', b'{}')
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (self.path, self.folder / 'yeni.json')],
                         [0o600, 0o600])

    @unittest.skipIf(os.name == 'nt', 'file links need a privilege on Windows')
    def test_a_link_is_replaced_and_its_target_stays(self):
        link = self.folder / 'bağ.md'
        link.symlink_to(self.path)
        files.write_file(link, b'new')
        self.assertFalse(link.is_symlink())
        self.assertEqual((link.read_bytes(), self.path.read_bytes()), (b'new', b'old\r\n'))

    def test_the_callers_last_look_can_stop_the_write_with_its_own_error(self):
        seen = []

        def changed(temporary):
            seen.append(Path(temporary).read_bytes())
            raise OSError(errno.EBUSY, 'changed meanwhile', 'başka.md')
        with self.assertRaises(OSError) as caught:
            files.write_file(self.path, b'new', before_replace=changed)
        self.assertEqual((seen, caught.exception.filename), ([b'new'], 'başka.md'))
        self.assertEqual((self.path.read_bytes(), self.names()), (b'old\r\n', [self.path.name]))

    def test_a_kill_between_any_two_steps_leaves_the_old_or_the_new_file(self):
        script = textwrap.dedent('''
            import os, sys
            sys.path.insert(0, sys.argv[1])
            import beyin_v3_files as files
            stop, step = int(sys.argv[3]), 0

            def killed_before(call):
                def run(*args, **options):
                    global step
                    step += 1
                    if step == stop:
                        os._exit(9)
                    return call(*args, **options)
                return run

            class Halves:
                """Every byte reaches the disk one by one, so a kill can fall inside the write."""
                def __init__(self, stream): self.stream = stream
                def __enter__(self): return self
                def __exit__(self, *_): self.stream.close()
                def __getattr__(self, name): return getattr(self.stream, name)
                @killed_before
                def one(self, byte): self.stream.write(byte); self.stream.flush()
                def write(self, data):
                    for at in range(len(data)): Halves.one(self, data[at:at + 1])

            real = os.fdopen
            os.fdopen = lambda fd, mode: Halves(real(fd, mode))
            for name in ('open', 'fsync', 'chmod', 'replace', 'close'):
                setattr(os, name, killed_before(getattr(os, name)))
            files.write_file(sys.argv[2], b'new')
            print(step)
        ''')
        self.path.chmod(0o644)
        states, stop = [], 0
        while True:
            stop += 1
            self.path.write_bytes(b'old')
            done = subprocess.run([sys.executable, '-c', script, str(SCRIPTS), str(self.path), str(stop)],
                                  capture_output=True, text=True, timeout=60)
            self.assertIn(done.returncode, (0, 9), done.stderr)
            self.assertIn(self.path.read_bytes(), (b'old', b'new'))
            states.append(self.path.read_bytes())
            left = [name for name in self.names() if name != self.path.name]
            self.assertLessEqual(len(left), 1)
            for name in left:  # the retention sweep knows exactly this name
                self.assertRegex(name, '^' + TEMPORARY + '$')
                (self.folder / name).unlink()
            if done.returncode == 0:
                break
        self.assertEqual(states, sorted(states, reverse=True))  # old ... old, new ... new
        self.assertGreater(states.count(b'old'), 4)

class RenameAndRemoveTest(Folder):
    def test_context_names_the_program_that_holds_the_index_not_a_sandbox(self):
        vault, state = self.folder / 'vault', self.folder / 'state'
        vault.mkdir()
        (vault / 'ornek.md').write_bytes(b'# Kahve tarifi\nKahve tarifi icin bir fincan su.\n')
        args = ['--vault', str(vault), '--state', str(state)]
        with patch.dict(os.environ, isolated_env(self.folder / 'home'), clear=True), loaded('scripts/beyin_v3.py') as cli:
            self.assertEqual(cli.main(args + ['sync'], return_result=True)[1], 0)
            for code in (32, 33):
                with self.subTest(code=code), patch.object(cli, 'load_sync') as load:
                    load.return_value.side_effect = refusal(code, state / 'hook-health.json')
                    answer, status = cli.main(args + ['context', 'kahve tarifi'], return_result=True)
                    self.assertEqual((status, [r['source'] for r in answer['records']]), (0, ['ornek.md']))
                    self.assertIn('başka bir program', answer['hint'])
                    self.assertNotIn('sandbox', answer['hint'])

    def test_the_installer_waits_for_old_bytecode_a_scanner_holds(self):
        vault = self.folder / 'vault'
        cache = vault / '.claude/scripts/__pycache__' / f'beyin_v3.{sys.implementation.cache_tag}.pyc'
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b'old')
        with patch.dict(os.environ, isolated_env(self.folder / 'home'), clear=True), \
                loaded('scripts/install_v3.py') as installer, \
                held(2, 'unlink', module=installer.file_errors, name=cache.name) as (calls, _):
            result = installer.install(vault, self.folder / 'state')
        self.assertEqual((len(calls), result['status'], cache.exists()), (3, 'installed', False))

    def test_a_file_that_goes_away_during_the_wait_is_removed(self):
        path = self.folder / 'a.md'
        path.write_bytes(b'old')
        with held(1, 'unlink'), patch.object(files.time, 'sleep', lambda _: os.replace(path, self.folder / 'b')):
            files.remove_file(path, recheck=lambda: self.fail('nothing is left to look at'))
        self.assertFalse(path.exists())

    def test_a_note_that_cannot_be_inspected_yet_is_part_of_the_wait(self):
        import beyin_v3_note_metadata as module
        path, looks, real = self.folder / 'a.md', [], module._snapshot
        path.write_bytes(b'old')

        def snapshot(target):
            if calls:
                looks.append(1)
                if len(looks) == 1:
                    raise PermissionError(errno.EACCES, 'synthetic')
            return real(target)
        with held(1) as (calls, waits), patch.object(module, '_snapshot', snapshot):
            module.atomic_note(path, 'new')
        self.assertEqual((path.read_bytes(), len(waits)), (b'new', 2))

    def test_repairing_the_hooks_keeps_the_mode_without_the_new_module(self):
        path = self.folder / 'beyin.sh'
        path.write_bytes(b'old')
        path.chmod(0o755)
        mode = path.stat().st_mode
        with loaded('scripts/beyin_v3.py') as module, patch.dict(sys.modules, beyin_v3_files=None):
            module._files().write_file(path, b'new')
        self.assertEqual((path.read_bytes(), path.stat().st_mode), (b'new', mode))

    def test_each_waits_for_a_held_file(self):
        first, second = self.folder / 'a.md', self.folder / 'b.md'
        first.write_bytes(b'x')
        for op, args, expected in (('rename', (first, second), ['b.md']), ('replace', (second, first), ['a.md']),
                                   ('unlink', (first,), [])):
            action = {'rename': files.rename_file, 'replace': files.replace_file, 'unlink': files.remove_file}[op]
            with held(2, op) as (calls, _):
                action(*args)
            self.assertEqual((len(calls), self.names()), (3, expected))
        files.remove_file(first)  # already gone is fine

class FirstWriteTest(Folder):
    def test_settings_are_readable_after_a_retry(self):
        import beyin_v3_exclusions as exclusions
        import beyin_v3_index as index
        import beyin_v3_parallel as parallel
        import beyin_v3_projects as projects
        import beyin_v3_scheduled as scheduled

        record = {'schema': 1, 'status': 'ok'}
        scopes = {'folders': {'alpha': 'alpha'}, 'shared_unscoped': False}
        for name, save, read, expected, errors in (
                ('exclusions', lambda p: exclusions.save_exclusions(p, ['launchers']),
                 exclusions.read_exclusions, ['launchers'], (5, 33)),
                ('parallel', lambda p: parallel.save_settings(p, True), parallel.read_settings, (True, True), (5,)),
                ('marker', lambda p: parallel._write(p / 'marker.json', record),
                 lambda p: json.loads((p / 'marker.json').read_bytes()), record, ()),
                ('index', lambda p: index.save(p, self.folder, add=('vendor',)),
                 lambda p: index.read(p, self.folder)[0], ['vendor'], ()),
                ('scheduled', lambda p: scheduled._write(p / scheduled.RECORD_FILE, record),
                 lambda p: scheduled._read(p / scheduled.RECORD_FILE), record, (5, 33)),
                ('projects', lambda p: projects._save_project_scopes(p, scopes),
                 lambda p: json.loads((p / projects.PROJECT_SCOPES_FILE).read_bytes()), scopes, (None,))):
            folder = self.folder / name
            folder.mkdir()
            for code in errors:
                with self.subTest(name, code=code), held(99, code=code) as (calls, waits), \
                        patch.object(files, '_read_only', return_value=code == 5):
                    with self.assertRaises(PermissionError):
                        save(folder)
                    self.assertEqual(waits, list(files.WAITS) if code == 33 else [])
                    self.assertEqual((len(calls), self.names(folder)), (len(waits) + 1, []))
            with self.subTest(name), held(2) as (calls, _):
                saved = save(folder)
                if name in ('exclusions', 'index'):
                    self.assertEqual(saved, expected)
                elif name in ('parallel', 'marker'):
                    self.assertTrue(saved)
                self.assertEqual((len(calls), read(folder)), (3, expected))

PLACES = {}

def place(waits=True, operation='replace'):
    def add(function):
        PLACES[function.__name__] = function, waits, operation
        return function
    return add

def rewrite(name, program, target, save, waits=True, operation='replace', prepare=None):
    # Import lazily so the interrupted update exercises its own copy.
    def run(state, vault, busy):
        module = importlib.import_module('beyin_v3_' + program)
        (prepare or save)(module, state, vault, 1)
        busy()
        save(module, state, vault, 2)
        return target(module, state, vault)
    PLACES[name] = run, waits, operation

rewrite('exclusions', 'exclusions', lambda m, s, v: m.exclusions_path(v),
        lambda m, s, v, i: m.save_exclusions(v, [] if i == 1 else ['skills/beyin']))
rewrite('hermes_platforms', 'hermes', lambda m, s, v: s / m.SETTINGS_FILE,
        lambda m, s, v, i: m.save_platforms(s, attended=['slack' if i == 1 else 'discord']))
rewrite('hermes_turns', 'hermes', lambda m, s, v: s / m.TURNS_FILE,
        lambda m, s, v, i: m.save_turns(s, {} if i == 1 else {'a' * 64: {'platform': 'slack', 'turns': i, 'at': time.time()}}))
rewrite('hermes_local_context', 'hermes', lambda m, s, v: s / m.LOCAL_CONTEXT_FILE,
        lambda m, s, v, i: m.record_local_context(s, i == 2))
rewrite('hygiene_settings', 'hygiene', lambda m, s, v: s / m.SETTINGS_FILE,
        lambda m, s, v, i: m.save_settings(s, {} if i == 1 else {'promotion': True}))
rewrite('hygiene_inbox', 'hygiene', lambda m, s, v: s / m.INBOX_SETTINGS_FILE,
        lambda m, s, v, i: m.save_inbox_settings(s, {} if i == 1 else {next(iter(m.INBOX_DEFAULTS)): True}))
rewrite('parallel_settings', 'parallel', lambda m, s, v: s / m.SETTINGS_FILE,
        lambda m, s, v, i: m.save_settings(s, i == 2))
rewrite('parallel_marker', 'parallel', lambda m, s, v: s / 'marker.json',
        lambda m, s, v, i: m._write(s / 'marker.json', {'at': i}), waits=2)
rewrite('project_scopes', 'projects', lambda m, s, v: v / m.PROJECT_SCOPES_FILE,
        lambda m, s, v, i: m._save_project_scopes(v, {'a': i}))
rewrite('workspace_registry', 'workspaces', lambda m, s, v: v / m.WORKSPACES_FILE,
        lambda m, s, v, i: m._save_registry(v, {'a': i}))
rewrite('release_state', 'releases', lambda m, s, v: s / 'release-cache.json',
        lambda m, s, v, i: m.atomic_json(s / 'release-cache.json', {'a': i}))
rewrite('scheduled_record', 'scheduled', lambda m, s, v: s / m.RECORD_FILE,
        lambda m, s, v, i: m._write(s / m.RECORD_FILE, {'a': i}))
rewrite('kapi_record', 'kapi', lambda m, s, v: s / 'kapi.json',
        lambda m, s, v, i: m._atomic_write(s / 'kapi.json', {'a': i}))
rewrite('index_exclusions', 'index', lambda m, s, v: s / 'index.json',
        lambda m, s, v, i: m._write_json(s, 'index.json', {'a': i}))
rewrite('web_running', 'web', lambda m, s, v: m._running_path(s),
        lambda m, s, v, i: m.write_running(s, SimpleNamespace(port=i, token='sentetik', read_only=True)))
rewrite('devices_settings', 'devices', lambda m, s, v: s / m.SETTINGS_FILE,
        lambda m, s, v, i: m._atomic(s / m.SETTINGS_FILE, str(i)))
rewrite('preferences', 'preferences', lambda m, s, v: v / '.beyin-preferences.json',
        lambda m, s, v, i: m.save(v, {}, 'normal' if i == 1 else 'manual'))
rewrite('daily_layout', 'preferences', lambda m, s, v: v / '.beyin-daily-layout.json',
        lambda m, s, v, i: m.save_daily_layout(v, 'v3' if i == 1 else 'flat'))
rewrite('person_template', 'preferences', lambda m, s, v: m._person_template_path(v),
        lambda m, s, v, i: m.save_person_template(v, 'seed' if i == 1 else 'off'))
rewrite('context_share', 'preferences', lambda m, s, v: s / m.CONTEXT_SHARE_FILE,
        lambda m, s, v, i: m.save_context_share(s, 'top' if i == 1 else 'balanced'))
rewrite('dedupe_settings', 'dedupe', lambda m, s, v: s / m.SETTINGS_FILE, lambda m, s, v, i: m.save_settings(s, i == 2))
rewrite('dedupe_ledger', 'dedupe', lambda m, s, v: m._session_file(s, 'claude', 'oturum'),
        lambda m, s, v, i: m.record_delivered(s, 'claude', 'oturum', [], notice=str(i)))
rewrite('mutation_queue', 'mutation', lambda m, s, v: s / m.MUTATION_QUEUE_FILE,
        lambda m, s, v, i: m._save_all_mutations(s, [{'a': i}]))
rewrite('note_idempotency', 'notes', lambda m, s, v: v / 'kayit.json',
        lambda m, s, v, i: m._save_idempotency(v / 'kayit.json', {'a': i}, 'x'))
rewrite('jev_audit_settings', 'jev', lambda m, s, v: m._audit_config_path(s),
        lambda m, s, v, i: m.save_audit_config(s, {'a': i}))
rewrite('hook_state', 'hook', lambda m, s, v: s / 'hook-health.json',
        lambda m, s, v, i: m.atomic(s / 'hook-health.json', {'a': i}))
rewrite('recall_log', 'hatirla', lambda m, s, v: next(s.rglob('*.jsonl')),
        lambda m, s, v, i: m.reserve(s, {'id': str(i), 'surum': 1}))
rewrite('launcher_settings', 'user_launcher', lambda m, s, v: s / 'beyin-launcher.json',
        lambda m, s, v, i: m.save(s / 'beyin-launcher.json', {'a': i}))
rewrite('session_goal_off', 'checkpoint', lambda m, s, v: s / 'session-goal.enabled',
        lambda m, s, v, i: m.goal_setting(s, 'on' if i == 1 else 'off'), operation='unlink')
rewrite('receipt_notice_off', 'preferences', lambda m, s, v: s / 'receipt-notice.enabled',
        lambda m, s, v, i: m.receipt_notice(s, 'on' if i == 1 else 'off'), operation='unlink')

rewrite('damaged_preferences', 'preferences', lambda m, s, v: v / '.beyin-preferences.json',
        lambda m, s, v, i: m.replace_invalid(v, {}, 'manual'),
        prepare=lambda m, s, v, i: (v / '.beyin-preferences.json').write_bytes(b'{bozuk'))
rewrite('learning_candidates', 'learning', lambda m, s, v: s / m.LEARNING_STATE_FILE,
        lambda m, s, v, i: m.resolve_candidates(s, 'oturum'),
        prepare=lambda m, s, v, i: m.stage_candidate(s, 'oturum', 'Sentetik öğrenme adayı', scope='global'))
rewrite('jev_call_log', 'jev_client', lambda m, s, v: v / 'jev-calls.jsonl',
        lambda m, s, v, i: m.log_event(v, {'event': 'sentetik'}),
        prepare=lambda m, s, v, i: (v / 'jev-calls.jsonl').write_bytes(b'{"at": 1}\n' * (m.LOG_LIMIT // 10 + 2)))
rewrite('hook_edit_window', 'hook', lambda m, s, v: s / 'bekleyen',
        lambda m, s, v, i: m._receipt_reminder_result(s / 'ok', s / 'bekleyen', 'UserPromptSubmit', True, 'x', window=1),
        prepare=lambda m, s, v, i: (s / 'bekleyen').touch(), operation='unlink')
rewrite('scheduled_notice', 'scheduled', lambda m, s, v: s / m.NOTICE_FILE,
        lambda m, s, v, i: m.session_notice(s),
        prepare=lambda m, s, v, i: m._write(s / m.NOTICE_FILE, {'schema': 1, 'text': 'x'}))

def replace_text(name, program, filename, edit, operation='replace'):
    rewrite(name, program, lambda m, s, v: v / filename,
            lambda m, s, v, i: edit(m, v / filename), operation=operation,
            prepare=lambda m, s, v, i: (v / filename).write_bytes(b'x'))

replace_text('note_rewrite', 'note_metadata', 'not.md', lambda m, p: m.atomic_note(p, 'yeni'))
replace_text('lint_moc', 'lint', 'MOC.md', lambda m, p: m._replace_if_unchanged(p, b'yeni', m._snapshot(p)[1]))
replace_text('openbot_removal', 'openbot', 'AGENTS.md', lambda m, p: m._apply(p, None), 'unlink')
replace_text('undone_compaction', 'compact', 'a.md', lambda m, p: m._undo(p, None, 'x'), 'unlink')
replace_text('forgotten_receipt', 'receipt_forget', 'makbuz.md',
             lambda m, p: m._remove_checked(p, hashlib.sha256(b'x').digest(), p.parent / '.bekleyen'))

@place()
def hygiene_touch_log(state, vault, busy):
    import beyin_v3_hygiene as module
    log = state / 'touch-log.tsv'
    log.write_text('1\teski/not.md\n' * 20000, encoding='utf-8')
    busy()
    module.touch_log(state, vault, {'hook_event_name': 'PostToolUse', 'tool_name': 'Write',
                                    'tool_input': {'file_path': str(vault / 'Notlar/a.md')}})
    return log

@place()
def usage_gap(state, vault, busy):
    import beyin_v3_usage as module
    (state / module.DATABASE).write_bytes(b'sentetik, bir veritabani degil')
    module._gap(state, 'oturum').write_bytes(b'eski')
    busy()
    module.missed_delivery(state, 'oturum')
    return module._gap(state, 'oturum')

@place()
def private_observations(state, vault, busy):
    import beyin_v3_observations as module
    path = state / module.LEDGER
    path.write_bytes(b'{}\n')
    before = path.stat().st_ino
    busy()
    module._moved_to_private(path)
    assert path.stat().st_ino != before
    assert path.read_bytes() == b'{}\n'
    assert not list(state.glob(f'.{module.LEDGER}.*.private'))
    path.write_bytes(b'{}\n{}\n')  # what the caller does next
    return path

@place()
def openbot_file(state, vault, busy):
    import beyin_v3_openbot as module
    path, staged = vault / 'AGENTS.md', vault / 'hazir'
    path.write_bytes(b'eski')
    staged.write_bytes(b'yeni')
    busy()
    module._apply(path, staged)
    return path

@place(operation='rename')
def parked_skill(state, vault, busy):
    import beyin_v3_skills as module
    root = vault / '.claude/skills'
    skill = root / (module.PARKED[0] + 'sentetik')
    skill.mkdir(parents=True)
    (skill / 'SKILL.md').write_bytes(b'x')
    busy()
    module._relocate_parked(root, vault)
    return skill / 'SKILL.md'

@place(operation='rename')
def installed_skill(state, vault, busy):
    import beyin_v3_skills as module
    source, target = vault / '.agents/skills/a', vault / '.claude/skills/a'
    for folder, data in ((source, b'yeni'), (target, b'eski')):
        folder.mkdir(parents=True)
        (folder / 'SKILL.md').write_bytes(data)
    expected = module._tree(target, vault, None, True)
    busy()
    module._copy(source, target, expected, vault)
    return target / 'SKILL.md'

@place(operation='unlink')
def undone_workspace(state, vault, busy):
    import beyin_v3_workspaces as module
    (vault / 'a.md').write_bytes(b'x')
    busy()
    made = [{'path': vault / 'a.md', 'content': b'x', 'complete': True}]
    try:
        module._compensate(vault, 'sentetik', 'x', False, [], made, [], ValueError('sentetik'))
    except ValueError:
        pass  # what the caller reports
    return vault / 'a.md'

@place(operation='unlink')
def archived_note(state, vault, busy):
    import beyin_v3_writelog as module
    (vault / 'a.md').write_bytes(b'x')
    (vault / 'arsiv').mkdir()
    busy()
    module._move_without_replace(vault / 'a.md', vault / 'arsiv/a.md', hashlib.sha256(b'x').hexdigest())
    return vault / 'a.md'

@place(operation='unlink')
def gemini_rules(state, vault, busy):
    import beyin_v3_bridge as module
    home = vault.parent / 'ev'
    module.global_gemini_md_path(home=home).parent.mkdir(parents=True)
    module.update_gemini_md(home=home)
    busy()
    module.remove_gemini_md(home=home)
    return module.global_gemini_md_path(home=home)

@place(waits=False, operation='unlink')
def ended_session(state, vault, busy):
    import beyin_v3_parallel as module
    module.save_settings(state, True)
    module.touch(state, 'claude', 'oturum')
    marker = module._folder(state) / module._marker_name('claude', 'oturum')
    assert marker.is_file()
    busy()
    module.end(state, 'claude', 'oturum')
    return marker

class PlacesTest(Folder):
    def run_place(self, name, times):
        function, _, operation = PLACES[name]
        root = self.folder / (name + str(times))
        state, vault = root / 'state', root / 'Kasa Ölçüm'
        for folder in (state, vault):
            folder.mkdir(parents=True)
        seen, hold = {}, held(times, operation)
        shot = lambda: {path.relative_to(root).as_posix(): path.read_bytes()
                        for path in root.rglob('*') if path.is_file() and not path.is_symlink()}

        with ExitStack() as stack:
            def busy():
                seen['before'] = shot()
                seen['calls'], seen['waits'] = stack.enter_context(hold)

            try:
                path = function(state, vault, busy)
            except OSError as exc:
                path = None
                self.assertIn('başka bir program', str(exc))
        after = shot()
        self.assertEqual([entry for entry in after if '.beyin-' in Path(entry).name and re.search(TEMPORARY + '$', entry)
                          or entry.endswith('.tmp')], [])
        return seen, after, path and path.relative_to(root).as_posix()

    def test_a_short_hold_costs_a_wait_and_a_long_one_keeps_the_old_file(self):
        for name, (_, waits, _) in PLACES.items():
            if name == 'recall_log' and os.name == 'nt':
                continue  # uses MoveFileExW there
            with self.subTest(name):
                if waits:
                    seen, after, path = self.run_place(name, 2)
                    self.assertGreaterEqual(len(seen['calls']), 3)
                    self.assertEqual(seen['waits'][:2], list(files.WAITS[:2]))
                    self.assertNotEqual(after.get(path), seen['before'].get(path))
                seen, after, path = self.run_place(name, 999)
                self.assertEqual(seen['waits'], list(files.WAITS if waits is True else files.WAITS[:waits]))
                for entry, data in seen['before'].items():
                    self.assertTrue(after[entry].startswith(data), entry)

    def test_an_interrupted_update_without_the_new_module_still_writes(self):
        scripts = self.folder / 'scripts'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('beyin_v3_files.py', '__pycache__'))
        run = subprocess.run([sys.executable, '-B', '-c', textwrap.dedent("""
            import sys, tempfile
            from pathlib import Path
            sys.path.insert(0, sys.argv[1])
            import v3_file_writes_test as places
            for name in [name for name in sys.modules if name.startswith('beyin_')]:
                del sys.modules[name]
            sys.path[:] = [sys.argv[2]] + [entry for entry in sys.path if entry != str(places.SCRIPTS)]
            for name, (function, *_) in places.PLACES.items():
                with tempfile.TemporaryDirectory() as folder:
                    state, vault = Path(folder).resolve() / 'state', Path(folder).resolve() / 'vault'
                    state.mkdir(), vault.mkdir()
                    print(name, flush=True)
                    function(state, vault, lambda: None)
            assert 'beyin_v3_files' not in sys.modules
            assert Path(sys.modules['beyin_v3_sync'].__file__).parent == Path(sys.argv[2])
            """), str(ROOT / 'tests'), str(scripts)], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(run.returncode, 0, run.stdout[-200:] + run.stderr)

def _retired_view(state, vault, busy):
    import beyin_v3_projections as module
    path = vault / 'knowledge.md'
    path.write_bytes(b'eski')
    digest = lambda data: hashlib.sha256(data).hexdigest()
    engine = SimpleNamespace(root=vault, _path=lambda relative: vault / relative)
    with patch.object(module, 'receipt_view_rows', return_value=[('knowledge.md', digest(b'eski'))]), \
            patch.object(module, 'is_receipt_view_source', return_value=True):
        busy()
        module._retire_stale_views(engine, SimpleNamespace(execute=lambda *_: None), {}, digest)

def _openbot_workspace(state, vault, busy):
    import beyin_v3_openbot as module
    workspace = vault.parent / 'proje'
    workspace.mkdir()
    (vault / 'beyin.py').write_bytes(b'')
    (workspace / 'AGENTS.md').write_bytes(b'# eski\n')
    busy()
    module.install_openbot_bridge(vault, state, [workspace], home=vault.parent)

def _gemini_text(state, vault, busy):
    import beyin_v3_bridge as module
    (vault / 'GEMINI.md').write_bytes(b'eski')
    busy()
    module._write_gemini_md(vault / 'GEMINI.md', 'yeni')

def _compacted_note(state, vault, busy):
    import beyin_v3_compact as module
    folder = vault / 'companion'
    folder.mkdir()
    (folder / 'Last-Session.md').write_text('## Previous\n2023-10-01 12:00: Test entry\n', encoding='utf-8')
    write = module._write

    def last(path, text):
        if path.name == 'Last-Session.md':
            busy()
        write(path, text)
    with patch.object(module, '_write', last):
        try:
            result = module._compact_files(vault, folder, {'Last-Session.md': 10, 'Threads.md': 1000}, dry_run=False,
                                           now=datetime(2023, 10, 1, tzinfo=timezone.utc))
        except OSError as exc:
            raise AssertionError('the compaction stopped with its archive half done') from exc
    assert result['files']['Last-Session.md']['status'] == 'conflict', result

def _updated_file(state, vault, busy):
    import beyin_v3_update as module
    (vault / '.claude/scripts').mkdir(parents=True)
    (vault / '.claude/scripts/beyin_v3.py').write_bytes(b'eski')
    busy()
    module._apply(vault, state, {'schema': 1, 'vault': str(vault), 'direction': 'uninstall', 'operations': [
        {'scope': 'vault', 'name': '.claude/scripts/beyin_v3.py', 'old': module.encode(b'eski'),
         'new': module.encode(b'yeni')}]})

class EditDuringWaitTest(Folder):
    def test_an_edit_saved_while_a_write_waits_is_kept(self):
        import beyin_v3_update as update
        places = {name: PLACES[name] for name in ('note_rewrite', 'lint_moc', 'undone_workspace', 'undone_compaction',
                                                  'archived_note', 'preferences', 'project_scopes', 'workspace_registry',
                                                  'exclusions')}
        places.update(retired_view=(_retired_view, True, 'unlink'), openbot=(_openbot_workspace, True, 'replace'),
                      updated_file=(_updated_file, True, 'replace'), gemini=(_gemini_text, True, 'replace'),
                      compacted=(_compacted_note, True, 'replace'))
        for name, (function, _, operation) in places.items():
            with self.subTest(name), ExitStack() as stack:
                state, vault = self.folder / name / 'state', self.folder / name / 'vault'
                state.mkdir(parents=True), vault.mkdir()
                hold = held(1, operation, module=update if name == 'updated_file' else files)
                edited = []

                def busy():
                    calls, _ = stack.enter_context(hold)

                    def save(_):
                        edited.append(Path(calls[-1][-1]))
                        edited[-1].write_bytes(b'kullanici')
                    stack.enter_context(patch.object(files.time, 'sleep', save))

                with suppress(OSError, ValueError, RuntimeError):
                    function(state, vault, busy)
                self.assertEqual(edited[0].read_bytes(), b'kullanici')

@contextmanager
def loaded(relative):
    path, before = ROOT / relative, list(sys.path)
    spec = importlib.util.spec_from_file_location('alone_' + path.stem.replace('-', '_'), path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        with patch.dict(sys.modules, {spec.name: module}):
            spec.loader.exec_module(module)
            yield module
    finally:
        sys.path[:] = before

def _new_running(module, path):
    with patch.object(module, '_running_path', return_value=path):
        module.write_running(path.parent, SimpleNamespace(port=1, token='sentetik'))

def _new_client_settings(module, path):
    path.write_text('{}', encoding='utf-8')
    with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(path.parent)):
        module.ayarla(True)

ALONE = {
    'template/.claude/scripts/beyin_v3_yakala.py': [('kart.md', lambda m, p: m._atomic_text(p, 'yeni')), ('is.json', lambda m, p: m._agent_json(p, {'a': 1}))],
    'extras/kapak-uretimi/uret.py': [('a.png', lambda m, p: m.yerine_yaz(p, b'yeni'))],
    'extras/web-kopru/web_kopru.py': [('ozet.md', lambda m, p: m._atomic_write_private(p, 'yeni'))],
    'extras/ruya/ozet.py': [('iz.json', lambda m, p: m.yerine_yaz(p, 'yeni'))],
    'extras/kullanim-paneli/panel.py': [('running.json', _new_running)],
    'extras/uzun-cikti/kisalt.py': [('settings.json', _new_client_settings)],
}

class AloneTest(Folder):
    def test_a_short_hold_costs_a_wait_and_a_failure_keeps_the_old_file_without_a_copy(self):
        for number, (relative, name, write) in enumerate(
                (relative, name, write) for relative, writes in ALONE.items() for name, write in writes):
            with self.subTest(relative, name=name), loaded(relative) as module:
                folder = self.folder / str(number)
                folder.mkdir()
                path = folder / name
                path.write_bytes(b'{}')
                full = patch.object(os, 'replace', side_effect=OSError(errno.ENOSPC, 'synthetic full disk'))
                for stop in (held(999, module=module), full):
                    with stop, self.assertRaises(OSError):
                        write(module, path)
                    self.assertEqual((path.read_bytes(), self.names(folder)), (b'{}', [name]))
                with held(2, module=module) as (_, waits):
                    write(module, path)
                self.assertEqual(waits, list(files.WAITS[:2]))
                self.assertNotEqual(path.read_bytes(), b'{}')
                self.assertEqual(self.names(folder), [name])

    def test_the_embedding_worker_saves_although_it_runs_isolated(self):
        cache = self.folder / 'cache.bin'
        run = subprocess.run([sys.executable, '-I', '-B', '-c', textwrap.dedent('''
            import runpy, sys, types
            from pathlib import Path
            sys.modules['win32crypt'] = types.SimpleNamespace(CryptProtectData=lambda data, *_: data)
            worker = runpy.run_path(sys.argv[1])['_Worker']
            matrix = types.SimpleNamespace(tobytes=lambda order: b'sentetik')
            worker._save(types.SimpleNamespace(generation=1, path=Path(sys.argv[2])), [], [], matrix)
            '''), str(ROOT / 'extras/ruya/research/embedding.py'), str(cache)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(cache.read_bytes().endswith(b'sentetik'))

    def test_the_client_settings_can_be_new_while_a_scanner_holds_the_file(self):
        with loaded('extras/uzun-cikti/kisalt.py') as module, held(1, module=module), \
                patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.folder)):
            module.ayarla(True)
        self.assertIn('kisalt.py', (self.folder / 'settings.json').read_text(encoding='utf-8'))

    def test_the_client_settings_keep_their_permissions(self):
        path = self.folder / 'settings.json'
        path.write_text('{"model": "sentetik"}', encoding='utf-8')
        path.chmod(0o644)
        with loaded('extras/uzun-cikti/kisalt.py') as module:
            before = stat.S_IMODE(path.stat().st_mode)
            with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.folder)):
                module.ayarla(True)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), before)

SHARED = 'beyin_v3_files'
# Files, or single functions, that may rename or replace in their own way, and why.
OWN_WAY = {
    'template/.claude/scripts/compile.py': 'the V2 engine, frozen: the installer knows its published hashes',
    'template/.claude/scripts/flush.py': 'the V2 engine',
    'template/.claude/scripts/antigravity_hooks.py': 'the V2 engine',
    'template/.claude/scripts/render_codex_hooks.py': 'the V2 engine',
    'template/.claude/scripts/render_antigravity_hooks.py': 'the V2 engine',
    'template/.claude/scripts/beyin_v3_import_guard.py': 'runs before any import and may use only sys and os; a cache',
    'template/.claude/scripts/beyin_v3_hatirla.py:_durable_replace': 'the write-through replacement of Windows, inside _patiently',
    'template/.claude/scripts/beyin_v3_sync.py:_retry_sharing': 'only compares with os.rename, for an older neighbour',
    'extras/hivemind/hivemind.py:yerine_koy': 'its own sabirla() waits around it',
    'extras/ruya/upgrade.py': 'swaps whole folders and finishes an interrupted swap on the next run',
    'extras/ruya/e5.py': 'moves a new download into place; the setup can be run again',
    'scripts/evaluate_v3_answers.py': 'a maintainer tool',
}
# A file written in place is lost when the disk is full. These functions write only a new file.
NEW_FILE_ONLY = {
    'beyin_v3_hatirla.py:_change_log': 'the temporary file of a replacement',
    'beyin_v3_migrate.py:finalize_migration': 'a copy in the state folder; removed when the migration fails',
    'beyin_v3_update.py:_download_release': 'a temporary folder',
    'beyin_v3_update.py:_preflight': 'a temporary folder',
    'beyin_v3_update.py:_resume': 'a temporary folder',
    'beyin_v3_yakala.py:youtube_tracks': 'a temporary folder',
    'beyin_v3_yakala.py:_temp_picture': 'a temporary folder',
    'beyin_v3_yakala.py:_agent_music_sample': 'a new sample in the folder of the job',
    'beyin_v3_yakala.py:_agent_run_job': 'the streams of one run',
    'graf_kontrol.py:_selftest': 'a temporary folder',
}

def _up(node):
    while hasattr(node, 'parent'):
        node = node.parent
        yield node

def _guarded(node):
    """True in a `try:` with an `except ImportError:` (or `except Exception:`), or inside that fallback."""
    return any(isinstance(up, ast.Try) and any(getattr(name, 'id', '') in ('ImportError', 'Exception') for handler in up.handlers
                                               if handler.type is not None for name in ast.walk(handler.type))
               for up in _up(node))

def _function(node):
    return next((up.name for up in _up(node) if isinstance(up, ast.FunctionDef)), '')

def other_ways(nodes):
    for node in nodes:
        if not isinstance(node, (ast.Attribute, ast.ImportFrom)):
            continue
        if isinstance(node, ast.Attribute) and node.attr not in ('replace', 'rename', 'renames', 'move'):
            continue
        if any(isinstance(up, ast.ExceptHandler) and getattr(up.type, 'id', '') == 'ImportError' for up in _up(node)):
            continue  # the fallback for a missing beyin_v3_files.py
        if isinstance(node, ast.ImportFrom) and node.module in ('os', 'shutil'):
            if {alias.name for alias in node.names} & {'replace', 'rename', 'renames', 'move'}:
                yield node.lineno, _function(node), 'import'
        if not isinstance(node, ast.Attribute):
            continue
        owner = node.value.id if isinstance(node.value, ast.Name) else ''
        call = node.parent if isinstance(node.parent, ast.Call) else None
        if owner == 'os' and node.attr in ('replace', 'rename', 'renames') or owner == 'shutil' and node.attr == 'move':
            if not (call and call.func is not node and getattr(call.func, 'id', '') == '_patiently'):
                yield node.lineno, _function(node), owner + '.' + node.attr
        elif call and call.func is node and node.attr in ('replace', 'rename') and owner != 'dataclasses' and (
                owner == 'Path' or any(word.arg == 'target' for word in call.keywords) or
                len(call.args) == 1 and not call.keywords and not isinstance(call.args[0], ast.Starred)):
            yield node.lineno, _function(node), 'Path.' + node.attr

def in_place(nodes):
    for node in nodes:
        if not isinstance(node, ast.Call):
            continue
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
        if name in ('write_text', 'write_bytes', 'copy', 'copy2', 'copyfile') and (
                name.startswith('write_') or getattr(getattr(node.func, 'value', None), 'id', '') == 'shutil'):
            yield node.lineno, _function(node), name
        elif name == 'open':
            modes = [value.value for value in [*node.args, *(word.value for word in node.keywords if word.arg == 'mode')]
                     if isinstance(value, ast.Constant) and isinstance(value.value, str)]
            if any(re.fullmatch(r'w[bt+]*', mode) for mode in modes) and 'devnull' not in ast.dump(node):
                yield node.lineno, _function(node), 'open for writing'
            if any(isinstance(part, ast.Attribute) and part.attr == 'O_TRUNC' for part in ast.walk(node)):
                yield node.lineno, _function(node), 'O_TRUNC'

class OneWayTest(unittest.TestCase):
    @staticmethod
    def sources():
        for folder in ('template/.claude/scripts', 'scripts', 'extras'):
            for path in sorted((ROOT / folder).rglob('*.py')):
                if not path.name.startswith('test_') and 'tests' not in path.parts:
                    yield path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8')

    def test_only_safe_writes_and_guarded_imports(self):
        own, new, copies = set(), set(), {}
        for name, source in self.sources():
            if not re.search(r'replace|rename|move|write_|copy|open|beyin_v3_files', source):
                continue
            tree = ast.parse(source)
            # Standalone scripts ship their own copies of the Windows retry and atomic writer.
            parts = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
            if '_patiently' in parts:
                parts.update((t.id, n.value) for n in tree.body if isinstance(n, ast.Assign)
                             for t in n.targets if isinstance(t, ast.Name) and t.id == 'WAITS')
                for part in parts.keys() & {'WAITS', '_read_only', '_patiently', 'write_file', 'replace_file', 'remove_file'}:
                    body = ast.dump(parts[part])
                    self.assertEqual(copies.setdefault(part, body), body, name)
            nodes = list(ast.walk(tree))
            for node in nodes:
                for child in ast.iter_child_nodes(node):
                    if child._fields:  # skip shared operator and context nodes
                        child.parent = node
                if (isinstance(node, ast.ImportFrom) and node.module == SHARED or
                        isinstance(node, ast.Import) and any(a.name == SHARED for a in node.names)):
                    self.assertTrue(_guarded(node), (name, node.lineno))
            for line, function, what in other_ways(nodes):
                key = name if name in OWN_WAY else name + ':' + function
                self.assertIn(key, OWN_WAY, (name, line, what))
                own.add(key)
            if (name.startswith(('template/', 'scripts/beyin_v3.py', 'scripts/beyin_entry.py', 'scripts/install_v3.py'))
                    and 'V2 engine' not in OWN_WAY.get(name, '') and 'import_guard' not in name):
                for line, function, what in in_place(nodes):
                    key = Path(name).name + ':' + function
                    self.assertIn(key, NEW_FILE_ONLY, (name, line, what))
                    new.add(key)
        self.assertEqual((own, new), (set(OWN_WAY), set(NEW_FILE_ONLY)))

if __name__ == "__main__":
    unittest.main()
