"""Opt-in conversation traces: synthetic metadata, real Markdown/search and installed hooks."""
from datetime import date
import errno
import functools
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, patient_hook, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3 import render_context
import beyin_v3_chat_trace as trace
import beyin_v3_continuity as continuity
import beyin_v3_hook as hook
from beyin_v3_jev import remote_allowed
from beyin_v3_notes import NoteConflict
from beyin_v3_passage import split_blocks
from beyin_v3_sync import SyncEngine, parse

NOTICE = '[Sohbet izi]'
CANARY = 'SYNTHETIC_CHAT_TEXT_MUST_NOT_ENTER_STATE'


def session_key(session):
    return hashlib.sha256(session.encode()).hexdigest()[:24]


class TraceCase(unittest.TestCase):
    trace = trace

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-chat-trace-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'Sentetik Beyin', self.root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.root / 'home'), CLAUDE_CODE_ENTRYPOINT='claude-desktop',
                                 CLAUDE_CODE_SESSION_ATTENDED='1')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.session = session_key('synthetic-chat')
        self.notes = self.vault / 'knowledge/conversations'

    def payload(self, turn, **extra):
        return dict({'session_id': 'synthetic-chat', 'event_id': str(turn), 'prompt': CANARY}, **extra)

    def hint(self, turn, **extra):
        return trace.hint(self.state, 'claude', self.payload(turn, **extra))

    def enable(self):
        trace.configure(self.state, True)

    def write(self, text='Zirkon planı: robot kamerasını sabit ray üzerinde dene.', session=None):
        return trace.write(self.vault, self.state, 'claude', session or self.session, text)

    def marker(self):
        return next((self.state / trace.SESSIONS).glob('*.json'))

    def transcript(self, name, rows, after=''):
        """A client's log: one JSON object a line, or the text as it is."""
        path = self.root / name
        path.write_text((rows if isinstance(rows, str) else ''.join(json.dumps(row) + '\n' for row in rows)) + after,
                        encoding='utf-8')
        return path

    def receipt(self, ident, harness, session):
        source = self.vault / 'notes/synthetic.md'
        source.parent.mkdir(exist_ok=True)
        source.write_text('Zirkon deneyi tamamlandı.', encoding='utf-8')
        SyncEngine(self.vault, self.state).receipt(ident, 'Öğrenilen: mekanik kontrol.', ['notes/synthetic.md'],
                                                   harness, session=session)


class HintTest(TraceCase):
    """When a prompt gets the soft hint, and what never reaches the state folder."""

    def test_default_and_explicit_off_do_not_write_any_counter_or_note(self):
        self.assertFalse(self.trace.settings(self.state)['enabled'])
        self.assertFalse(self.state.exists())
        for n in range(5):
            self.assertEqual(self.hint(n), '')
        self.assertFalse(self.state.exists())
        self.trace.configure(self.state, False)
        for n in range(5):
            self.assertEqual(self.hint(n), '')
        self.assertEqual([p.name for p in self.state.iterdir()], ['chat-trace.json'])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_43_human_prompts_nudge_only_at_2_10_18_without_persisting_prompt(self):
        self.enable()
        shown = [n for n in range(1, 44) if self.hint(n)]
        self.assertEqual(shown, [2, 10, 18])
        marker = self.marker().read_text()
        self.assertNotIn(CANARY, marker)
        self.assertNotIn('synthetic-chat', marker)
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_nudge_names_the_windows_launcher(self):
        self.enable()
        with patch.object(hook, '_local_cli', functools.partial(hook._local_cli, platform='nt', which=str)):
            self.hint(1)
            self.assertIn('py -3 beyin.py chat-trace write --harness claude', self.hint(2))

    def test_unattended_unknown_and_synthetic_origins_stay_silent(self):
        self.enable()
        for env in ({}, {'CLAUDE_CODE_ENTRYPOINT': 'sdk-cli'}, {'CLAUDE_CODE_ENTRYPOINT': 'cli'},
                    {'CLAUDE_CODE_ENTRYPOINT': 'claude-desktop', 'CLAUDE_CODE_SESSION_ATTENDED': 'false'}):
            with patch.dict(os.environ, env, clear=True):
                self.assertEqual([self.hint(n) for n in range(3)], ['', '', ''])
        for extra in ({'prompt': '<task-notification>done'}, {'prompt': '<agent-message from="worker">done'},
                      {'origin': {'kind': 'peer'}}, {'agent_id': 'synthetic-worker'}, {'prompt': ''}):
            self.assertEqual(self.hint(1, **extra), '')
        self.assertFalse((self.state / trace.SESSIONS).exists())

    def test_codex_reads_only_matching_first_metadata_record(self):
        self.enable()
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

    def test_codex_terminal_session_gets_the_hint_at_the_second_turn(self):
        self.enable()
        log = self.transcript('synthetic-rollout.jsonl', [{'type': 'session_meta', 'payload': {
            'id': 'synthetic-chat', 'originator': 'codex-tui', 'source': 'cli'}}])
        shown = [n for n in range(1, 6)
                 if trace.hint(self.state, 'codex', self.payload(n, transcript_path=str(log)))]
        self.assertEqual(shown, [2])

    def test_repeat_event_does_not_count_twice_and_turn_id_is_supported(self):
        self.enable()
        self.assertEqual(self.hint(1), '')
        self.assertEqual(self.hint(1), '')
        self.assertIn(NOTICE, self.hint(2))
        self.assertEqual(self.hint(2), '')
        self.assertEqual(self.hint('', turn_id='next-turn'), '')
        self.assertEqual(self.hint('', turn_id='next-turn'), '')
        self.assertEqual(json.loads(self.marker().read_text())['turns'], 3)

    def test_written_checkpoint_resets_gap_but_not_lifetime_notice_limit(self):
        self.enable()
        self.hint(1)
        self.assertIn(NOTICE, self.hint(2))
        self.assertEqual(self.write()['covered_turns'], 2)
        self.assertEqual(self.hint(3), '')
        self.assertIn(NOTICE, self.hint(4))
        self.write('Kobalt deneyi: ışık açısı otuz derece olarak denenecek.')
        self.assertEqual(self.hint(5), '')
        self.assertIn(NOTICE, self.hint(6))
        self.write('Lale malzemesi: yüzey örneği mat olarak karşılaştırılacak.')
        self.assertFalse(any(self.hint(n) for n in range(7, 25)))

    def test_real_receipt_closes_prior_counted_turns_for_same_session_only(self):
        self.enable()
        self.hint(1)
        self.receipt('another-result', 'claude', '0' * 24)
        self.assertIn(NOTICE, self.hint(2))
        self.receipt('synthetic-result', 'claude', self.session)
        self.assertEqual(self.hint(3), '')
        self.assertIn(NOTICE, self.hint(4))

    def test_busy_lock_skips_hint_instead_of_waiting_or_changing_the_counter(self):
        self.enable()
        self.hint(1)
        marker = self.marker()
        before = marker.read_bytes()
        with self.trace._lock(self.state):
            self.assertEqual(self.hint(2), '')
        self.assertEqual(marker.read_bytes(), before)
        self.assertIn(NOTICE, self.hint(2))

    def test_bad_settings_or_counter_fail_open_without_destroying_them(self):
        self.enable()
        config = self.state / 'chat-trace.json'
        config.write_text('{"schema":1,"enabled":"true"}', encoding='utf-8')
        self.assertFalse(self.trace.settings(self.state)['valid'])
        self.assertEqual(self.hint(1), '')
        self.enable()
        self.hint(1)
        marker = self.marker()
        marker.write_text('broken', encoding='utf-8')
        self.assertEqual(self.hint(2), '')
        self.assertEqual(marker.read_text(), 'broken')

    def test_symlinked_settings_or_marker_folder_cannot_write_outside_state(self):
        target = self.root / 'elsewhere'
        target.mkdir()
        self.enable()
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


class OptOutTest(TraceCase):
    """[kaydetme] keeps a conversation out: no hint, no explicit trace."""

    def test_an_opt_out_suppresses_this_session_and_its_explicit_trace_only(self):
        self.enable()
        for prompt in ('Bu konuşma [kaydetme]', 'Keep this chat out [NOSAVE]'):
            with self.subTest(prompt=prompt):
                self.hint(1, session_id=prompt, prompt=prompt)
                self.assertEqual({self.hint(n, session_id=prompt) for n in range(2, 25)}, {''})
                with self.assertRaisesRegex(ValueError, 'suppressed'):
                    self.write(session=session_key(prompt))
        self.assertEqual(self.hint(1), '')
        self.assertIn(NOTICE, self.hint(2))

    def test_explicit_opt_out_survives_silent_origin_and_origin_change(self):
        self.enable()
        for entry in ('cli', 'sdk-cli', ''):
            with self.subTest(entry=entry):
                raw = 'silent-' + entry
                with patch.dict(os.environ, {'CLAUDE_CODE_ENTRYPOINT': entry}):
                    self.assertEqual(self.hint(1, session_id=raw, prompt='Bu konuşma [kaydetme]'), '')
                with self.assertRaisesRegex(ValueError, 'suppressed'):
                    self.write(session=session_key(raw))
                self.assertEqual([self.hint(n, session_id=raw) for n in range(2, 5)], ['', '', ''])
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_agent_opt_out_text_cannot_suppress_human_session(self):
        self.enable()
        for extra in ({'origin': {'kind': 'peer'}}, {'origin': 'coordinator'},
                      {'agent_id': 'worker'}, {'agent_type': 'reviewer'},
                      {'no_memory': True}, {'prompt': '<task-notification>[kaydetme]'},
                      {'prompt': '<agent-message from="worker">[kaydetme]'}):
            self.assertEqual(self.hint('peer', **{'prompt': 'Alıntı: [kaydetme]', **extra}), '')
            self.assertFalse((self.state / trace.SESSIONS).exists())
        self.assertEqual(self.hint(1), '')
        self.assertIn(NOTICE, self.hint(2))
        self.assertEqual(self.write()['status'], 'written')

    def test_unreadable_receipt_marker_keeps_trace_silent_and_refuses_the_write(self):
        self.enable()
        folder = (self.state / 'receipt-reminders').resolve()
        folder.mkdir()
        lstat = os.lstat
        blocked = set()

        def unreadable_marker(path, *args, **kwargs):
            if isinstance(path, Path) and path.parent.resolve() / path.name in blocked:
                raise PermissionError('synthetic marker access denied')
            return lstat(path, *args, **kwargs)

        for suffix, error in (('.optout', 'suppressed'), ('.done', 'cannot be read'),
                              ('.kdone', 'cannot be read')):
            with self.subTest(suffix=suffix):
                raw = 'synthetic-unreadable' + suffix
                digest = hashlib.sha256(raw.encode()).hexdigest()
                marker = folder / (digest + suffix)
                marker.touch()
                blocked.add(marker)
                with patch.object(os, 'lstat', side_effect=unreadable_marker):
                    with self.subTest(operation='hint'):
                        self.assertEqual([self.hint(n, session_id=raw) for n in (1, 2)], ['', ''])
                    with self.subTest(operation='write'):
                        with self.assertRaisesRegex(ValueError, error):
                            self.write(session=digest[:24])
                self.assertFalse(self.notes.exists())
                if suffix != '.optout':
                    self.assertEqual(self.hint(3, session_id=raw), '')
                    self.assertIn(NOTICE, self.hint(4, session_id=raw))

        with patch.object(os, 'lstat', side_effect=unreadable_marker):
            self.assertEqual(self.hint(1), '')
            self.assertIn(NOTICE, self.hint(2))
            self.assertEqual(self.write()['status'], 'written')

    def test_an_unreadable_marker_folder_refuses_the_write_without_blaming_kaydetme(self):
        self.enable()
        folder = self.state.resolve() / 'receipt-reminders'
        folder.mkdir()
        scandir = os.scandir

        def unreadable_folder(path):
            if isinstance(path, (str, os.PathLike)) and Path(path).resolve() == folder:
                raise PermissionError('synthetic folder access denied')
            return scandir(path)

        with patch.object(os, 'scandir', side_effect=unreadable_folder):
            with self.assertRaisesRegex(ValueError, 'cannot be read'):
                self.write()
        self.assertFalse(self.notes.exists())

    def test_receipt_optout_follows_filesystem_case_matching(self):
        self.enable()
        folder = self.state / 'receipt-reminders'
        folder.mkdir()
        digest = hashlib.sha256(b'synthetic-chat').hexdigest()
        (folder / (digest.upper() + '.OPTOUT')).touch()
        if (folder / (digest + '.optout')).is_file():
            with self.assertRaisesRegex(ValueError, 'suppressed'):
                self.write()
            self.assertFalse(self.notes.exists())
        else:
            self.assertEqual(self.write()['status'], 'written')


class WriteTest(TraceCase):
    """The monthly note of short paragraphs."""

    def setUp(self):
        super().setUp()
        self.enable()

    def test_monthly_paragraphs_are_separate_searchable_sources_of_context(self):
        first = self.write()
        second = self.write('Kobalt deneyi için ışık açısı otuz derece seçildi.')
        self.assertEqual(first['source'], second['source'])
        metadata, body = parse((self.vault / first['source']).read_text(encoding='utf-8'))
        self.assertEqual(metadata['visibility'], 'internal')
        self.assertFalse(metadata['remote_allowed'])
        paragraphs = [body[a:b] for _, a, b in split_blocks(body) if 'planı:' in body[a:b] or 'Kobalt' in body[a:b]]
        self.assertEqual(len(paragraphs), 2)
        self.assertTrue(all(len(p) <= 450 for p in paragraphs))
        engine = SyncEngine(self.vault, self.state)
        result = engine.store.context_for('claude', 'zirkon robot kamerası', strict=True)
        self.assertEqual(len(result['records']), 1)
        self.assertIn('sabit ray', result['records'][0]['text'])
        # A monthly trace keeps its paragraphs separate even with spare room (#530):
        # neither the whole note nor its one section is a delivery extension.
        self.assertNotIn('Kobalt deneyi', result['records'][0]['text'])
        self.assertNotIn('Kobalt deneyi', result.sources[0]['text'])
        self.assertFalse(remote_allowed(result['records'][0]))
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

    def test_monthly_trace_never_hands_a_prompt_other_sessions_summaries(self):
        mine = 'Alfa projesi: zirkon robot kamerası sabit ray üzerinde denendi.'
        other = 'Beta projesi: kobalt sözleşmesi için sentetik fiyat 4200 konuşuldu.'
        self.write(mine)
        self.write(other, session_key('other'))
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        context = engine.store.context_for('claude', 'zirkon robot kamerası', strict=True, budget_chars=8000)
        self.assertEqual(len(context['records']), 1)
        self.assertTrue(context['records'][0]['chat_trace'])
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
        before = path.read_bytes()
        self.assertEqual(self.write()['status'], 'unchanged')
        for bad in ('', 'x' * 439, 'x' * 4097):
            with self.assertRaises(ValueError):
                trace.write(self.vault, self.state, 'claude', self.session, bad)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(self.write('x' * 438)['paragraph_chars'], 450)

    def test_crlf_note_is_not_duplicated_on_replay_or_normalized_on_append(self):
        path = self.vault / self.write()['source']
        before = path.read_bytes().replace(b'\n', b'\r\n')
        path.write_bytes(before)
        self.assertEqual(self.write()['status'], 'unchanged')
        self.assertEqual(path.read_bytes(), before)
        self.write('Kobalt deneyi için açıyı sabit tut.')
        self.assertTrue(path.read_bytes().startswith(before))
        self.assertNotIn(b'\n', path.read_bytes().replace(b'\r\n', b''))

    def test_write_waits_for_another_sessions_write_and_names_the_reason_when_it_cannot(self):
        held, release = threading.Event(), threading.Event()

        def other_session():
            with trace._lock(self.state):
                held.set()
                release.wait(30)

        thread = threading.Thread(target=other_session)
        thread.start()
        try:
            self.assertTrue(held.wait(30))
            with patch.object(trace, 'WRITER_WAIT', 0.2):
                with self.assertRaisesRegex(TimeoutError, 'another session is still writing'):
                    self.write()
            self.assertFalse((self.vault / 'knowledge').exists())
            timer = threading.Timer(0.3, release.set)
            timer.start()
            self.assertEqual(self.write()['status'], 'written')
            timer.join()
        finally:
            release.set()
            thread.join(30)

    @unittest.skipIf(os.name == 'nt', 'fcntl is the POSIX lock')
    def test_a_folder_without_locks_fails_at_once_with_its_own_reason(self):
        import fcntl
        broken = OSError(errno.ENOLCK, 'No locks available')
        with patch.object(fcntl, 'flock', side_effect=broken), patch.object(trace.time, 'sleep') as sleep:
            with self.assertRaisesRegex(OSError, 'No locks available'):
                self.write()
        sleep.assert_not_called()

    def test_existing_foreign_monthly_source_is_preserved(self):
        note = self.notes / (date.today().isoformat()[:7] + '.md')
        note.parent.mkdir(parents=True)
        note.write_text('Synthetic pre-existing monthly note.\n', encoding='utf-8')
        before = note.read_bytes()
        with self.assertRaisesRegex(ValueError, 'ownership/privacy'):
            self.write()
        self.assertEqual(note.read_bytes(), before)

    def test_a_write_that_is_not_confirmed_leaves_the_checkpoint_open(self):
        self.hint(1)
        before = self.marker().read_bytes()
        for status in ('conflict', 'error'):
            with patch.object(SyncEngine, 'note_edit', return_value={'status': status}):
                with self.assertRaisesRegex(NoteConflict, 'not confirmed'):
                    self.write()
            self.assertEqual(self.marker().read_bytes(), before)
        original = SyncEngine.note_edit
        replacement = 'Sentetik dış düzenleyici bu kaynağı değiştirdi.\n'
        changed = []

        def external_editor(engine, request):
            result = original(engine, request)  # real source and index transaction
            changed.append(engine.root / request['source'])
            changed[0].write_text(replacement, encoding='utf-8')
            return result

        with patch.object(SyncEngine, 'note_edit', external_editor):
            with self.assertRaisesRegex(NoteConflict, 'changed before acknowledgement'):
                self.write()
        self.assertEqual(self.marker().read_bytes(), before)
        self.assertEqual(changed[0].read_text(encoding='utf-8'), replacement)

    def test_antigravity_write_creates_and_replays_monthly_trace(self):
        def write():
            return trace.write(self.vault, self.state, 'antigravity', self.session, 'Zirkon planı: sabit ray denendi.')
        first = write()
        self.assertEqual((first['status'], first['remote_allowed']), ('written', False))
        self.assertEqual(write()['status'], 'unchanged')
        self.assertTrue((self.state / trace.SESSIONS / ('antigravity-' + self.session + '.json')).is_file())


def ag_steps(*kinds):
    """An Antigravity transcript: `user` is a prompt a person typed, `model` an answer."""
    rows = {'user': {'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': CANARY},
            'model': {'type': 'PLANNER_RESPONSE', 'source': 'MODEL'}}
    return [dict(rows[kind], step_index=index) for index, kind in enumerate(kinds)]


class AntigravityTest(TraceCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_human_turn_requires_explicit_user_transcript_metadata(self):
        valid = self.transcript('ag-human.jsonl', ag_steps('user'))
        base = {'session_id': 'synthetic-ag', 'prompt': CANARY, 'lastUserInput': CANARY,
                'initialNumSteps': 1, 'transcriptPath': str(valid)}
        short = {name: base[name] for name in ('session_id', 'prompt')}

        def human(payload, path=None, **changes):
            if path is not None:
                changes['transcriptPath'] = str(path)
            return trace.human_turn('antigravity', dict(payload, **changes))

        self.assertTrue(human(base))
        multi = self.transcript('ag-multi.jsonl', ag_steps('user', 'model', 'user'))
        self.assertTrue(human(base, multi, initialNumSteps=3))
        # Above 64 KiB only the head and a bounded tail are read; either may hold the person's step.
        big_head = self.transcript('ag-big-head.jsonl', ag_steps('user'), 'HUGE AND NOT JSON ' + 'x' * 70_000 + '\n')
        answer, prompt = ag_steps('model', 'user')
        big_tail = self.transcript('ag-big-tail.jsonl', [dict(answer, content='x' * 70_000), prompt])
        for path in (big_head, big_tail):
            self.assertTrue(human(short, path), path.name)

        # Missing, relative, UNC, non-.jsonl, non-canonical, and malformed transcript paths fail closed.
        non_jsonl = self.transcript('ag-human.json', ag_steps('user'))
        (self.root / 'sub').mkdir()
        for bad_path in (None, '', 'ag-human.jsonl', r'\\server\share\ag.jsonl', '//server/share/ag.jsonl',
                         str(non_jsonl), str(self.root / 'sub/..' / valid.name), str(self.root / 'missing.jsonl'),
                         str(valid) + '\0'):
            with self.subTest(bad_path=bad_path):
                self.assertFalse(human(base, transcriptPath=bad_path))

        # Subagent, programmatic or malformed transcripts fail closed.
        for label, content in (
                ('planner-only', ag_steps('model')), ('system-source', [dict(prompt, step_index=0, source='SYSTEM')]),
                ('missing-source', [{'step_index': 0, 'type': 'USER_INPUT'}]), ('malformed-json', 'not-json\n'),
                ('empty', '')):
            with self.subTest(transcript=label):
                self.assertFalse(human(base, self.transcript(f'ag-{label}.jsonl', content)))

        # A wakeup turn after an answer is no human turn, with and without lastUserInput.
        wakeup = self.transcript('ag-wakeup.jsonl', ag_steps('user', 'model'))
        for payload in (base, short):
            self.assertFalse(human(payload, wakeup, initialNumSteps=2))
        for change in ({'agent_id': 'worker'}, {'no_memory': True}, {'prompt': '<task-notification>done'}):
            self.assertFalse(human(base, **change), change)

        # A reparse point or symlink is rejected (a real symlink if supported, plus the stat guard).
        real_stat = valid.lstat()
        fake_reparse = type('FakeStat', (), {
            'st_mode': real_stat.st_mode, 'st_size': real_stat.st_size, 'st_reparse_tag': 0xA000000C,
            'st_file_attributes': getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)})()
        with patch.object(Path, 'lstat', return_value=fake_reparse):
            self.assertFalse(human(base))
        link = self.root / 'ag-link.jsonl'
        try:
            link.symlink_to(valid)
        except OSError:
            pass
        else:
            self.assertFalse(human(base, link))
        self.assertFalse((self.state / trace.SESSIONS).exists())

    def test_hint_dedupes_steps_resets_on_receipt_and_suppresses(self):
        raw_session = 'synthetic-ag-chat'
        session = session_key(raw_session)
        log = self.transcript('ag-session.jsonl', ag_steps('user', 'model', 'user', 'model', 'user', 'model', 'user'))

        def hint(steps, session_id=raw_session):
            return trace.hint(self.state, 'antigravity', {
                'session_id': session_id, 'prompt': CANARY, 'lastUserInput': CANARY, 'initialNumSteps': steps,
                'transcriptPath': str(log)})

        self.assertEqual([hint(1), hint(1)], ['', ''])
        marker = self.state / trace.SESSIONS / ('antigravity-' + session + '.json')
        self.assertEqual(json.loads(marker.read_text(encoding='utf-8'))['turns'], 1)
        nudge = hint(3)
        self.assertIn(NOTICE, nudge)
        self.assertIn('--harness antigravity --session ' + session, nudge)
        self.assertEqual(hint(3), '')
        saved = marker.read_text(encoding='utf-8')
        self.assertEqual(json.loads(saved)['turns'], 2)
        self.assertNotIn(CANARY, saved)
        self.assertNotIn(raw_session, saved)
        # A receipt of this session moves the next hint two turns on.
        self.receipt('ag-receipt-1', 'antigravity', session)
        self.assertEqual(hint(5), '')
        self.assertIn(NOTICE, hint(7))

        # [kaydetme] suppresses a session even without transcriptPath, and blocks its explicit write.
        quiet = {'session_id': 'ag-optout', 'prompt': 'Bunu [kaydetme]'}
        self.assertEqual(trace.hint(self.state, 'antigravity', quiet), '')
        self.assertEqual([hint(1, 'ag-optout'), hint(3, 'ag-optout')], ['', ''])
        with self.assertRaisesRegex(ValueError, 'suppressed'):
            trace.write(self.vault, self.state, 'antigravity', session_key('ag-optout'), 'Sentetik özet')


class InstalledTraceTest(TraceCase):
    def setUp(self):
        super().setUp()
        done = install_here(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def switch(self, enabled):
        (self.state / 'chat-trace.json').write_text(json.dumps({'schema': 1, 'enabled': enabled}), encoding='utf-8')

    def client(self, harness, payload, *options, start=run_here):
        script = patient_hook(self.root, self.vault / '.claude/scripts/beyin_v3_hook.py')
        done = start(script, ['--vault', self.vault, '--state', self.state, '--harness', harness, *options],
                     self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def prompt(self, turn, *options, start=run_here, **fields):
        return self.client('claude', {'hook_event_name': 'UserPromptSubmit', 'session_id': 'synthetic-chat',
                                      'event_id': str(turn), 'prompt': 'Sentetik zirkon planı konuşalım.', **fields},
                           *options, start=start)

    def cli(self, *args, code=0, start=beyin_here):
        """stdout and stderr of `chat-trace ...`."""
        done = start(self.vault, self.env, 'chat-trace', *args)
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return (done.stdout + done.stderr).decode('utf-8')

    def write_trace(self, *content, harness='claude', session=None, **options):
        return self.cli('write', '--harness', harness, '--session', session or self.session, *content, **options)

    def test_second_human_prompt_gets_soft_hint_and_a_peer_cannot_opt_out(self):
        def process(vault, env, *args):
            return run_python(vault / 'beyin.py', args, vault, env)
        baseline = self.prompt(0)
        self.switch(False)
        self.assertEqual(self.prompt(0), baseline)
        self.assertEqual(json.loads(self.cli('on', start=process))['enabled'], True)
        self.assertEqual(self.prompt(1, '--metadata-only'), {})
        self.assertFalse((self.state / trace.SESSIONS).exists())
        self.prompt('peer', origin={'kind': 'peer'}, prompt='Alıntı: [kaydetme]')
        self.assertNotIn(NOTICE, json.dumps(self.prompt(1)))
        output = self.prompt(2, start=run_python)
        self.assertIn(NOTICE, output.get('hookSpecificOutput', {}).get('additionalContext', ''))
        self.assertNotIn('decision', output)
        self.assertFalse(self.notes.exists())
        self.write_trace('--text', 'Sentetik insan oturumu özeti.', start=process)
        self.assertEqual(len(list(self.notes.glob('*.md'))), 1)
        self.cli('off')
        self.assertFalse(trace.settings(self.state)['enabled'])
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

    def test_a_utf8_bom_does_not_enter_the_note(self):
        # PowerShell 5.1 and Notepad save "UTF-8" files with a BOM.
        self.switch(True)
        summary = self.root / 'iz.txt'
        summary.write_text('Sentetik BOM özeti.', encoding='utf-8-sig')
        write = [self.vault / 'beyin.py', 'chat-trace', 'write', '--harness', 'claude', '--session', self.session,
                 '--file']
        for cwd in (self.vault, self.root):  # outside the vault the secret check reads the file first
            done = run_here(write[0], [*write[1:], summary], cwd, self.env)
            self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        done = subprocess.run([sys.executable, *map(str, write), '-'], input='\ufeffSentetik stdin özeti.'.encode(),
                              capture_output=True, env=self.env, cwd=self.vault, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        [note] = self.notes.glob('*.md')
        text = note.read_text(encoding='utf-8')
        for part in ('Sentetik BOM özeti.', 'Sentetik stdin özeti.'):
            self.assertEqual(text.count(part), 1)
        self.assertNotIn('\ufeff', text)

    def test_kaydetme_said_while_trace_was_off_still_holds_after_it_is_turned_on(self):
        self.prompt(1, prompt='Bu konuşmayı [kaydetme]')
        self.prompt(1, session_id='synthetic-quiet', prompt='Bunu da [kaydetme]')
        self.assertEqual(len(list((self.state / 'receipt-reminders').glob('*.optout'))), 2)
        self.switch(True)
        for turn in (2, 3, 10):
            self.assertNotIn(NOTICE, json.dumps(self.prompt(turn)))
        # The session that got prompts, and one whose summary is written without any further prompt.
        for raw in ('synthetic-chat', 'synthetic-quiet'):
            said = self.write_trace('--text', 'Bu oturum kaydedilmemeliydi.', session=session_key(raw), code=1)
            self.assertIn('suppressed', said)
        self.assertFalse(self.notes.exists())
        # Another session is untouched.
        self.prompt(1, session_id='synthetic-open')
        self.assertIn(NOTICE, json.dumps(self.prompt(2, session_id='synthetic-open')))

    def test_antigravity_cli_write_and_preinvocation_hint(self):
        conversation = 'synthetic-ag-installed'
        log = self.transcript('ag-installed.jsonl', ag_steps('user', 'model', 'user', 'model', 'user', 'model'))

        def event(name, start=run_here, **fields):
            return self.client('antigravity', {'hookEventName': name, 'conversationId': conversation,
                                               'cwd': str(self.vault), 'transcriptPath': str(log), **fields},
                               '--event', name, start=start)

        def turn(steps, said, **options):
            return event('PreInvocation', invocationNum=0, initialNumSteps=steps, lastUserInput=said, **options)

        self.cli('on')
        # The native opening supplies companion context; actual user turns start at PreInvocation.
        self.assertNotIn(NOTICE, json.dumps(event('SessionStart', lastUserInput='ilk soru')))
        self.assertNotIn(NOTICE, json.dumps(turn(1, 'ilk soru')))
        # The second actual user turn emits exactly one hint, even if the hook repeats the step.
        shown = turn(3, 'ikinci soru', start=run_python).get('injectSteps', [{}])[0].get('ephemeralMessage', '')
        self.assertIn(NOTICE, shown)
        self.assertIn('--harness antigravity --session ' + session_key(conversation), shown)
        self.assertNotIn(NOTICE, json.dumps(turn(3, 'ikinci soru')))
        self.assertNotIn(NOTICE, json.dumps(turn(5, 'ucuncu soru')))
        # A wakeup turn after an answer stays quiet.
        self.assertEqual(turn(6, 'ucuncu soru'), {})
        self.write_trace('--text', 'Antigravity CLI özeti.', harness='antigravity', session=session_key(conversation))
        self.assertEqual(len(list(self.notes.glob('*.md'))), 1)
        self.assertIn('Claude Code transcripts only', self.cli('backfill', '--harness', 'antigravity', code=1))


if __name__ == '__main__':
    unittest.main()
