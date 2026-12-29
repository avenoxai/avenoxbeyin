#!/usr/bin/env python3
"""#1534. Claude Code logs durations for success but only timestamps for context."""
import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
import unittest
from contextlib import closing
from unittest.mock import Mock, patch

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, isolated_env, snapshot

sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_chat_backfill as backfill
from beyin_entry import human_result

SECRET = 'GIZLI-ISTEM-METNI'
OURS = 'Receipt session=0123456789abcdef01234567; now=2026-12-24 05:51 +0000; --harness CLIENT.\n' + SECRET
COMMAND = '/usr/bin/python3 /x/.claude/scripts/beyin_v3_hook.py --vault /x --state /y --harness claude'
FIGURES = ('count', 'median_ms', 'p95_ms', 'max_ms', 'upper_bound')


class HookTimesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.projects = self.root / 'home/.claude/projects'
        self.folder = self.projects / backfill.sanitized(str(self.vault))
        self.folder.mkdir(parents=True)
        self.now = float(int(time.time()))
        self.serial = 0

    def record(self, seconds, kind, **fields):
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
        import beyin_v3_hook as hook
        state = self.root / 'measured-state'
        state.mkdir(exist_ok=True)
        (state / hook.TIMEOUT_LOG).unlink(missing_ok=True)
        if timeouts:
            (state / hook.TIMEOUT_LOG).write_text(json.dumps({'at': [self.now - 3600 + at for at in timeouts]}),
                                                  encoding='utf-8')
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.projects.parent)}):
            return backfill.hook_times(self.vault, state, now=self.now)

    def silent(self, at, seconds=5):
        return [self.prompt(at), self.record(at + seconds, 'assistant', message={})]

    def human(self, found, **more):
        return human_result(dict(more, claude_hook_times=found), 'doctor', '3.0.0')

    def test_installed_doctor_reports_the_times_and_writes_nothing(self):
        state, env = self.root / 'state', isolated_env(self.root / 'home')
        env.pop('CLAUDE_CONFIG_DIR', None)
        self.assertEqual(install_here(self.vault, state, env, cwd=self.vault, repeated=False).returncode, 0)

        def doctor(*args):
            result = beyin_here(self.vault, env, 'doctor', *args)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            return result.stdout.decode('utf-8')

        self.write([self.opening(0, 700), *self.turn(10, 4.5), *self.turn(30, 4.5),
                    *[line for number in range(18) for line in self.turn(60 + number * 20, 1.25)]])
        projects = snapshot(self.projects)
        self.assertNotIn('claude_hook_times', json.loads(doctor('--json')))  # Claude Code was never used here
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        base = ['--vault', self.vault, '--state', state, '--harness', 'claude']
        for args, payload in (([], {'hook_event_name': 'SessionEnd', 'session_id': 'one', 'event_id': 'end',
                                    'cwd': str(self.vault)}), (['--drain-queue'], None)):
            self.assertEqual(run_here(hook, [*base, *args], self.vault, env, payload).returncode, 0)

        report = json.loads(doctor('--json'))
        found = report['claude_hook_times']
        self.assertEqual(found['status'], 'ok')
        self.figures(found['prompt'], 20, 1250, 4500, 4500)
        self.figures(found['session_start'], 1, 700, 700, 700, False)
        before = snapshot(state)
        human = doctor('--human')
        self.assertEqual(snapshot(state), before)
        self.assertEqual(snapshot(self.projects), projects)
        for term in ('Kanca süreleri', 'üst sınır', 'sync --passages'):
            self.assertIn(term, human)
        self.assertNotIn(SECRET, human + json.dumps(report))
        self.assertNotIn(str(self.projects), human + json.dumps(found))

    def figures(self, row, count, median, p95, maximum, upper=True):
        self.assertEqual(tuple(row[key] for key in FIGURES), (count, median, p95, maximum, upper))

    def test_only_this_vaults_beyin_hooks_are_measured(self):
        encoded = base64.b64encode("& 'py' 'C:\\v\\.claude\\scripts\\beyin_v3_hook.py'".encode('utf-16le')).decode()
        elsewhere = {'cwd': str(self.root / 'other')}
        self.write([
            self.opening(0, 900, 'powershell.exe -NoProfile -EncodedCommand ' + encoded),
            self.opening(0, 9000, '/usr/local/bin/other-hook'),
            self.opening(0, 9000, record=elsewhere),
            self.prompt(10), self.context(10.2, 'other tool'), self.context(11.5),
            self.prompt(20), self.hook(24, 'hook_cancelled', command=COMMAND, durationMs=4015, timedOut=True),
            self.prompt(30), self.hook(31, 'hook_cancelled', command=COMMAND, durationMs=90),  # Esc, not a time
            self.prompt(40), self.hook(43, 'hook_success', command=COMMAND, durationMs=2000, stdout=''),
            *self.turn(50, 1.5), self.context(58),
            self.prompt(60, isSidechain=True), self.context(61, record={'isSidechain': True}),
            self.prompt(70), self.context(900),
        ])
        found = self.measure()
        self.assertEqual((found['session_start']['count'], found['session_start']['max_ms']), (1, 900))
        self.figures(found['prompt'], 4, 1750, 4015, 4015)
        self.assertEqual(found['prompt']['timeouts'], 1)

    def test_hook_cancelled_timeout_below_budget_counts_as_timeout_and_slow(self):
        self.write([
            self.prompt(10), self.hook(12.5, 'hook_cancelled', command=COMMAND, durationMs=2500, timedOut=True),
            self.prompt(20), self.hook(21, 'hook_cancelled', command=COMMAND, durationMs=1000, timedOut=False),
        ])
        found = self.measure()
        self.assertEqual(found['prompt']['count'], 1)
        self.assertEqual(found['prompt']['timeouts'], 1)
        self.assertEqual(found['prompt']['slow_count'], 1)
        self.assertIn('last_slow_at', found['prompt'])

    def test_percentile_week_and_copied_records(self):
        records = [line for number in range(100) for line in self.turn(number * 20, (number + 1) / 100)]
        self.write(records)
        self.write(records, 'fork')  # a forked session repeats earlier records
        self.write(self.turn(-8 * 86400, 3), 'old')
        found = self.measure()
        self.figures(found['prompt'], 100, 505, 950, 1000)
        self.assertNotIn('session_start', found)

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
        for value in (found, {'status': 'unavailable'}):
            lines = [s for s in self.human(value).splitlines() if 'Kanca süreleri' in s]
            self.assertEqual(len(lines), 1)
            self.assertIn('ölçüm bulunamadı', lines[0])

    def test_large_transcripts_are_read_only_at_both_ends(self):
        path = self.write([self.opening(0, 800), *self.turn(10, 1)])
        # Place the final records beyond the read budget without generating 64 MB of JSON.
        with path.open('r+b') as stream:
            stream.seek(64 << 20)
            stream.write(b'\n')
            for line in self.turn(100, 2):
                stream.write(json.dumps(line, separators=(',', ':')).encode() + b'\n')
        self.enterContext(patch.object(backfill, 'HOOK_MAX_FILES', 4))
        for number in range(6):
            small = self.write(self.turn(200, 1), f'small-{number}')
            os.utime(small, (self.now, self.now))  # the large file stays the newest, however long writing it took
        files, real = [], Path.open

        def counting(path, *args, **kwargs):
            handle = real(path, *args, **kwargs)
            if path.suffix != '.jsonl':
                return handle
            files.append(Mock(wraps=handle))
            return closing(files[-1])

        os.utime(path, (self.now + 5, self.now + 5))
        for budget in (backfill.HOOK_MAX_BYTES, 5000):
            files.clear()
            with patch.object(Path, 'open', counting), patch.object(backfill, 'HOOK_MAX_BYTES', budget):
                result = self.measure()
            reads = [c.args[0] for f in files for c in f.read.call_args_list]
            self.assertLessEqual(sum(reads), budget)
            self.assertLessEqual(max(reads), backfill.HOOK_HEAD_BYTES + backfill.HOOK_TAIL_BYTES)
            if budget != 5000:
                self.assertEqual(len(files), 4)
                found = result
        self.assertTrue(found['partial'])
        self.assertEqual((found['session_start']['max_ms'], found['prompt']['max_ms']), (800, 2000))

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
        self.figures(found['prompt'], 40, 900, 3900, 4000)
        self.assertEqual((found['prompt']['timeouts'], found['prompt']['slow_count']), (11, 11))
        self.assertAlmostEqual(found['prompt']['last_slow_at'], self.now - 3600 + starts[-1], delta=5)
        text = self.human(found)
        # Another client's timeout belongs to no prompt here.
        self.assertFalse(self.measure([2500, 2600])['slow'])

    def test_a_timeout_belongs_to_the_prompt_that_was_still_open(self):
        self.write([*self.turn(0, 1.2), *self.silent(8, 6),
                    *self.silent(100, 2), *self.silent(108, 6),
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
        self.write([line for number in range(20) for line in self.turn(100 + number * 30, 4.5 if number < 2 else 1)])
        found = self.measure()
        self.assertTrue(found['slow'])
        text = self.human(found)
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
        self.assertEqual(self.measure()['prompt']['max_ms'], 2000)


if __name__ == '__main__':
    unittest.main()
