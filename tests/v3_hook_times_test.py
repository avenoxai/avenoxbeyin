#!/usr/bin/env python3
"""doctor reports how long the Claude Code hooks took, from transcripts already on disk (#1534).

The record shapes were captured from Claude Code 2.1.107 to 2.1.358 with the installed hook: a prompt
hook that delivered context leaves `hook_additional_context` without a duration or a command.
"""
import base64
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_chat_backfill import sanitized  # noqa: E402

SECRET = 'GIZLI-ISTEM-METNI'
OURS = 'Receipt session=0123456789abcdef01234567; now=2026-12-24 05:51 +0000; --harness CLIENT.\n' + SECRET
COMMAND = '/usr/bin/python3 /x/.claude/scripts/beyin_v3_hook.py --vault /x --state /y --harness claude'
FIGURES = ('count', 'median_ms', 'p95_ms', 'max_ms', 'upper_bound')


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
        self.folder = self.projects / sanitized(str(self.vault))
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
        import beyin_v3_hook as hook
        import beyin_v3_chat_backfill as backfill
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

        def doctor(*args):
            result = run_python(self.vault / 'beyin.py', ['doctor', *args], self.vault, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            return result.stdout.decode('utf-8')

        self.write([self.opening(0, 700), *self.turn(10, 4.5), *self.turn(30, 4.5),
                    *[line for number in range(18) for line in self.turn(60 + number * 20, 1.25)]])
        projects = snapshot(self.projects)
        self.assertNotIn('claude_hook_times', json.loads(doctor('--json')))  # Claude Code was never used here
        self.assertNotIn('Kanca süreleri', doctor('--human'))
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        base = ['--vault', self.vault, '--state', state, '--harness', 'claude']
        for args, payload in (([], {'hook_event_name': 'SessionEnd', 'session_id': 'one', 'event_id': 'end',
                                    'cwd': str(self.vault)}), (['--drain-queue'], None)):
            self.assertEqual(run_python(hook, [*base, *args], self.vault, env, payload).returncode, 0)

        report = json.loads(doctor('--json'))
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
        import beyin_v3_chat_backfill as backfill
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

    def test_prompt_reaching_the_budget_counts_as_slow(self):
        # Exactly one in twenty reaches 3.8 s. Keep the comparison finer than the displayed milliseconds.
        records = [line for n in range(19) for line in self.turn(n * 30, 3.799)]
        records[1]['timestamp'] = records[1]['timestamp'].replace('.799Z', '.799999Z')
        self.write([*records, *self.turn(600, 3.8)])
        found = self.measure()
        self.assertEqual(found['prompt']['slow_count'], 1)
        self.assertEqual(found['prompt']['last_slow_at'], self.now - 3600 + 603.8)
        self.assertTrue(found['slow'])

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
        import beyin_v3_chat_backfill as backfill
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


if __name__ == '__main__':
    unittest.main()
