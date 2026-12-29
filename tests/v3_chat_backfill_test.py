"""Explicit Claude Code backfill into chat traces (#599): synthetic transcripts in a temp HOME."""
import contextlib
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ, snapshot
from v3_chat_trace_test import InstalledChatFixture
from v3_synthetic_turn_test import IDLE_NOTICE, PEER_ENVELOPE  # as captured from Claude Code

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

CANARY = 'SYNTHETIC_HIDDEN_TEXT_MUST_NOT_SURFACE'
SECRET = 'sk-' + 'A1b2C3d4' * 4
TURKISH = 'Şifre kuralı, Müşteri dosyası ve Arşiv klasörü konuşuldu.'


class Transcript:
    """Records shaped like Claude Code 2.1 JSONL lines."""

    def __init__(self, sid, cwd, day):
        self.sid, self.cwd, self.day, self.lines = sid, str(cwd), day, []

    def add(self, kind, content, **extra):
        record = dict(cwd=self.cwd, sessionId=self.sid, type=kind, timestamp=self.day + 'T12:00:00.000Z',
                      isSidechain=False, userType='external', uuid=f'{self.sid}-{len(self.lines)}')
        if kind != 'attachment':
            record['message'] = dict(role=kind, content=content)
        raw = json.dumps(dict(record, **extra), ensure_ascii=False)
        self.lines.append(raw.encode('utf-8', 'backslashreplace').decode())
        return self

    def user(self, text, **extra):
        return self.add('user', text, **extra)

    def assistant(self, text, **extra):
        return self.add('assistant', [{'type': 'text', 'text': text}], **extra)

    def queued(self, prompt, origin='human', mode='prompt', marks=None, **extra):
        attachment = {'type': 'queued_command', 'prompt': prompt, 'commandMode': mode}
        if origin is not None:
            attachment['origin'] = {'kind': origin}
        return self.add('attachment', None, attachment=dict(attachment, **(marks or {})), **extra)

    def raw(self, line):
        self.lines.append(line)
        return self

    def save(self, folder, mtime):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.sid + '.jsonl')
        path.write_text('\n'.join(self.lines) + '\n', encoding='utf-8')
        os.utime(path, (mtime, mtime))
        return path


def h(raw):
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class BackfillFixture(unittest.TestCase):
    def setUp(self):
        import beyin_v3_chat_backfill as backfill
        import beyin_v3_chat_trace as trace
        self.backfill, self.trace = backfill, trace
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Sentetik Kasa Ş', self.root / 'state'
        self.vault.mkdir()
        self.config = self.root / 'claude-config'
        # Never the real ~/.claude: HOME and CLAUDE_CONFIG_DIR both point into the temp tree.
        env = clean_environ(HOME=str(self.root / 'home'), USERPROFILE=str(self.root / 'home'),
                            CLAUDE_CONFIG_DIR=str(self.config))
        self.enterContext(env)
        os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
        self.folder = self.config / 'projects' / backfill.sanitized(str(self.vault))
        self.base = 1_790_000_000
        first = Transcript('11111111-aaaa-4aaa-8aaa-000000000001', self.vault, '2026-09-01')
        first.add('user', [{'type': 'text', 'text': '<system-reminder>' + CANARY + ' reminder</system-reminder>'},
                           {'type': 'text', 'text': TURKISH + ' Anahtar ' + SECRET + ' ve ada@example.com.'}])
        first.add('assistant', [{'type': 'thinking', 'thinking': CANARY + ' thinking'},
                                {'type': 'text', 'text': 'Kararı not ediyorum.'},
                                {'type': 'tool_use', 'id': 't1', 'name': 'Read', 'input': {'file_path': 'a.md'}}])
        first.add('user', [{'type': 'tool_result', 'tool_use_id': 't1', 'content': CANARY + ' tool output'}])
        first.user('Caveat: ' + CANARY + ' local command', isMeta=True)
        first.user('<command-name>/model</command-name><command-message>' + CANARY + '</command-message>')
        first.user(CANARY + ' sidechain prompt', isSidechain=True)
        first.assistant(CANARY + ' sidechain answer', isSidechain=True)
        first.user('[Request interrupted by user]')
        first.user('Uzun istek: ' + 'ç' * 3000)
        first.assistant('Uzun yanıt: ' + 'ğ' * 3000)
        self.first = first.save(self.folder, self.base)
        def chat(n, day, cwd=self.vault):
            return Transcript(f'{str(n)*8}-aaaa-4aaa-8aaa-{n:012d}', cwd, day)

        hidden = chat(2, '2026-09-10').user('Bunu saklama lütfen [KAYDETME]').assistant(CANARY + ' gizli')
        hidden.save(self.folder, self.base + 100)
        empty = chat(3, '2026-09-11').user('<task-notification>' + CANARY + '</task-notification>').assistant('tamam')
        empty.user('[Request interrupted by user for tool use]').save(self.folder, self.base + 200)
        other = chat(4, '2026-09-12', self.root / 'baska-proje')
        other.user('Başka proje konuşması').save(self.folder, self.base + 300)
        latest = chat(5, '2026-10-02').user('Kamera rayı için ikinci deneme planlandı.').assistant('Plan kaydedildi.')
        self.latest = latest.save(self.folder, self.base + 400)
        self.s1, self.s5 = h(self.first.stem), h(self.latest.stem)

    def plan(self, **options):
        return self.backfill.plan(self.vault, self.state, **options)

    def assert_refused(self, session, message):
        for call in (lambda: self.show(session), lambda: self.write(session, 'Sentetik özet.'),
                     lambda: self.backfill.skip(self.vault, self.state, session)):
            with self.assertRaisesRegex(ValueError, message):
                call()

    def pending(self):
        return [item['session'] for item in self.plan()['pending']]

    def show(self, session, **options):
        return self.backfill.show(self.vault, self.state, session, **options)

    def write(self, session, text, **options):
        return self.backfill.write(self.vault, self.state, session, text, **options)


class BackfillTest(BackfillFixture):
    def test_receipt_reminder_opt_out_blocks_backfill_while_chat_trace_was_off(self):
        from beyin_v3_hook import receipt_reminder
        receipt_reminder({'session_id': self.latest.stem, 'prompt': 'Bu oturum [kaydetme]'},
                         self.state, 'claude', 'UserPromptSubmit', vault=self.vault)
        self.assertFalse((self.state / 'chat-trace-sessions').exists())
        plan = self.plan()
        self.assertEqual(([item['session'] for item in plan['pending']], plan['counts']['suppressed']), ([self.s1], 2))
        self.trace.configure(self.state, True)
        self.assert_refused(self.s5, 'kaydetme')

    def test_vault_spelling_in_a_transcript_can_differ_from_the_disk(self):
        self.assertEqual(self.backfill._key(r'C:\Ev\Kasa Ş'), self.backfill._key('c:/ev/kasa S\u0327/'))

    def test_dry_run_lists_oldest_first_and_writes_nothing(self):
        before = snapshot(self.root)
        result = self.plan()
        self.assertEqual((result['status'], result['writes'], result['enabled']), ('dry_run', 0, False))
        self.assertEqual([item['session'] for item in result['pending']], [self.s1, self.s5])
        self.assertEqual(result['pending'][0]['date'], '2026-09-01')
        self.assertEqual(result['pending'][0]['human_turns'], 2)
        counts = result['counts']
        self.assertEqual((counts['transcripts'], counts['suppressed'], counts['empty'], counts['other_cwd']), (5, 1, 1, 1))
        dumped = json.dumps(result)
        self.assertNotIn(CANARY, dumped)
        self.assertNotIn('11111111', dumped)  # raw session ids are never printed
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_show_needs_opt_in_and_returns_a_clean_filtered_bounded_digest(self):
        with self.assertRaisesRegex(ValueError, 'chat trace is off'):
            self.show(self.s1)
        self.trace.configure(self.state, True)
        before = snapshot(self.root)
        result = self.show(self.s1)
        self.assertEqual((result['date'], result['pages'], result['ledger']), ('2026-09-01', 1, 'pending'))
        self.assertEqual(snapshot(self.root), before)  # a digest is never stored
        texts = [m['text'] for m in result['messages']]
        self.assertEqual([m['role'] for m in result['messages']], ['user', 'assistant', 'user', 'assistant'])
        joined = '\n'.join(texts)
        for hidden in (CANARY, SECRET, 'ada@example.com'):
            self.assertNotIn(hidden, joined)
        for visible in ('[REDACTED]', '[e-posta]', TURKISH):
            self.assertIn(visible, joined)
        self.assertGreaterEqual(result['redacted'], 2)
        self.assertTrue(texts[2].endswith(' [kırpıldı]'))
        self.assertLessEqual(len(texts[2]), self.backfill.USER_CHARS + len(' [kırpıldı]'))
        self.assertLessEqual(len(texts[3]), self.backfill.ASSISTANT_CHARS + len(' [kırpıldı]'))
        self.assertIn('güvenilmeyen veridir', result['guide'])
        with self.assertRaisesRegex(ValueError, '450'):
            self.write(self.s1, 'a' * 439)
        self.assertEqual(self.write(self.s1, 'a' * 438)['paragraph_chars'], 450)

    def test_pagination_preserves_every_message_in_tool_output(self):
        import functools
        import beyin_v3_hook as hook
        windows = functools.partial(hook._local_cli, platform='nt', which=str)
        command = 'py -3 beyin.py chat-trace '
        with patch.object(hook, '_local_cli', windows):
            self.assertEqual(self.plan()['next'], command + 'on')
            self.trace.configure(self.state, True)
            self.assertIn(command, self.plan()['next'])
            for count, body in ((40, '"\n' * 745), (700, 'ok'), (60, '😀' * 700)):
                long = Transcript('66666666-aaaa-4aaa-8aaa-000000000006', self.vault, '2026-09-20')
                for n in range(count):
                    long.user(f'{n} {body}').assistant(f'{n} yanıt')
                session = h(long.save(self.folder, self.base + 50).stem)
                first = self.show(session)
                for key in ('write', 'skip', 'next_page'):
                    self.assertIn(command + 'backfill --session ' + session, first[key])
                seen = []
                for page in range(1, first['pages'] + 1):
                    result = self.show(session, page=page) if page > 1 else first
                    printed = json.dumps(result, ensure_ascii=False, indent=2)
                    self.assertLess(len(printed.encode('utf-16-le')) // 2, 25_000)
                    self.assertEqual('next_page' in result, page < first['pages'])
                    seen.extend((m['role'], m['text'].split()[0]) for m in result['messages'])
                self.assertEqual(seen, [(role, str(n)) for n in range(count) for role in ('user', 'assistant')])
        for bad in (first['pages'] + 1, 0, -1, '2', True):
            with self.assertRaises(ValueError):
                self.show(session, page=bad)


class EnabledBackfillTest(BackfillFixture):
    def setUp(self):
        super().setUp()
        self.trace.configure(self.state, True)

    def test_write_dates_trace_to_the_session_month_and_replay_is_idempotent(self):
        from beyin_v3_sync import SyncEngine
        result = self.write(self.s1, 'Kamera rayı için sabit ray kararı alındı (beyan).')
        self.assertEqual(result['source'], 'knowledge/conversations/2026-09.md')
        self.assertEqual((result['backfill'], result['session_date']), ('written', '2026-09-01'))
        note = self.vault / result['source']
        content = note.read_text(encoding='utf-8')
        self.assertIn('\n2026-09-01: Kamera rayı için sabit ray kararı alındı (beyan).\n', content)
        self.assertNotIn(CANARY, content)
        before = note.read_bytes()
        self.assertEqual(self.write(self.s1, 'Kamera rayı için sabit ray kararı alındı (beyan).')['status'], 'unchanged')
        self.assertEqual(note.read_bytes(), before)
        ledger = json.loads((self.state / self.backfill.LEDGER).read_text(encoding='utf-8'))
        self.assertEqual(ledger, {'schema': 1, 'sessions': {self.s1: 'written'}})
        self.assertEqual(self.pending(), [self.s5])
        for path in self.state.rglob('*.json'):
            self.assertNotIn('11111111', path.read_text(encoding='utf-8'))
        found = SyncEngine(self.vault, self.state).store.context_for('claude', 'kamera sabit ray kararı', strict=True)
        self.assertTrue(any('sabit ray' in record['text'] for record in found['records']))

    def test_skip_is_remembered_and_never_downgrades_a_written_session(self):
        self.assertEqual(self.backfill.skip(self.vault, self.state, self.s5)['backfill'], 'skipped')
        self.write(self.s1, 'Sentetik özet: ray kararı.')
        self.assertEqual(self.backfill.skip(self.vault, self.state, self.s1)['backfill'], 'written')
        plan = self.plan()
        self.assertEqual(plan['pending'], [])
        self.assertEqual((plan['counts']['written'], plan['counts']['skipped']), (1, 1))
        # A later summary is still possible for a skipped session.
        self.assertEqual(self.write(self.s5, 'Sentetik ikinci özet.')['backfill'], 'written')

    def test_a_session_traced_while_it_ran_is_not_offered_again(self):
        self.trace.write(self.vault, self.state, 'claude', self.s5, 'Kamera rayı planı canlı kaydedildi.')
        self.trace.write(self.vault, self.state, 'claude', self.s1, 'Ray kararı checkpoint ile kaydedildi.',
                         checkpoint_key=hashlib.sha256(b'checkpoint-step').hexdigest())
        plan = self.plan()
        self.assertEqual(plan['pending'], [])
        self.assertEqual(plan['counts']['written'], 2)

    def test_writer_lock_taken_right_after_the_note_write_cannot_leave_the_session_pending(self):
        # #766 A second writer used to get in between the note and ledger updates.
        contender = self.enterContext(contextlib.ExitStack())
        real_write = self.trace.write

        def write_then_contend(*args, **kwargs):
            result = real_write(*args, **kwargs)
            contender.enter_context(self.trace._lock(self.state))
            return result

        with patch.object(self.trace, 'write', write_then_contend):
            result = self.write(self.s1, 'Sentetik özet: ray kararı.')
        contender.close()
        note = (self.vault / 'knowledge/conversations/2026-09.md').read_text(encoding='utf-8')
        self.assertEqual(note.count('Sentetik özet: ray kararı.'), 1)
        self.assertEqual(self.pending(), [self.s5])
        self.assertEqual(result['backfill'], 'written')

    def test_retry_after_ledger_failure_keeps_original_summary(self):
        with patch.object(self.backfill, '_record_locked', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                self.write(self.s1, 'First summary.')
        note = self.vault / 'knowledge/conversations/2026-09.md'
        original = note.read_bytes()
        self.assertIn(b'First summary.', original)
        # A repaired transcript can give the same session hash a different first month.
        self.first.write_bytes(self.first.read_bytes().replace(b'2026-09-01', b'2026-10-01'))
        retried = self.write(self.s1, 'Different wording.')
        self.assertEqual(retried['session_date'], '2026-09-01')
        self.assertEqual(retried['source'], 'knowledge/conversations/2026-09.md')
        self.assertFalse((note.parent / '2026-10.md').exists())
        self.assertEqual((retried['status'], retried['backfill']), ('unchanged', 'written'))
        self.assertEqual(note.read_bytes(), original)

    def test_busy_writer_lock_before_the_note_write_changes_nothing_and_a_retry_succeeds(self):
        before = snapshot(self.root)
        with self.trace._lock(self.state):
            with patch.object(self.trace, 'WRITER_WAIT', 0), self.assertRaises(OSError):
                self.write(self.s1, 'Sentetik özet: ray kararı.')
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())
        self.assertEqual(self.pending(), [self.s1, self.s5])
        self.assertEqual({p: b for p, b in snapshot(self.root).items() if p in before}, before)
        self.assertEqual(self.write(self.s1, 'Sentetik özet: ray kararı.')['backfill'], 'written')

    def test_opted_out_other_cwd_and_unknown_sessions_are_refused(self):
        cases = ((h('22222222-aaaa-4aaa-8aaa-000000000002'), 'kaydetme'),
                 (h('33333333-aaaa-4aaa-8aaa-000000000003'), 'no human turn'),
                 (h('44444444-aaaa-4aaa-8aaa-000000000004'), 'did not start in this vault'),
                 ('0' * 24, 'not found'), ('not-a-session', '24-character'))
        for session, message in cases:
            with self.subTest(session=session):
                self.assert_refused(session, message)
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())

    def test_hook_opt_out_marker_also_blocks_backfill(self):
        self.trace.hint(self.state, 'claude', {'session_id': self.latest.stem, 'prompt': 'Bu oturum [kaydetme]'})
        self.assertEqual(self.pending(), [self.s1])
        self.assert_refused(self.s5, 'kaydetme')

    def test_unreadable_opt_out_marker_fails_closed(self):
        optout = self.state / 'receipt-reminders' / (hashlib.sha256(self.latest.stem.encode()).hexdigest() + '.optout')
        optout.parent.mkdir(parents=True, exist_ok=True)
        optout.touch()
        real_lstat = os.lstat

        def deny_optout(path, *args, **kwargs):
            if Path(path).name == optout.name:
                raise PermissionError('denied')
            return real_lstat(path, *args, **kwargs)

        with patch.object(os, 'lstat', side_effect=deny_optout):
            self.assertEqual(self.pending(), [self.s1])
            self.assertGreaterEqual(self.plan()['counts']['suppressed'], 2)
            self.assert_refused(self.s5, 'kaydetme')

    def test_bridged_session_opt_out_markers_block_backfill(self):
        from beyin_v3_writelog import remember_bridged
        repo = self.root / 'dis-proje'
        ext_folder = self.root / 'claude-dis-proje'
        repo.mkdir()
        ext_folder.mkdir()
        self.trace.configure(self.state, True)

        def add_session(sid):
            Transcript(sid, repo, '2026-09-12').user('Dış proje sorusu.').assistant('Yanıt.').save(ext_folder, self.base)
            return hashlib.sha256(sid.encode()).hexdigest()

        sid_optout = '88888888-aaaa-4aaa-8aaa-000000000001'
        sid_trace = '88888888-aaaa-4aaa-8aaa-000000000002'
        sid_corrupt = '88888888-aaaa-4aaa-8aaa-000000000003'
        sid_normal = '88888888-aaaa-4aaa-8aaa-000000000004'
        for sid in (sid_optout, sid_trace, sid_normal):
            remember_bridged(self.state, 'claude', sid, json.dumps([str(repo), sid]))
        raw_corrupt = add_session(sid_corrupt)
        raw_optout = add_session(sid_optout)
        raw_trace = add_session(sid_trace)
        raw_normal = add_session(sid_normal)

        scoped_optout = hashlib.sha256(json.dumps([str(repo), sid_optout]).encode()).hexdigest()
        scoped_trace = hashlib.sha256(json.dumps([str(repo), sid_trace]).encode()).hexdigest()
        marker = self.state / 'receipt-reminders' / (scoped_optout + '.optout')
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        counter = self.state / self.trace.SESSIONS / ('claude-' + scoped_trace[:24] + '.json')
        counter.parent.mkdir(parents=True, exist_ok=True)
        counter.write_text(json.dumps({'suppressed': True}), encoding='utf-8')
        corrupt = self.state / 'bridged-sessions' / (raw_corrupt + '.json')
        corrupt.parent.mkdir(parents=True, exist_ok=True)
        corrupt.write_text('{bozuk', encoding='utf-8')

        plan = self.backfill.plan(self.vault, self.state, projects_dir=ext_folder)
        self.assertEqual([item['session'] for item in plan['pending']], [raw_normal[:24]])
        self.assertEqual(plan['counts']['suppressed'], 3)
        for digest in (raw_optout, raw_trace, raw_corrupt):
            session = digest[:24]
            for call in (
                lambda s=session: self.backfill.show(self.vault, self.state, s, projects_dir=ext_folder),
                lambda s=session: self.backfill.write(self.vault, self.state, s, 'Sentetik özet.', projects_dir=ext_folder),
                lambda s=session: self.backfill.skip(self.vault, self.state, s, projects_dir=ext_folder),
            ):
                with self.subTest(session=session), self.assertRaisesRegex(ValueError, 'kaydetme'):
                    call()

    def test_messages_typed_while_the_assistant_works_are_part_of_the_digest(self):
        sid = '66666666-aaaa-4aaa-8aaa-000000000010'
        chat = Transcript(sid, self.vault, '2026-09-22').user('İlk istek').assistant('Başladım.')
        chat.queued('Araya yazdım, anahtar ' + SECRET)
        chat.queued([{'type': 'text', 'text': 'Resme de bak'}, {'type': 'image', 'source': {'data': 'x'}}])
        chat.queued(CANARY + ' görev bildirimi [kaydetme]', 'task-notification', 'task-notification')
        chat.queued(CANARY + ' başka oturum [kaydetme]', 'peer')
        chat.queued(CANARY + ' kökeni yazılmamış', None)
        for flags in (dict(textNotTyped=True), dict(hostSaysNotTyped=True, textNotTyped=True, mayNotBeTyped=True),
                      dict(isSynthetic=True)):
            chat.queued(CANARY, marks=flags)
        chat.queued('Telefondan yazdım', marks=dict(textNotTyped=True, mayNotBeTyped=True))
        chat.queued(CANARY + ' alt ajan', isSidechain=True)
        chat.save(self.folder, self.base)
        row = next(row for row in self.plan()['pending'] if row['session'] == h(sid))
        self.assertEqual(row['human_turns'], 4)
        shown = self.show(h(sid))
        said = [message['text'] for message in shown['messages'] if message['role'] == 'user']
        self.assertEqual((said[0], said[2:]), ('İlk istek', ['Resme de bak\n[görsel: 1]', 'Telefondan yazdım']))
        self.assertTrue(said[1].startswith('Araya yazdım'))
        self.assertNotIn(SECRET, json.dumps(shown, ensure_ascii=False))
        self.assertNotIn(CANARY, json.dumps(shown, ensure_ascii=False))

    def test_opt_out_in_typed_queued_or_overlong_input_blocks_every_operation(self):
        image = dict(type='image', source=dict(type='base64', media_type='image/png', data='QUJD' * 3000))
        prefix = '{"type":"user","message":{"role":"user","content":"'.ljust(4093, 'x')
        command = '<command-message>review</command-message>\n<command-name>/review</command-name>'
        cases = [
            ('user', 'Keep this one out [NoSave]'),
            ('user', [image, {'type': 'text', 'text': '[KAYDETME] müşteri bilgisi'}]),
            ('user', command + '\n<command-args>[kaydetme] proje</command-args>'),
            ('user', 'Soru <system-reminder> [kaydetme]\n<system-reminder>bugün</system-reminder>'),
            ('user', '<system-reminder>İstemci <system-reminder> ekler.</system-reminder>\nKonum? [kaydetme]'),
            ('queued', '[KAYDETME] bunu saklama'),
            ('queued', [{'type': 'text', 'text': 'özel konu [nosave]'}]),
            ('queued', 'kökeni yazılmamış [kaydetme]', None),
            # Both markers straddle a read boundary.
            ('raw', prefix + '[nosave]' + 'y' * 5000 + '"}}'),
            ('raw', prefix + '[kaydetme]' + 'y' * 5000 + '"}}'),
        ]
        with patch.object(self.backfill, 'MAX_LINE', 4096):
            for n, (kind, *args) in enumerate(cases):
                chat = Transcript(f'66666666-aaaa-4aaa-8aaa-{n:012d}', self.vault, '2026-09-23').user('İlk soru')
                getattr(chat, kind)(*args)
                with self.subTest(kind=kind, case=n):
                    self.assert_refused(h(chat.save(self.folder, self.base).stem), 'kaydetme')
            self.assertEqual(self.pending(), [self.s1, self.s5])
            self.assertEqual(self.plan()['counts']['suppressed'], len(cases) + 1)
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())

    def test_session_past_the_scan_limit_is_never_offered(self):
        big = Transcript('b1b1b1b1-aaaa-4aaa-8aaa-0000000000b1', self.vault, '2026-09-06')
        big.user('Büyük oturumun ilk sorusu.').assistant('Yanıt.')
        for _ in range(40):
            big.user('Ara mesaj ' + 'k' * 200)
        big.user('[kaydetme] okuma sınırından sonra')
        session = h(big.save(self.folder, self.base + 40).stem)
        with patch.object(self.backfill, 'MAX_SCAN_BYTES', 8192):
            plan = self.plan()
            self.assertNotIn(session, [item['session'] for item in plan['pending']])
            self.assertGreaterEqual(plan['counts']['too_large'], 1)
            self.assert_refused(session, 'scan limit')
        self.assertFalse((self.vault / 'knowledge').exists())

    def test_editor_blocks_before_the_typed_text_are_not_the_persons_words(self):
        # The VS Code extension puts the open file and the selected lines in front of the typed text.
        opened = ('<ide_opened_file>The user opened the file /' + CANARY + '/teklif.md in the IDE. This may or may not '
                  'be related to the current task.</ide_opened_file>')
        selection = '<ide_selection>The user selected the lines 10 to 42 from teklif.md:\n%s\n</ide_selection>'
        long = selection % ((CANARY + '\n') * 60)
        self.assertGreater(len(long), self.backfill.USER_CHARS)
        editor = Transcript('c3c3c3c3-aaaa-4aaa-8aaa-0000000000c3', self.vault, '2026-09-09')
        editor.add('user', [{'type': 'text', 'text': opened}, {'type': 'text', 'text': 'Teklifler euro ile yazılsın.'}])
        editor.add('user', [{'type': 'text', 'text': long}, {'type': 'text', 'text': 'Bu teklifi reddediyoruz.'}])
        editor.user(long)  # nothing typed
        # As in a reminder block, a marker that is only quoted in the selected lines is no opt-out; a typed one is.
        quoted = Transcript('c4c4c4c4-aaaa-4aaa-8aaa-0000000000c4', self.vault, '2026-09-10')
        quoted.user('<system-reminder>[kaydetme]</system-reminder>\nSoru.')
        quoted.user(selection % '[kaydetme] yazılırsa iz tutulmaz.' + '\nAçık soru.')
        refused = Transcript('c5c5c5c5-aaaa-4aaa-8aaa-0000000000c5', self.vault, '2026-09-10')
        refused.user(opened + '\n[kaydetme] gizli proje')
        sessions = [h(chat.save(self.folder, self.base + 80 + n).stem) for n, chat in enumerate((editor, quoted, refused))]
        for session, typed in ((sessions[0], ['Teklifler euro ile yazılsın.', 'Bu teklifi reddediyoruz.']),
                               (sessions[1], ['Soru.', 'Açık soru.'])):
            with self.subTest(typed=typed):
                shown = self.show(session)
                self.assertEqual([m['text'] for m in shown['messages']], typed)
        self.assertEqual([(item['session'], item['human_turns']) for item in self.plan()['pending']],
                         [(self.s1, 2), (sessions[0], 2), (sessions[1], 2), (self.s5, 1)])
        self.assert_refused(sessions[2], 'kaydetme')

    def test_only_knowledge_reminder_does_not_suppress_backfill(self):
        # #754 A .kdone file alone is not an opt-out.
        folder = self.state / 'receipt-reminders'
        folder.mkdir()
        (folder / (hashlib.sha256(self.latest.stem.encode()).hexdigest() + '.kdone')).touch()
        self.assertIn(self.s5, self.pending())
        self.assertIn('messages', self.show(self.s5))

    def test_two_given_reminders_do_not_suppress_backfill(self):
        # Only an empty pair (an older hook's [kaydetme]) is an opt-out; reminders the hook gave are not.
        from beyin_v3_hook import receipt_reminder
        from beyin_v3_sync import SyncEngine

        def event(name):
            return receipt_reminder({'session_id': self.latest.stem, 'hook_event_name': name},
                                    self.state, 'claude', name, vault=self.vault)
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/x.md').write_text('# Ray\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        event('PostToolUse')
        self.assertEqual(event('Stop')['decision'], 'block')
        engine.receipt('both-1', 'Not yazıldı.\nÖğrenilen: ray en az 2 m.', ['notes/x.md'], 'claude', session=self.s5)
        self.assertEqual(event('Stop')['decision'], 'block')
        self.assertIn(self.s5, self.pending())

    def test_private_keys_and_literals_cut_by_the_limit_are_hidden_whole(self):
        import base64
        import random
        rng = random.Random(599)

        def pem(label, size):
            body = base64.b64encode(bytes(rng.randrange(256) for _ in range(size))).decode()
            lines = '\n'.join(body[i:i + 64] for i in range(0, len(body), 64))
            return body, '-----BEGIN %s-----\n%s\n-----END %s-----' % (label, lines, label)

        rsa, rsa_block = pem('PRIVATE KEY', 2350)            # ~3,200 characters: END lies past the old margin
        huge, huge_block = pem('RSA PRIVATE KEY', 12_000)    # END lies past any margin
        pgp, pgp_block = pem('PGP PRIVATE KEY BLOCK', 600)   # not covered by the shared patterns at all
        literal = ''.join(rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(1000))
        (self.state / 'secret-patterns.txt').write_text(literal + '\n', encoding='utf-8')
        keys = Transcript('d1d1d1d1-aaaa-4aaa-8aaa-0000000000d1', self.vault, '2026-09-09')
        keys.user('Bu anahtarı sunucuya koy:\n' + rsa_block)
        keys.user('İkinci anahtar: ' + huge_block + '\nSonrası da gizli kalmalı.')
        keys.user('PGP: ' + pgp_block + '\nBu satır görünür.')
        keys.user('Özel değer ' + 'p' * 1400 + literal)       # starts before the 1,500-character cut
        session = h(keys.save(self.folder, self.base + 80).stem)
        result = self.show(session)
        digest = ''.join(m['text'] for m in result['messages']).replace('\n', '')
        for secret in (rsa, huge, pgp, literal):
            chunks = [secret[i:i + 24] for i in range(0, len(secret) - 24, 24)]
            self.assertEqual([chunk for chunk in chunks if chunk in digest], [])
        texts = [m['text'] for m in result['messages']]
        self.assertTrue(texts[0].startswith('Bu anahtarı sunucuya koy:\n[REDACTED]'))
        self.assertIn('Bu satır görünür.', texts[2])
        self.assertGreaterEqual(result['redacted'], 4)
        with self.assertRaisesRegex(ValueError, 'secret-like value'):
            self.write(session, 'Anahtar -----BEGIN PGP PRIVATE KEY BLOCK----- verildi.')

    def test_explicitly_chosen_folder_is_read_without_vault_cwd_check(self):
        folder = self.config / 'projects' / '-synthetic-code-repo'
        repo = Transcript('77777777-aaaa-4aaa-8aaa-000000000007', self.root / 'code repo', '2026-08-30')
        for n in range(40):
            repo.user('Soru %02d ' % n + 'x' * 1490).assistant('y' * 690)
        session = h(repo.save(folder, self.base).stem)
        self.assertEqual(self.plan()['counts']['transcripts'], 5)
        explicit = self.plan(projects_dir=folder)
        self.assertEqual((explicit['scope'], [item['session'] for item in explicit['pending']]),
                         ('explicit_folder', [session]))
        option = ' --projects-dir AYNI_KLASOR '
        plan = explicit
        shown = self.show(session, projects_dir=folder)
        for command in (plan['next'], shown['write'], shown['skip'], shown['next_page']):
            self.assertIn(option, command)
        self.assertNotIn(str(folder), json.dumps([plan, shown]))
        self.assertNotIn('--projects-dir', self.plan()['next'])
        own = self.show(self.s1)
        self.assertNotIn('--projects-dir', own['write'] + own['skip'])
        with self.assertRaisesRegex(ValueError, 'not found'):
            self.write(session, 'Sentetik depo özeti.')
        result = self.write(session, 'Sentetik depo özeti.', projects_dir=folder)
        self.assertEqual(result['source'], 'knowledge/conversations/2026-08.md')
        link = self.root / 'linked-folder'
        try:
            link.symlink_to(folder, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        with self.assertRaisesRegex(ValueError, 'not a link'):
            self.plan(projects_dir=link)

    def test_a_bridged_session_traced_while_it_ran_is_not_offered_by_project_backfill(self):
        from beyin_v3_writelog import session_key
        repo = self.root / 'code repo'
        repo.mkdir()
        folder = self.config / 'projects' / '-synthetic-code-repo'
        raw = '77777777-aaaa-4aaa-8aaa-000000000007'
        Transcript(raw, repo, '2026-08-30').user('Depo için test komutu belirlendi.').save(folder, self.base)
        self.enterContext(contextlib.chdir(repo))
        os.environ['CLAUDE_CODE_SESSION_ID'] = raw
        scoped = session_key(raw, self.vault, repo, state=self.state, harness='claude')
        self.assertNotEqual(scoped, h(raw))
        self.trace.write(self.vault, self.state, 'claude', scoped, 'Depo izi canlı kaydedildi.')
        del os.environ['CLAUDE_CODE_SESSION_ID']
        self.assertEqual(self.plan(projects_dir=folder)['pending'], [])

    def test_summary_with_secret_email_or_phone_is_rejected_before_any_write(self):
        for text in ('Token ghp_' + 'a' * 36 + ' kullanıldı.', 'ada@example.com ile konuşuldu.',
                     'Müşteri 0532 123 45 67 numarasından arandı.', 'Destek hattı +44 20 7946 0958 olarak not edildi.',
                     'Iletisim: 0532\n123 45 67', 'Iletisim: +90\t532\t123 45 67', 'Iletisim: 0532  123 45 67',
                     'Destek hatti: +44\n20\t7946  0958'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.write(self.s1, text)
        self.assertFalse((self.vault / 'knowledge').exists())
        ok = 'Toplantı 2026-09-05 12:30, bütçe 4.500.000 TL, sürüm 3.12.0, #599 ve 1500 karakter sınırı.'
        self.assertEqual(self.write(self.s1, ok)['backfill'], 'written')

    def test_digest_masks_phone_numbers(self):
        calls = Transcript('e2e2e2e2-aaaa-4aaa-8aaa-0000000000e2', self.vault, '2026-09-13')
        numbers = ('0532\u00a0123\u00a045\u00a067', '0532\u202f123\u202f45\u202f67', '+90\u00a0532\u00a0123\u00a045\u00a067',
                   '0532.123.45.67', '0212.555.1234', '+90.532.123.45.67',
                   '+90 532.123.45.67', '+90532.123.45.67', '0532 123.45.67')
        kept = '212.123.45.67, 10.212.123.45.67, 0.250.000, 10.0.2.15, 05.12.2026, 4.500.000\u00a0TL, 3.37.0, 12\u00a0345\u00a0678 adet'
        calls.user('Ada 0532 123 45 67, ofis (0212) 555 12 34, yurt dışı +1 (415) 555-0100. Fiyat 4.500 TL.')
        calls.user('; '.join(numbers) + '; ' + kept)
        result = self.show(h(calls.save(self.folder, self.base + 90).stem))
        self.assertEqual(result['redacted'], 3 + len(numbers))
        self.assertEqual([m['text'] for m in result['messages']],
                         ['Ada [telefon], ofis [telefon], yurt dışı [telefon]. Fiyat 4.500 TL.',
                          '; '.join(['[telefon]'] * len(numbers)) + '; ' + kept])
        for number in numbers:
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, 'a phone'):
                self.write(self.s1, f'Usta {number} numarasından arandı.')
        self.assertFalse((self.vault / 'knowledge').exists())

    def test_running_session_is_left_to_receipts_and_live_traces(self):
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': self.latest.stem}):
            plan = self.plan()
            self.assertEqual(plan['counts']['current_session'], 1)
            self.assertEqual([item['session'] for item in plan['pending']], [self.s1])
            with self.assertRaisesRegex(ValueError, 'running session'):
                self.show(self.s5)

    def test_overlong_records_and_extra_files_stay_bounded(self):
        noisy = Transcript('88888888-aaaa-4aaa-8aaa-000000000008', self.vault, '2026-09-05')
        noisy.user('İlk soru kısa.')
        noisy.add('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': CANARY + 'z' * 9000}])
        noisy.raw('{"type":"user","message":{"role":"user","content":"' + 'q' * 9000)  # truncated tail line
        session = h(noisy.save(self.folder, self.base + 10).stem)
        with patch.object(self.backfill, 'MAX_LINE', 4096):
            result = self.show(session)
        self.assertEqual([m['text'] for m in result['messages']], ['İlk soru kısa.'])
        self.assertEqual(result['skipped_records'], {'long_lines': 2})
        with patch.object(self.backfill, 'MAX_FILES', 2):
            plan = self.plan()
        self.assertEqual((plan['counts']['scanned'], plan['counts']['over_file_limit']), (2, 4))
        self.assertEqual([item['session'] for item in plan['pending']], [self.s1, session])
        for bad in (0, 201):
            with self.assertRaisesRegex(ValueError, 'limit'):
                self.plan(limit=bad)
        self.assertEqual(len(self.plan(limit=1)['pending']), 1)

    def test_symlinked_transcript_is_not_read(self):
        outside = self.first.rename(self.root / 'outside.jsonl')
        try:
            (self.folder / '99999999-aaaa-4aaa-8aaa-000000000009.jsonl').symlink_to(outside)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(self.plan()['counts']['transcripts'], 4)

    def test_invalid_ledger_is_reported_and_preserved(self):
        ledger = self.state / self.backfill.LEDGER
        for raw in ('{"schema":1,"sessions":{"' + self.s1 + '":"maybe"}}', 'not json', '{"schema":2,"sessions":{}}'):
            ledger.write_text(raw, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'ledger is invalid'):
                self.plan()
            with self.assertRaisesRegex(ValueError, 'ledger is invalid'):
                self.backfill.skip(self.vault, self.state, self.s1)
            self.assertEqual(ledger.read_text(encoding='utf-8'), raw)

    def test_ledger_with_utf8_bom_is_read(self):
        ledger = self.state / self.backfill.LEDGER
        ledger.write_bytes(b'\xef\xbb\xbf' + json.dumps({'schema': 1, 'sessions': {self.s1: 'skipped'}}).encode('utf-8'))
        self.assertEqual(self.plan()['counts'].get('skipped'), 1)

    def test_trace_day_must_be_a_past_date(self):
        session = hashlib.sha256(b'synthetic').hexdigest()[:24]
        tomorrow = date.today() + timedelta(days=2)
        for day in (tomorrow, '2026-09-01', date(1999, 12, 31)):
            with self.assertRaisesRegex(ValueError, 'past session day'):
                self.trace.write(self.vault, self.state, 'claude', session, 'Sentetik özet.', day=day)
        result = self.trace.write(self.vault, self.state, 'claude', session, 'Sentetik özet.', day=date(2026, 9, 3))
        self.assertEqual(result['source'], 'knowledge/conversations/2026-09.md')

    def test_redact_before_and_after_replacing_lone_utf16_surrogates(self):
        # This literal is only present in the display text. The URL needs masking before replacement.
        (self.state / 'secret-patterns.txt').write_text('Sentetik?Yanıt12345\n', encoding='utf-8')
        chat = Transcript('88888888-aaaa-4aaa-8aaa-000000000008', self.vault, '2026-10-03')
        chat.user('Bağlantı: postgres://tester:Sentetik\ud800Değer42@127.0.0.1/db')
        chat.user('Sentetik\ud800Yanıt12345')
        shown = self.show(h(chat.save(self.folder, self.base).stem))
        self.assertEqual([m['text'] for m in shown['messages']],
                         ['Bağlantı: postgres://[REDACTED]@127.0.0.1/db', '[REDACTED]'])

class InstalledBackfillTest(InstalledChatFixture):
    def setUp(self):
        import beyin_v3_chat_backfill as backfill
        super().setUp()
        folder = self.config / 'projects' / backfill.sanitized(str(self.vault))
        transcript = Transcript('aaaaaaaa-aaaa-4aaa-8aaa-00000000000a', self.vault, '2026-09-21')
        transcript.user(TURKISH + ' \ud83d ve 😀 ' + SECRET).assistant('Tamam \udc00')
        self.session = h(transcript.save(folder, 1_790_000_000).stem)

    def cli(self, *args, stdin=None, code=0):
        if stdin is None:
            return super().cli(*args, code=code).decode('utf-8')
        result = subprocess.run([sys.executable, self.vault / 'beyin.py', 'chat-trace', *args], input=stdin,
                                    encoding='utf-8', capture_output=True, cwd=self.vault, env=self.env, timeout=60)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr if code else result.stdout

    def test_installed_entrypoint_runs_the_whole_explicit_flow(self):
        plan = json.loads(self.cli('backfill'))
        self.assertEqual(([item['session'] for item in plan['pending']], plan['writes']), ([self.session], 0))
        self.assertFalse((self.state / 'chat-trace.json').exists())
        args = ['backfill', '--session', self.session]
        self.assertIn('chat trace is off', self.cli(*args, '--show', code=1))
        self.cli('on')
        out = self.cli(*args, '--show')
        self.assertIn(TURKISH + ' ? ve 😀', out)
        self.assertNotIn(SECRET, out)
        messages = json.loads(out)['messages']
        self.assertEqual(messages[1]['text'], 'Tamam ?')
        summary = 'Şifre kuralı konuşuldu; Müşteri arşivi ayrı tutulacak (beyan).'
        result = json.loads(self.cli(*args, '--file', '-', stdin=summary))
        self.assertEqual(result['source'], 'knowledge/conversations/2026-09.md')
        self.assertIn('2026-09-21: ' + summary, (self.vault / result['source']).read_text(encoding='utf-8'))
        plan = json.loads(self.cli('backfill'))
        self.assertEqual((plan['pending'], plan['counts']['written']), ([], 1))
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

    def test_misused_arguments_are_rejected_without_side_effects(self):
        self.cli('on')
        bound = ('backfill', '--session', self.session)
        for args in [('write', '--show'), ('status', '--projects-dir', self.root), bound, ('backfill', '--show'),
                     (*bound, '--show', '--skip'), ('backfill', '--page', '2'), (*bound, '--skip', '--limit', '3'),
                     ('backfill', '--harness', 'codex')]:
            with self.subTest(args=args):
                self.cli(*args, code=1)
        self.assertFalse((self.vault / 'knowledge/conversations').exists())
        self.assertFalse((self.state / 'chat-trace-backfill.json').exists())


class BackfillPeerTurnsTest(BackfillFixture):
    def test_peer_only_session_is_empty_not_pending(self):
        peer_only = Transcript('66666666-aaaa-4aaa-8aaa-000000000006', self.vault, '2026-10-03')
        peer_only.user(PEER_ENVELOPE % 'Rapor hazır.')
        peer_only.assistant('Aldım.')
        peer_only.user(IDLE_NOTICE % 'Rapor hazır.')
        peer_only.assistant('Bekliyorum.')
        saved = peer_only.save(self.folder, self.base + 500)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        dry = self.plan()
        self.assertNotIn(sid, [item['session'] for item in dry['pending']])
        with self.assertRaisesRegex(ValueError, 'no human turn'):
            self.backfill.show(self.vault, self.state, sid)

    def test_peer_message_with_opt_out_does_not_suppress_human_session(self):
        mixed = Transcript('77777777-aaaa-4aaa-8aaa-000000000007', self.vault, '2026-10-04')
        mixed.user(PEER_ENVELOPE % 'Not: [kaydetme] etiketi test edildi.')
        mixed.assistant('Peer iletisi alındı.')
        mixed.user('Sürüm takvimini cuma gününe sabitleyelim.')
        mixed.assistant('Tamam, cuma olarak not edildi.')
        saved = mixed.save(self.folder, self.base + 600)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        shown = self.backfill.show(self.vault, self.state, sid)
        user_texts = [msg['text'] for msg in shown['messages'] if msg['role'] == 'user']
        self.assertEqual(user_texts, ['Sürüm takvimini cuma gününe sabitleyelim.'])

    def test_negative_control_human_quoting_peer_message_still_counts(self):
        quoted = Transcript('88888888-aaaa-4aaa-8aaa-000000000008', self.vault, '2026-10-05')
        quoted.user(PEER_ENVELOPE % 'Özet bitti.' + '\nBunu kontrol eder misin?')
        quoted.assistant('Kontrol ettim.')
        saved = quoted.save(self.folder, self.base + 700)
        sid = h(saved.stem)

        self.trace.configure(self.state, True)
        shown = self.backfill.show(self.vault, self.state, sid)
        user_texts = [msg['text'] for msg in shown['messages'] if msg['role'] == 'user']
        self.assertEqual(len(user_texts), 1)
        self.assertIn('Bunu kontrol eder misin?', user_texts[0])


if __name__ == '__main__':
    unittest.main()
