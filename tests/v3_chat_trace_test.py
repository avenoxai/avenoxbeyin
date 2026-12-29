"""Opt-in conversation traces: synthetic metadata, real Markdown/search and installed hooks."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, inherited_env, isolated_env, patient_hook
from v3_in_process import install_here, run_here

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
NOTICE = '[Sohbet izi]'
CANARY = 'SYNTHETIC_CHAT_TEXT_MUST_NOT_ENTER_STATE'


def ag_log(root, turns):
    path = root / 'ag.jsonl'
    rows = [dict(step_index=i, type='USER_INPUT', source='USER_EXPLICIT', content=CANARY) if i % 2 == 0
            else dict(step_index=i, type='PLANNER_RESPONSE', source='MODEL') for i in range(turns)]
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    return path


class TraceFixture(unittest.TestCase):
    def setUp(self):
        import beyin_v3_chat_trace as trace
        self.trace = trace
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Sentetik Beyin', self.root / 'state'
        self.vault.mkdir()
        env = inherited_env(CLAUDE_CODE_ENTRYPOINT='claude-desktop', CLAUDE_CODE_SESSION_ATTENDED='1')
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.session = hashlib.sha256(b'synthetic-chat').hexdigest()[:24]

    def payload(self, turn, **extra):
        return dict({'session_id': 'synthetic-chat', 'event_id': str(turn), 'prompt': CANARY}, **extra)

    def hint(self, turn, **extra):
        return self.trace.hint(self.state, 'claude', self.payload(turn, **extra))

    def write(self, text='Zirkon planı: robot kamerasını sabit ray üzerinde dene.'):
        return self.trace.write(self.vault, self.state, 'claude', self.session, text)


class DisabledTraceTest(TraceFixture):
    def test_disabled_trace_creates_nothing(self):
        self.assertFalse(self.trace.settings(self.state)['enabled'])
        self.assertFalse(self.state.exists())
        for enabled in (None, False):
            if enabled is False:
                self.trace.configure(self.state, False)
            self.assertFalse(any(self.hint(n) for n in range(5)))
            self.assertEqual(list(self.state.glob('*')), [] if enabled is None else [self.state / 'chat-trace.json'])
            self.assertEqual(list(self.vault.iterdir()), [])

class TraceTest(TraceFixture):
    def setUp(self):
        super().setUp()
        self.trace.configure(self.state, True)

    def test_43_human_prompts_nudge_only_at_2_10_18_without_persisting_prompt(self):
        shown = [n for n in range(1, 44) if self.hint(n)]
        self.assertEqual(shown, [2, 10, 18])
        marker = next((self.state / self.trace.SESSIONS).glob('*.json')).read_text()
        self.assertNotIn(CANARY, marker)
        self.assertNotIn('synthetic-chat', marker)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_nudge_names_the_windows_launcher(self):
        import functools
        import beyin_v3_hook as hook
        windows = functools.partial(hook._local_cli, platform='nt', which=str)
        with patch.object(hook, '_local_cli', windows):
            self.hint(1)
            self.assertIn('py -3 beyin.py chat-trace write --harness claude', self.hint(2))

    def test_unattended_unknown_and_synthetic_origins_stay_silent(self):
        cases = ({}, {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {'CLAUDE_CODE_ENTRYPOINT': 'cli'},
                 {'CLAUDE_CODE_ENTRYPOINT': 'claude-desktop', 'CLAUDE_CODE_SESSION_ATTENDED': 'false'})
        for env in cases:
            with patch.dict(os.environ, env, clear=True):
                for n in range(3):
                    self.assertEqual(self.hint(n), '')
        for prompt in ('<task-notification>done', '<agent-message from="worker">done'):
            self.assertEqual(self.hint(1, prompt=prompt), '')
        self.assertEqual(self.hint(1, origin={'kind': 'peer'}), '')
        self.assertEqual(self.hint(1, agent_id='synthetic-worker'), '')
        self.assertEqual(self.hint(1, prompt=''), '')
        self.assertFalse((self.state / self.trace.SESSIONS).exists())

    def test_opt_out_survives_origin_change_and_blocks_only_that_session(self):
        for entry in ('cli', 'sdk-cli', '', 'claude-desktop'):
            for marker in ('[kaydetme]', '[NOSAVE]'):
                raw = 'silent-' + entry + marker
                with self.subTest(entry=entry, marker=marker):
                    with patch.dict(os.environ, CLAUDE_CODE_ENTRYPOINT=entry):
                        self.assertEqual(self.hint(1, session_id=raw, prompt='Bu konuşma ' + marker), '')
                    self.assertFalse(any(self.hint(n, session_id=raw) for n in (2, 3, 10)))
                    with self.assertRaisesRegex(ValueError, 'suppressed'):
                        session = hashlib.sha256(raw.encode()).hexdigest()[:24]
                        self.trace.write(self.vault, self.state, 'claude', session, 'Sentetik özet')
        self.assertEqual(list(self.vault.iterdir()), [])
        self.hint(1)
        self.assertIn(NOTICE, self.hint(2))

    def test_agent_opt_out_text_cannot_suppress_human_session(self):
        for extra in ({'origin': {'kind': 'peer'}}, {'origin': 'coordinator'},
                      {'agent_id': 'worker'}, {'agent_type': 'reviewer'},
                      {'no_memory': True}, {'prompt': '<task-notification>[kaydetme]'},
                      {'prompt': '<agent-message from="worker">[kaydetme]'}):
            payload = self.payload('peer', prompt='Alıntı: [kaydetme]')
            payload.update(extra)
            self.assertEqual(self.trace.hint(self.state, 'claude', payload), '')
            self.assertFalse((self.state / self.trace.SESSIONS).exists())
        self.assertEqual(self.hint(1), '')
        self.assertIn(NOTICE, self.hint(2))
        self.assertEqual(self.write()['status'], 'written')

    def test_codex_reads_only_matching_first_metadata_record(self):
        log = self.root / 'synthetic-rollout.jsonl'
        meta = {'id': 'synthetic-chat', 'originator': 'codex_cli_rs', 'source': 'cli'}
        def save(**fields):
            log.write_text(json.dumps({'type': 'session_meta', 'payload': dict(meta, **fields)}) +
                           '\nTHIS IS NOT JSON AND MUST NEVER BE READ\n', encoding='utf-8')
        save()
        payload = self.payload(1, transcript_path=str(log))
        self.assertTrue(self.trace.human_turn('codex', payload))
        # The terminal client names itself codex-tui; behind the shared daemon its source reads vscode.
        for source in ('cli', 'vscode'):
            save(originator='codex-tui', source=source)
            self.assertTrue(self.trace.human_turn('codex', payload), source)
        for change in ({'originator': 'codex_exec'}, {'source': 'exec'}, {'source': 'vscode'}, {'id': 'other'},
                       {'originator': 'codex-tui', 'source': 'exec'}, {'originator': 'codex_vscode', 'source': 'vscode'},
                       {'originator': 'codex-tui', 'source': {'subagent': 'review'}}):
            save(**change)
            self.assertFalse(self.trace.human_turn('codex', payload))
        save()
        self.assertFalse(self.trace.human_turn('codex', dict(payload, agent_id='worker')))
        self.assertFalse(self.trace.human_turn('codex', dict(payload, originator='codex_exec')))
        self.assertFalse(self.trace.human_turn('codex', self.payload(1)))
        log.write_text('x' * 65_537 + '\n', encoding='utf-8')
        self.assertFalse(self.trace.human_turn('codex', payload))
        self.assertFalse((self.state / self.trace.SESSIONS).exists())

        save(originator='codex-tui')
        shown = [n for n in range(1, 6) if self.trace.hint(self.state, 'codex', self.payload(n, transcript_path=str(log)))]
        self.assertEqual(shown, [2])

    def test_repeat_event_does_not_count_twice_and_turn_id_is_supported(self):
        for turn, extra in [(1, {}), (2, {}), ('', {'turn_id': 'next-turn'})]:
            self.assertEqual(NOTICE in self.hint(turn, **extra), turn == 2)
            self.assertEqual(self.hint(turn, **extra), '')
        value = json.loads(next((self.state / self.trace.SESSIONS).glob('*.json')).read_text())
        self.assertEqual(value['turns'], 3)

    def test_unreadable_receipt_marker_keeps_trace_silent_and_refuses_the_write(self):
        folder = (self.state / 'receipt-reminders').resolve()
        folder.mkdir()
        lstat = os.lstat
        blocked = set()

        def unreadable_marker(path, *args, **kwargs):
            if isinstance(path, Path) and path.parent.resolve() / path.name in blocked:
                raise PermissionError('synthetic marker access denied')
            return lstat(path, *args, **kwargs)

        for suffix, error in (('.optout', 'suppressed'), ('.done', 'cannot be read'), ('.kdone', 'cannot be read')):
            with self.subTest(suffix=suffix):
                raw = 'synthetic-unreadable' + suffix
                digest = hashlib.sha256(raw.encode()).hexdigest()
                marker = folder / (digest + suffix)
                marker.touch()
                blocked.add(marker)
                with patch.object(os, 'lstat', side_effect=unreadable_marker):
                    self.assertEqual([self.hint(n, session_id=raw) for n in (1, 2)], ['', ''])
                    with self.assertRaisesRegex(ValueError, error):
                        self.trace.write(self.vault, self.state, 'claude', digest[:24], 'Sentetik özet.')
                self.assertFalse((self.vault / 'knowledge/conversations').exists())
                if suffix != '.optout':
                    self.assertEqual(self.hint(3, session_id=raw), '')
                    self.assertIn(NOTICE, self.hint(4, session_id=raw))

        with patch.object(os, 'lstat', side_effect=unreadable_marker):
            self.assertEqual(self.hint(1), '')
            self.assertIn(NOTICE, self.hint(2))
            self.assertEqual(self.write()['status'], 'written')

    def test_receipt_optout_follows_filesystem_case_matching(self):
        folder = self.state / 'receipt-reminders'
        folder.mkdir()
        digest = hashlib.sha256(b'synthetic-chat').hexdigest()
        (folder / (digest.upper() + '.OPTOUT')).touch()
        if (folder / (digest + '.optout')).is_file():
            with self.assertRaisesRegex(ValueError, 'suppressed'):
                self.write()
            self.assertFalse((self.vault / 'knowledge/conversations').exists())
        else:
            self.assertEqual(self.write()['status'], 'written')

    def test_written_checkpoint_resets_gap_but_not_lifetime_notice_limit(self):
        for turn in (2, 4, 6):
            self.assertEqual(self.hint(turn-1), '')
            self.assertIn(NOTICE, self.hint(turn))
            self.assertEqual(self.write(f'Sentetik karar {turn}.')['covered_turns'], turn)
        self.assertFalse(any(self.hint(n) for n in range(7, 25)))

    def receipt(self, client, session):
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        ref = self.vault / 'synthetic.md'
        ref.write_text('Zirkon deneyi tamamlandı.', encoding='utf-8')
        engine.receipt('result-' + session, 'Öğrenilen: mekanik kontrol.', [ref.name], client, session=session)

    def test_real_receipt_closes_prior_counted_turns_for_same_session_only(self):
        self.hint(1)
        self.receipt('claude', '0' * 24)
        self.assertIn(NOTICE, self.hint(2))
        self.receipt('claude', self.session)
        self.assertEqual(self.hint(3), '')
        self.assertIn(NOTICE, self.hint(4))

    def test_monthly_chat_trace_only_delivers_the_matching_paragraph(self):
        # #530. Even spare room must not reveal the other summary, including through continuity.
        from beyin_v3 import render_context
        from beyin_v3_sync import SyncEngine, parse
        from beyin_v3_jev import remote_allowed
        import beyin_v3_continuity as continuity
        mine = 'Alfa projesi: zirkon robot kamerası sabit ray üzerinde denendi.'
        other = 'Beta projesi: kobalt sözleşmesi için sentetik fiyat 4200 konuşuldu.'
        first = self.write(mine)
        second = self.trace.write(self.vault, self.state, 'claude', hashlib.sha256(b'other').hexdigest()[:24], other)
        self.assertEqual(first['source'], second['source'])
        metadata, _ = parse((self.vault / first['source']).read_text(encoding='utf-8'))
        self.assertEqual(metadata['visibility'], 'internal')
        self.assertFalse(metadata['remote_allowed'])
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        context = engine.store.context_for('claude', 'zirkon robot kamerası', strict=True, budget_chars=8000)
        hit, = context['records']
        self.assertTrue(hit['chat_trace'])
        self.assertFalse(remote_allowed(hit))
        for item in (hit, context.sources[0]):
            self.assertIn(mine, item['text'])
            self.assertNotIn('kobalt', item['text'].casefold())
        self.assertEqual(getattr(context, 'extensions', {}), {})
        wire, delivered = render_context(context, 8000, prefix='Receipt session=synthetic\n')
        self.assertIn(mine, wire)
        self.assertNotIn('kobalt', wire.casefold())
        self.assertNotIn('4200', wire)
        continuity.remember(engine.store, 'claude', 'trace-session', 'zirkon robot kamerası', delivered)
        saved = json.loads(continuity._path(engine.store, 'claude', 'trace-session').read_text(encoding='utf-8'))
        record = next(r for r in engine.store._records() if r['id'] == context['records'][0]['id'])
        shown = ''.join(record['text'][start:end] for start, end in saved['refs'][0]['ranges'])
        self.assertIn(mine, shown)
        self.assertNotIn(other, shown)

    def test_explicit_write_replay_is_idempotent_and_long_text_is_rejected(self):
        path = self.vault / self.write()['source']
        for before in (path.read_bytes(), path.read_text(encoding='utf-8').replace('\n', '\r\n').encode()):
            path.write_bytes(before)
            self.assertEqual(self.write()['status'], 'unchanged')
            self.assertEqual(path.read_bytes(), before)
        for bad in ('', 'x' * 439, 'x' * 4097):
            with self.assertRaises(ValueError):
                self.write(bad)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.write('x' * 438)['paragraph_chars'], 450)
        self.assertTrue(path.read_bytes().startswith(before))
        self.assertNotIn(b'\n', path.read_bytes().replace(b'\r\n', b''))

    def test_monthly_limit_rejects_utf8_overflow_without_blocking_a_shorter_summary(self):
        from datetime import date
        day = date(2024, 2, 29)

        def write(text):
            return self.trace.write(self.vault, self.state, 'claude', self.session, text, day=day)

        first = 'Zirkon deneyi başlatıldı.'
        path = self.vault / write(first)['source']
        before = path.read_bytes()
        text = 'Ölçüm sonuçları görüşüldü. İkinci sürüş için görüş açısı küçültüldü.'
        with patch.object(self.trace, 'MAX_NOTE_BYTES', len(before) + 85):
            with self.assertRaisesRegex(ValueError, 'monthly trace note is full'):
                write(text)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(write(first)['status'], 'unchanged')
            self.assertEqual(write('Ölçüm tamamlandı.')['status'], 'written')
            self.assertLessEqual(len(path.read_bytes()), self.trace.MAX_NOTE_BYTES)

    def test_monthly_limit_accepts_exact_fit_and_replay_with_crlf(self):
        from datetime import date
        day = date(2024, 2, 29)

        def write(text):
            return self.trace.write(self.vault, self.state, 'claude', self.session, text, day=day)

        path = self.vault / write('Zirkon deneyi başlatıldı.')['source']
        before = path.read_text(encoding='utf-8').replace('\n', '\r\n').encode('utf-8')
        path.write_bytes(before)
        text = 'İkinci ölçüm tamamlandı.'
        expected = before + ('\r\n2024-02-29: ' + text + '\r\n').encode('utf-8')
        with patch.object(self.trace, 'MAX_NOTE_BYTES', len(expected)):
            self.assertEqual(write(text)['status'], 'written')
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(write(text)['status'], 'unchanged')
            self.assertEqual(path.read_bytes(), expected)
            with self.assertRaisesRegex(ValueError, 'monthly trace note is full'):
                write('Deney kapatıldı.')
            self.assertEqual(path.read_bytes(), expected)

    def test_busy_lock_skips_hint_instead_of_waiting_or_changing_the_counter(self):
        self.hint(1)
        marker = next((self.state / self.trace.SESSIONS).glob('*.json'))
        before = marker.read_bytes()
        with self.trace._lock(self.state):
            self.assertEqual(self.hint(2), '')
        self.assertEqual(marker.read_bytes(), before)
        self.assertIn(NOTICE, self.hint(2))

    def test_write_retries_only_after_the_other_session_releases_its_lock(self):
        import beyin_v3_learning as learning
        held = self.trace._lock(self.state)
        with self.trace._lock(self.state), patch.object(self.trace, 'WRITER_WAIT', 0):
            with self.assertRaisesRegex(TimeoutError, 'another session is still writing'):
                self.write()
        self.assertFalse((self.vault / 'knowledge').exists())
        # Release the real lock at the first retry instead of relying on a timer.
        with contextlib.ExitStack() as stack:
            stack.enter_context(held)
            with patch.object(learning, 'time', wraps=learning.time) as clock:
                clock.monotonic.side_effect = (0, 0.5)  # still busy half a second into the write
                clock.sleep.side_effect = lambda _: stack.close()
                self.assertEqual(self.write()['status'], 'written')
                clock.sleep.assert_called()

    @unittest.skipIf(os.name == 'nt', 'fcntl is the POSIX lock')
    def test_a_folder_without_locks_fails_at_once_with_its_own_reason(self):
        import errno
        import fcntl
        broken = OSError(errno.ENOLCK, 'No locks available')
        with patch.object(fcntl, 'flock', side_effect=broken), patch.object(self.trace.time, 'sleep') as sleep:
            with self.assertRaisesRegex(OSError, 'No locks available'):
                self.write()
        sleep.assert_not_called()

    def test_existing_foreign_monthly_source_is_preserved(self):
        from datetime import date
        note = self.vault / 'knowledge/conversations' / (date.today().isoformat()[:7] + '.md')
        note.parent.mkdir(parents=True)
        note.write_text('Synthetic pre-existing monthly note.\n', encoding='utf-8')
        before = note.read_bytes()
        with self.assertRaisesRegex(ValueError, 'ownership/privacy'):
            self.write()
        self.assertEqual(note.read_bytes(), before)

    def test_unconfirmed_write_result_does_not_close_the_checkpoint(self):
        from beyin_v3_sync import SyncEngine
        from beyin_v3_notes import NoteConflict
        self.hint(1)
        marker = next((self.state / self.trace.SESSIONS).glob('*.json'))
        before = marker.read_bytes()
        for status in ('conflict', 'error'):
            with patch.object(SyncEngine, 'note_edit', return_value={'status': status}):
                with self.assertRaisesRegex(NoteConflict, 'not confirmed'):
                    self.write()
            self.assertEqual(marker.read_bytes(), before)
        original = SyncEngine.note_edit
        replacement = 'Sentetik dış düzenleyici bu kaynağı değiştirdi.\n'
        changed = []
        def external_editor(engine, request):
            result = original(engine, request)  # real source and index transaction
            source = engine.root / request['source']
            source.write_text(replacement, encoding='utf-8')
            changed.append(source)
            return result
        with (patch.object(SyncEngine, 'note_edit', external_editor),
              self.assertRaisesRegex(NoteConflict, 'changed before acknowledgement')):
            self.write()
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual(changed[0].read_text(encoding='utf-8'), replacement)

    def test_bad_settings_or_counter_fail_open_without_destroying_them(self):
        config = self.state / 'chat-trace.json'
        config.write_text('{"schema":1,"enabled":"true"}', encoding='utf-8')
        self.assertFalse(self.trace.settings(self.state)['valid'])
        self.assertEqual(self.hint(1), '')
        self.trace.configure(self.state, True)
        self.hint(1)
        marker = next((self.state / self.trace.SESSIONS).glob('*.json'))
        marker.write_text('broken', encoding='utf-8')
        self.assertEqual(self.hint(2), '')
        self.assertEqual(marker.read_text(), 'broken')

    def test_symlinked_settings_or_marker_folder_cannot_write_outside_state(self):
        target = self.root / 'elsewhere'
        target.mkdir()
        link = self.state / self.trace.SESSIONS
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(self.hint(1), '')
        self.assertEqual(list(target.iterdir()), [])
        link.unlink()
        config = self.state / 'chat-trace.json'
        config.unlink()
        external = target / 'settings.json'
        external.write_text('{"schema":1,"enabled":true}', encoding='utf-8')
        config.symlink_to(external)
        self.assertFalse(self.trace.settings(self.state)['enabled'])
        with self.assertRaises(ValueError):
            self.trace.configure(self.state, False)
        self.assertTrue(json.loads(external.read_text())['enabled'])

    def test_antigravity_human_turn_requires_explicit_user_transcript_metadata(self):
        valid = ag_log(self.root, 3)
        base = dict(session_id='synthetic-ag', prompt=CANARY, initialNumSteps=1, transcriptPath=str(valid))

        def human(**extra):
            return self.trace.human_turn('antigravity', dict(base, **extra))

        self.assertTrue(human())
        self.assertTrue(human(initialNumSteps=3, lastUserInput=CANARY))
        for fields in (dict(initialNumSteps=2), dict(initialNumSteps=2, lastUserInput=CANARY),
                       dict(agent_id='worker'), dict(no_memory=True), dict(prompt='<task-notification>done')):
            self.assertFalse(human(**fields), fields)
        non_jsonl = valid.with_suffix('.json')
        non_jsonl.write_bytes(valid.read_bytes())
        sub = self.root / 'sub'
        sub.mkdir()
        for path in (None, '', valid.name, r'\\server\share\ag.jsonl', '//server/share/ag.jsonl', str(non_jsonl),
                     str(sub / '..' / valid.name), str(self.root / 'missing.jsonl'), str(valid) + '\0'):
            self.assertFalse(human(transcriptPath=path), path)
        log = self.root / 'other.jsonl'
        first, planner, _ = valid.read_text(encoding='utf-8').splitlines()
        huge = json.dumps(dict(step_index=0, type='PLANNER_RESPONSE', content='x' * 70_000))
        for content, allowed in [(first + '\n' + 'x' * 70_000, True),
                                 (huge + '\n' + json.dumps(dict(step_index=1, type='USER_INPUT', source='USER_EXPLICIT')), True),
                                 (planner, False), (first.replace('USER_EXPLICIT', 'SYSTEM'), False),
                                 ('{"type":"USER_INPUT","step_index":0}', False), ('not-json', False), ('', False)]:
            log.write_text(content, encoding='utf-8')
            payload = dict(session_id='synthetic-ag', prompt=CANARY, transcriptPath=str(log))
            self.assertEqual(self.trace.human_turn('antigravity', payload), allowed, content[:30])
        # Reparse point / symlinked transcript is rejected (real symlink if supported, plus stat guard).
        from cloud_folder import ATTRIBUTE, Info, SYMLINK_TAG
        linked = Info(valid.lstat(), st_reparse_tag=SYMLINK_TAG, st_file_attributes=ATTRIBUTE)
        with patch.object(Path, 'lstat', return_value=linked):
            self.assertFalse(human())
        link = (self.root / 'ag-link.jsonl').resolve()
        try:
            link.symlink_to(valid)
        except OSError:
            pass
        else:
            self.assertFalse(self.trace.human_turn('antigravity', dict(base, transcriptPath=str(link))))

        self.assertFalse((self.state / self.trace.SESSIONS).exists())

    def test_antigravity_hint_dedupes_steps_resets_on_receipt_and_suppresses(self):
        raw_session = 'synthetic-ag-chat'
        ag_session = hashlib.sha256(raw_session.encode()).hexdigest()[:24]
        transcript = ag_log(self.root, 7)
        def hint(steps, **extra):
            payload = dict(session_id=raw_session, prompt=CANARY, lastUserInput=CANARY,
                           initialNumSteps=steps, transcriptPath=str(transcript))
            return self.trace.hint(self.state, 'antigravity', dict(payload, **extra))

        self.assertEqual([hint(1), hint(1)], ['', ''])
        self.assertIn('--harness antigravity --session ' + ag_session, hint(3))
        self.assertEqual(hint(3), '')
        marker_path = self.state / self.trace.SESSIONS / ('antigravity-' + ag_session + '.json')
        raw_marker = marker_path.read_text(encoding='utf-8')
        self.assertEqual(json.loads(raw_marker)['turns'], 2)
        self.assertNotIn(CANARY, raw_marker)
        self.assertNotIn(raw_session, raw_marker)

        self.receipt('antigravity', ag_session)
        self.assertEqual(hint(5), '')
        self.assertIn(NOTICE, hint(7))

        # [kaydetme] suppresses a session (even without transcriptPath) and blocks explicit write.
        opt_raw = 'synthetic-ag-optout'
        opt_session = hashlib.sha256(opt_raw.encode()).hexdigest()[:24]
        self.assertEqual(self.trace.hint(self.state, 'antigravity',
                                         {'session_id': opt_raw, 'prompt': 'Bunu [kaydetme]'}), '')
        self.assertEqual([hint(n, session_id=opt_raw) for n in (1, 3)], ['', ''])
        with self.assertRaisesRegex(ValueError, 'suppressed'):
            self.trace.write(self.vault, self.state, 'antigravity', opt_session, 'Sentetik özet')

class InstalledChatFixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Sentetik Vault', self.root / 'runtime'
        self.vault.mkdir()
        self.config = self.root / 'claude-config'
        self.env = inherited_env(**isolated_env(self.root / 'home'), CLAUDE_CODE_ENTRYPOINT='claude-desktop',
                                 CLAUDE_CODE_SESSION_ATTENDED='true', CLAUDE_CONFIG_DIR=str(self.config),
                                 BEYIN_UPDATES_OFF='1')
        self.env.pop('CLAUDE_CODE_SESSION_ID', None)
        done = install_here(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def cli(self, *args, code=0):
        result = run_here(self.vault / 'beyin.py', ['chat-trace', *args], self.vault, self.env)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stderr + result.stdout


class InstalledTraceTest(InstalledChatFixture):
    def setUp(self):
        super().setUp()
        self.script = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        self.session = hashlib.sha256(b'synthetic-chat').hexdigest()[:24]
        self.notes = self.vault / 'knowledge/conversations'

    def event(self, client, payload, *extra):
        args = ['--vault', self.vault, '--state', self.state, '--harness', client, *extra]
        result = run_here(self.script, args, self.vault, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def hook(self, turn, *extra, **fields):
        payload = dict(hook_event_name='UserPromptSubmit', session_id='synthetic-chat',
                       event_id=str(turn), prompt='Sentetik zirkon planı konuşalım.')
        return self.event('claude', dict(payload, **fields), *extra)

    def test_peer_opt_out_does_not_disable_the_second_human_prompt(self):
        self.cli('on')
        self.hook('peer', origin={'kind': 'peer'}, prompt='Alıntı: [kaydetme]')
        self.assertNotIn(NOTICE, json.dumps(self.hook(1)))
        output = self.hook(2)
        self.assertIn(NOTICE, output.get('hookSpecificOutput', {}).get('additionalContext', ''))
        self.assertNotIn('decision', output)
        self.assertFalse((self.vault / 'knowledge/conversations').exists())
        self.cli('write', '--harness', 'claude', '--session', self.session, '--text', 'Sentetik insan oturumu özeti.')
        self.cli('off')
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())
        self.assertEqual(len(list(self.notes.glob('*.md'))), 1)

    def test_utf8_bom_from_file_or_stdin_never_enters_the_trace(self):
        self.cli('on')
        for n, cwd in enumerate((self.root, self.vault, self.vault)):
            text = f'Sentetik BOM özeti {n}.'
            data = text.encode('utf-8-sig')
            summary = self.root / 'iz.txt'
            summary.write_bytes(data)
            cmd = [sys.executable, self.vault / 'beyin.py', 'chat-trace', 'write', '--harness', 'claude',
                   '--session', str(n) * 24, '--file', '-' if n == 2 else summary]
            done = subprocess.run(cmd, input=data if n == 2 else None, capture_output=True, env=self.env, cwd=cwd, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            note = next(self.notes.glob('*.md')).read_text(encoding='utf-8')
            self.assertIn(text, note)
            self.assertNotIn('\ufeff', note)

    def test_kaydetme_said_while_trace_was_off_still_holds_after_it_is_turned_on(self):
        self.hook(1, prompt='Bu konuşmayı [kaydetme]')
        self.hook(1, session_id='synthetic-quiet', prompt='Bunu da [kaydetme]')
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.optout'))), 2)
        self.cli('on')
        for turn in (2, 3, 4, 10):
            self.assertNotIn(NOTICE, json.dumps(self.hook(turn)))
        # The hinted session, and one whose summary is written without any further prompt.
        for raw in (b'synthetic-chat', b'synthetic-quiet'):
            session = hashlib.sha256(raw).hexdigest()[:24]
            result = self.cli('write', '--harness', 'claude', '--session', session, '--text', 'Gizli özet.', code=1)
            self.assertIn(b'suppressed', result)
        self.assertFalse(self.notes.exists())
        # Another session is untouched.
        self.hook(1, session_id='synthetic-open')
        self.assertIn(NOTICE, json.dumps(self.hook(2, session_id='synthetic-open')))

    def test_unreadable_opt_out_markers_refuse_the_write_without_blaming_kaydetme(self):
        import beyin_v3_chat_trace as trace
        self.cli('on')
        folder = self.state / 'receipt-reminders'
        folder.mkdir(exist_ok=True)
        scandir = os.scandir

        def unreadable_folder(path):
            if isinstance(path, (str, os.PathLike)) and Path(path).resolve() == folder:
                raise PermissionError('synthetic folder access denied')
            return scandir(path)

        with patch.object(os, 'scandir', side_effect=unreadable_folder):
            with self.assertRaisesRegex(ValueError, 'cannot be read'):
                trace.write(self.vault, self.state, 'claude', self.session, 'Sentetik özet.')
        self.assertFalse((self.vault / 'knowledge/conversations').exists())

    def test_metadata_only_and_disabled_configuration_keep_output_unchanged(self):
        baseline = self.hook(1)
        (self.state / 'chat-trace.json').write_text('{"schema":1,"enabled":false}', encoding='utf-8')
        self.assertEqual(self.hook(2), baseline)
        self.cli('on')
        self.assertEqual(self.hook(3, '--metadata-only'), {})
        self.assertFalse((self.state / 'chat-trace-sessions').exists())

    def test_installed_antigravity_cli_write_and_preinvocation_hint(self):
        conversation = 'synthetic-ag-installed'
        session = hashlib.sha256(conversation.encode()).hexdigest()[:24]
        transcript = ag_log(self.root, 6)
        self.cli('on')
        for n, steps in enumerate((0, 1, 3, 3, 5, 6)):
            event = 'PreInvocation' if steps else 'SessionStart'
            payload = dict(hookEventName=event, conversationId=conversation, cwd=str(self.vault),
                           transcriptPath=str(transcript), lastUserInput='soru', invocationNum=0, initialNumSteps=steps)
            output = self.event('antigravity', payload, '--event', event)
            if n == 2:
                message = output['injectSteps'][0]['ephemeralMessage']
                self.assertIn(NOTICE, message)
                self.assertIn('--harness antigravity --session ' + session, message)
            else:
                self.assertNotIn(NOTICE, json.dumps(output))
        self.assertEqual(output, {})  # wakeup following planner response
        args = ['write', '--harness', 'antigravity', '--session', session, '--text', 'Antigravity CLI özeti.']
        for status in (b'written', b'unchanged'):
            self.assertIn(status, self.cli(*args))
        self.assertEqual(len(list(self.notes.glob('*.md'))), 1)
        self.cli('backfill', '--harness', 'antigravity', code=1)


if __name__ == '__main__':
    unittest.main()
