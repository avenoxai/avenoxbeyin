"""How long the Claude Code hooks took, as doctor reads it from transcripts already on disk, and the background
run that finishes the passage cache so that prompts do not lose that time (#1534).

The record shapes were captured from Claude Code 2.1.107 to 2.1.358 with the installed hook: a prompt
hook that delivered context leaves `hook_additional_context` without a duration or a command.
"""
import base64
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_chat_backfill as backfill  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_passage_store as index_store  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

SECRET = 'GIZLI-ISTEM-METNI'
OURS = 'Receipt session=0123456789abcdef01234567; now=2026-12-24 05:51 +0000; --harness CLIENT.\n' + SECRET
COMMAND = '/usr/bin/python3 /x/.claude/scripts/beyin_v3_hook.py --vault /x --state /y --harness claude'
FIGURES = ('count', 'median_ms', 'p95_ms', 'max_ms', 'upper_bound')
NOTES = 6


def entry_module():
    spec = importlib.util.spec_from_file_location('v3_hook_times_entry', ROOT / 'scripts/beyin_entry.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HookTimesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-hook-times-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.projects = self.root / 'home/.claude/projects'
        self.folder = self.projects / backfill.sanitized(str(self.vault))
        self.folder.mkdir(parents=True)
        self.now = float(int(time.time()))
        self.serial = 0

    def record(self, seconds, kind, **fields):
        """One transcript line, `seconds` after an hour ago."""
        self.serial += 1
        moment = datetime.fromtimestamp(self.now - 3600, timezone.utc) + timedelta(seconds=seconds)
        return dict({'type': kind, 'uuid': f'u{self.serial}', 'isSidechain': False, 'cwd': str(self.vault),
                     'timestamp': moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')}, **fields)

    def prompt(self, at, **fields):
        return self.record(at, 'user', message={'role': 'user', 'content': SECRET}, **fields)

    def hook(self, at, kind, event='UserPromptSubmit', record=None, **fields):
        return self.record(at, 'attachment', attachment=dict({'type': kind, 'hookEvent': event}, **fields), **(record or {}))

    def context(self, at, text=OURS, **fields):
        return self.hook(at, 'hook_additional_context', content=[text], **fields)

    def opening(self, at, ms, command=COMMAND, **fields):
        return self.hook(at, 'hook_success', 'SessionStart', stdout='{}', command=command, durationMs=ms, **fields)

    def turn(self, at, seconds):
        return [self.prompt(at), self.context(at + seconds), self.record(at + seconds + 1, 'assistant', message={})]

    def write(self, records, name='one'):
        path = self.folder / f'{name}.jsonl'
        path.write_text(''.join((r if isinstance(r, str) else json.dumps(r, separators=(',', ':'))) + '\n'
                                for r in records), encoding='utf-8')
        return path

    def measure(self, timeouts=()):
        """`timeouts` are seconds on the transcript's own clock, as the hook logs them in the state folder."""
        state = self.root / 'measured-state'
        state.mkdir(exist_ok=True)
        (state / hook.TIMEOUT_LOG).unlink(missing_ok=True)
        if timeouts:
            (state / hook.TIMEOUT_LOG).write_text(json.dumps({'at': [self.now - 3600 + at for at in timeouts]}),
                                                  encoding='utf-8')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.projects.parent)}):
            return backfill.hook_times(self.vault, state, now=self.now)

    def silent(self, at, seconds=5):
        """A prompt whose hook left nothing in the transcript: an empty answer, or a repeated timeout."""
        return [self.prompt(at), self.record(at + seconds, 'assistant', message={})]

    def human(self, found, **more):
        return entry_module().human_result(dict(more, claude_hook_times=found), 'doctor', '3.0.0')

    def test_installed_doctor_reports_the_times_and_writes_nothing(self):
        state, env = self.root / 'state', isolated_env(self.root / 'home')
        env.pop('CLAUDE_CONFIG_DIR', None)
        self.assertEqual(install(self.vault, state, env).returncode, 0)

        def doctor(*args, run=run_here):
            result = run(self.vault / 'beyin.py', ['doctor', *args], self.vault, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            return result.stdout.decode('utf-8')

        self.write([self.opening(0, 700), *self.turn(10, 4.5), *self.turn(30, 4.5),
                    *[line for number in range(18) for line in self.turn(60 + number * 20, 1.25)]])
        projects = snapshot(self.projects)
        self.assertNotIn('claude_hook_times', json.loads(doctor('--json')))  # Claude Code was never used here
        self.assertNotIn('Kanca süreleri', doctor('--human'))
        base = ['--vault', self.vault, '--state', state, '--harness', 'claude']
        for args, payload in (([], {'hook_event_name': 'SessionEnd', 'session_id': 'one', 'event_id': 'end',
                                    'cwd': str(self.vault)}), (['--drain-queue'], None)):
            answer = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py', [*base, *args], self.vault, env, payload)
            self.assertEqual(answer.returncode, 0)

        report = json.loads(doctor('--json', run=run_python))
        found = report['claude_hook_times']
        self.assertEqual(found['status'], 'ok')
        self.assertEqual({key: found['prompt'][key] for key in FIGURES},
                         {'count': 20, 'median_ms': 1250, 'p95_ms': 4500, 'max_ms': 4500, 'upper_bound': True})
        self.assertEqual(found['session_start'], {'count': 1, 'median_ms': 700, 'p95_ms': 700, 'max_ms': 700,
                                                  'upper_bound': False})
        before = snapshot(state)
        human = doctor('--human')
        self.assertEqual(snapshot(state), before)
        self.assertEqual(snapshot(self.projects), projects)
        self.assertIn('Kanca süreleri (bilgi, Claude Code, son 7 gün)', human)
        self.assertIn('sync --passages', human)
        self.assertNotIn(SECRET, human + json.dumps(report))
        self.assertNotIn(str(self.projects), human + json.dumps(found))

    def test_only_this_vaults_beyin_hooks_are_measured(self):
        encoded = base64.b64encode("& 'py' 'C:\\v\\.claude\\scripts\\beyin_v3_hook.py'".encode('utf-16le')).decode()
        elsewhere = {'cwd': str(self.root / 'other')}
        self.write([
            self.opening(0, 900, 'powershell.exe -NoProfile -EncodedCommand ' + encoded),
            self.opening(0, 9000, '/usr/local/bin/other-hook'),
            self.opening(0, 9000, record=elsewhere),
            # Another tool's hook finishes first: its record says nothing about ours.
            self.prompt(10), self.context(10.2, 'other tool'), self.context(11.5),
            self.prompt(20), self.hook(24, 'hook_cancelled', command=COMMAND, durationMs=4015, timedOut=True),
            self.prompt(30), self.hook(31, 'hook_cancelled', command=COMMAND, durationMs=90),  # Esc, not a time
            # An exact duration wins over the gap.
            self.prompt(40), self.hook(43, 'hook_success', command=COMMAND, durationMs=2000, stdout=''),
            # No prompt to measure from: after the answer, in a subagent, or a computer that slept.
            *self.turn(50, 1.5), self.context(58),
            self.prompt(60, isSidechain=True), self.context(61, record={'isSidechain': True}),
            self.prompt(70), self.context(900),
        ])
        found = self.measure()
        self.assertEqual((found['session_start']['count'], found['session_start']['max_ms']), (1, 900))
        self.assertEqual({key: found['prompt'][key] for key in FIGURES},
                         {'count': 4, 'median_ms': 1750, 'p95_ms': 4015, 'max_ms': 4015, 'upper_bound': True})

    def test_percentile_week_and_copied_records(self):
        records = [line for number in range(100) for line in self.turn(number * 20, (number + 1) / 100)]
        self.write(records)
        self.write(records, 'fork')  # a forked session repeats earlier records
        old = self.turn(-8 * 86400, 3)
        self.write(old, 'old')
        prompt = self.measure()['prompt']
        self.assertEqual({key: prompt[key] for key in FIGURES},
                         {'count': 100, 'median_ms': 505, 'p95_ms': 950, 'max_ms': 1000, 'upper_bound': True})
        self.assertNotIn('session_start', self.measure())

    def test_missing_unreadable_and_changed_formats_are_one_calm_line(self):
        self.assertEqual(self.measure()['status'], 'no_data')
        strange = [
            '', '{broken "hook_ "UserPromptSubmit"', '[' * 100_000 + '"hook_" "SessionStart"', '"hook_" "SessionStart"',
            '["hook_success","SessionStart"]', self.record(0, 'attachment', attachment=['hook_success', 'SessionStart']),
            self.opening(1, 'fast'), self.opening(1, True), self.opening(1, -5), self.opening(1, float('nan')),
            dict(self.opening(1, 5), timestamp=17), dict(self.opening(1, 5), cwd=None), dict(self.opening(1, 5), uuid=[]),
            dict(self.prompt(2), timestamp=None), self.context(3), self.context(4, {'text': OURS}),
        ]
        path = self.write(strange)
        self.assertEqual(self.measure()['status'], 'no_data')
        with patch.object(Path, 'open', side_effect=PermissionError(str(path))):
            found = self.measure()
        self.assertEqual(found, {'status': 'no_data', 'days': 7})
        render = entry_module().human_result
        for value in (found, {'status': 'unavailable'}):
            lines = [line for line in render({'claude_hook_times': value}, 'doctor', '3.0.0').splitlines()
                     if 'Kanca süreleri' in line]
            self.assertEqual(len(lines), 1)
            self.assertIn('ölçüm bulunamadı', lines[0])

    def test_large_transcripts_are_read_only_at_both_ends(self):
        filler = json.dumps(self.record(5, 'user', message={'role': 'user', 'content': 'x' * 4000}), separators=(',', ':'))
        path = self.write([self.opening(0, 800), *self.turn(10, 1), *[filler] * 16_000, *self.turn(100, 2)])
        self.assertGreater(path.stat().st_size, 60_000_000)
        for number in range(backfill.HOOK_MAX_FILES + 20):
            small = self.write(self.turn(200, 1), f'small-{number}')
            os.utime(small, (self.now, self.now))  # the large file stays the newest, however long writing it took
        read, opened, real = [], [], Path.open

        class Counted:
            def __init__(self, handle):
                self.handle = handle

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.handle.close()

            def seek(self, *args):
                return self.handle.seek(*args)

            def read(self, size):
                read.append(size)
                return self.handle.read(size)

        def counting(path, *args, **kwargs):
            if path.suffix != '.jsonl':
                return real(path, *args, **kwargs)
            opened.append(path)
            return Counted(real(path, *args, **kwargs))

        os.utime(path, (self.now + 5, self.now + 5))
        started = time.monotonic()
        with patch.object(Path, 'open', counting):
            found = self.measure()
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(len(opened), backfill.HOOK_MAX_FILES)
        self.assertLessEqual(sum(read), backfill.HOOK_MAX_BYTES)
        self.assertLessEqual(max(read), backfill.HOOK_HEAD_BYTES + backfill.HOOK_TAIL_BYTES)
        self.assertTrue(found['partial'])
        self.assertEqual((found['session_start']['max_ms'], found['prompt']['max_ms']), (800, 2000))

        opened.clear(), read.clear()
        with patch.object(Path, 'open', counting), patch.object(backfill, 'HOOK_MAX_BYTES', 5000):
            self.measure()
        self.assertLessEqual(sum(read), 5000)

    def test_silent_timeouts_count_as_slow_prompts(self):
        # The notice comes once per session: ten of these eleven timeouts left no record of their own.
        records = [line for number in range(29) for line in self.turn(number * 30, 0.9)]
        starts = [1000 + number * 30 for number in range(11)]
        records += [self.prompt(starts[0]), self.context(starts[0] + 4, 'Beyin: süre sınırı aşıldı, bu isteme'),
                    self.record(starts[0] + 6, 'assistant', message={})]
        records += [line for at in starts[1:] for line in self.silent(at)]
        records += self.silent(1500) + self.silent(1530)  # nothing to add, not a timeout
        self.write(records)
        found = self.measure([at + 3.9 for at in starts])
        self.assertTrue(found['slow'])
        self.assertEqual(found['unmeasured'], 2)
        self.assertEqual(found['prompt'], {'count': 40, 'median_ms': 900, 'p95_ms': 3900, 'max_ms': 4000,
                                           'upper_bound': True, 'timeouts': 11, 'slow_count': 11,
                                           'last_slow_at': found['prompt']['last_slow_at']})
        self.assertAlmostEqual(found['prompt']['last_slow_at'], self.now - 3600 + starts[-1], delta=5)
        text = self.human(found)
        self.assertIn('11 istem süre sınırını aştı', text)
        self.assertIn('2 istemin süresi ölçülemedi', text)
        self.assertNotIn('daha kısa', text)
        # Another client's timeout belongs to no prompt here.
        self.assertFalse(self.measure([2500, 2600])['slow'])

    def test_a_timeout_belongs_to_the_prompt_that_was_still_open(self):
        # Fast prompts, with and without a record of their own; a silent timeout follows within 20 seconds.
        self.write([*self.turn(0, 1.2), *self.silent(8, 6),
                    *self.silent(100, 2), *self.silent(108, 6),
                    # The closing reply cannot be dated: nothing may be claimed for its prompt.
                    self.prompt(200), dict(self.record(202, 'assistant', message={}), timestamp=None), *self.silent(208, 6)])
        found = self.measure([8 + 3.98, 108 + 3.94, 208 + 3.9])
        self.assertEqual(found['unmeasured'], 2)
        prompt = found['prompt']
        self.assertEqual((prompt['count'], prompt['timeouts'], prompt['slow_count']), (4, 3, 3))
        self.assertAlmostEqual(prompt['median_ms'], 3920, delta=2)
        self.assertAlmostEqual(prompt['max_ms'], 3980, delta=2)

    def test_only_enough_slow_prompts_ask_for_action(self):
        opening = [self.opening(at, 9000) for at in range(25)]
        self.write([*opening, *self.turn(50, 4.5)])
        found = self.measure()
        self.assertFalse(found['slow'])  # one prompt, and the opening has no command that helps
        self.assertIn('Her şey yolunda', self.human(found))
        self.write([line for number in range(20) for line in self.turn(100 + number * 30, 4.5 if number < 2 else 1)])
        found = self.measure()
        self.assertTrue(found['slow'])
        text = self.human(found)
        self.assertNotIn('Her şey yolunda', text)
        self.assertNotIn('--interval-minutes', text)
        when = datetime.fromtimestamp(found['prompt']['last_slow_at'])
        self.assertAlmostEqual(found['prompt']['last_slow_at'], self.now - 3600 + 130, delta=5)
        self.assertIn(f'{when:%d.%m.%Y %H:%M}', text)
        self.write([line for number in range(20) for line in self.turn(1000 + number * 30, 1)], 'later')
        self.assertFalse(self.measure()['slow'])  # twenty fast prompts since: whatever it was is over

    def test_skipped_files_are_named_and_foreign_text_is_not_ours(self):
        for number in range(6):
            self.write([self.prompt(10), self.context(10.1, 'Beyin notes: V3 source plan, see beyin.py'),
                        self.context(12), self.record(13, 'assistant', message={})], f's{number}')
        size = (self.folder / 's0.jsonl').stat().st_size
        with patch.object(backfill, 'HOOK_MAX_BYTES', size * 2 + 10):
            found = self.measure()
        self.assertEqual((found['files_read'], found['files']), (3, 6))
        self.assertIn('6 oturum kaydından en yeni 3 tanesi okundu', self.human(found))
        self.assertEqual(self.measure()['prompt']['max_ms'], 2000)
        self.assertNotIn('en yeni', self.human(self.measure()))

    def test_human_line_labels_the_bound(self):
        times = {'count': 40, 'median_ms': 1240, 'p95_ms': 2100, 'max_ms': 3000, 'upper_bound': True,
                 'timeouts': 0, 'slow_count': 0}
        value = {'status': 'ok', 'days': 7, 'partial': False, 'slow': False, 'prompt': times}
        text = self.human(value)
        self.assertIn('istem (üst sınır): ortanca 1,2 sn, en yavaş yüzde 5 için 2,1 sn ve üstü, en uzun 3,0 sn (40 ölçüm)', text)
        self.assertNotIn('--passages', text)
        self.assertNotIn('Kanca süreleri', entry_module().human_result({}, 'doctor', '3.0.0'))


class BackgroundWarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-background-warm-', ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        for number in range(NOTES):
            self.note(number)
        self.sync()
        self.cache = self.state / index_store.NAME
        small = patch.object(hook, 'WARM_SMALL', NOTES - 1)  # these few notes stand for a large vault
        small.start()
        self.addCleanup(small.stop)

    def sync(self):
        SyncEngine(self.vault, self.state).sync()

    def note(self, number, front=''):
        (self.vault / f'notes/n{number}.md').write_text(
            f'{front}# Quartz {number}\n\nQuartz observatory calibration {number}.\n', encoding='utf-8')

    def log(self):
        return json.loads((self.state / hook.WARM_LOG).read_text(encoding='utf-8'))

    def complete(self):
        """A prompt finds every passage and rewrites nothing."""
        with patch.object(passage, '_passages', side_effect=AssertionError('rebuilt')), \
                patch.object(index_store, 'save', side_effect=AssertionError('rewritten')):
            store = runtime.MemoryStore(self.state, self.vault, read_only=True)
            return passage.context_for(store, 'claude', 'quartz observatory calibration')['records']

    def worker(self, *extra, **env):
        """The worker main() runs, with the background process it would start captured."""
        started = []
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude', '--worker', *extra]
        with patch.object(sys, 'argv', argv), patch.dict(os.environ, inherited_env(**env), clear=True), \
                patch('builtins.print'), patch.object(hook.subprocess, 'Popen', lambda cmd, **kw: started.append(cmd)):
            hook.main()
        return [cmd for cmd in started if '--warm-passages' in cmd]

    def test_a_new_small_vault_starts_no_process(self):
        with patch.object(hook, 'WARM_SMALL', NOTES):
            self.assertEqual(self.worker(), [])  # its prompt has not built the cache yet
            hook.record_timeout(self.state)
            self.assertEqual(len(self.worker()), 1)  # it could not, whatever the number of notes
            (self.state / hook.TIMEOUT_LOG).unlink()
            self.note(NOTES)
            self.assertEqual(len(self.worker()), 1)

    def test_real_worker_completes_a_missing_cache_and_a_previous_format(self):
        for number in range(100):  # the real process has the real limit
            (self.vault / f'notes/more{number}.md').write_text(f'# Garden {number}\n\nTomato bed {number}.\n', encoding='utf-8')
        # Under --maintenance no hook is waiting, so the run starts at once.
        for old, extra in ((False, []), (True, ['--maintenance'])):
            if not old:
                self.assertFalse(self.cache.exists())
            else:
                # What an update finds: the previous release's cache and its own record of building it.
                index_store._create(self.cache, 'another format', 1)
                hook.atomic(self.state / hook.WARM_LOG, dict(self.log(), format=[passage.CACHE_VERSION - 1, passage._PARAMS]))
            env = inherited_env(PYTHONDONTWRITEBYTECODE='1')
            env.pop('BEYIN_V3_NO_SPAWN', None)
            done = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                                   '--state', str(self.state), '--harness', 'claude', '--worker', *extra],
                                  env=env, capture_output=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            deadline = time.monotonic() + 60
            finished = False
            while not finished and time.monotonic() < deadline:
                time.sleep(0.1)
                try:
                    finished = passage.cache_current(self.state) and self.log()['saved']
                except (AttributeError, KeyError, OSError, ValueError):
                    pass
            self.assertTrue(finished, 'the worker left prompts without a passage cache')
            self.assertEqual(len(self.complete()), 5)

    def test_the_background_run_inherits_python_b(self):
        # A hook process too: without -B it would open the module cache the user turned off.
        flags = {name: getattr(sys.flags, name) for name in dir(sys.flags) if name.islower() and name[0] != '_'}
        for on in (1, 0):
            with self.subTest(on=on), patch.object(sys, 'flags', SimpleNamespace(**dict(flags, dont_write_bytecode=on))):
                command, = self.worker()
                self.assertEqual(command[1] == '-B', bool(on))

    def test_a_ready_cache_starts_nothing(self):
        command, = self.worker()  # a hook may be waiting: the run starts late
        self.assertNotIn('--maintenance', command)
        command, = self.worker('--maintenance')
        self.assertIn('--maintenance', command)
        hook.warm_passages(self.vault, self.state)
        self.assertEqual(self.worker(), [])
        self.assertTrue(self.complete())
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertFalse(hook.passage_warm_due(self.state))

    def test_only_a_vault_whose_prompts_use_the_cache_is_warmed(self):
        self.assertEqual(self.worker('--metadata-only'), [])
        self.assertEqual(self.worker(BEYIN_V3_NO_SPAWN='1'), [])
        from beyin_v3_preferences import read
        with patch('beyin_v3_preferences.read', lambda vault: dict(read(vault), context_mode='session')):
            self.assertEqual(self.worker(), [])

    def later(self, seconds):
        return patch.object(hook.time, 'time', return_value=time.time() + seconds)

    def test_timeouts_and_a_note_changed_every_turn_start_one_run_an_hour(self):
        hook.warm_passages(self.vault, self.state)
        runs = []
        with patch.object(passage, 'warm', side_effect=lambda store: runs.append(1)):
            for turn in range(8):
                self.note(0, f'---\ntitle: turn {turn}\n---\n')
                self.sync()
                hook.record_timeout(self.state)
                self.assertEqual(self.worker('--maintenance'), [])
                hook.warm_passages(self.vault, self.state)
        self.assertEqual(runs, [])
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(self.complete())

    def test_a_large_import_does_not_wait(self):
        hook.warm_passages(self.vault, self.state)
        seen = 0
        for timeout in (False, True):
            for grown, due in ((hook.WARM_GROWTH, False), (hook.WARM_GROWTH + 1, True)):
                with self.subTest(timeout=timeout, grown=grown):
                    if timeout:
                        hook.record_timeout(self.state)
                    hook.atomic(self.state / 'hook-health.json', {'sync': {'indexed': seen + grown}})
                    self.assertEqual(hook.passage_warm_due(self.state), due)
            seen += grown
            hook.warm_passages(self.vault, self.state)
            if timeout:
                hook.record_timeout(self.state)
            self.assertFalse(hook.passage_warm_due(self.state))  # the same import is a reason only once

    def test_a_cache_that_keeps_disappearing_is_built_once_in_five_minutes(self):
        """A cleaner or a synced state folder takes the file away after each save; every turn ends with a Stop."""
        runs, original = [], passage.warm

        def counted(store):
            runs.append(1)
            return original(store)

        def six_turns():
            for _ in range(6):
                if self.worker('--maintenance'):
                    hook.warm_passages(self.vault, self.state)
                self.cache.unlink(missing_ok=True)
        with patch.object(passage, 'warm', counted):
            six_turns()
            self.assertEqual(len(runs), 1)
            with self.later(hook.WARM_CUT_SECONDS + 1):
                six_turns()
        self.assertEqual(len(runs), 2)

    def prompt(self, seconds=60.0):
        """An ordinary prompt within its time limit; `seconds` is its budget for new notes."""
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with patch.object(passage, 'BUILD_SECONDS', seconds):
            return store.context_for('claude', 'quartz observatory calibration', strict=True,
                                     deadline=time.monotonic() + 60)

    def test_the_next_prompt_takes_a_deleted_or_hidden_note_out_of_the_file(self):
        words = (b'deletedword', b'Deletedheading', b'hiddenword', b'Hiddenheading', b'oldword')
        for name, text in (('gone', '## Deletedheading\n\ndeletedword'), ('hide', '## Hiddenheading\n\nhiddenword'),
                           ('edit', 'oldword')):
            (self.vault / f'notes/{name}.md').write_text(f'# Quartz {name}\n\n{text} observatory.\n', encoding='utf-8')
        self.sync()
        self.prompt()
        saved = self.cache.read_bytes()
        self.assertEqual([word for word in words if word not in saved], [])
        (self.vault / 'notes/gone.md').unlink()
        (self.vault / 'notes/hide.md').write_text('---\nvisibility: private\n---\n# Quartz\n\nhiddenword\n', encoding='utf-8')
        (self.vault / 'notes/edit.md').write_text('# Quartz edit\n\nnewword observatory.\n', encoding='utf-8')
        self.sync()
        self.prompt()
        saved = self.cache.read_bytes()
        self.assertEqual([word for word in words if word in saved], [])
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), NOTES + 1)
        self.assertTrue(self.complete())

    def test_a_cache_that_prompts_built_starts_no_process(self):
        # A new vault, or one updated from a release that kept no record: nothing is missing.
        # On Windows the needless process kept the folders of short tests open.
        self.prompt()
        self.assertTrue(passage.cache_current(self.state))
        self.assertEqual(self.worker(), [])
        for reason in (lambda: hook.record_timeout(self.state), self.cache.unlink):
            for name in (hook.WARM_LOG, hook.TIMEOUT_LOG):
                (self.state / name).unlink(missing_ok=True)
            self.prompt()
            self.assertFalse(hook.passage_warm_due(self.state))
            time.sleep(0.01)
            reason()
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_run_a_day_takes_out_what_no_prompt_did(self):
        note = self.vault / 'notes/gone.md'
        note.write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        self.sync()
        self.prompt()
        self.assertEqual(self.worker(), [])  # nothing is missing: the first day begins now
        for _day in range(2):
            note.unlink(missing_ok=True)
            self.sync()
            with self.later(hook.WARM_CLEAN_SECONDS - 60):
                self.assertEqual(self.worker(), [])
            with self.later(hook.WARM_CLEAN_SECONDS + 60):
                self.assertEqual(len(self.worker()), 1)
                hook.warm_passages(self.vault, self.state)
                self.assertEqual(self.worker(), [])
            self.assertNotIn(b'deletedword', self.cache.read_bytes())
            hook.atomic(self.state / hook.WARM_LOG, dict(self.log(), at=time.time()))

    def test_a_run_that_did_not_finish_is_tried_again(self):
        index_store._create(self.cache, passage._FORMAT, 0)
        hook.record_timeout(self.state)
        with patch.object(passage, 'warm', return_value={'status': 'pending'}):
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(passage.cache_current(self.state))
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))
        self.assertTrue(self.complete())

    def test_the_passages_command_takes_a_deleted_note_out_at_once(self):
        (self.vault / 'notes/gone.md').write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        (self.vault / 'notes/other.md').write_text('---\nproject: alfa\n---\n# Quartz\n\nprojectword\n', encoding='utf-8')
        self.sync()
        store = runtime.MemoryStore(self.state, self.vault)
        passage.warm(store)
        (self.vault / 'notes/gone.md').unlink()
        self.sync()
        self.assertEqual(passage.warm(store)['status'], 'complete')
        saved = self.cache.read_bytes()
        self.assertNotIn(b'deletedword', saved)
        self.assertIn(b'projectword', saved)
        with patch.object(index_store, 'save', side_effect=AssertionError('rewritten')):
            passage.warm(store)  # nothing left to take out

    def test_a_lost_cache_that_a_prompt_began_again_is_finished_after_five_minutes(self):
        for number in range(NOTES, 40):  # words of their own, so that the size says how much is there
            self.note(number, ' '.join(f'kelime{number}x{word}' for word in range(200)) + '\n\n')
        self.sync()
        hook.warm_passages(self.vault, self.state)
        self.cache.unlink()
        self.prompt(seconds=-1.0)
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), 1)
        self.assertTrue(passage.cache_current(self.state))
        hook.record_timeout(self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_CUT_SECONDS + 1):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))
        self.assertTrue(self.complete())

    def busy(self):
        """Another process is writing the index."""
        db = sqlite3.connect(self.cache, isolation_level=None, check_same_thread=False)
        self.addCleanup(db.close)
        db.execute('BEGIN IMMEDIATE')
        return db

    def test_a_prompt_does_not_wait_for_a_held_index_and_a_background_run_does(self):
        hook.warm_passages(self.vault, self.state)
        self.note(0, '---\ntitle: changed\n---\n')
        self.sync()
        db = self.busy()
        with patch.object(index_store, 'WAIT', 30.0):
            started = time.monotonic()
            found = self.prompt()
        self.assertLess(time.monotonic() - started, 15)
        self.assertTrue(found['records'])
        release = threading.Timer(0.2, db.rollback)
        release.start()
        self.addCleanup(release.join)
        self.assertEqual(passage.warm(runtime.MemoryStore(self.state, self.vault))['status'], 'complete')
        self.assertTrue(self.complete())

    def test_an_index_refused_every_time_waits_an_hour_not_a_day(self):
        real = index_store.os.open

        def refused(path, *args, **kwargs):
            # Only the index: the lock and the log of the run are opened the same way.
            if str(path).startswith(str(self.cache)):
                asked.append(path)
                raise PermissionError('refused')
            return real(path, *args, **kwargs)
        asked = []
        with patch.object(index_store.os, 'open', refused):
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(asked)
        self.assertFalse(self.log()['saved'])
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_killed_run_is_tried_again_after_five_minutes(self):
        with patch.object(passage, 'warm', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(301):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_the_next_format_gets_its_own_attempt_and_a_clock_set_back_does_not_block(self):
        hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with patch.object(passage, 'CACHE_VERSION', passage.CACHE_VERSION + 1), patch.object(passage, '_FORMAT', 'next'):
            self.assertTrue(hook.passage_warm_due(self.state))
        self.cache.unlink()
        with self.later(-30 * 86400):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_state_folder_that_refuses_the_log_is_not_worked_on(self):
        with patch.object(hook, 'atomic', side_effect=PermissionError('read-only')), \
                patch.object(passage, '_passages', side_effect=AssertionError('built')):
            with self.assertRaises(PermissionError):
                hook.warm_passages(self.vault, self.state)

    def test_two_sessions_build_once(self):
        built, original, errors = [], passage._passages, []

        def slow(record):
            built.append(record['id'])
            time.sleep(0.05)
            return original(record)

        def run():
            try:
                hook.warm_passages(self.vault, self.state)
            except OSError as exc:  # the lock is held: main() drops this run
                errors.append(exc)

        with patch.object(passage, '_passages', slow):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual(len(built), NOTES)
        self.assertLessEqual(len(errors), 1)
        self.assertTrue(self.complete())

    def test_a_prompt_step_never_replaces_a_newer_cache(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        notes, original, ran = store._eligible()[0], passage._passages, []

        def meanwhile(record):
            if not ran:  # the background run finishes while this prompt tokenises its first note
                ran.append(1)
                hook.warm_passages(self.vault, self.state)
            return original(record)

        token = runtime._context_deadline.set(time.monotonic() + 60)
        try:
            with patch.object(passage, '_passages', meanwhile), self.assertRaises(passage.IndexPending):
                passage.build(self.state, notes, seconds=-1)
        finally:
            runtime._context_deadline.reset(token)
        self.assertTrue(self.complete())

    def test_private_and_excluded_notes_stay_out(self):
        self.note(90, '---\nvisibility: private\n---\n')
        (self.vault / 'daily').mkdir()
        (self.vault / 'daily/2026-01-01.md').write_text('# Quartz\n\nQuartz dailyonlyword line.\n', encoding='utf-8')
        self.note(91, '---\nvisibility: private\n---\nprivateonlyword\n')
        self.sync()
        hook.warm_passages(self.vault, self.state)
        snapshot, _status = index_store.read(self.state, passage._FORMAT)
        self.assertEqual(len(snapshot.docs), NOTES)
        self.assertNotIn(b'onlyword', self.cache.read_bytes())
        self.assertNotIn('quartz', (self.state / hook.WARM_LOG).read_text(encoding='utf-8').lower())


if __name__ == '__main__':
    unittest.main()
