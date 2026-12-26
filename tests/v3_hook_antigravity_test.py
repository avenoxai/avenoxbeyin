#!/usr/bin/env python3
"""The hook for Antigravity: openings, per-message context, Stop, transcripts and post-edit notices.

The payload shapes were recorded on Antigravity CLI 1.5.18.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_hook_test import HOOK, SCRIPTS, HookCase, digest, session_key
from v3_package_helpers import HANG_GUARD, ROOT

STOP = {'decision': 'stop'}
OWNER = 'Who owns Nebula calibration?'
OPENING = 'companion protocol'
FOUND = 'Synthetic Reviewer'


class AntigravityCase(HookCase):
    def agy(self, event, session, message=None, script=None, **fields):
        """One event: PreInvocation of a new user message and a fully idle Stop unless `fields` say otherwise."""
        payload = {'hookEventName': event, 'conversationId': session, 'cwd': str(self.vault),
                   'workspacePaths': [str(self.vault)]}
        if event == 'PreInvocation':
            payload.update(invocationNum=0, initialNumSteps=1)
        elif event == 'Stop':
            payload.update(fullyIdle=True, continuationActive=False)
        if message is not None:
            payload['lastUserInput'] = message
        return self.invoke(dict(payload, **fields), 'antigravity', script=script, extra=['--event', event])

    def text(self, event, session, message=None, **fields):
        """The context of an event that must give some."""
        return self.agy(event, session, message, **fields)['injectSteps'][0]['ephemeralMessage']

    def tool(self, session, name, args, **fields):
        # PostToolUse answers {} as the contract expects; error is "" on success.
        call = {'id': 'call-1', 'name': name, 'args': args}
        answer = self.agy('PostToolUse', session, **dict({'error': '', 'stepIdx': 3, 'toolCall': call}, **fields))
        self.assertEqual(answer, {})

    def write_note(self, session, path='notes/task.md', name='write_file'):
        self.tool(session, name, {'Path': str((self.vault / path).resolve()), 'Content': 'x'})

    def assertAsked(self, session, words, prompt='edit the note', **fields):
        answer = self.agy('Stop', session, prompt, **fields)
        self.assertEqual(answer['decision'], 'continue')
        self.assertIn(words, answer['reason'])
        return answer['reason']

    def assertStops(self, session, prompt='edit the note', **fields):
        self.assertEqual(self.agy('Stop', session, prompt, **fields), STOP)

    def reminder_file(self, session, suffix):
        return self.state / 'receipt-reminders' / (digest(session) + suffix)

    def marker(self, session):
        return self.hook.antigravity_session_marker(self.state, session)

    def write_steps(self, path, rows):
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8', newline='\n')


class AntigravityConversationTest(AntigravityCase):
    def setUp(self):
        super().setUp()
        self.engine = self.seed()

    def test_antigravity_start_only_first_invocation_and_final_idle_stop(self):
        # The event name comes from the payload here, as in installs without --event.
        payload = {'hook_event_name': 'PreInvocation', 'conversationId': 'synthetic-agy',
                   'invocationNum': 0, 'event_id': 'ag-start', 'prompt': 'Nebula calibration'}
        response = self.invoke(payload, 'antigravity')
        self.assertIn(FOUND, response['injectSteps'][0]['ephemeralMessage'])
        self.assertEqual(self.invoke(dict(payload, invocationNum=1), 'antigravity'), {})
        before = len(self.queued())
        stop = {'hook_event_name': 'Stop', 'conversationId': 'synthetic-agy', 'fullyIdle': False, 'event_id': 'ag-stop'}
        self.assertEqual(self.invoke(stop, 'antigravity'), STOP)
        self.assertEqual(len(self.queued()), before)
        self.assertEqual(self.invoke(dict(stop, fullyIdle=True), 'antigravity'), STOP)
        self.assertEqual(len(self.queued()), before + 1)

    def test_antigravity_opening_once_per_conversation_then_per_message_retrieval(self):
        # SessionStart runs once per conversation (not on resume), and invocationNum restarts at 0 for
        # every user message (#903). The start has a 5 s limit, so it does not search: the first message
        # is searched by its own PreInvocation (#1082).
        first = 'Nebula calibration status?'
        opening = self.text('SessionStart', 'agy-903', first, prompt=first)
        self.assertIn(OPENING, opening)
        self.assertNotIn(FOUND, opening)
        for count, (prompt, steps) in enumerate(((first, 1), (OWNER, 9)), start=1):
            text = self.text('PreInvocation', 'agy-903', prompt, initialNumSteps=steps)
            self.assertIn('"records"', text)
            self.assertIn(FOUND, text)
            self.assertNotIn(OPENING, text)
            same_turn = {'invocationNum': 1, 'initialNumSteps': steps + 3}
            self.assertEqual(self.agy('PreInvocation', 'agy-903', prompt, **same_turn), {})
            self.assertEqual(sorted(json.loads(path.read_text(encoding='utf-8'))['event'] for path in self.queued()),
                             ['SessionStart'] + ['UserPromptSubmit'] * count)
        # An unrelated message injects nothing at all.
        self.assertEqual(self.agy('PreInvocation', 'agy-903', 'zzqx', initialNumSteps=14), {})

    def test_antigravity_marker_refresh_is_hourly_and_never_revives_an_expired_marker(self):
        # A conversation idle longer than a day gets its opening once more, one in use does not. A message
        # refreshes the marker at most once an hour (#1592); one already expired waits for the sweep.
        import beyin_v3_retention as retention
        self.agy('SessionStart', 'agy-marker', 'Nebula calibration status?')
        marker = self.marker('agy-marker')
        day = retention.SESSION_MARKER_MAX_AGE_SECONDS
        for name, age, refreshed in (('in use', day - 1800, True), ('recent', 600, False),
                                     ('expired', day + 60, False)):
            with self.subTest(name):
                before = time.time() - age
                os.utime(marker, (before, before))
                self.assertNotIn(OPENING, self.text('PreInvocation', 'agy-marker', OWNER, initialNumSteps=9))
                if refreshed:
                    self.assertGreater(marker.stat().st_mtime, time.time() - 600)
                else:
                    self.assertAlmostEqual(marker.stat().st_mtime, before, delta=1)

    def test_antigravity_opt_out_in_the_first_message_still_counts(self):
        first = 'Bunu [kaydetme], sadece bak'
        self.agy('SessionStart', 'agy-optout', first)
        self.assertEqual(self.agy('PreInvocation', 'agy-optout', first), {})
        self.assertTrue(self.reminder_file('agy-optout', '.optout').exists())

    def test_antigravity_opt_out_in_a_message_that_opens_the_conversation_counts(self):
        # Without a start marker (a client without SessionStart, or an idle conversation that was swept)
        # the message itself opens the conversation; its [kaydetme] is still the user's word.
        import beyin_v3_retention as retention
        for session, prompt in (('no start', 'Nebula notunu düzelt [kaydetme]'), ('plain', 'Nebula notunu düzelt'),
                                ('swept', 'Nebula notunu düzelt [kaydetme]')):
            with self.subTest(session):
                if session == 'swept':
                    self.agy('SessionStart', session, 'selam')
                    expired = time.time() - retention.SESSION_MARKER_MAX_AGE_SECONDS - 3600
                    os.utime(self.marker(session), (expired, expired))
                    retention.sweep_session_markers(self.state)
                    self.assertFalse(self.marker(session).exists())
                self.assertIn(OPENING, self.text('PreInvocation', session, prompt, initialNumSteps=3))
                self.assertEqual(self.reminder_file(session, '.optout').exists(), 'kaydetme' in prompt)
                self.tool(session, 'write_to_file', {'TargetFile': str(self.vault / 'notes/task.md')})
                fields = {'executionNum': 0, 'terminationReason': 'NO_TOOL_CALL', 'error': ''}
                if 'kaydetme' in prompt:
                    self.assertStops(session, prompt, **fields)
                else:
                    self.assertAsked(session, 'Receipt session=', prompt, **fields)

    def test_antigravity_without_session_start_opens_once_then_retrieves(self):
        self.assertIn(OPENING, self.text('PreInvocation', 'agy-legacy', 'Nebula calibration status?'))
        again = self.text('PreInvocation', 'agy-legacy', 'Nebula calibration status?', initialNumSteps=5)
        self.assertIn('"records"', again)
        self.assertNotIn(OPENING, again)

    def test_antigravity_nested_session_start_is_silent(self):
        # #885: a nested agent's conversation starts without user input; it gets no opening or checkpoint.
        self.assertEqual(self.agy('SessionStart', 'agy-nested', ''), {})
        self.assertEqual(self.queued(), [])
        self.assertFalse((self.state / 'antigravity-sessions').exists())
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.agy('SessionStart', 'agy-nested', ''))

    def test_antigravity_a_run_the_hook_skips_is_quiet_and_leaves_no_marker(self):
        # Stop expects {"decision":"stop"} on every quiet exit (#903).
        markers = self.state / 'antigravity-sessions'
        for variable, fields in (('BEYIN_V3_SKIP', {}), ('BEYIN_V3_INTERNAL', {}), (None, {'no_memory': True})):
            with self.subTest(variable=variable):
                if variable:
                    self.env[variable] = '1'
                for event in ('SessionStart', 'PreInvocation'):
                    self.assertEqual(self.agy(event, 'agy-skip', 'Nebula calibration?', **fields), {})
                self.assertStops('agy-skip', None, **fields)
                self.env.pop(variable, None)
        self.assertFalse(markers.exists())
        self.assertIn('injectSteps', self.agy('SessionStart', 'agy-skip', 'Nebula calibration?'))
        self.assertEqual(len(list(markers.glob('[0-9a-f]*.json'))), 1)

    def test_antigravity_unreadable_marker_key_fails_open_to_retrieval(self):
        markers = self.state / 'antigravity-sessions'
        markers.mkdir(parents=True)
        (markers / 'key.json').write_text('not json', encoding='utf-8', newline='\n')
        self.agy('SessionStart', 'agy-nokey', OWNER)
        # The native start keeps no prompt digest (#1082).
        self.assertNotIn('pending', json.loads(self.marker('agy-nokey').read_text(encoding='utf-8')))
        self.assertIn('"records"', self.text('PreInvocation', 'agy-nokey', OWNER))
        self.assertEqual((markers / 'key.json').read_text(encoding='utf-8'), 'not json')

    def test_antigravity_hook_lifecycle_receipt_coverage_parity(self):
        # #903: per-turn scope and edit observation match Claude and Codex.
        edited, readonly = 'agy-cov-edited', 'agy-cov-readonly'
        self.agy('SessionStart', edited, 'Update notes/task.md')
        self.assertIn('injectSteps', self.agy('PreInvocation', edited, 'Update notes/task.md'))
        self.write_note(edited)
        time.sleep(0.02)
        self.engine.receipt('agy-cov-receipt', 'Updated task note.', ['notes/task.md'], 'antigravity',
                            session=session_key(edited))
        self.assertStops(edited, None, executionNum=0)
        time.sleep(0.02)
        # A follow-up question must not reopen the covered session.
        self.agy('PreInvocation', edited, 'Thanks, what is the status?', initialNumSteps=6)
        self.assertStops(edited, None, executionNum=0)
        self.agy('SessionStart', readonly, 'Just checking status')
        self.assertEqual(self.agy('PreInvocation', readonly, 'Just checking status'), {})
        self.assertStops(readonly, None, executionNum=0)

        self.assertEqual(self.hook.drain_queue(self.vault, self.state)['failed'], 0)
        gaps = json.loads((self.state / 'receipt-gaps.json').read_text(encoding='utf-8'))
        checkpoint, = gaps['checkpoints']
        self.assertEqual((checkpoint['session'], checkpoint['harness'], checkpoint['scope']),
                         (session_key(readonly), 'antigravity', 'turn'))
        self.assertIs(checkpoint.get('no_observed_edit'), True)
        self.assertEqual((gaps['potential_missing_receipts'], gaps['no_observed_edit']), (1, 1))
        self.assertNotIn('antigravity', gaps['scope_limits'])
        coverage = gaps['receipt_coverage']
        self.assertEqual([coverage[key] for key in ('total', 'covered', 'missing', 'no_observed_edit',
                                                    'missing_no_observed_edit')], [2, 1, 1, 1, 1])


class AntigravityStopTest(AntigravityCase):
    ABNORMAL = ('USER_CANCELED', 'ERROR', 'MAX_INVOCATIONS', 'MAX_FORCED_INVOCATIONS', 'MAX_TOKEN_BUDGET_EXCEEDED',
                'TERMINAL_STEP_TYPE', 'TERMINAL_CUSTOM_HOOK', 'INJECTED_RESPONSE')

    def test_antigravity_stop_receipt_reminder_continues_model(self):
        self.seed()
        session = 'ag-reminder-session'
        edited = self.reminder_file(session, '.edited')
        note = str((self.vault / 'notes/task.md').resolve())
        outside = str((self.root / 'outside project/app.py').resolve())
        # Reads, shell steps, failed writes and writes outside the vault open no edit window.
        self.tool(session, 'read_file', {'Path': note})
        self.tool(session, 'run_command', {'CommandLine': 'ls'})
        self.tool(session, 'write_file', {'Path': note, 'Content': 'x'}, error='denied')
        self.tool(session, 'write_file', {'Path': outside, 'Content': 'x'})
        self.assertFalse(edited.exists())
        self.assertStops(session)
        self.write_note(session, name='edit_file')
        self.assertTrue(edited.exists())
        # A Stop that ends work a Stop hook asked for is not asked again.
        self.assertStops(session, continuationActive=True)
        self.assertIn('--harness antigravity', self.assertAsked(session, 'Receipt session='))
        self.assertStops(session)

    def test_antigravity_continued_stop_by_execution_num_asks_nothing_more_that_turn(self):
        # The Stop right after {"decision":"continue"} came with continuationActive false and executionNum 1.
        engine = self.seed()
        session = 'agy-execution-num'
        self.write_note(session)
        normal = {'executionNum': 0, 'terminationReason': 'NO_TOOL_CALL', 'error': ''}
        self.assertAsked(session, 'Receipt session=', **normal)
        engine.receipt('learned', 'Not güncellendi.\nÖğrenilen: Nebula kalibrasyonu haftalık.', ['notes/task.md'],
                       'antigravity', session=session_key(session))
        self.assertStops(session, **dict(normal, executionNum=1))
        # The learning reminder comes at the next message's Stop, once.
        self.assertAsked(session, 'knowledge/concepts/', **normal)
        self.assertStops(session, **normal)
        continued = self.hook.antigravity_continued_stop
        for value in (True, '1', 1.0, -1, 0, None):  # only a positive integer counts
            with self.subTest(executionNum=value):
                self.assertFalse(continued({'executionNum': value, 'continuationActive': False}))
        self.assertTrue(continued({'executionNum': 2}))
        self.assertTrue(continued({'executionNum': 0, 'continuationActive': True}))

    def test_antigravity_abnormal_stop_ends_the_turn_and_keeps_the_edit_window(self):
        self.seed()
        session = 'agy-abnormal-stop'
        self.write_note(session)
        queued = len(self.queued())
        normal = {'executionNum': 0, 'terminationReason': 'NO_TOOL_CALL', 'error': ''}
        # Not even a sync worker starts for such a Stop.
        started = self.root / 'spawned.flag'
        guard = self.root / 'guard_no_spawn_hook.py'
        guard.write_text(f'''import pathlib, runpy, subprocess, sys
sys.path.insert(0, {str(SCRIPTS)!r})
def record_spawn(*args, **kwargs):
    pathlib.Path({str(started)!r}).write_text("spawned", encoding="utf-8")
    raise RuntimeError("unexpected worker spawn")
subprocess.Popen = record_spawn
sys.argv[0] = {str(HOOK)!r}
runpy.run_path({str(HOOK)!r}, run_name="__main__")
''', encoding='utf-8')
        cases = [dict(normal, terminationReason=reason) for reason in self.ABNORMAL]
        cases += [dict(normal, error='model error'), {'executionNum': 0, 'error': 'tool error'},
                  dict(normal, terminationReason='USER_CANCELED', script=guard)]
        for fields in cases:
            with self.subTest(fields):
                if 'script' in fields:
                    del self.env['BEYIN_V3_NO_SPAWN']
                self.assertStops(session, **fields)
                self.assertTrue(self.reminder_file(session, '.edited').exists())
                self.assertFalse(self.reminder_file(session, '.done').exists())
                self.assertEqual(len(self.queued()), queued)
        self.assertFalse(started.exists())
        self.env['BEYIN_V3_NO_SPAWN'] = '1'
        # The next normal turn is still asked; so are clients that send neither field.
        self.assertAsked(session, 'Receipt session=', **normal)
        self.write_note('agy-legacy-stop')
        self.assertAsked('agy-legacy-stop', 'Receipt session=')

    def test_antigravity_abnormal_stop_values(self):
        normal = 'NO_TOOL_CALL'
        # CHAINED and the next two are in the 1.5.18 binary but not in its hook document.
        abnormal = [{'terminationReason': reason, 'error': ''} for reason in self.ABNORMAL + (
            'UNKNOWN_TERMINAL_REASON', 'CHAINED', 'EARLY_CONTINUE', 'HALTED_STEP')]
        abnormal += [{'terminationReason': normal, 'error': 'rate limit exceeded'}, {'error': 'upstream failure'},
                     {'terminationReason': None, 'error': 'timeout'}, {'terminationReason': '', 'error': 'cancelled'},
                     {'terminationReason': 'UNSPECIFIED', 'error': 'model failure'}]
        quiet = [{'terminationReason': reason, 'error': error} for reason, error in (
            (normal, ''), (' NO_TOOL_CALL ', '   '), (normal, None), (None, None), ('', ''), ('   ', '   '),
            (123, True), (False, ['err']),
            ('UNSPECIFIED', ''))]  # the enum's zero value records no reason, like an absent field
        quiet += [{'terminationReason': normal}, {}]
        for payloads, expected in ((abnormal, True), (quiet, False)):
            for payload in payloads:
                with self.subTest(payload=payload):
                    self.assertEqual(self.hook.antigravity_abnormal_stop(payload), expected)

    def test_antigravity_stop_contract_docs_name_every_input_the_stop_decision_reads(self):
        # Both documents are the Stop contract; the fields are recorded from the helpers, so that a
        # new one cannot slip past.
        class Recorder(dict):
            read = {'fullyIdle'}  # main() reads this one inline

            def get(self, key, default=None):
                self.read.add(key)
                return super().get(key, default)

            def __getitem__(self, key):
                self.read.add(key)
                return super().__getitem__(key)

            def __contains__(self, key):
                self.read.add(key)
                return super().__contains__(key)

        # A fully idle Stop without user input reaches every check, the transcript read included.
        payload = Recorder(fullyIdle=True, lastUserInput='', initialNumSteps=1,
                           transcriptPath=str(self.root / 'missing.jsonl'))
        self.hook.antigravity_abnormal_stop(payload)
        self.hook.antigravity_continued_stop(payload)
        self.hook._antigravity_nonhuman_turn(payload, 'Stop')
        self.assertLessEqual({'error', 'terminationReason', 'executionNum', 'continuationActive',
                              'initialNumSteps', 'lastUserInput', 'transcriptPath'}, payload.read)
        # A field may be written `name` or `name: value`.
        names = [r'`%s[`:]' % re.escape(field) for field in sorted(payload.read)]
        names += [r'`%s`' % re.escape(value) for value in self.hook.ANTIGRAVITY_NORMAL_TERMINATIONS]
        names += [r'\b%d MB\b' % (self.hook.ANTIGRAVITY_TRANSCRIPT_LIMIT // (1024 * 1024)),
                  r'\b%d KB\b' % (self.hook.ANTIGRAVITY_TRANSCRIPT_HEAD // 1024),
                  re.escape('{"decision":"continue"}'), re.escape('{"decision":"stop"}')]
        for doc in ('PLATFORM-TESTS.md', 'GLOBAL-BRIDGE.md'):
            text = (ROOT / 'docs/v3' / doc).read_text(encoding='utf-8')
            blocks = [block for block in re.split(r'\n\s*\n|\n(?=- )', text) if '`fullyIdle' in block]
            self.assertEqual(len(blocks), 1, doc)
            for name in names:
                with self.subTest(doc=doc, name=name):
                    self.assertRegex(blocks[0], name)

    def probe(self, payload, *extra):
        """What a real process answers, which heavy modules it loaded and how often it read a transcript."""
        code = '''import contextlib, io, json, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_hook
reads = []
beyin_v3_hook._antigravity_transcript_steps = lambda value: reads.append(value)
raw_input = sys.stdin.read()
sys.argv = ["beyin_v3_hook.py"] + sys.argv[2:]
sys.stdin = io.StringIO(raw_input)
out = io.StringIO()
with contextlib.redirect_stdout(out):
    beyin_v3_hook.main()
loaded = [m for m in ("beyin_v3", "beyin_v3_preferences", "beyin_v3_sync") if m in sys.modules]
print(json.dumps({"output": out.getvalue().strip(), "loaded": loaded, "reads": len(reads)}))
'''
        result = subprocess.run([sys.executable, '-c', code, str(SCRIPTS), *self.place(), '--harness', 'antigravity',
                                 *extra], input=payload if isinstance(payload, str) else json.dumps(payload),
                                text=True, encoding='utf-8', capture_output=True, cwd=self.vault, env=self.env,
                                timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_antigravity_fast_path_skips_heavy_imports_on_later_preinvocation_and_non_idle_stop(self):
        invocation = {'hookEventName': 'PreInvocation', 'conversationId': 'fast-1', 'invocationNum': 3}
        later = ('--event', 'PreInvocation')
        quiet = '{"decision":"stop"}'
        for extra, payload, output in (
                (later, invocation, '{}'),
                ((), {'hook_event_name': 'PreInvocation', 'conversationId': 'fast-2', 'invocationNum': 2}, '{}'),
                (('--event', 'Stop'), {'hookEventName': 'Stop', 'conversationId': 'fast-3', 'fullyIdle': False}, quiet),
                ((), {'hook_event_name': 'Stop', 'conversationId': 'fast-4', 'fullyIdle': None}, quiet),
                (later, '\ufeff' + json.dumps(dict(invocation, invocationNum=1)), '{}')):
            with self.subTest(extra=extra, payload=payload):
                self.assertEqual(self.probe(payload, *extra), {'output': output, 'loaded': [], 'reads': 0})
        # A post-edit notice of another conversation keeps this exit fast; one for this conversation
        # takes the full path that delivers it.
        notices = self.state / 'antigravity-notices'
        notices.mkdir(parents=True, exist_ok=True)
        (notices / (digest('other-conversation') + '.json')).write_text('{}', encoding='utf-8', newline='\n')
        self.assertEqual(self.probe(invocation, *later)['loaded'], [])
        (notices / (digest('fast-1') + '.json')).write_text('{}', encoding='utf-8', newline='\n')
        self.assertNotEqual(self.probe(invocation, *later)['loaded'], [])

    def test_antigravity_abnormal_stop_is_answered_before_any_transcript_read(self):
        # The nested-agent check can read 2 MB of transcript; a cancelled or failed turn never pays that.
        base = {'hookEventName': 'Stop', 'fullyIdle': True, 'continuationActive': False, 'executionNum': 0,
                'lastUserInput': '', 'initialNumSteps': 2, 'transcriptPath': str(self.root / 'agy-transcript.jsonl')}
        for reason, error, reads in (('USER_CANCELED', '', 0), ('NO_TOOL_CALL', 'boom', 0), ('NO_TOOL_CALL', '', 1)):
            with self.subTest(reason=reason, error=error):
                report = self.probe(dict(base, conversationId=f'agy-{reason}-{error}', terminationReason=reason,
                                         error=error), '--event', 'Stop')
                self.assertEqual(report['reads'], reads)
                if not reads:
                    self.assertEqual(report['output'], '{"decision":"stop"}')

    def test_antigravity_fast_path_preserves_malformed_json_error_and_in_vault_state_refusal(self):
        error = self.state / 'hook-error.json'
        for event, data, expected, output in (
                ('PreInvocation', b'{invalid json', 'JSONDecodeError', b'{}'),
                ('Stop', b'{invalid json', 'JSONDecodeError', b'{"decision":"stop"}'),
                ('PreInvocation', b'[]', 'AttributeError', b'{}')):
            with self.subTest(event=event, expected=expected):
                error.unlink(missing_ok=True)
                result = self.raw(data, '--event', event, harness='antigravity')
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertEqual(result.stdout.strip(), output)
                self.assertEqual(json.loads(error.read_text(encoding='utf-8'))['error'], expected)
        # A state inside the vault is refused also on the fast path, without writing there.
        inside = self.vault / '.state'
        for payload in ({'hookEventName': 'PreInvocation', 'invocationNum': 3},
                        {'hookEventName': 'Stop', 'fullyIdle': False}):
            event = payload['hookEventName']
            with self.subTest(in_vault_event=event):
                result = self.raw(json.dumps(payload).encode(), '--event', event, harness='antigravity', state=inside)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Runtime state must be outside vault', result.stderr.decode())
                self.assertFalse(inside.exists())

    def test_antigravity_tool_input_maps_only_successful_file_writes(self):
        for name, args, error, expected in (
                ('write_file', {'Path': '/v/a.md', 'Content': 'x'}, '', '/v/a.md'),
                ('edit_file', {'Path': '/v/a.md'}, None, '/v/a.md'),
                ('code_action', {'TargetFile': '/v/b.md'}, '', '/v/b.md'),
                ('code_action', {'AbsolutePath': '/v/c.md'}, '', '/v/c.md'),
                # The IDE agent's file tools.
                ('write_to_file', {'TargetFile': '/v/d.md', 'CodeContent': 'x'}, '', '/v/d.md'),
                ('replace_file_content', {'TargetFile': '/v/e.md'}, '', '/v/e.md'),
                ('multi_replace_file_content', {'TargetFile': '/v/f.md'}, '', '/v/f.md'),
                ('edit_file', {'Path': 'file:///v/not%20%C5%9F.md'}, '', '/v/not ş.md'),
                ('edit_file', {'Path': 'file:///C:/v/a.md'}, '', 'C:/v/a.md'),
                ('write_file', {}, '', ''), ('write_file', None, '', ''),  # a write without a known path
                ('replace_file_content', {'TargetFile': '/v/e.md'}, 'target content not found', None),
                ('write_file', {'Path': '/v/a.md'}, 'exit status 1', None),
                ('view_file', {'AbsolutePath': '/v/a.md'}, '', None),
                ('list_dir', {'DirectoryPath': '/v'}, '', None),
                ('read_file', {'Path': '/v/a.md'}, '', None),
                ('run_command', {'CommandLine': 'ls'}, '', None)):
            with self.subTest(name=name, args=args, error=error):
                payload = {'toolCall': {'name': name, 'args': args}}
                if error is not None:
                    payload['error'] = error
                if expected is not None:
                    expected = {'file_path': expected} if expected else {}
                self.assertEqual(self.hook.antigravity_tool_input(payload), expected)
        for call in ('write_file', None):
            self.assertIsNone(self.hook.antigravity_tool_input({'toolCall': call, 'error': ''}))


class AntigravityTranscriptTest(AntigravityCase):
    """Whether a turn is a person's or a nested agent's is read from the transcript (#940)."""

    def nonhuman(self, event, path, count, prompt=''):
        return self.hook._antigravity_nonhuman_turn(
            {'lastUserInput': prompt, 'initialNumSteps': count, 'transcriptPath': str(path)}, event)

    def write_large(self, path, first_type, last_type, extra_bytes=256 * 1024, first_detail='start', gap_at_end=0):
        """More steps than the bounded read takes; returns the number of steps."""
        target = self.hook.ANTIGRAVITY_TRANSCRIPT_LIMIT + extra_bytes
        lines = [json.dumps({'step_index': 0, 'type': first_type, 'detail': first_detail}) + '\n']
        size = len(lines[0])
        while size < target:
            lines.append(json.dumps({'step_index': len(lines), 'type': 'TOOL_OUTPUT', 'detail': 'x' * 8192}) + '\n')
            size += len(lines[-1])
        last = len(lines) + gap_at_end
        lines.append(json.dumps({'step_index': last, 'type': last_type}) + '\n')
        path.write_text(''.join(lines), encoding='utf-8', newline='\n')
        self.assertGreater(path.stat().st_size, self.hook.ANTIGRAVITY_TRANSCRIPT_LIMIT)
        return last + 1

    def test_antigravity_filters_nested_turns_before_checkpointing(self):
        self.seed()
        transcript = (self.vault / 'antigravity.jsonl').resolve()

        def steps(*types):
            self.write_steps(transcript, [{'step_index': index, 'type': kind} for index, kind in enumerate(types)])

        payload = {'hook_event_name': 'PreInvocation', 'conversationId': 'antigravity-report', 'invocationNum': 0,
                   'lastUserInput': '', 'initialNumSteps': 0, 'transcriptPath': str(transcript)}
        self.assertEqual(self.invoke(payload, 'antigravity'), {})
        steps('PLANNER_RESPONSE')
        self.assertEqual(self.invoke(dict(payload, initialNumSteps=1), 'antigravity'), {})
        stop = dict(payload, hook_event_name='Stop', fullyIdle=True, initialNumSteps=1)
        self.assertEqual(self.invoke(stop, 'antigravity'), STOP)
        steps('USER_INPUT', 'PLANNER_RESPONSE')
        self.assertEqual(self.invoke(dict(payload, initialNumSteps=2, lastUserInput='old prompt'), 'antigravity'), {})
        self.assertEqual(self.queued(), [])
        human = dict(payload, initialNumSteps=1, lastUserInput='prompt')
        self.assertIn('injectSteps', self.invoke(human, 'antigravity'))
        self.assertEqual(self.invoke(dict(stop, lastUserInput='prompt'), 'antigravity'), STOP)
        self.assertEqual(len(self.queued()), 2)

        # An unknown step type, and the opt-out of the filter, preserve the turn.
        steps('NEW_EVENT')
        fields = {'transcriptPath': str(transcript)}
        self.assertIn('injectSteps', self.agy('PreInvocation', 'unknown', 'prompt', **fields))
        steps('PLANNER_RESPONSE')
        self.env['BEYIN_V3_FILTER_HARNESS_TURNS'] = '0'
        self.assertIn('injectSteps', self.agy('PreInvocation', 'filter-off', 'prompt', **fields))

    def test_antigravity_large_transcript_filters_nested_turns_and_preserves_human_ones(self):
        self.seed()
        path = (self.vault / 'antigravity-large.jsonl').resolve()
        fields = {'transcriptPath': str(path)}
        count = self.write_large(path, 'USER_INPUT', 'PLANNER_RESPONSE')
        self.assertTrue(self.nonhuman('PreInvocation', path, count, 'old prompt'))
        self.assertEqual(self.agy('PreInvocation', 'nested', 'old prompt', initialNumSteps=count, **fields), {})
        self.assertEqual(self.queued(), [])
        # A step out of bounds, or in the middle that is not read, fails open.
        for unread in (count + 1, 15):
            self.assertFalse(self.nonhuman('PreInvocation', path, unread, 'old prompt'))
        # The user input of a Stop is only in the head.
        self.assertFalse(self.nonhuman('Stop', path, count))
        self.assertStops('human-stop', '', initialNumSteps=count, **fields)
        self.assertEqual(len(self.queued()), 1)

        # Without one in head or tail, the unread middle could still hold it: the Stop is queued.
        count = self.write_large(path, 'PLANNER_RESPONSE', 'PLANNER_RESPONSE')
        self.assertFalse(self.nonhuman('Stop', path, count))
        self.assertStops('subagent', '', initialNumSteps=count, **fields)
        self.assertEqual(len(self.queued()), 2)

        count = self.write_large(path, 'USER_INPUT', 'USER_INPUT')
        self.assertFalse(self.nonhuman('PreInvocation', path, count, 'new prompt'))
        self.assertIn('injectSteps', self.agy('PreInvocation', 'human', 'new prompt', initialNumSteps=count, **fields))

        # A non-contiguous step_index in the tail fails open.
        count = self.write_large(path, 'USER_INPUT', 'PLANNER_RESPONSE', gap_at_end=2)
        self.assertFalse(self.nonhuman('PreInvocation', path, count, 'old prompt'))
        # Head and tail that overlap, with CRLF endings, still decide.
        count = self.write_large(path, 'PLANNER_RESPONSE', 'PLANNER_RESPONSE', extra_bytes=1024)
        path.write_bytes(path.read_bytes().replace(b'\n', b'\r\n'))
        for event in ('Stop', 'PreInvocation'):
            self.assertTrue(self.nonhuman(event, path, count))
        # A first step larger than the head: Stop fails open while PreInvocation still reads the tail.
        count = self.write_large(path, 'USER_INPUT', 'PLANNER_RESPONSE', 128 * 1024, 'u' * (70 * 1024))
        self.assertFalse(self.nonhuman('Stop', path, count))
        self.assertTrue(self.nonhuman('PreInvocation', path, count))

    def test_antigravity_bounded_transcript_read_never_filters_more_than_a_full_read(self):
        # The bounded read may decide less than a full read but never more. PreInvocation reads one step,
        # so it matches exactly; Stop decides only without an unread gap. Small limits sweep the tail cut
        # over every byte of LF and CRLF lines with 2-, 3- and 4-byte UTF-8.
        hook = self.hook
        rest = ['GENERIC', 'PLANNER_RESPONSE']
        middle = ['SYSTEM_MESSAGE'] + rest * 12 + ['USER_INPUT'] + rest * 17
        layouts = {'human': ['USER_INPUT'] + rest * 30, 'subagent': ['SYSTEM_MESSAGE'] + rest * 30,
                   'human-input-mid-only': middle, 'ends-with-user-input': ['USER_INPUT'] + rest * 30 + ['USER_INPUT']}
        path = (self.root / 'bounded-sweep.jsonl').resolve()
        decided = 0
        with patch.object(hook, 'ANTIGRAVITY_TRANSCRIPT_LIMIT', 2048), \
                patch.object(hook, 'ANTIGRAVITY_TRANSCRIPT_HEAD', 256):
            for name, kinds in layouts.items():
                rows = [json.dumps({'step_index': i, 'type': kind, 'content': 'ş€😀' * (3 + i % 4)},
                                   ensure_ascii=False) for i, kind in enumerate(kinds)]
                nested = 'USER_INPUT' not in kinds
                for newline in ('\n', '\r\n'):
                    for pad in range(48):
                        padded = rows[:-1] + [rows[-1][:-1] + ', "pad": "' + 'ğ' * pad + '"}']
                        path.write_text(newline.join(padded) + newline, encoding='utf-8', newline='')
                        self.assertGreater(path.stat().st_size, 2048)
                        with self.subTest(layout=name, newline=newline, pad=pad):
                            self.assertEqual(self.nonhuman('PreInvocation', path, len(kinds), 'old prompt'),
                                             kinds[-1] == 'PLANNER_RESPONSE')
                            stopped = self.nonhuman('Stop', path, len(kinds))
                            self.assertLessEqual(stopped, nested)
                            decided += stopped + (kinds[-1] == 'PLANNER_RESPONSE')
            self.assertGreater(decided, 0)
            # The one user input in the unread middle: Stop must fail open there.
            self.write_steps(path, [{'step_index': i, 'type': kind, 'content': 'x' * 40}
                                    for i, kind in enumerate(middle)])
            head, tail = hook._antigravity_transcript_steps(str(path))
            self.assertNotIn(middle.index('USER_INPUT'), head)
            self.assertNotIn(middle.index('USER_INPUT'), tail)
            self.assertFalse(self.nonhuman('Stop', path, len(middle)))

    def test_antigravity_large_transcript_security_rejects_symlinks_and_reparse_points(self):
        folder = (self.root / 'real-transcripts').resolve()
        folder.mkdir()
        transcript = folder / 'subagent.jsonl'
        count = self.write_large(transcript, 'PLANNER_RESPONSE', 'PLANNER_RESPONSE')
        self.assertTrue(self.nonhuman('PreInvocation', transcript, count))

        links = []
        link = self.root / 'linked-large.jsonl'
        try:
            link.symlink_to(transcript)
            links.append(link)
        except OSError:
            pass
        if os.name == 'nt':  # directory junctions work without admin rights
            junction = self.root / 'junction-transcripts'
            created = subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(folder)],
                                     capture_output=True, text=True, timeout=HANG_GUARD)
            if created.returncode == 0:
                self.addCleanup(lambda: os.rmdir(junction) if junction.exists() else None)
                links.append(junction / transcript.name)
        for path in links:
            with self.subTest(path=path):
                self.assertFalse(self.nonhuman('PreInvocation', path, count))
                self.assertIsNone(self.hook._antigravity_transcript_steps(str(path)))

        # A simulated Windows link tag is refused before the file is opened.
        real_lstat = Path.lstat

        class Tagged:
            def __init__(self, inner):
                self.st_mode = inner.st_mode
                self.st_size = inner.st_size
                self.st_file_attributes = getattr(inner, 'st_file_attributes', 0) | stat.FILE_ATTRIBUTE_REPARSE_POINT
                self.st_reparse_tag = 0xA000000C
        with patch.object(Path, 'lstat', autospec=True,
                          side_effect=lambda p: Tagged(real_lstat(p)) if p == transcript else real_lstat(p)), \
                patch.object(os, 'open', side_effect=AssertionError('reparse point must not be opened')):
            self.assertFalse(self.nonhuman('PreInvocation', transcript, count))

        directory = (self.root / 'folder.jsonl').resolve()
        directory.mkdir()
        for bad in (str(directory), 'relative.jsonl', str(transcript) + '\0.jsonl'):
            with self.subTest(bad=bad):
                self.assertFalse(self.nonhuman('PreInvocation', bad, count))

    def test_antigravity_latest_checkpoint_reads_bounded_tail_and_rejects_unsafe_paths(self):
        latest = self.hook.antigravity_latest_checkpoint
        transcript = (self.root / 'agy-cp.jsonl').resolve()
        rows = [{'step_index': 0, 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': 'start'}]
        for step, source in ((12, 'SYSTEM'), (20, 'USER_EXPLICIT'),  # a checkpoint of the wrong source is ignored
                             (25, None), (True, 'SYSTEM'), (-3, 'SYSTEM')):
            rows.append({'step_index': step, 'source': source, 'type': 'CHECKPOINT'})
        del rows[3]['source']
        self.write_steps(transcript, rows)
        with transcript.open('a', encoding='utf-8') as stream:
            stream.write('{truncated\n')
        self.assertEqual(latest(str(transcript)), 25)

        big = (self.root / 'agy-cp-big.jsonl').resolve()
        self.write_steps(big, [
            {'step_index': 0, 'source': 'SYSTEM', 'type': 'CHECKPOINT', 'padding': 'x' * 1000},
            {'step_index': 99, 'source': 'SYSTEM', 'type': 'CHECKPOINT'}])
        with patch.object(self.hook, 'ANTIGRAVITY_TRANSCRIPT_LIMIT', 256):
            self.assertEqual(latest(str(big)), 99)

        wrong_ext = (self.root / 'agy-cp.txt').resolve()
        shutil.copyfile(transcript, wrong_ext)
        folder = (self.root / 'agy-dir.jsonl').resolve()
        folder.mkdir()
        unsafe = [None, '', 'relative.jsonl', str(wrong_ext), str(folder), str(transcript) + '\0.jsonl',
                  '//server/share/t.jsonl', r'\\server\share\t.jsonl']
        link = self.root.resolve() / 'agy-cp-link.jsonl'
        try:
            link.symlink_to(transcript)
            unsafe.append(str(link))
        except OSError:
            pass
        for bad in unsafe:
            with self.subTest(bad=bad):
                self.assertIsNone(latest(bad))


class AntigravityCheckpointTest(AntigravityCase):
    """A CHECKPOINT step in the transcript is the client's compaction."""

    OWN = 'Next: finish phase two verification (marker agy-own-card).'
    HANDOFF = "This session's own handoff card"

    def setUp(self):
        super().setUp()
        self.session = 'agy-compact-e2e'
        (self.vault / '🔮 850-Companion').mkdir()
        self.card('What: parallel work. ' + 'Filler sentence for the newest card. ' * 120)
        self.transcript = (self.root / 'agy-e2e.jsonl').resolve()
        self.steps = []

    def card(self, newest):
        """Another session's card on top, this session's own below it."""
        own = digest(self.session)[:8]
        (self.vault / '🔮 850-Companion/Last-Session.md').write_text(
            '# Last session\n\n## 2026-11-27 01:30 · other · Parallel session card · aaaaaaaa\n- ' + newest +
            f'\n\n## 2026-11-27 01:05 · agy · Active antigravity session · {own}\n- {self.OWN}\n'
            '\n## Previous sessions\n- older\n', encoding='utf-8', newline='\n')

    def step(self, index, source, kind, **fields):
        self.steps.append(dict({'step_index': index, 'source': source, 'type': kind}, **fields))
        self.write_steps(self.transcript, self.steps)

    def say(self, index, prompt):
        """The user's next message; returns the answer as text."""
        self.step(index, 'USER_EXPLICIT', 'USER_INPUT', content=prompt)
        answer = self.agy('PreInvocation', self.session, prompt, initialNumSteps=len(self.steps),
                          transcriptPath=str(self.transcript))
        return answer['injectSteps'][0]['ephemeralMessage'] if answer else ''

    def start(self, prompt):
        opening = self.agy('SessionStart', self.session, prompt, transcriptPath=str(self.transcript))
        self.assertIn('injectSteps', opening)

    def checkpoint(self):
        return json.loads(self.marker(self.session).read_text(encoding='utf-8')).get('checkpoint_step')

    def test_antigravity_checkpoint_resets_dedupe_context_fill_and_injects_own_card_once(self):
        engine = self.seed()
        (self.state / 'context-dedupe.json').write_text(json.dumps({'schema': 1, 'enabled': True}), encoding='utf-8')
        (self.state / 'context-fill.json').write_text(
            json.dumps({'enabled': True, 'first_threshold': 150000, 'repeat_threshold': 75000}), encoding='utf-8')
        tokens = {'input_tokens': 10000, 'cache_read_tokens': 190000}
        self.step(0, 'USER_EXPLICIT', 'USER_INPUT', content='hello')
        self.step(1, 'MODEL', 'PLANNER_RESPONSE', **tokens)
        self.start('hello')
        self.assertIsNone(self.checkpoint())

        # The first question delivers the note, the same question again is deduplicated.
        text = self.say(2, OWNER)
        self.assertIn(FOUND, text)
        self.assertNotIn(self.HANDOFF, text)
        self.assertNotIn(FOUND, self.say(3, OWNER))

        # Stop fires the context-fill reminder once; a turn that ended abnormally does not use it up.
        self.step(4, 'MODEL', 'PLANNER_RESPONSE', **tokens)
        fields = {'transcriptPath': str(self.transcript), 'executionNum': 0}
        for abnormal in ({'terminationReason': 'USER_CANCELED'}, {'terminationReason': 'MAX_INVOCATIONS'},
                         {'error': 'model failed'}):
            with self.subTest(abnormal=abnormal):
                self.assertStops(self.session, OWNER, **fields, **abnormal)
        self.assertAsked(self.session, '200.000', OWNER, **fields)
        fill = self.state / 'context-fill' / f'{session_key(self.session)}.json'
        self.assertTrue(fill.is_file())
        self.assertStops(self.session, OWNER, **dict(fields, executionNum=1))

        # The next message after a checkpoint gets the card, and dedupe and context-fill start over.
        self.step(5, 'SYSTEM', 'CHECKPOINT', status='DONE')
        text = self.say(6, OWNER)
        for words in (self.HANDOFF, self.OWN, FOUND):
            self.assertIn(words, text)
        self.assertFalse(fill.exists())
        self.assertEqual(self.checkpoint(), 5)
        text = self.say(7, OWNER)
        self.assertNotIn(self.HANDOFF, text)
        self.assertNotIn(FOUND, text)

        # A message that matches nothing gets the card too, once.
        self.step(12, 'SYSTEM', 'CHECKPOINT', status='DONE')
        text = self.say(13, 'devam edelim')
        self.assertIn(self.HANDOFF, text)
        self.assertIn(self.OWN, text)
        self.assertEqual(self.checkpoint(), 12)
        self.assertEqual(self.say(14, 'devam edelim'), '')

        # A continuity question already shows the own card: not a second time.
        self.card('What: short.')
        engine.sync()
        self.step(20, 'SYSTEM', 'CHECKPOINT', status='DONE')
        text = self.say(21, 'nerede kalmistik?')
        self.assertEqual(text.count(self.OWN), 1)
        self.assertNotIn(self.HANDOFF, text)

    def test_antigravity_session_start_records_existing_checkpoint_without_false_trigger(self):
        self.seed()
        self.step(5, 'SYSTEM', 'CHECKPOINT')
        self.start('hi')
        self.assertEqual(self.checkpoint(), 5)
        self.assertEqual(self.say(6, 'hi'), '')
        self.assertEqual(self.checkpoint(), 5)
        self.assertEqual(self.say(7, 'zzqx'), '')


class AntigravityNoticeTest(AntigravityCase):
    """PostToolUse cannot answer with text, so its warnings wait for the next model call."""

    WARNING = 'Bolum SINYALI'

    def setUp(self):
        super().setUp()
        self.seed()

    def long_note(self):
        (self.vault / 'notes/uzun.md').write_text('kelime ' * 600, encoding='utf-8')
        self.enable(word_cap_warning=True)

    def notice(self, session):
        return self.state / 'antigravity-notices' / (digest(session) + '.json')

    def next_call(self, session, number=1, **fields):
        """The next model call of the same turn."""
        return self.agy('PreInvocation', session, 'devam', invocationNum=number, initialNumSteps=3, **fields)

    def test_antigravity_post_edit_companion_limit_notice_delivers_on_next_pre_invocation(self):
        card = '🔮 850-Companion/Last-Session.md'
        (self.vault / card).parent.mkdir()
        (self.vault / card).write_text('# Son oturum\n' + 'x' * 3100, encoding='utf-8')
        self.agy('SessionStart', 'limit', 'devam')
        for name in ('write_file', 'edit_file'):  # the second write adds no second line
            self.write_note('limit', card, name)
        self.assertTrue(self.notice('limit').is_file())
        text = self.next_call('limit')['injectSteps'][0]['ephemeralMessage']
        self.assertEqual(text.count('Memory hygiene: Last-Session.md'), 1)
        self.assertFalse(self.notice('limit').exists())
        self.assertEqual(self.next_call('limit', 2), {})

    def test_antigravity_post_edit_word_cap_warning_delivers_on_next_pre_invocation(self):
        self.long_note()
        self.write_note('cap', 'notes/uzun.md')
        text = self.next_call('cap')['injectSteps'][0]['ephemeralMessage']
        self.assertIn(self.WARNING, text)
        self.assertIn('notes/uzun.md', text)
        self.assertEqual(self.next_call('cap', 2), {})

    def test_antigravity_pending_notice_delivers_on_next_turn_invocation_zero(self):
        self.long_note()
        self.agy('SessionStart', 'next-turn', 'basla')
        self.write_note('next-turn', 'notes/uzun.md')
        # The next message matches no record and still delivers the notice, once.
        self.assertIn(self.WARNING, self.text('PreInvocation', 'next-turn', 'zzqx', initialNumSteps=5))
        self.assertEqual(self.agy('PreInvocation', 'next-turn', 'zzqx', initialNumSteps=8), {})
        self.write_note('next-turn', 'notes/uzun.md')
        text = self.text('PreInvocation', 'next-turn', OWNER, initialNumSteps=11)
        for words in (self.WARNING, '"records"', FOUND):
            self.assertIn(words, text)

    def test_antigravity_post_edit_notice_without_auto_sync_and_with_opt_outs(self):
        self.long_note()
        (self.vault / '.beyin-preferences.json').write_text(
            json.dumps({'auto_sync': False, 'context_mode': 'off'}), encoding='utf-8')
        self.write_note('manual', 'notes/uzun.md')
        # no_memory and BEYIN_V3_SKIP must not consume or inject the notice.
        self.assertEqual(self.next_call('manual', no_memory=True), {})
        self.assertTrue(self.notice('manual').is_file())
        self.env['BEYIN_V3_SKIP'] = '1'
        self.assertEqual(self.next_call('manual'), {})
        del self.env['BEYIN_V3_SKIP']
        self.assertTrue(self.notice('manual').is_file())
        self.assertIn(self.WARNING, str(self.next_call('manual')))
        self.assertFalse(self.notice('manual').exists())
        self.write_note('manual', 'notes/uzun.md')
        self.assertIn(self.WARNING, self.text('PreInvocation', 'manual', 'devam', initialNumSteps=6))
        self.assertEqual(self.agy('PreInvocation', 'manual', 'devam', initialNumSteps=9), {})

    def test_antigravity_notice_stale_or_damaged_is_ignored(self):
        notice = self.notice('safety')
        notice.parent.mkdir(parents=True)
        for name, at, text in (('stale', time.time() - 4000, 'old warning\n'), ('oversized', time.time(), 'x' * 9000),
                               ('no time', True, 'bad ts\n')):
            with self.subTest(name):
                notice.write_text(json.dumps({'at': at, 'text': text}), encoding='utf-8')
                self.assertEqual(self.next_call('safety'), {})
                notice.write_text(json.dumps({'at': at, 'text': text}), encoding='utf-8')
                self.assertEqual(self.hook._consume_antigravity_notice(self.state, 'safety'), '')

    def assertNoticeRefused(self, session='safety'):
        """Neither read nor written."""
        self.assertEqual(self.hook._consume_antigravity_notice(self.state, session), '')
        self.hook._queue_antigravity_notice(self.state, session, 'new warning\n')

    @unittest.skipIf(os.name == 'nt', 'symlinks')
    def test_antigravity_notice_behind_a_symlink_is_refused(self):
        notice = self.notice('safety')
        notice.parent.mkdir(parents=True)
        outside = self.root / 'outside-notice.json'
        saved = json.dumps({'at': time.time(), 'text': 'secret\n'})
        outside.write_text(saved, encoding='utf-8')
        notice.symlink_to(outside)
        self.assertNoticeRefused()
        self.assertTrue(notice.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), saved)
        folder = self.root / 'outside-notices-dir'
        folder.mkdir()
        shutil.rmtree(notice.parent)
        notice.parent.symlink_to(folder, target_is_directory=True)
        self.assertNoticeRefused()
        self.assertEqual(list(folder.iterdir()), [])

    @unittest.skipUnless(os.name == 'nt', 'reparse points')
    def test_antigravity_notice_behind_a_reparse_point_is_refused(self):
        notice = self.notice('safety')
        notice.parent.mkdir(parents=True)
        saved = json.dumps({'at': time.time(), 'text': 'reparse\n'})
        notice.write_text(saved, encoding='utf-8')
        real_lstat = Path.lstat

        class Tagged:
            st_size = 64
            st_file_attributes = stat.FILE_ATTRIBUTE_REPARSE_POINT
        for tagged, mode, tag in ((notice, stat.S_IFREG | 0o600, 0xA000000C),
                                  (notice.parent, stat.S_IFDIR | 0o700, 0xA0000003)):
            with self.subTest(tagged=tagged):
                link = Tagged()
                link.st_mode, link.st_reparse_tag = mode, tag
                with patch.object(Path, 'lstat', lambda p: link if p == tagged else real_lstat(p)):
                    self.assertNoticeRefused()
                self.assertEqual(notice.read_text(encoding='utf-8'), saved)


if __name__ == '__main__':
    unittest.main()
