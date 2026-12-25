#!/usr/bin/env python3
"""doctor still shows prompts that ran out of time after hook-error.json is gone (#1534); real installed hook."""
import json
from pathlib import Path
import sys
import time
import unittest

from v3_package_helpers import (ScratchDirectory, install, isolated_env, patient_hook, run_python, snapshot,
                                 warm_installed_runtime)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hook as hook  # noqa: E402

DAY = 86400


class ContextTimeoutsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-context-timeouts-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/task.md').write_text('# Nebula\n\nNebula calibration owner is synthetic.\n', encoding='utf-8')
        self.env = isolated_env(root / 'home')
        self.log = self.state / hook.TIMEOUT_LOG
        self.error = self.state / 'hook-error.json'
        # The installed hook with its budget already spent: what a cold read of every note does to it.
        self.spent = root / 'spent.py'
        self.spent.write_text('import sys\nsys.path.insert(0, sys.argv.pop(1))\n'
                              'import beyin_v3_hook\nbeyin_v3_hook.HOOK_BUDGET = 0\nbeyin_v3_hook.main()\n', encoding='utf-8')

    def installed(self):
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        warm_installed_runtime(self.vault)
        self.scripts = self.vault / '.claude/scripts'
        self.worker()

    def run_ok(self, *args, payload=None):
        result = run_python(args[0], args[1:], self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
        return result.stdout.decode('utf-8')

    def prompt(self, number, *script):
        return self.run_ok(*script, '--vault', self.vault, '--state', self.state, '--harness', 'claude', payload={
            'hook_event_name': 'UserPromptSubmit', 'session_id': 'one', 'event_id': f'prompt-{number}',
            'cwd': str(self.vault), 'prompt': 'Nebula calibration owner kim?'})

    def worker(self):
        self.run_ok(self.scripts / 'beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                    '--harness', 'claude', '--drain-queue')

    def test_doctor_counts_timeouts_the_next_good_sync_used_to_erase(self):
        self.installed()
        self.assertIn('synthetic', self.prompt(0, patient_hook(self.vault.parent, self.scripts / 'beyin_v3_hook.py')))
        self.assertFalse(self.log.exists())  # a prompt that was answered in time leaves nothing
        self.worker()
        healthy = json.loads(self.run_ok(self.vault / 'beyin.py', 'doctor', '--json'))
        self.assertNotIn('context_timeouts', healthy)

        started = time.time()
        first, second = (self.prompt(number, self.spent, self.scripts) for number in (1, 2))
        self.assertIn('süre sınırı', json.loads(first)['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('süre sınırı', second)  # the notice comes once per session, the count does not
        self.assertEqual(json.loads(self.error.read_text(encoding='utf-8'))['error'], 'ContextDeadlineExceeded')
        self.worker()
        self.assertFalse(self.error.exists())

        before = snapshot(self.state)
        report = json.loads(self.run_ok(self.vault / 'beyin.py', 'doctor', '--json'))
        self.assertEqual(snapshot(self.state)[hook.TIMEOUT_LOG], before[hook.TIMEOUT_LOG])
        found = report['context_timeouts']
        self.assertEqual((found['days'], found['count']), (7, 2))
        self.assertTrue(started <= found['last_at'] <= time.time(), found)
        self.assertEqual(report['status'], healthy['status'])  # information, not a fault
        human = self.run_ok(self.vault / 'beyin.py', 'doctor', '--human')
        self.assertIn('Süre sınırı (bilgi): son 7 günde 2 isteme otomatik not bağlamı yetişmedi', human)

    def test_only_the_last_week_counts_and_the_log_stays_short(self):
        self.state.mkdir()
        now = time.time()
        old, kept = now - 8 * DAY, now - 6 * DAY
        self.log.write_text(json.dumps({'at': [kept, old, now + DAY, True, 'x']}), encoding='utf-8')
        self.assertEqual(hook.recent_timeouts(self.state), [kept])
        hook.record_timeout(self.state)
        saved = json.loads(self.log.read_text(encoding='utf-8'))['at']
        self.assertEqual((len(saved), saved[0]), (2, kept))
        self.log.write_text(json.dumps({'at': [now - n for n in range(hook.TIMEOUT_LOG_LIMIT)]}), encoding='utf-8')
        hook.record_timeout(self.state)
        saved = json.loads(self.log.read_text(encoding='utf-8'))['at']
        self.assertEqual(len(saved), hook.TIMEOUT_LOG_LIMIT)
        self.assertGreaterEqual(saved[-1], now)

    def test_a_damaged_log_or_refused_write_never_reaches_the_prompt(self):
        self.state.mkdir()
        for damaged in (b'{', b'[]', b'{"at": 5}', b'{"at": null}', b'\xff', b'{}'):
            with self.subTest(damaged=damaged):
                self.log.write_bytes(damaged)
                self.assertEqual(hook.recent_timeouts(self.state), [])
        hook.record_timeout(self.state)
        self.assertEqual(len(hook.recent_timeouts(self.state)), 1)
        self.log.unlink()
        self.log.mkdir()  # the replace is refused on every platform
        hook.record_timeout(self.state)
        self.assertEqual(hook.recent_timeouts(self.state), [])


if __name__ == '__main__':
    unittest.main()
