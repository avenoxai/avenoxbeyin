"""One way to write, rename and remove a file (template/.claude/scripts/beyin_v3_files.py).

Windows is simulated: the operation raises the WinError another program causes, and the shared module
sees os.name 'nt'. Everything here is synthetic.
"""
import ast
from contextlib import contextmanager
import errno
import functools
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

from v3_package_helpers import isolated_env

ROOT = Path(__file__).resolve().parents[1]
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
        temporary = tempfile.TemporaryDirectory(prefix='v3-file-writes-')
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()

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
            self.assertEqual(self.path.read_bytes(), b'new %d\r\n' % code)
            self.assertEqual(self.names(), [self.path.name])

    def test_a_program_that_never_lets_go_leaves_the_old_file_and_a_clear_error(self):
        with held(99) as (calls, waits), self.assertRaises(PermissionError) as caught:
            files.write_file(self.path, b'new')
        self.assertEqual(waits, list(files.WAITS))
        self.assertLess(sum(waits), 1)
        self.assertEqual(self.path.read_bytes(), b'old\r\n')
        self.assertEqual(self.names(), [self.path.name])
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

        class Full:
            def __init__(self, stream):
                self.stream = stream

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.stream.close()

            def write(self, data):
                self.stream.write(data[:1])
                raise full
        real = os.fdopen
        for step in (patch.object(os, 'fdopen', lambda fd, mode: Full(real(fd, mode))),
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

    def test_a_look_at_a_file_that_cannot_be_read_yet_is_part_of_the_wait(self):
        path, looks = self.folder / 'a.md', []
        path.write_bytes(b'old')

        def look(_):
            looks.append(1)
            if len(looks) == 2:
                raise PermissionError(errno.EACCES, 'synthetic: open() gives no WinError')
        with held(1) as (_, waits):
            files.write_file(path, b'new', before_replace=look)
        self.assertEqual((path.read_bytes(), len(looks), len(waits)), (b'new', 3, 2))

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
        with held(2, 'rename') as (calls, _):
            files.rename_file(first, second)
        self.assertEqual((len(calls), self.names()), (3, ['b.md']))
        with held(2) as (calls, _):
            files.replace_file(second, first)
        self.assertEqual((len(calls), self.names()), (3, ['a.md']))
        with held(2, 'unlink') as (calls, _):
            files.remove_file(first)
        self.assertEqual((len(calls), self.names()), (3, []))
        files.remove_file(first)  # already gone is fine


class FirstWriteTest(Folder):
    """The places below replace existing files. A first save must also survive a short hold."""

    def test_settings_are_readable_after_a_retry(self):
        import beyin_v3_exclusions as exclusions
        import beyin_v3_index as index
        import beyin_v3_parallel as parallel
        import beyin_v3_projects as projects
        import beyin_v3_scheduled as scheduled

        def retried(write, *args, **kwargs):
            with held(2) as (calls, _):
                result = write(*args, **kwargs)
            self.assertEqual(len(calls), 3, write)
            return result

        vault, state = self.folder, self.folder / 'state'
        self.assertEqual(retried(exclusions.save_exclusions, vault, ['launchers']), ['launchers'])
        self.assertEqual(exclusions.read_exclusions(vault), ['launchers'])
        self.assertTrue(retried(parallel.save_settings, state, True))
        self.assertEqual(parallel.read_settings(state), (True, True))
        self.assertTrue(retried(parallel._write, state / 'marker.json', {'schema': 1, 'session': 'abc'}))
        self.assertTrue((state / 'marker.json').is_file())
        self.assertEqual(retried(index.save, state, vault, add=('vendor',)), ['vendor'])
        self.assertEqual(index.read(state, vault)[0], ['vendor'])
        record = {'schema': 1, 'status': 'ok'}
        retried(scheduled._write, state / scheduled.RECORD_FILE, record)
        self.assertEqual(scheduled._read(state / scheduled.RECORD_FILE), record)
        scopes = {'folders': {'alpha': 'alpha'}, 'shared_unscoped': False}
        retried(projects._save_project_scopes, vault, scopes)
        self.assertEqual(json.loads((vault / projects.PROJECT_SCOPES_FILE).read_bytes()), scopes)

    def test_a_failed_first_save_leaves_no_file(self):
        import beyin_v3_exclusions as exclusions
        import beyin_v3_parallel as parallel
        import beyin_v3_projects as projects
        import beyin_v3_scheduled as scheduled

        save = lambda: exclusions.save_exclusions(self.folder, ['launchers'])
        schedule = lambda: scheduled._write(self.folder / scheduled.RECORD_FILE, {'schema': 1, 'status': 'ok'})
        for write, code in ((save, 33), (schedule, 33), (save, 5), (schedule, 5),
                            (lambda: parallel.save_settings(self.folder, True), 5),
                            (lambda: projects._save_project_scopes(self.folder, {'folders': {}}), None)):
            with self.subTest(write=write, code=code), held(99, code=code) as (calls, waits), \
                    patch.object(files, '_read_only', return_value=code == 5):
                with self.assertRaises(PermissionError):
                    write()
                self.assertEqual(waits, list(files.WAITS) if code == 33 else [])
                self.assertEqual(len(calls), len(waits) + 1)
                self.assertEqual(self.names(), [])


PLACES = {}


def place(waits=True, operation='replace'):
    """A place that writes a file, or renames or removes it, and returns its path. waits: all, none or the first few.

    After its `busy()` another program holds the files: os.<operation> refuses."""
    def add(function):
        PLACES[function.__name__] = function, waits, operation
        return function
    return add


@place()
def exclusions(state, vault, busy):
    import beyin_v3_exclusions as module
    module.save_exclusions(vault, [])
    busy()
    module.save_exclusions(vault, ['skills/beyin'])
    return module.exclusions_path(vault)


@place()
def hermes_platforms(state, vault, busy):
    import beyin_v3_hermes as module
    module.save_platforms(state, attended=['slack'])
    busy()
    module.save_platforms(state, attended=['discord'])
    return state / module.SETTINGS_FILE


@place()
def hermes_turns(state, vault, busy):
    import beyin_v3_hermes as module
    module.save_turns(state, {})
    busy()
    module.save_turns(state, {'a' * 64: {'platform': 'slack', 'turns': 2, 'at': time.time()}})
    return state / module.TURNS_FILE


@place()
def hermes_local_context(state, vault, busy):
    import beyin_v3_hermes as module
    module.record_local_context(state, False)
    busy()
    module.record_local_context(state, True)
    return state / module.LOCAL_CONTEXT_FILE


@place()
def hygiene_settings(state, vault, busy):
    import beyin_v3_hygiene as module
    module.save_settings(state, {})
    busy()
    module.save_settings(state, {'promotion': True})
    return state / module.SETTINGS_FILE


@place()
def hygiene_inbox(state, vault, busy):
    import beyin_v3_hygiene as module
    module.save_inbox_settings(state, {})
    busy()
    module.save_inbox_settings(state, {next(iter(module.INBOX_DEFAULTS)): True})
    return state / module.INBOX_SETTINGS_FILE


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
def parallel_settings(state, vault, busy):
    import beyin_v3_parallel as module
    module.save_settings(state, False)
    busy()
    module.save_settings(state, True)
    return state / module.SETTINGS_FILE


@place(waits=2)
def parallel_marker(state, vault, busy):
    import beyin_v3_parallel as module
    module._write(state / 'marker.json', {'at': 1})
    busy()
    module._write(state / 'marker.json', {'at': 2})
    return state / 'marker.json'


@place()
def project_scopes(state, vault, busy):
    import beyin_v3_projects as module
    module._save_project_scopes(vault, {'a': 1})
    busy()
    module._save_project_scopes(vault, {'a': 2})
    return vault / module.PROJECT_SCOPES_FILE


@place()
def workspace_registry(state, vault, busy):
    import beyin_v3_workspaces as module
    module._save_registry(vault, {'a': 1})
    busy()
    module._save_registry(vault, {'a': 2})
    return vault / module.WORKSPACES_FILE


@place()
def release_state(state, vault, busy):
    import beyin_v3_releases as module
    module.atomic_json(state / 'release-cache.json', {'a': 1})
    busy()
    module.atomic_json(state / 'release-cache.json', {'a': 2})
    return state / 'release-cache.json'


@place()
def scheduled_record(state, vault, busy):
    import beyin_v3_scheduled as module
    module._write(state / module.RECORD_FILE, {'a': 1})
    busy()
    module._write(state / module.RECORD_FILE, {'a': 2})
    return state / module.RECORD_FILE


@place()
def kapi_record(state, vault, busy):
    import beyin_v3_kapi as module
    module._atomic_write(state / 'kapi.json', {'a': 1})
    busy()
    module._atomic_write(state / 'kapi.json', {'a': 2})
    return state / 'kapi.json'


@place()
def index_exclusions(state, vault, busy):
    import beyin_v3_index as module
    module._write_json(state, 'index.json', {'a': 1})
    busy()
    module._write_json(state, 'index.json', {'a': 2})
    return state / 'index.json'


@place()
def web_running(state, vault, busy):
    import beyin_v3_web as module
    server = SimpleNamespace(port=1, token='sentetik', read_only=True)
    module.write_running(state, server)
    busy()
    server.port = 2
    module.write_running(state, server)
    return module._running_path(state)


@place()
def devices_settings(state, vault, busy):
    import beyin_v3_devices as module
    module._atomic(state / module.SETTINGS_FILE, 'a')
    busy()
    module._atomic(state / module.SETTINGS_FILE, 'b')
    return state / module.SETTINGS_FILE


@place()
def preferences(state, vault, busy):
    import beyin_v3_preferences as module
    module.save(vault, {}, 'normal')
    busy()
    module.save(vault, {}, 'manual')
    return vault / '.beyin-preferences.json'


@place()
def damaged_preferences(state, vault, busy):
    import beyin_v3_preferences as module
    path = vault / '.beyin-preferences.json'
    path.write_bytes(b'{bozuk')
    busy()
    module.replace_invalid(vault, {}, 'manual')
    return path


@place()
def daily_layout(state, vault, busy):
    import beyin_v3_preferences as module
    module.save_daily_layout(vault, 'v3')
    busy()
    module.save_daily_layout(vault, 'flat')
    return vault / '.beyin-daily-layout.json'


@place()
def person_template(state, vault, busy):
    import beyin_v3_preferences as module
    module.save_person_template(vault, 'seed')
    busy()
    module.save_person_template(vault, 'off')
    return module._person_template_path(vault)


@place()
def context_share(state, vault, busy):
    import beyin_v3_preferences as module
    module.save_context_share(state, 'top')
    busy()
    module.save_context_share(state, 'balanced')
    return state / module.CONTEXT_SHARE_FILE


@place()
def dedupe_settings(state, vault, busy):
    import beyin_v3_dedupe as module
    module.save_settings(state, False)
    busy()
    module.save_settings(state, True)
    return state / module.SETTINGS_FILE


@place()
def dedupe_ledger(state, vault, busy):
    import beyin_v3_dedupe as module
    module.record_delivered(state, 'claude', 'oturum', [], notice='bir')
    busy()
    module.record_delivered(state, 'claude', 'oturum', [], notice='iki')
    return module._session_file(state, 'claude', 'oturum')


@place()
def learning_candidates(state, vault, busy):
    import beyin_v3_learning as module
    module.stage_candidate(state, 'oturum', 'Sentetik öğrenme adayı', scope='global')
    busy()
    module.resolve_candidates(state, 'oturum')
    return state / module.LEARNING_STATE_FILE


@place()
def mutation_queue(state, vault, busy):
    import beyin_v3_mutation as module
    module._save_all_mutations(state, [{'a': 1}])
    busy()
    module._save_all_mutations(state, [{'a': 2}])
    return state / module.MUTATION_QUEUE_FILE


@place()
def note_idempotency(state, vault, busy):
    import beyin_v3_notes as module
    module._save_idempotency(vault / 'kayit.json', {'a': 1}, 'x')
    busy()
    module._save_idempotency(vault / 'kayit.json', {'a': 2}, 'x')
    return vault / 'kayit.json'


@place()
def usage_gap(state, vault, busy):
    import beyin_v3_usage as module
    (state / module.DATABASE).write_bytes(b'sentetik, bir veritabani degil')
    module._gap(state, 'oturum').write_bytes(b'eski')
    busy()
    module.missed_delivery(state, 'oturum')
    return module._gap(state, 'oturum')


@place(waits=False)
def token_counts(state, vault, busy):
    import beyin_v3 as module
    for text in ('bir', 'iki'):
        if text == 'iki':
            busy()
        cache = module._CountCache(state)
        cache.counts(text)
        cache.save()
    return state / 'token-counts.json'


@place()
def jev_audit_settings(state, vault, busy):
    import beyin_v3_jev as module
    module.save_audit_config(state, {'a': 1})
    busy()
    module.save_audit_config(state, {'a': 2})
    return module._audit_config_path(state)


@place()
def jev_call_log(state, vault, busy):
    import beyin_v3_jev_client as module
    log = vault / 'jev-calls.jsonl'
    log.write_bytes(b'{"at": 1}\n' * (module.LOG_LIMIT // 10 + 2))
    busy()
    module.log_event(vault, {'event': 'sentetik'})
    return log


@place()
def hook_state(state, vault, busy):
    import beyin_v3_hook as module
    module.atomic(state / 'hook-health.json', {'a': 1})
    busy()
    module.atomic(state / 'hook-health.json', {'a': 2})
    return state / 'hook-health.json'


@place(operation='unlink')
def hook_edit_window(state, vault, busy):
    import beyin_v3_hook as module
    pending = state / 'bekleyen'
    pending.touch()
    busy()
    module._receipt_reminder_result(state / 'hatirlatildi', pending, 'UserPromptSubmit', True, 'sentetik', window=1.0)
    return pending


@place()
def lint_moc(state, vault, busy):
    import beyin_v3_lint as module
    path = vault / 'MOC.md'
    path.write_bytes(b'eski')
    busy()
    module._replace_if_unchanged(path, b'yeni', module._snapshot(path)[1])
    return path


@place()
def note_rewrite(state, vault, busy):
    import beyin_v3_note_metadata as module
    path = vault / 'not.md'
    path.write_bytes(b'eski')
    busy()
    module.atomic_note(path, 'yeni')
    return path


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


@place(operation='unlink')
def openbot_removal(state, vault, busy):
    import beyin_v3_openbot as module
    (vault / 'AGENTS.md').write_bytes(b'eski')
    busy()
    module._apply(vault / 'AGENTS.md', None)
    return vault / 'AGENTS.md'


@place()
def forgotten_receipt(state, vault, busy):
    import beyin_v3_receipt_forget as module
    path = vault / 'makbuz.md'
    path.write_bytes(b'sentetik')
    busy()
    module._remove_checked(path, hashlib.sha256(b'sentetik').digest(), vault / '.bekleyen')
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


@place()
def recall_log(state, vault, busy):
    import beyin_v3_hatirla as module
    log = module.reserve(state, {'id': 'a', 'surum': 1}) and next(state.rglob('*.jsonl'))
    busy()
    module.reserve(state, {'id': 'b', 'surum': 1})
    return log


@place()
def launcher_settings(state, vault, busy):
    import beyin_v3_user_launcher as module
    module.save(state / 'beyin-launcher.json', {'a': 1})
    busy()
    module.save(state / 'beyin-launcher.json', {'a': 2})
    return state / 'beyin-launcher.json'


@place()
def scheduled_notice(state, vault, busy):
    import beyin_v3_scheduled as module
    module._write(state / module.NOTICE_FILE, {'schema': 1, 'text': 'x'})
    busy()
    module.session_notice(state)
    return state / module.NOTICE_FILE


@place(operation='unlink')
def session_goal_off(state, vault, busy):
    import beyin_v3_checkpoint as module
    module.goal_setting(state, 'on')
    busy()
    module.goal_setting(state, 'off')
    return state / 'session-goal.enabled'


@place(operation='unlink')
def receipt_notice_off(state, vault, busy):
    import beyin_v3_preferences as module
    module.receipt_notice(state, 'on')
    busy()
    module.receipt_notice(state, 'off')
    return state / 'receipt-notice.enabled'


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
def undone_compaction(state, vault, busy):
    import beyin_v3_compact as module
    (vault / 'a.md').write_bytes(b'x')
    busy()
    module._undo(vault / 'a.md', None, 'x')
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
    """Every place above still writes when another program holds its file for a moment."""

    def run_place(self, name, times):
        function, _, operation = PLACES[name]
        root = self.folder / (name + str(times))
        state, vault = root / 'state', root / 'Kasa Ölçüm'
        for folder in (state, vault):
            folder.mkdir(parents=True)
        seen, hold = {}, held(times, operation)
        shot = lambda: {path.relative_to(root).as_posix(): path.read_bytes()
                        for path in root.rglob('*') if path.is_file() and not path.is_symlink()}

        def busy():
            seen['before'] = shot()
            seen['calls'], seen['waits'] = hold.__enter__()
        try:
            try:
                path = function(state, vault, busy)
            except OSError as exc:
                path = None
                self.assertIn('başka bir program', str(exc))
        finally:
            hold.__exit__(None, None, None)
        after = shot()
        self.assertEqual([entry for entry in after if '.beyin-' in Path(entry).name and re.search(TEMPORARY + '$', entry)
                          or entry.endswith('.tmp')], [])
        return seen, after, path and path.relative_to(root).as_posix()

    def test_a_short_hold_costs_a_wait_and_a_long_one_keeps_the_old_file(self):
        for name, (_, waits, _) in PLACES.items():
            if name == 'recall_log' and os.name == 'nt':
                continue  # written through MoveFileExW there, which this stand-in for os.replace does not see
            with self.subTest(name):
                if waits:
                    seen, after, path = self.run_place(name, 2)
                    self.assertGreaterEqual(len(seen['calls']), 3)
                    self.assertEqual(seen['waits'][:2], list(files.WAITS[:2]))
                    self.assertNotEqual(after.get(path), seen['before'].get(path))
                seen, after, path = self.run_place(name, 999)
                self.assertEqual(seen['waits'], list(files.WAITS if waits is True else files.WAITS[:waits]))
                for entry, data in seen['before'].items():  # a log may have got its new line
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


class EditDuringWaitTest(PlacesTest):
    """The program that holds the file may be the editor that saves it: the new text stays."""
    test_a_short_hold_costs_a_wait_and_a_long_one_keeps_the_old_file = None
    test_an_interrupted_update_without_the_new_module_still_writes = None

    def test_an_edit_saved_while_a_write_waits_is_kept(self):
        import beyin_v3_update as update
        places = {name: PLACES[name] for name in ('note_rewrite', 'lint_moc', 'undone_workspace', 'undone_compaction',
                                                  'archived_note', 'preferences', 'project_scopes', 'workspace_registry',
                                                  'exclusions')}
        places.update(retired_view=(_retired_view, True, 'unlink'), openbot=(_openbot_workspace, True, 'replace'),
                      updated_file=(_updated_file, True, 'replace'), gemini=(_gemini_text, True, 'replace'),
                      compacted=(_compacted_note, True, 'replace'))
        for name, (function, _, operation) in places.items():
            with self.subTest(name):
                state, vault = self.folder / name / 'state', self.folder / name / 'vault'
                state.mkdir(parents=True), vault.mkdir()
                hold = held(1, operation, module=update if name == 'updated_file' else files)
                edited = []

                def busy():
                    calls, _ = hold.__enter__()

                    def save(_):
                        edited.append(Path(calls[-1][-1]))
                        edited[-1].write_bytes(b'kullanici')
                    patches.append(patch.object(files.time, 'sleep', save))
                    patches[-1].start()
                patches = []
                try:
                    function(state, vault, busy)
                except (OSError, ValueError, RuntimeError):
                    pass  # refused, as an edit just before the write always was
                finally:
                    patches[-1].stop()
                    hold.__exit__(None, None, None)
                self.assertEqual(edited[0].read_bytes(), b'kullanici')


@contextmanager
def loaded(relative):
    """A file that also runs alone, loaded by its path as a module of its own."""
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


def _new_card(module, path):
    module._atomic_text(path, 'yeni')


def _new_agent_record(module, path):
    module._agent_json(path, {'a': 1})


def _new_cover(module, path):
    module.yerine_yaz(path, b'yeni')


def _new_summary(module, path):
    module._atomic_write_private(path, 'yeni')


def _new_trace(module, path):
    module.yerine_yaz(path, 'yeni')


def _new_running(module, path):
    with patch.object(module, '_running_path', return_value=path):
        module.write_running(path.parent, SimpleNamespace(port=1, token='sentetik'))


def _new_client_settings(module, path):
    path.write_text('{}', encoding='utf-8')
    with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(path.parent)):
        module.ayarla(True)


ALONE = {
    'template/.claude/scripts/beyin_v3_yakala.py': [('kart.md', _new_card), ('is.json', _new_agent_record)],
    'extras/kapak-uretimi/uret.py': [('a.png', _new_cover)],
    'extras/web-kopru/web_kopru.py': [('ozet.md', _new_summary)],
    'extras/ruya/ozet.py': [('iz.json', _new_trace)],
    'extras/kullanim-paneli/panel.py': [('running.json', _new_running)],
    'extras/uzun-cikti/kisalt.py': [('settings.json', _new_client_settings)],
}


class AloneTest(Folder):
    """The files with a copy of the shared functions behave the same."""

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
    'scripts/triage_round.py': 'a maintainer tool',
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
    'beyin_v3_yakala.py:clipboard_image': 'a temporary folder',
    'beyin_v3_yakala.py:window_image': 'a temporary folder',
    'beyin_v3_yakala.py:_agent_music_sample': 'a new sample in the folder of the job',
    'beyin_v3_yakala.py:_agent_run_job': 'the streams of one run',
    'graf_kontrol.py:_selftest': 'a temporary folder',
}


@functools.lru_cache(maxsize=None)
def _tree(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            child.parent = node
    return tree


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


def other_ways(source):
    """(line, function, what) for each rename or replacement that does not go through the shared way.

    A plain removal is not listed: many of them are best effort, and one that fails loses nothing."""
    for node in ast.walk(_tree(source)):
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


def in_place(source):
    """(line, function, what) for each write that empties an existing file before it writes."""
    for node in ast.walk(_tree(source)):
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
    """New code writes, renames and replaces files through beyin_v3_files.py."""

    @staticmethod
    def sources():
        for folder in ('template/.claude/scripts', 'scripts', 'extras'):
            for path in sorted((ROOT / folder).rglob('*.py')):
                if not path.name.startswith('test_') and 'tests' not in path.parts:
                    yield path.relative_to(ROOT).as_posix(), path.read_text(encoding='utf-8')

    def test_nothing_replaces_or_renames_a_file_another_way(self):
        found, used = [], set()
        for name, source in self.sources():
            for line, function, what in other_ways(source):
                own = name if name in OWN_WAY else name + ':' + function
                used.add(own)
                if own not in OWN_WAY:
                    found.append(f'{name}:{line} {function}: {what}')
        self.assertEqual(found, [], 'Use write_file, replace_file or rename_file of beyin_v3_files.py '
                                    '(in a file that runs alone: a copy of its _patiently).')
        self.assertEqual(sorted(set(OWN_WAY) - used), [], 'no longer needed here')

    def test_nothing_in_the_installed_runtime_empties_a_file_before_it_writes(self):
        found, used = [], set()
        for name, source in self.sources():
            if 'V2 engine' in OWN_WAY.get(name, '') or 'import_guard' in name or not name.startswith(('template/', 'scripts/beyin_v3.py', 'scripts/beyin_entry.py', 'scripts/install_v3.py')):
                continue
            for line, function, what in in_place(source):
                key = name.rpartition('/')[2] + ':' + function
                used.add(key)
                if key not in NEW_FILE_ONLY:
                    found.append(f'{name}:{line} {function}: {what}')
        self.assertEqual(found, [], 'Use write_file of beyin_v3_files.py; a full disk keeps the old file then.')
        self.assertEqual(sorted(set(NEW_FILE_ONLY) - used), [], 'no longer needed here')

    def test_the_check_sees_the_usual_ways(self):
        for code in ('os.replace(a, b)', 'os.rename(a, b)', 'shutil.move(a, b)', 'Path(a).replace(b)', 'a.rename(b)',
                     'move = os.replace', 'from os import replace', 'a.replace(target=b)', 'Path.replace(a, b)'):
            with self.subTest(code):
                self.assertEqual(len(list(other_ways(code))), 1)
        for code in ('text.replace("a", "b")', 'text.replace(*pair)', 'when.replace(hour=1)', '_patiently(os.replace, a, b)',
                     'try:\n import x\nexcept ImportError:\n from os import replace'):
            with self.subTest(code):
                self.assertEqual(list(other_ways(code)), [])
        for code in ('a.write_text("x")', 'a.write_bytes(b"x")', 'open(a, "w")', 'a.open("wb")', 'open(a, mode="w")',
                     'shutil.copy2(a, b)', 'os.open(a, os.O_WRONLY | os.O_TRUNC)'):
            with self.subTest(code):
                self.assertEqual(len(list(in_place(code))), 1)
        for code in ('open(a)', 'open(a, "xb")', 'open(a, "a")', 'open(a, "rb")'):
            with self.subTest(code):
                self.assertEqual(list(in_place(code)), [])

    def test_a_copy_for_a_file_that_runs_alone_is_the_same_code(self):
        def parts(source):
            tree = _tree(source)
            found = {node.name: ast.dump(node) for node in tree.body if isinstance(node, ast.FunctionDef)}
            found.update((target.id, ast.dump(node.value)) for node in tree.body if isinstance(node, ast.Assign)
                         for target in node.targets if isinstance(target, ast.Name))
            return found
        shared, copies = parts((SCRIPTS / (SHARED + '.py')).read_text(encoding='utf-8')), []
        for name, source in self.sources():
            own = parts(source)
            if '_patiently' in own and not name.endswith('/' + SHARED + '.py'):
                copies.append(name)
                for part in set(own) & set(shared):
                    with self.subTest(name, part=part):
                        self.assertEqual(own[part], shared[part])
        self.assertGreaterEqual(len(copies), 7)

    def test_every_import_of_the_shared_module_survives_its_absence(self):
        for name, source in self.sources():
            for node in ast.walk(_tree(source)):
                if isinstance(node, ast.ImportFrom) and node.module == SHARED or \
                        isinstance(node, ast.Import) and any(alias.name == SHARED for alias in node.names):
                    with self.subTest(name, line=node.lineno):
                        self.assertTrue(_guarded(node))


if __name__ == '__main__':
    unittest.main()
