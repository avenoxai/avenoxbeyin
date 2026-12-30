#!/usr/bin/env python3
"""What the hook says about the context window: the fill reminder (#685) and prompts that ran out of time (#1534)."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
from threading import Barrier
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import (ROOT, ScratchDirectory, clean_environ, install, isolated_env, patient_hook, run_python,
                                warm_installed_runtime)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_context_fill as cf
import beyin_v3_hook as hook

CONFIG = {'enabled': True, 'first_threshold': 150000, 'repeat_threshold': 75000}
FRESH = {'tokens': 0, 'last_reminded_at': 0, 'reminders_sent': 0}

def user(content):
    return {'role': 'user', 'content': content}

def used(tokens, **more):
    return {'role': 'assistant', 'usage': dict(input_tokens=tokens, **more)}

SILENT = {'role': 'assistant', 'content': 'no usage'}

def typed(step, content):
    return {'step_index': step, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'status': 'DONE', 'content': content}

def planned(step, tokens, cached=0, **more):
    return dict({'step_index': step, 'source': 'MODEL', 'type': 'PLANNER_RESPONSE', 'status': 'DONE',
                 'input_tokens': tokens, 'cache_read_tokens': cached}, **more)

def checkpoint(step):
    return {'step_index': step, 'source': 'SYSTEM', 'type': 'CHECKPOINT', 'status': 'DONE'}

class ContextFillFixture(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve()
        # The reminder reads BEYIN_V3_NO_RECEIPT_REMINDER from os.environ in process (#887).
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)

    def stop(self, harness='claude', **payload):
        return cf.context_fill_reminder(dict({'session_id': 'session'}, **payload), self.state, harness, 'Stop')

    def assertReminds(self, *numbers, harness='claude', **payload):
        answer = self.stop(harness, **payload)
        self.assertIsNotNone(answer)
        self.assertEqual(answer['decision'], 'continue' if harness == 'antigravity' else 'block')
        for number in numbers:
            self.assertIn(number, answer['reason'])
        return answer['reason']

class ContextFillTest(ContextFillFixture):
    def test_configuration_and_session_state(self):
        self.assertEqual(cf.load_config(self.state), dict(CONFIG, enabled=False))
        config = {'enabled': True, 'first_threshold': 200000, 'repeat_threshold': 100000}
        cf.save_config(self.state, config)
        self.assertEqual(cf.load_config(self.state), config)
        (self.state / 'context-fill.json').write_text('{"enabled": "yes"}', encoding='utf-8')
        self.assertFalse(cf.load_config(self.state)['enabled'])
        digest = cf._session_digest('session')
        self.assertEqual(cf.load_session_state(self.state, digest), FRESH)
        saved = dict(FRESH, tokens=200000, reminders_sent=2, last_reminded_tokens=160000, checkpoint_step=42)
        cf.save_session_state(self.state, digest, saved)
        self.assertEqual(cf.load_session_state(self.state, digest), saved)
        path = self.state / cf.CONTEXT_FILL_DIR / f'{digest}.json'
        path.write_text(json.dumps(saved), encoding='utf-8-sig')
        self.assertEqual(cf.load_session_state(self.state, digest), saved)
        cf.reset_session_state(self.state, 'session')
        self.assertEqual(cf.load_session_state(self.state, digest), FRESH)

    def test_reminds_at_the_first_and_each_repeat_threshold(self):
        digest = cf._session_digest('session')
        for tokens, sent, enabled, expected in ((200000, 0, True, True), (250000, 1, True, True),
                                                (100000, 0, True, False), (200000, 0, False, False)):
            with self.subTest(tokens=tokens, sent=sent, enabled=enabled):
                cf.save_config(self.state, dict(CONFIG, enabled=enabled))
                cf.save_session_state(self.state, digest, dict(tokens=1, last_reminded_at=0, reminders_sent=sent))
                self.assertEqual(self.stop(usage={'input_tokens': tokens}) is not None, expected)
                self.assertEqual(cf.load_session_state(self.state, digest)['reminders_sent'], sent + expected)

    def test_reminder_reports_tokens_and_crossed_threshold(self):
        cf.save_config(self.state, CONFIG)
        self.assertIsNone(self.stop(transcript=[used(100000)]))
        self.assertIsNone(self.stop(transcript=[used(200000)], stop_hook_active=True))
        reason = self.assertReminds('164.601', '150.000', 'sıkıştırma', 'devir kartını güncelle',
                                    transcript=[used(64601, cache_creation_input_tokens=60000,
                                                     cache_read_input_tokens=40000)])
        self.assertNotIn('doluluk', reason)
        self.assertReminds('250.000', '239.601', transcript=[used(250000)])  # last reminder + repeat interval

    def test_installed_stop_and_global_bridge_read_only_their_own_main_chain(self):
        base = self.state
        vault, project, state = base / 'vault', base / 'project', base / 'runtime'
        vault.mkdir()
        project.mkdir()
        env = isolated_env(base / 'home')
        self.assertEqual(install(vault, state, env).returncode, 0)
        configured = run_here(vault / 'beyin.py', ['preferences', '--context-fill', 'on'], vault, env)
        self.assertEqual(configured.returncode, 0, configured.stderr)
        transcript = base / 'session.jsonl'

        def append(*messages, **fields):
            with transcript.open('a', encoding='utf-8') as out:
                for message in messages:
                    out.write(json.dumps(dict(dict(sessionId='session', type=message['role'], message=message),
                                              **fields)) + '\n')
        for script, cwd, more in (('beyin_v3_hook.py', vault, ()),
                                  ('beyin_v3_bridge.py', project, ('--project-root', project))):
            def send(event, run=run_here):
                result = run(vault / '.claude/scripts' / script,
                             ['--vault', vault, '--state', state, '--harness', 'claude', *more], cwd, env,
                             dict(cwd=str(cwd), session_id='session', hook_event_name=event,
                                  transcript_path=str(transcript)))
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout).get('decision')
            with self.subTest(script=script):
                transcript.write_text('', encoding='utf-8')
                append(user('first turn'), used(10000, cache_read_input_tokens=140001))
                append(used(1), isSidechain=True)
                append(used(1), sessionId='another')
                self.assertEqual(send('Stop', run_python), 'block')
                self.assertIsNone(send('Stop'))
                append(used(225001))
                self.assertEqual(send('Stop'), 'block')
                append(user('[kaydetme]'), used(400000))
                self.assertIsNone(send('Stop'))
                send('PreCompact', run_python)
                append(user('new turn'), used(150001))
                self.assertEqual(send('Stop'), 'block')
                send('SessionEnd', run_python)
        self.assertEqual(list((state / 'context-fill').glob('*.json')), [])

    def test_concurrent_stops_claim_a_threshold_once(self):
        cf.save_config(self.state, CONFIG)
        barrier = Barrier(8)

        def stop(_):
            barrier.wait()
            return self.stop(usage={'input_tokens': 175000})
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(stop, range(8)))
        self.assertEqual(sum(bool(response) for response in responses), 1)

    def test_disabled_configuration_does_not_open_transcript_or_create_state(self):
        with patch.object(cf, '_extract_context_tokens', side_effect=AssertionError) as reader:
            self.assertIsNone(self.stop())
        reader.assert_not_called()
        self.assertEqual(list(self.state.iterdir()), [])

    def test_current_prompt_opt_out_prevents_a_stop_reminder(self):
        cf.save_config(self.state, CONFIG)
        usage = {'input_tokens': 175000}
        self.assertIsNone(self.stop(prompt='[kaydetme] bu tur', usage=usage))
        self.assertReminds('175.000', usage=usage)

    def test_kaydetme_of_an_earlier_turn_silences_the_reminder(self):
        cf.save_config(self.state, CONFIG)
        marks = self.state / 'receipt-reminders'
        marks.mkdir()
        (marks / (hashlib.sha256(b'quiet').hexdigest() + '.optout')).touch()
        self.assertIsNone(self.stop(session_id='quiet', usage={'input_tokens': 160000}))
        self.assertReminds(session_id='other', usage={'input_tokens': 160000})

    def test_kaydetme_drops_a_waiting_reminder(self):
        pending = self.state / 'receipt-reminders' / (hashlib.sha256(b's').hexdigest() + '.pending-context-fill')
        pending.parent.mkdir()
        for gate in (True, False):
            for prompt, waiting in (('[kaydetme] devam', False), ('devam', True)):
                with self.subTest(gate=gate, prompt=prompt):
                    pending.write_text('x', encoding='utf-8')
                    hook.receipt_reminder({'session_id': 's', 'prompt': prompt}, self.state, 'claude',
                                          'UserPromptSubmit', vault=self.state, bridge_cli='beyin', gate=gate)
                    self.assertEqual(pending.exists(), waiting)

class InlineTranscriptTest(ContextFillFixture):

    def setUp(self):
        super().setUp()
        cf.save_config(self.state, CONFIG)

    def test_tokens_of_the_current_turn(self):
        nested = '[kaydetme]'
        for _ in range(850):
            nested = [nested]
        tool = user([{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'ok'}])
        for label, transcript, tokens in (
                ('all kinds of input', [user('go'), used(50000, cache_creation_input_tokens=30000,
                                                         cache_read_input_tokens=20000)], 100000),
                ('past an error, a tool and an empty answer',
                 [user('go'), used(100000, cache_read_input_tokens=60000), tool,
                  dict(used(999999), isApiErrorMessage=True), SILENT], 160000),
                ('a new turn', [user('old'), used(180000), user('new'), SILENT], 0),
                ('an empty answer', [SILENT], 0), ('a prompt', [user('new')], 0),
                ('no row', [], 240000),
                ('user without content', [{'role': 'user'}], 240000), ('user with a number', [user(42)], 240000),
                ('without content in a turn', [user('go'), used(175000), {'role': 'user'}, SILENT], 175000),
                ('a number in a turn', [user('go'), used(175000), user(42), SILENT], 175000),
                ('opt-out', [user('[Kaydetme] please'), used(250000)], 0),
                ('opt-out in a part', [user([{'type': 'text', 'text': 'ignore [kaydetme]'}]), used(250000)], 0),
                ('opt-out in a list', [user(['İptal [KaYdEtMe]']), used(250000)], 0),
                ('deep list', [user([nested, 'devam et']), used(175000)], 175000),
                ('deep text', [user([{'type': 'text', 'text': nested}, 'devam et']), used(175000)], 175000),
                ('list in a list', [user([['[kaydetme]'], 'devam et']), used(175000)], 175000)):
            with self.subTest(label):
                payload = dict(session_id=label, transcript=transcript, usage={'input_tokens': 240000})
                self.assertEqual(cf._extract_context_tokens(payload), tokens)
                if tokens < 150000:
                    self.assertIsNone(self.stop(**payload))
                else:
                    self.assertReminds(f'{tokens // 1000}.000', **payload)
        self.assertEqual(cf._extract_context_tokens({'usage': {'input_tokens': 60000}}), 60000)

    def test_transcript_file_opt_out_ignores_case(self):
        transcript = self.state / 'case.jsonl'
        for prompt, tokens in (('[Kaydetme] not', 0), ('not', 400000)):
            transcript.write_text(''.join(json.dumps(dict(sessionId='s', type=row['role'], message=row)) + '\n'
                                          for row in (user(prompt), used(400000))), encoding='utf-8')
            self.assertEqual(cf._extract_context_tokens(dict(session_id='s', transcript_path=str(transcript))), tokens)

class AntigravityTranscriptTest(ContextFillFixture):
    def setUp(self):
        super().setUp()
        cf.save_config(self.state, CONFIG)
        self.transcript = self.state / 'agy.jsonl'

    def write(self, *rows):
        self.transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8', newline='\n')

    def payload(self, session='session', prompt='go', **more):
        return dict({'harness': 'antigravity', 'session_id': session, 'transcriptPath': str(self.transcript),
                     'lastUserInput': prompt}, **more)

    def test_stop_reminds_with_continue_and_respects_stop_hook_active(self):
        self.write(typed(0, 'analyze'), planned(1, 10000, 20000),
                   {'step_index': 2, 'source': 'SYSTEM', 'type': 'GENERIC', 'status': 'DONE'},
                   planned(3, 7949, 507670, output_tokens=1652))
        self.assertReminds('515.619', '150.000', **self.payload())
        self.assertIsNone(self.stop(**self.payload()))  # the same count is below the repeat threshold
        for extra in ({'stop_hook_active': True}, {'continuationActive': True}, {'executionNum': 1}):
            with self.subTest(extra=extra):
                self.assertIsNone(self.stop(**self.payload('suppressed', **extra)))
        self.write(typed(0, 'go'), planned(1, True, -500000), planned(2, '200000', None))
        self.assertIsNone(self.stop(**self.payload('bad types')))

    def test_checkpoint_stops_backward_scan_and_resets_reminders(self):
        rows = [typed(0, 'turn 1'), planned(1, 10000, 190000)]
        self.write(*rows)
        self.assertReminds(**self.payload())
        rows.append(checkpoint(328))
        self.write(*rows)
        self.assertIsNone(self.stop(**self.payload()))
        saved = cf.load_session_state(self.state, cf._session_digest('session'))
        self.assertEqual((saved['reminders_sent'], saved.get('checkpoint_step')), (0, 328))
        for turn, (added, reminder) in enumerate((
                ([planned(330, 6395, 16763)], None),
                ([planned(332, 10000, 150000)], '160.000'),  # past the first threshold again
                ([planned(334, 10000, 160000)], None),  # the same checkpoint must not reset twice
                ([checkpoint(600), planned(602, 5000, 150000)], '155.000')), 2):  # no Stop in between
            with self.subTest(turn=turn):
                rows += [*added[:-1], typed(added[-1]['step_index'] - 1, f'turn {turn}'), added[-1]]
                self.write(*rows)
                if reminder:
                    self.assertReminds(reminder, '150.000', **self.payload(prompt=f'turn {turn}'))
                else:
                    self.assertIsNone(self.stop(**self.payload(prompt=f'turn {turn}')))

    def test_kaydetme_opt_out_suppresses_reminder(self):
        self.write(typed(0, 'Bunu [KAYDETME] lutfen'), planned(1, 200000))
        self.assertIsNone(self.stop(**self.payload('in the transcript', 'plain')))
        self.assertFalse((self.state / 'context-fill').exists())
        self.write(typed(0, 'normal'), planned(1, 200000))
        self.assertIsNone(self.stop(**self.payload('in the payload', 'sadece bak [Kaydetme]')))
        self.assertReminds(**self.payload('nowhere', 'normal'))

    def test_unsafe_transcript_paths_fail_open(self):
        self.write(typed(0, 'go'), planned(1, 200000))
        real, folder, link = self.transcript, self.state / 'dir.jsonl', self.state / 'link.jsonl'
        real.with_suffix('.txt').write_bytes(real.read_bytes())
        folder.mkdir()
        unsafe = [None, 123, '', 'relative.jsonl', str(real.with_suffix('.txt')), str(folder), str(real) + '\0.jsonl',
                  '//server/share/transcript.jsonl', r'\\server\share\transcript.jsonl', str(self.state / 'none.jsonl')]
        try:
            link.symlink_to(real)
        except OSError:
            pass
        else:
            unsafe.append(str(link))
        for path in unsafe:
            with self.subTest(path=path):
                self.assertIsNone(self.stop(**self.payload('unsafe', transcriptPath=path)))
        self.assertReminds(**self.payload('unsafe'))

    def test_bounded_tail_reads_only_last_limit_bytes(self):
        self.write(planned(0, 500000, padding='x' * 1500), checkpoint(1), typed(2, 'after'), planned(3, 160000))
        with patch.object(hook, 'ANTIGRAVITY_TRANSCRIPT_LIMIT', 512):
            self.assertReminds('160.000', **self.payload())

DAY = 86400

class ContextTimeoutsTest(unittest.TestCase):

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-context-timeouts-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.log = self.state / hook.TIMEOUT_LOG

    def test_doctor_counts_timeouts_the_next_good_sync_used_to_erase(self):
        vault, env, error = self.root / 'vault', isolated_env(self.root / 'home'), self.state / 'hook-error.json'
        (vault / 'notes').mkdir(parents=True)
        (vault / 'notes/task.md').write_text('# Nebula\n\nNebula calibration owner is synthetic.\n', encoding='utf-8')
        done = install(vault, self.state, env)
        self.assertEqual(done.returncode, 0, done.stderr)
        warm_installed_runtime(vault)
        scripts = vault / '.claude/scripts'
        spent = self.root / 'spent.py'
        spent.write_text('import sys\nsys.path.insert(0, sys.argv.pop(1))\n'
                         'import beyin_v3_hook\nbeyin_v3_hook.HOOK_BUDGET = 0\nbeyin_v3_hook.main()\n',
                         encoding='utf-8')
        common = ('--vault', vault, '--state', self.state, '--harness', 'claude')

        def run_ok(script, *args, payload=None, run=run_here):
            result = run(script, args, vault, env, payload)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            return result.stdout.decode('utf-8')

        def prompt(number, script, *args):
            return run_ok(script, *args, *common, run=run_python, payload={
                'hook_event_name': 'UserPromptSubmit', 'session_id': 'one', 'event_id': f'prompt-{number}',
                'cwd': str(vault), 'prompt': 'Nebula calibration owner kim?'})

        def worker():
            run_ok(scripts / 'beyin_v3_hook.py', *common, '--drain-queue')

        def doctor():
            return json.loads(run_ok(vault / 'beyin.py', 'doctor', '--json'))
        worker()
        self.assertIn('synthetic', prompt(0, patient_hook(self.root, scripts / 'beyin_v3_hook.py')))
        self.assertFalse(self.log.exists())  # a prompt that was answered in time leaves nothing
        worker()
        healthy = doctor()
        self.assertNotIn('context_timeouts', healthy)
        started = time.time()
        first, second = (prompt(number, spent, scripts) for number in (1, 2))
        self.assertIn('süre sınırı', json.loads(first)['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('systemMessage', first)  # the agent is told, the user is not alarmed
        self.assertNotIn('süre sınırı', second)  # the notice comes once per session, the count does not
        self.assertEqual(json.loads(error.read_text(encoding='utf-8'))['error'], 'ContextDeadlineExceeded')
        worker()
        self.assertFalse(error.exists())
        before = self.log.read_bytes()
        report = doctor()
        self.assertEqual(self.log.read_bytes(), before)
        found = report['context_timeouts']
        self.assertEqual((found['days'], found['count']), (7, 2))
        self.assertTrue(started <= found['last_at'] <= time.time(), found)
        self.assertEqual(report['status'], healthy['status'])  # information, not a fault
        human = run_ok(vault / 'beyin.py', 'doctor', '--human')
        self.assertIn('Süre sınırı (bilgi): son 7 günde 2 isteme otomatik not bağlamı yetişmedi', human)
        third, fourth = (prompt(number, spent, scripts) for number in (3, 4))
        self.assertIn('Bu hafta 3 kez oldu', json.loads(third)['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('kez oldu', fourth)

    def write(self, value):
        self.log.write_text(json.dumps({'at': value}), encoding='utf-8')

    def recorded(self):
        hook.record_timeout(self.state)
        return json.loads(self.log.read_text(encoding='utf-8'))['at']

    def test_only_the_last_week_counts_and_the_log_stays_short(self):
        self.state.mkdir()
        now = time.time()
        kept = now - 6 * DAY
        self.write([kept, now - 8 * DAY, now + DAY, True, 'x'])
        self.assertEqual(hook.recent_timeouts(self.state), [kept])
        saved = self.recorded()
        self.assertEqual((len(saved), saved[0]), (2, kept))
        self.write([now - n for n in range(hook.TIMEOUT_LOG_LIMIT)])
        saved = self.recorded()
        self.assertEqual(len(saved), hook.TIMEOUT_LOG_LIMIT)
        self.assertGreaterEqual(saved[-1], now)

    def test_the_agent_offers_help_from_the_third_timeout_once_a_month(self):
        self.state.mkdir()
        self.assertEqual([hook.record_timeout(self.state) for _ in range(4)], [0, 0, 3, 0])
        for days, answer in ((29, 0), (31, 4)):
            with self.subTest(days=days):
                now = time.time()
                self.log.write_text(json.dumps({'at': [now - 60] * 3, 'asked': now - days * DAY}), encoding='utf-8')
                self.assertEqual(hook.record_timeout(self.state), answer)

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


class DeferredLinkGuardTest(unittest.TestCase):
    def test_deferred_note_rejects_symlink_and_junction_receipt_reminders(self):
        import hashlib
        import os
        import stat
        import subprocess
        from types import SimpleNamespace

        tmp = ScratchDirectory(prefix='v3-context-fill-link-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        state, outside = root / 'state', root / 'outside'
        state.mkdir()
        outside.mkdir()
        (state / 'context-fill.json').write_text(
            json.dumps({'enabled': True, 'first_threshold': 1000}), encoding='utf-8')
        reminders = state / 'receipt-reminders'
        reminders.mkdir()
        digest = hashlib.sha256(b'sess1').hexdigest()
        planted = outside / (digest + '.pending-context-fill')
        planted.write_text('PLANTED_OUTSIDE', encoding='utf-8')
        real_lstat = Path.lstat

        def fake_lstat(candidate, *args, **kwargs):
            if candidate == reminders:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_reparse_tag=0xA0000003)
            return real_lstat(candidate, *args, **kwargs)

        with patch.dict(os.environ, {'BEYIN_V3_RECEIPT_REMINDER': 'context'}):
            with patch.object(Path, 'lstat', fake_lstat):
                res = cf.context_fill_reminder({'session_id': 'sess1', 'usage': {'input_tokens': 2000}},
                                               state, 'claude', 'Stop')
                self.assertEqual(res['decision'], 'block')
                self.assertFalse((reminders / (digest + '.pending-context-fill')).exists())
                (reminders / (digest + '.pending-context-fill')).write_text('PLANTED_OUTSIDE', encoding='utf-8')
                self.assertIsNone(cf.context_fill_reminder({'session_id': 'sess1', 'prompt': 'hello'},
                                                           state, 'claude', 'UserPromptSubmit'))
                self.assertTrue((reminders / (digest + '.pending-context-fill')).exists())
                cf.reset_session_state(state, 'sess1')
                self.assertTrue((reminders / (digest + '.pending-context-fill')).exists())

            (reminders / (digest + '.pending-context-fill')).unlink()
            reminders.rmdir()
            if os.name == 'nt':
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(reminders), str(outside)],
                               check=True, capture_output=True)
                self.addCleanup(lambda: reminders.rmdir() if reminders.exists() else None)
            else:
                reminders.symlink_to(outside, target_is_directory=True)
                self.addCleanup(lambda: reminders.unlink() if reminders.is_symlink() else None)
            cf.reset_session_state(state, 'sess1')
            self.assertTrue(planted.exists())
            self.assertIsNone(cf.context_fill_reminder({'session_id': 'sess1', 'prompt': 'hello'},
                                                       state, 'claude', 'UserPromptSubmit'))
            self.assertTrue(planted.exists())
            planted.unlink()
            res = cf.context_fill_reminder({'session_id': 'sess1', 'usage': {'input_tokens': 2000}},
                                           state, 'claude', 'Stop')
            self.assertEqual(res['decision'], 'block')
            self.assertEqual(list(outside.iterdir()), [])
