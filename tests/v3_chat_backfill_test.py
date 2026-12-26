"""Explicit Claude Code backfill into chat traces (#599): synthetic transcripts in a temp HOME."""
import collections
import contextlib
from datetime import date, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, isolated_env, run_installer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

CANARY = 'SYNTHETIC_HIDDEN_TEXT_MUST_NOT_SURFACE'
SECRET = 'sk-' + 'A1b2C3d4' * 4
TURKISH = 'Şifre kuralı, Müşteri dosyası ve Arşiv klasörü konuşuldu.'


def stamp(day):
    return day + 'T12:00:00.000Z'  # midday UTC keeps the local day stable in every timezone


class Transcript:
    """Records shaped like Claude Code 2.1 JSONL lines."""

    def __init__(self, sid, cwd, day):
        self.sid, self.cwd, self.day, self.lines = sid, str(cwd), day, []

    def add(self, kind, content, **extra):
        record = {'parentUuid': None, 'isSidechain': False, 'userType': 'external', 'cwd': self.cwd,
                  'sessionId': self.sid, 'version': '2.1.287', 'type': kind,
                  'uuid': '%s-%d' % (self.sid, len(self.lines)), 'timestamp': stamp(self.day)}
        if kind == 'user':
            record['message'] = {'role': 'user', 'content': content}
        else:
            record['message'] = {'id': 'msg', 'type': 'message', 'role': 'assistant',
                                 'model': 'claude-synthetic', 'content': content}
        record.update(extra)
        self.lines.append(json.dumps(record, ensure_ascii=False))
        return self

    def user(self, text, **extra):
        return self.add('user', text, **extra)

    def assistant(self, text, **extra):
        return self.add('assistant', [{'type': 'text', 'text': text}], **extra)

    def queued(self, prompt, origin='human', mode='prompt', **extra):
        """A message that arrived while the assistant was working."""
        attachment = {'type': 'queued_command', 'prompt': prompt, 'commandMode': mode}
        if origin is not None:
            attachment['origin'] = {'kind': origin}
        self.add('attachment', None)
        record = json.loads(self.lines.pop())
        del record['message']
        record.update({'attachment': attachment}, **extra)
        self.lines.append(json.dumps(record, ensure_ascii=False))
        return self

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


class BackfillTest(unittest.TestCase):
    def setUp(self):
        import beyin_v3_chat_backfill as backfill
        import beyin_v3_chat_trace as trace
        self.backfill, self.trace = backfill, trace
        self.tmp = ScratchDirectory(prefix='v3-chat-backfill-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state = self.root / 'Sentetik Kasa Ş', self.root / 'state'
        self.vault.mkdir()
        self.config = self.root / 'claude-config'
        # Never the real ~/.claude: HOME and CLAUDE_CONFIG_DIR both point into the temp tree.
        env = clean_environ(HOME=str(self.root / 'home'), USERPROFILE=str(self.root / 'home'),
                            CLAUDE_CONFIG_DIR=str(self.config))
        env.start()
        self.addCleanup(env.stop)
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
        suppressed = Transcript('22222222-aaaa-4aaa-8aaa-000000000002', self.vault, '2026-09-10')
        suppressed.user('Bunu saklama lütfen [KAYDETME]').assistant(CANARY + ' gizli')
        suppressed.save(self.folder, self.base + 100)
        empty = Transcript('33333333-aaaa-4aaa-8aaa-000000000003', self.vault, '2026-09-11')
        empty.user('<task-notification>' + CANARY + '</task-notification>').assistant('tamam')
        empty.user('[Request interrupted by user for tool use]')
        empty.save(self.folder, self.base + 200)
        other = Transcript('44444444-aaaa-4aaa-8aaa-000000000004', self.root / 'baska-proje', '2026-09-12')
        other.user('Başka proje konuşması').save(self.folder, self.base + 300)
        latest = Transcript('55555555-aaaa-4aaa-8aaa-000000000005', self.vault, '2026-10-02')
        latest.user('Kamera rayı için ikinci deneme planlandı.').assistant('Plan kaydedildi.')
        self.latest = latest.save(self.folder, self.base + 400)
        self.s1, self.s5 = h(self.first.stem), h(self.latest.stem)

    def enable(self):
        self.trace.configure(self.state, True)

    def plan(self, **options):
        return self.backfill.plan(self.vault, self.state, **options)

    def snapshot(self):
        return {p: p.read_bytes() for p in sorted(self.root.rglob('*')) if p.is_file()}

    def test_dry_run_lists_oldest_first_and_writes_nothing(self):
        before = self.snapshot()
        result = self.plan()
        self.assertEqual(result['status'], 'dry_run')
        self.assertEqual(result['writes'], 0)
        self.assertFalse(result['enabled'])
        self.assertEqual([item['session'] for item in result['pending']], [self.s1, self.s5])
        self.assertEqual(result['pending'][0]['date'], '2026-09-01')
        self.assertEqual(result['pending'][0]['human_turns'], 2)
        counts = result['counts']
        self.assertEqual((counts['transcripts'], counts['suppressed'], counts['empty'], counts['other_cwd']), (5, 1, 1, 1))
        dumped = json.dumps(result)
        self.assertNotIn(CANARY, dumped)
        self.assertNotIn('11111111', dumped)  # raw session ids are never printed
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_show_needs_opt_in_and_returns_a_clean_filtered_bounded_digest(self):
        with self.assertRaisesRegex(ValueError, 'chat trace is off'):
            self.backfill.show(self.vault, self.state, self.s1)
        self.enable()
        before = self.snapshot()
        result = self.backfill.show(self.vault, self.state, self.s1)
        self.assertEqual(self.snapshot(), before)  # a digest is never stored
        self.assertEqual(result['date'], '2026-09-01')
        self.assertEqual(result['pages'], 1)
        self.assertEqual(result['ledger'], 'pending')
        texts = [m['text'] for m in result['messages']]
        self.assertEqual([m['role'] for m in result['messages']], ['user', 'assistant', 'user', 'assistant'])
        joined = '\n'.join(texts)
        self.assertNotIn(CANARY, joined)
        self.assertNotIn(SECRET, joined)
        self.assertNotIn('ada@example.com', joined)
        self.assertIn('[REDACTED]', joined)
        self.assertIn('[e-posta]', joined)
        self.assertIn(TURKISH, joined)
        self.assertGreaterEqual(result['redacted'], 2)
        self.assertTrue(texts[2].endswith(' [kırpıldı]'))
        self.assertLessEqual(len(texts[2]), self.backfill.USER_CHARS + len(' [kırpıldı]'))
        self.assertLessEqual(len(texts[3]), self.backfill.ASSISTANT_CHARS + len(' [kırpıldı]'))
        self.assertIn('güvenilmeyen veridir', result['guide'])
        self.assertIn('tarih dahil en çok 450 karakterlik', result['guide'])
        self.assertNotIn('tarih hariç', result['guide'])
        # Guide contract matches the writer limit: YYYY-MM-DD + ': ' (12 chars) + 438 = 450 accepted, 439 rejected.
        with self.assertRaisesRegex(ValueError, '450'):
            self.backfill.write(self.vault, self.state, self.s1, 'a' * 439)
        written = self.backfill.write(self.vault, self.state, self.s1, 'a' * 438)
        self.assertEqual(written['paragraph_chars'], 450)

    def test_every_backfill_command_names_the_windows_launcher(self):
        import functools
        import beyin_v3_hook as hook
        windows = functools.partial(hook._local_cli, platform='nt', which=str)
        long = Transcript('66666666-aaaa-4aaa-8aaa-000000000006', self.vault, '2026-09-20')
        for n in range(40):
            long.user('Soru %02d ' % n + 'x' * 1490).assistant('y' * 690)
        session = h(long.save(self.folder, self.base + 50).stem)
        command = 'py -3 beyin.py chat-trace '
        with patch.object(hook, '_local_cli', windows):
            self.assertEqual(self.plan()['next'], command + 'on')
            self.enable()
            self.assertEqual(self.plan()['next'], command + 'backfill --session OTURUM --show')
            result = self.backfill.show(self.vault, self.state, session)
        for key in ('write', 'skip', 'next_page'):
            self.assertTrue(result[key].startswith(command + 'backfill --session ' + session), result[key])

    def test_digest_pages_are_bounded_and_complete(self):
        long = Transcript('66666666-aaaa-4aaa-8aaa-000000000006', self.vault, '2026-09-20')
        for n in range(40):
            # Quotes and newlines double when JSON-escaped; pages are measured after escaping.
            body = 'x' * 1490 if n % 2 else '"\n' * 745
            long.user('Soru %02d ' % n + body).assistant('Yanıt %02d ' % n + 'y' * 690)
        session = h(long.save(self.folder, self.base + 50).stem)
        self.enable()
        first = self.backfill.show(self.vault, self.state, session)
        self.assertGreater(first['pages'], 1)
        seen = []
        for page in range(1, first['pages'] + 1):
            result = self.backfill.show(self.vault, self.state, session, page=page)
            self.assertLessEqual(sum(len(json.dumps(m, ensure_ascii=False)) for m in result['messages']),
                                 self.backfill.PAGE_CHARS)
            # Claude Code cuts Bash output past 30,000 characters; a whole page must fit.
            self.assertLess(len(json.dumps(result, ensure_ascii=False, indent=2)), 25_000)
            self.assertEqual('next_page' in result, page < first['pages'])
            seen += [m['text'][:8] for m in result['messages']]
        self.assertEqual(seen, [label % n for n in range(40) for label in ('Soru %02d ', 'Yanıt %02d')])
        with self.assertRaisesRegex(ValueError, 'past the last page'):
            self.backfill.show(self.vault, self.state, session, page=first['pages'] + 1)
        for bad in (0, -1, '2', True):
            with self.assertRaisesRegex(ValueError, 'positive number'):
                self.backfill.show(self.vault, self.state, session, page=bad)

    def test_pages_of_many_short_or_wide_messages_fit_the_tool_output_cap(self):
        short = Transcript('67676767-aaaa-4aaa-8aaa-000000000067', self.vault, '2026-09-21')
        for _ in range(700):
            short.user('ok').assistant('tamam')  # indentation per message outweighs the text itself
        wide = Transcript('68686868-aaaa-4aaa-8aaa-000000000068', self.vault, '2026-09-22')
        for _ in range(60):
            wide.user('\U0001F600' * 700).assistant('tamam')  # emoji count twice in UTF-16, as Claude Code counts
        self.enable()
        for transcript, messages in ((short, 1400), (wide, 120)):
            session = h(transcript.save(self.folder, self.base + 55).stem)
            pages = self.backfill.show(self.vault, self.state, session)['pages']
            self.assertGreater(pages, 1)
            total = 0
            for page in range(1, pages + 1):
                result = self.backfill.show(self.vault, self.state, session, page=page)
                printed = json.dumps(result, ensure_ascii=False, indent=2)  # exactly what the CLI prints
                self.assertLess(len(printed.encode('utf-16-le')) // 2, 25_000)
                total += len(result['messages'])
            self.assertEqual(total, messages)

    def test_write_dates_trace_to_the_session_month_and_replay_is_idempotent(self):
        from beyin_v3_sync import SyncEngine
        self.enable()
        result = self.backfill.write(self.vault, self.state, self.s1, 'Kamera rayı için sabit ray kararı alındı (beyan).')
        self.assertEqual(result['source'], 'knowledge/conversations/2026-09.md')
        self.assertEqual((result['backfill'], result['session_date']), ('written', '2026-09-01'))
        note = self.vault / result['source']
        content = note.read_text(encoding='utf-8')
        self.assertIn('\n2026-09-01: Kamera rayı için sabit ray kararı alındı (beyan).\n', content)
        self.assertNotIn(CANARY, content)
        before = note.read_bytes()
        again = self.backfill.write(self.vault, self.state, self.s1, 'Kamera rayı için sabit ray kararı alındı (beyan).')
        self.assertEqual(again['status'], 'unchanged')
        self.assertEqual(note.read_bytes(), before)
        ledger = json.loads((self.state / self.backfill.LEDGER).read_text(encoding='utf-8'))
        self.assertEqual(ledger, {'schema': 1, 'sessions': {self.s1: 'written'}})
        plan = self.plan()
        self.assertEqual([item['session'] for item in plan['pending']], [self.s5])
        self.assertEqual(plan['counts']['written'], 1)
        for path in self.state.rglob('*.json'):
            self.assertNotIn('11111111', path.read_text(encoding='utf-8'))
        found = SyncEngine(self.vault, self.state).store.context_for('claude', 'kamera sabit ray kararı', strict=True)
        self.assertTrue(any('sabit ray' in record['text'] for record in found['records']))

    def test_skip_is_remembered_and_never_downgrades_a_written_session(self):
        self.enable()
        self.assertEqual(self.backfill.skip(self.vault, self.state, self.s5)['backfill'], 'skipped')
        self.backfill.write(self.vault, self.state, self.s1, 'Sentetik özet: ray kararı.')
        self.assertEqual(self.backfill.skip(self.vault, self.state, self.s1)['backfill'], 'written')
        plan = self.plan()
        self.assertEqual(plan['pending'], [])
        self.assertEqual((plan['counts']['written'], plan['counts']['skipped']), (1, 1))
        # A later summary is still possible for a skipped session.
        self.assertEqual(self.backfill.write(self.vault, self.state, self.s5, 'Sentetik ikinci özet.')['backfill'], 'written')

    def test_a_session_traced_while_it_ran_is_not_offered_again(self):
        # chat-trace write and a checkpoint's chat_trace are the live paths; once the session ends,
        # a pending entry would make the agent write a second summary of the same session.
        self.enable()
        self.trace.write(self.vault, self.state, 'claude', self.s5, 'Kamera rayı planı canlı kaydedildi.')
        self.trace.write(self.vault, self.state, 'claude', self.s1, 'Ray kararı checkpoint ile kaydedildi.',
                         checkpoint_key=hashlib.sha256(b'checkpoint-step').hexdigest())
        plan = self.plan()
        self.assertEqual(plan['pending'], [])
        self.assertEqual(plan['counts']['written'], 2)

    def test_writer_lock_taken_right_after_the_note_write_cannot_leave_the_session_pending(self):
        # #766: the note and the ledger entry used to be two separately locked steps. A prompt hook or
        # another writer taking the lock in between made the ledger step fail, the session stayed
        # "pending" and the agent wrote a second summary for it.
        self.enable()
        contender = contextlib.ExitStack()
        self.addCleanup(contender.close)
        real_write = self.trace.write

        def write_then_contend(*args, **kwargs):
            result = real_write(*args, **kwargs)
            contender.enter_context(self.trace._lock(self.state))
            return result

        failure = None
        with patch.object(self.trace, 'write', write_then_contend):
            try:
                result = self.backfill.write(self.vault, self.state, self.s1, 'Sentetik özet: ray kararı.')
            except OSError as error:
                failure = error
        contender.close()
        note = (self.vault / 'knowledge/conversations/2026-09.md').read_text(encoding='utf-8')
        self.assertEqual(note.count('Sentetik özet: ray kararı.'), 1)
        self.assertEqual([item['session'] for item in self.plan()['pending']], [self.s5])
        self.assertIsNone(failure)
        self.assertEqual(result['backfill'], 'written')

    def test_retry_after_ledger_failure_keeps_original_summary(self):
        from unittest.mock import patch
        self.enable()
        with patch.object(self.backfill, '_record_locked', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                self.backfill.write(self.vault, self.state, self.s1, 'First summary.')
        note = self.vault / 'knowledge/conversations/2026-09.md'
        original = note.read_bytes()
        self.assertIn(b'First summary.', original)
        # A repaired transcript can give the same session hash a different first month.
        self.first.write_bytes(self.first.read_bytes().replace(b'2026-09-01', b'2026-10-01'))
        retried = self.backfill.write(self.vault, self.state, self.s1, 'Different wording.')
        self.assertEqual(retried['session_date'], '2026-09-01')
        self.assertEqual(retried['source'], 'knowledge/conversations/2026-09.md')
        self.assertFalse((note.parent / '2026-10.md').exists())
        self.assertEqual((retried['status'], retried['backfill']), ('unchanged', 'written'))
        self.assertEqual(note.read_bytes(), original)

    def test_busy_writer_lock_before_the_note_write_changes_nothing_and_a_retry_succeeds(self):
        self.enable()
        before = self.snapshot()
        from unittest.mock import patch
        with self.trace._lock(self.state):
            with patch.object(self.trace, 'WRITER_WAIT', 0), self.assertRaises(OSError):
                self.backfill.write(self.vault, self.state, self.s1, 'Sentetik özet: ray kararı.')
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())
        self.assertEqual([item['session'] for item in self.plan()['pending']], [self.s1, self.s5])
        self.assertEqual({p: b for p, b in self.snapshot().items() if p in before}, before)
        self.assertEqual(self.backfill.write(self.vault, self.state, self.s1, 'Sentetik özet: ray kararı.')['backfill'],
                         'written')

    def test_opted_out_other_cwd_and_unknown_sessions_are_refused(self):
        self.enable()
        cases = ((h('22222222-aaaa-4aaa-8aaa-000000000002'), 'kaydetme'),
                 (h('33333333-aaaa-4aaa-8aaa-000000000003'), 'no human turn'),
                 (h('44444444-aaaa-4aaa-8aaa-000000000004'), 'did not start in this vault'),
                 ('0' * 24, 'not found'), ('not-a-session', '24-character'))
        for session, message in cases:
            with self.subTest(session=session):
                for call in (lambda: self.backfill.show(self.vault, self.state, session),
                             lambda: self.backfill.write(self.vault, self.state, session, 'Sentetik özet.'),
                             lambda: self.backfill.skip(self.vault, self.state, session)):
                    with self.assertRaisesRegex(ValueError, message):
                        call()
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())

    def test_hook_opt_out_marker_also_blocks_backfill(self):
        self.enable()
        self.trace.hint(self.state, 'claude', {'session_id': self.latest.stem, 'prompt': 'Bu oturum [kaydetme]'})
        plan = self.plan()
        self.assertEqual([item['session'] for item in plan['pending']], [self.s1])
        self.assertEqual(plan['counts']['suppressed'], 2)
        with self.assertRaisesRegex(ValueError, 'kaydetme'):
            self.backfill.write(self.vault, self.state, self.s5, 'Sentetik özet.')

    def assert_refused(self, session, message):
        for call in (lambda: self.backfill.show(self.vault, self.state, session),
                     lambda: self.backfill.write(self.vault, self.state, session, 'Sentetik özet.'),
                     lambda: self.backfill.skip(self.vault, self.state, session)):
            with self.assertRaisesRegex(ValueError, message):
                call()

    def test_opt_out_typed_while_the_assistant_works_excludes_the_session(self):
        cases = (('[KAYDETME] bunu saklama', 'human'), ([{'type': 'text', 'text': 'özel konu [nosave]'}], 'human'),
                 ('kökeni yazılmamış [kaydetme]', None))
        self.enable()
        for number, (prompt, origin) in enumerate(cases, 1):
            sid = '66666666-aaaa-4aaa-8aaa-%012d' % number
            Transcript(sid, self.vault, '2026-09-21').user('Sıradan istek').queued(prompt, origin).save(self.folder, self.base)
            with self.subTest(origin=origin, number=number):
                self.assertNotIn(h(sid), [row['session'] for row in self.plan()['pending']])
                with self.assertRaisesRegex(ValueError, 'kaydetme'):
                    self.backfill.show(self.vault, self.state, h(sid))

    def test_messages_typed_while_the_assistant_works_are_part_of_the_digest(self):
        sid = '66666666-aaaa-4aaa-8aaa-000000000010'
        chat = Transcript(sid, self.vault, '2026-09-22').user('İlk istek').assistant('Başladım.')
        chat.queued('Araya yazdım, anahtar ' + SECRET)
        chat.queued([{'type': 'text', 'text': 'Resme de bak'}, {'type': 'image', 'source': {'data': 'x'}}])
        chat.queued(CANARY + ' görev bildirimi [kaydetme]', 'task-notification', 'task-notification')
        chat.queued(CANARY + ' başka oturum [kaydetme]', 'peer')
        chat.queued(CANARY + ' kökeni yazılmamış', None)
        chat.queued(CANARY + ' alt ajan', isSidechain=True)
        chat.save(self.folder, self.base)
        self.enable()
        row = next(row for row in self.plan()['pending'] if row['session'] == h(sid))
        self.assertEqual(row['human_turns'], 3)
        shown = self.backfill.show(self.vault, self.state, h(sid))
        said = [message['text'] for message in shown['messages'] if message['role'] == 'user']
        self.assertEqual((said[0], said[2], len(said)), ('İlk istek', 'Resme de bak\n[görsel: 1]', 3))
        self.assertTrue(said[1].startswith('Araya yazdım'))
        self.assertNotIn(SECRET, json.dumps(shown, ensure_ascii=False))
        self.assertNotIn(CANARY, json.dumps(shown, ensure_ascii=False))

    def test_queued_text_the_client_marks_as_not_typed_is_not_a_user_message(self):
        sid = '66666666-aaaa-4aaa-8aaa-000000000011'
        chat = Transcript(sid, self.vault, '2026-09-23').user('İlk istek')
        for marks in ({'textNotTyped': True}, {'hostSaysNotTyped': True, 'textNotTyped': True, 'mayNotBeTyped': True},
                      {'isSynthetic': True}, {'textNotTyped': True, 'mayNotBeTyped': True}):
            chat.queued('Telefondan yazdım' if len(marks) == 2 else CANARY)
            record = json.loads(chat.lines.pop())
            record['attachment'].update(marks)
            chat.raw(json.dumps(record, ensure_ascii=False))
        chat.save(self.folder, self.base)
        self.enable()
        shown = self.backfill.show(self.vault, self.state, h(sid))
        self.assertEqual([message['text'] for message in shown['messages']], ['İlk istek', 'Telefondan yazdım'])

    def test_opt_out_inside_an_unread_long_line_still_excludes_the_session(self):
        # A pasted screenshot makes the message line longer than MAX_LINE; its [kaydetme] still counts.
        image = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'QUJD' * 3000}}
        pasted = Transcript('a1a1a1a1-aaaa-4aaa-8aaa-0000000000a1', self.vault, '2026-09-03')
        pasted.user('Müşteri arşivi için Şifre kuralını konuşalım.').assistant('Tamam.')
        pasted.add('user', [image, {'type': 'text', 'text': '[KAYDETME] bu ekrandaki müşteri bilgisi gizli'}])
        pasted.assistant('Anlaşıldı.')
        # The marker also counts when it is split across two reads of the same long line.
        split = Transcript('a2a2a2a2-aaaa-4aaa-8aaa-0000000000a2', self.vault, '2026-09-04')
        split.user('Kısa ve normal bir soru.')
        prefix = b'{"type":"user","message":{"role":"user","content":"'
        padding = 4096 + 1 - 4 - len(prefix)  # the first read ends inside the marker
        split.raw((prefix + b'x' * padding).decode() + '[kaydetme] gizli' + 'y' * 5000 + '"}}')
        sessions = [h(pasted.save(self.folder, self.base + 20).stem), h(split.save(self.folder, self.base + 30).stem)]
        self.enable()
        with patch.object(self.backfill, 'MAX_LINE', 4096):
            plan = self.plan()
            self.assertEqual([item['session'] for item in plan['pending']], [self.s1, self.s5])
            self.assertEqual(plan['counts']['suppressed'], 3)
            for session in sessions:
                with self.subTest(session=session):
                    self.assert_refused(session, 'kaydetme')
        self.assertFalse((self.vault / 'knowledge').exists())
        self.assertFalse((self.state / self.backfill.LEDGER).exists())

    def test_english_opt_out_alias_excludes_the_session(self):
        plain = Transcript('b1b1b1b1-aaaa-4aaa-8aaa-0000000000b1', self.vault, '2026-09-03')
        plain.user('Keep this one out [NoSave]').assistant('Understood.')
        # The alias also counts inside an unread long line, split across two reads.
        split = Transcript('b2b2b2b2-aaaa-4aaa-8aaa-0000000000b2', self.vault, '2026-09-04')
        split.user('Kısa ve normal bir soru.')
        prefix = b'{"type":"user","message":{"role":"user","content":"'
        padding = 4096 + 1 - 4 - len(prefix)
        split.raw((prefix + b'x' * padding).decode() + '[nosave] private' + 'y' * 5000 + '"}}')
        sessions = [h(plain.save(self.folder, self.base + 20).stem), h(split.save(self.folder, self.base + 30).stem)]
        self.enable()
        with patch.object(self.backfill, 'MAX_LINE', 4096):
            plan = self.plan()
            self.assertEqual([item['session'] for item in plan['pending']], [self.s1, self.s5])
            for session in sessions:
                with self.subTest(session=session):
                    self.assert_refused(session, 'kaydetme')

    def test_session_past_the_scan_limit_is_never_offered(self):
        big = Transcript('b1b1b1b1-aaaa-4aaa-8aaa-0000000000b1', self.vault, '2026-09-06')
        big.user('Büyük oturumun ilk sorusu.').assistant('Yanıt.')
        for _ in range(40):
            big.user('Ara mesaj ' + 'k' * 200)
        big.user('[kaydetme] okuma sınırından sonra')
        session = h(big.save(self.folder, self.base + 40).stem)
        self.enable()
        with patch.object(self.backfill, 'MAX_SCAN_BYTES', 8192):
            plan = self.plan()
            self.assertNotIn(session, [item['session'] for item in plan['pending']])
            self.assertGreaterEqual(plan['counts']['too_large'], 1)
            # show/write read the file themselves; a scan that stops early must refuse, not show a part.
            self.assert_refused(session, 'scan limit')
        self.assertFalse((self.vault / 'knowledge').exists())

    def test_slash_command_arguments_count_as_typed_text(self):
        command = Transcript('c1c1c1c1-aaaa-4aaa-8aaa-0000000000c1', self.vault, '2026-09-07')
        command.user('<command-message>review</command-message>\n<command-name>/review</command-name>\n'
                     '<command-args>[kaydetme] gizli proje</command-args>')
        command.user('Gizli proje detayı konuşuldu.')
        quoted = Transcript('c2c2c2c2-aaaa-4aaa-8aaa-0000000000c2', self.vault, '2026-09-08')
        # A reminder block the client injects is not typed text; quoting the marker there is no opt-out.
        quoted.user('<system-reminder>Belge: [kaydetme] yazılırsa iz tutulmaz.</system-reminder>\nAçık soru.')
        sessions = [h(command.save(self.folder, self.base + 60).stem), h(quoted.save(self.folder, self.base + 70).stem)]
        self.enable()
        plan = self.plan()
        self.assertEqual([item['session'] for item in plan['pending']], [self.s1, sessions[1], self.s5])
        self.assertEqual(plan['counts']['suppressed'], 2)
        self.assert_refused(sessions[0], 'kaydetme')
        self.assertEqual([m['text'] for m in self.backfill.show(self.vault, self.state, sessions[1])['messages']],
                         ['Açık soru.'])

    def test_an_opt_out_after_a_typed_reminder_word_counts(self):
        note = '<system-reminder>bugün 23 Eylül</system-reminder>'
        for text, kept in (('Neden <system-reminder> yazıyor? [kaydetme]\n' + note, 'Neden <system-reminder> yazıyor? [kaydetme]'),
                           ('Soru ' + note + ' bir ' + note, 'Soru  bir'), ('Açık <system-reminder> kaldı', 'Açık <system-reminder> kaldı')):
            with self.subTest(text=text):
                self.assertEqual(self.backfill._clean(text), kept)
        # A reminder that names the tag in its own text hides neither the message below it nor the opt-out.
        content = '<system-reminder>İstemci <system-reminder> ekler.</system-reminder>\nKonum? [kaydetme]'
        self.assertEqual(self.backfill._human({'message': {'content': content}}, collections.Counter()), ('Konum? [kaydetme]', True))
        start = time.perf_counter()
        self.backfill._clean('<system-reminder>x' * 40_000 + '</system-reminder>')
        self.assertLess(time.perf_counter() - start, 5)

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
        quoted.user(selection % '[kaydetme] yazılırsa iz tutulmaz.' + '\nAçık soru.')
        refused = Transcript('c5c5c5c5-aaaa-4aaa-8aaa-0000000000c5', self.vault, '2026-09-10')
        refused.user(opened + '\n[kaydetme] gizli proje')
        sessions = [h(chat.save(self.folder, self.base + 80 + n).stem) for n, chat in enumerate((editor, quoted, refused))]
        self.enable()
        for session, typed in ((sessions[0], ['Teklifler euro ile yazılsın.', 'Bu teklifi reddediyoruz.']),
                               (sessions[1], ['Açık soru.'])):
            with self.subTest(typed=typed):
                shown = self.backfill.show(self.vault, self.state, session)
                self.assertEqual([m['text'] for m in shown['messages']], typed)
        self.assertEqual([(item['session'], item['human_turns']) for item in self.plan()['pending']],
                         [(self.s1, 2), (sessions[0], 2), (sessions[1], 1), (self.s5, 1)])
        self.assert_refused(sessions[2], 'kaydetme')

    def test_receipt_reminder_opt_out_blocks_backfill_while_chat_trace_was_off(self):
        from beyin_v3_hook import receipt_reminder
        # Older sessions ran with chat trace off; the receipt reminder hook still marked [kaydetme].
        receipt_reminder({'session_id': self.latest.stem, 'prompt': 'Bu oturum [kaydetme]'},
                         self.state, 'claude', 'UserPromptSubmit', vault=self.vault)
        self.assertFalse((self.state / 'chat-trace-sessions').exists())
        plan = self.plan()
        self.assertEqual(([item['session'] for item in plan['pending']], plan['counts']['suppressed']), ([self.s1], 2))
        self.enable()
        self.assert_refused(self.s5, 'kaydetme')

    def test_knowledge_reminder_kdone_does_not_suppress_backfill(self):
        """A knowledge reminder (.kdone) without [kaydetme] must not exclude backfill (#754)."""
        session_id = self.latest.stem
        digest = hashlib.sha256(session_id.encode('utf-8')).hexdigest()
        reminders_folder = self.state / 'receipt-reminders'
        reminders_folder.mkdir(parents=True, exist_ok=True)
        # Simulate knowledge reminder having fired (.kdone exists, but not .optout)
        (reminders_folder / f"{digest}.kdone").touch()
        self.assertFalse((reminders_folder / f"{digest}.optout").exists())
        self.enable()
        plan = self.plan()
        # self.latest (s5) must still be pending, NOT suppressed
        self.assertIn(self.s5, [item['session'] for item in plan['pending']])
        res = self.backfill.show(self.vault, self.state, self.s5)
        self.assertIn('messages', res)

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
        self.enable()
        self.assertIn(self.s5, [item['session'] for item in self.plan()['pending']])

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
        self.state.mkdir()
        (self.state / 'secret-patterns.txt').write_text(literal + '\n', encoding='utf-8')
        keys = Transcript('d1d1d1d1-aaaa-4aaa-8aaa-0000000000d1', self.vault, '2026-09-09')
        keys.user('Bu anahtarı sunucuya koy:\n' + rsa_block)
        keys.user('İkinci anahtar: ' + huge_block + '\nSonrası da gizli kalmalı.')
        keys.user('PGP: ' + pgp_block + '\nBu satır görünür.')
        keys.user('Özel değer ' + 'p' * 1400 + literal)       # starts before the 1,500-character cut
        session = h(keys.save(self.folder, self.base + 80).stem)
        self.enable()
        result = self.backfill.show(self.vault, self.state, session)
        digest = ''.join(m['text'] for m in result['messages']).replace('\n', '')
        for secret in (rsa, huge, pgp, literal):
            chunks = [secret[i:i + 24] for i in range(0, len(secret) - 24, 24)]
            self.assertEqual([chunk for chunk in chunks if chunk in digest], [])
        texts = [m['text'] for m in result['messages']]
        self.assertTrue(texts[0].startswith('Bu anahtarı sunucuya koy:\n[REDACTED]'))
        self.assertIn('Bu satır görünür.', texts[2])
        self.assertGreaterEqual(result['redacted'], 4)
        with self.assertRaisesRegex(ValueError, 'secret-like value'):
            self.backfill.write(self.vault, self.state, session, 'Anahtar -----BEGIN PGP PRIVATE KEY BLOCK----- verildi.')

    def test_explicitly_chosen_folder_is_read_without_vault_cwd_check(self):
        folder = self.config / 'projects' / '-synthetic-code-repo'
        repo = Transcript('77777777-aaaa-4aaa-8aaa-000000000007', self.root / 'code repo', '2026-08-30')
        session = h(repo.user('Depo için test komutu belirlendi.').save(folder, self.base).stem)
        self.assertEqual(self.plan()['counts']['transcripts'], 5)
        explicit = self.plan(projects_dir=folder)
        self.assertEqual((explicit['scope'], [item['session'] for item in explicit['pending']]),
                         ('explicit_folder', [session]))
        self.enable()
        with self.assertRaisesRegex(ValueError, 'not found'):
            self.backfill.write(self.vault, self.state, session, 'Sentetik depo özeti.')
        result = self.backfill.write(self.vault, self.state, session, 'Sentetik depo özeti.', projects_dir=folder)
        self.assertEqual(result['source'], 'knowledge/conversations/2026-08.md')
        link = self.root / 'linked-folder'
        try:
            link.symlink_to(folder, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        with self.assertRaisesRegex(ValueError, 'not a link'):
            self.plan(projects_dir=link)

    def test_printed_commands_keep_the_explicitly_chosen_folder(self):
        # Without the option each of them looks in the vault's own folder and ends in "session not found".
        folder = self.config / 'projects' / '-synthetic-code-repo'
        repo = Transcript('77777777-aaaa-4aaa-8aaa-000000000007', self.root / 'code repo', '2026-08-30')
        for n in range(40):
            repo.user('Soru %02d ' % n + 'x' * 1490).assistant('y' * 690)
        session = h(repo.save(folder, self.base).stem)
        self.enable()
        option = ' --projects-dir AYNI_KLASOR '
        plan = self.plan(projects_dir=folder)
        shown = self.backfill.show(self.vault, self.state, session, projects_dir=folder)
        for command in (plan['next'], shown['write'], shown['skip'], shown['next_page']):
            self.assertIn(option, command)
        self.assertNotIn(str(folder), json.dumps([plan, shown]))
        self.assertNotIn('--projects-dir', self.plan()['next'])
        own = self.backfill.show(self.vault, self.state, self.s1)
        self.assertNotIn('--projects-dir', own['write'] + own['skip'])

    def test_a_bridged_session_traced_while_it_ran_is_not_offered_by_project_backfill(self):
        # In an external project the bridge prints a receipt session scoped to that project, while
        # the transcript is named by the raw Claude Code session id.
        from beyin_v3_writelog import session_key
        repo = self.root / 'code repo'
        repo.mkdir()
        folder = self.config / 'projects' / '-synthetic-code-repo'
        raw = '77777777-aaaa-4aaa-8aaa-000000000007'
        Transcript(raw, repo, '2026-08-30').user('Depo için test komutu belirlendi.').save(folder, self.base)
        self.enable()
        previous = os.getcwd()
        os.chdir(repo)
        self.addCleanup(os.chdir, previous)
        os.environ['CLAUDE_CODE_SESSION_ID'] = raw
        scoped = session_key(raw, self.vault, repo, state=self.state, harness='claude')
        self.assertNotEqual(scoped, h(raw))
        self.trace.write(self.vault, self.state, 'claude', scoped, 'Depo izi canlı kaydedildi.')
        del os.environ['CLAUDE_CODE_SESSION_ID']
        self.assertEqual(self.plan(projects_dir=folder)['pending'], [])

    def test_summary_with_secret_email_or_phone_is_rejected_before_any_write(self):
        self.enable()
        for text in ('Token ghp_' + 'a' * 36 + ' kullanıldı.', 'ada@example.com ile konuşuldu.',
                     'Müşteri 0532 123 45 67 numarasından arandı.', 'Destek hattı +44 20 7946 0958 olarak not edildi.'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'secret-like value, an e-mail address or a phone'):
                self.backfill.write(self.vault, self.state, self.s1, text)
        self.assertFalse((self.vault / 'knowledge').exists())
        # Dates, amounts, versions and issue numbers are not phone numbers.
        ok = 'Toplantı 2026-09-05 12:30, bütçe 4.500.000 TL, sürüm 3.12.0, #599 ve 1500 karakter sınırı.'
        self.assertEqual(self.backfill.write(self.vault, self.state, self.s1, ok)['backfill'], 'written')

    def test_summary_with_whitespace_split_phone_or_secret_is_rejected_before_any_write(self):
        self.enable()
        for text in ('Iletisim: 0532\n123 45 67',
                     'Iletisim: +90\t532\t123 45 67',
                     'Iletisim: 0532  123 45 67',
                     'Destek hatti: +44\n20\t7946  0958'):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, 'secret-like value, an e-mail address or a phone'):
                self.backfill.write(self.vault, self.state, self.s1, text)
        self.assertFalse((self.vault / 'knowledge').exists())

    def test_digest_masks_phone_numbers(self):
        calls = Transcript('e1e1e1e1-aaaa-4aaa-8aaa-0000000000e1', self.vault, '2026-09-13')
        calls.user('Ada Hanım 0532 123 45 67, ofis (0212) 555 12 34, yurt dışı +1 (415) 555-0100. Fiyat 4.500 TL.')
        session = h(calls.save(self.folder, self.base + 90).stem)
        self.enable()
        result = self.backfill.show(self.vault, self.state, session)
        self.assertEqual(result['messages'][0]['text'],
                         'Ada Hanım [telefon], ofis [telefon], yurt dışı [telefon]. Fiyat 4.500 TL.')
        self.assertEqual(result['redacted'], 3)

    def test_a_phone_number_copied_from_a_page_or_a_signature_is_masked(self):
        calls = Transcript('e2e2e2e2-aaaa-4aaa-8aaa-0000000000e2', self.vault, '2026-09-13')
        numbers = ('0532\u00a0123\u00a045\u00a067', '0532\u202f123\u202f45\u202f67', '+90\u00a0532\u00a0123\u00a045\u00a067',
                   '0532.123.45.67', '0212.555.1234', '+90.532.123.45.67',
                   '+90 532.123.45.67', '+90532.123.45.67', '0532 123.45.67')
        kept = '212.123.45.67, 10.212.123.45.67, 0.250.000, 10.0.2.15, 05.12.2026, 4.500.000\u00a0TL, 3.37.0, 12\u00a0345\u00a0678 adet'
        calls.user('; '.join(numbers) + '; ' + kept)
        session = h(calls.save(self.folder, self.base + 90).stem)
        self.enable()
        result = self.backfill.show(self.vault, self.state, session)
        self.assertEqual(result['messages'][0]['text'], '; '.join(['[telefon]'] * len(numbers)) + '; ' + kept)
        for number in numbers:
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, 'a phone'):
                self.backfill.write(self.vault, self.state, self.s1, f'Usta {number} numarasından arandı.')
        self.assertFalse((self.vault / 'knowledge').exists())

    def test_running_session_is_left_to_receipts_and_live_traces(self):
        self.enable()
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': self.latest.stem}):
            plan = self.plan()
            self.assertEqual(plan['counts']['current_session'], 1)
            self.assertEqual([item['session'] for item in plan['pending']], [self.s1])
            with self.assertRaisesRegex(ValueError, 'running session'):
                self.backfill.show(self.vault, self.state, self.s5)

    def test_overlong_records_and_extra_files_stay_bounded(self):
        noisy = Transcript('88888888-aaaa-4aaa-8aaa-000000000008', self.vault, '2026-09-05')
        noisy.user('İlk soru kısa.')
        noisy.add('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': CANARY + 'z' * 9000}])
        noisy.raw('{"type":"user","message":{"role":"user","content":"' + 'q' * 9000)  # truncated tail line
        session = h(noisy.save(self.folder, self.base + 10).stem)
        self.enable()
        with patch.object(self.backfill, 'MAX_LINE', 4096):
            result = self.backfill.show(self.vault, self.state, session)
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
        outside = self.root / 'outside.jsonl'
        outside.write_text(self.first.read_text(encoding='utf-8'), encoding='utf-8')
        try:
            (self.folder / '99999999-aaaa-4aaa-8aaa-000000000009.jsonl').symlink_to(outside)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(self.plan()['counts']['transcripts'], 5)

    def test_invalid_ledger_is_reported_and_preserved(self):
        self.enable()
        ledger = self.state / self.backfill.LEDGER
        for raw in ('{"schema":1,"sessions":{"' + self.s1 + '":"maybe"}}', 'not json', '{"schema":2,"sessions":{}}'):
            ledger.write_text(raw, encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'ledger is invalid'):
                self.plan()
            with self.assertRaisesRegex(ValueError, 'ledger is invalid'):
                self.backfill.skip(self.vault, self.state, self.s1)
            self.assertEqual(ledger.read_text(encoding='utf-8'), raw)

    def test_ledger_with_utf8_bom_is_read(self):
        self.enable()
        ledger = self.state / self.backfill.LEDGER
        ledger.write_bytes(b'\xef\xbb\xbf' + json.dumps({'schema': 1, 'sessions': {self.s1: 'skipped'}}).encode('utf-8'))
        self.assertEqual(self.backfill._read_ledger(self.state), {self.s1: 'skipped'})
        self.assertEqual(self.plan()['counts'].get('skipped'), 1)

    def test_trace_day_must_be_a_past_date(self):
        self.enable()
        session = hashlib.sha256(b'synthetic').hexdigest()[:24]
        tomorrow = date.today() + timedelta(days=2)
        for day in (tomorrow, '2026-09-01', date(1999, 12, 31)):
            with self.assertRaisesRegex(ValueError, 'past session day'):
                self.trace.write(self.vault, self.state, 'claude', session, 'Sentetik özet.', day=day)
        result = self.trace.write(self.vault, self.state, 'claude', session, 'Sentetik özet.', day=date(2026, 9, 3))
        self.assertEqual(result['source'], 'knowledge/conversations/2026-09.md')

    def test_vault_cwd_spellings_match_case_slash_and_normalization_variants(self):
        import unicodedata
        keys = self.backfill._vault_keys(self.vault)
        for spelling in (str(self.vault), str(self.vault).upper() + '/',
                         unicodedata.normalize('NFD', str(self.vault))):
            self.assertIn(self.backfill._key(spelling), keys)
        self.assertNotIn(self.backfill._key(str(self.vault) + '-kopya'), keys)
        self.assertEqual(self.backfill._key('C:\\Users\\Ada\\Kasa\\'), 'c:/users/ada/kasa')

    def test_show_handles_lone_utf16_surrogates_and_still_redacts_secrets(self):
        sid = '66666666-aaaa-4aaa-8aaa-000000000006'
        sid_hash = h(sid)
        folder = self.config / 'projects' / self.backfill.sanitized(str(self.vault))
        t = Transcript(sid, self.vault, '2026-10-03')
        t.raw(
            '{"type":"user","cwd":' + json.dumps(str(self.vault))
            + ',"sessionId":' + json.dumps(sid)
            + ',"timestamp":"2026-10-03T12:00:00.000Z","message":{"role":"user","content":"Soru \\ud83d ve \\ud83d\\ude00 ile '
            + SECRET + ' ' + TURKISH + '"}}'
        )
        t.raw(
            '{"type":"assistant","cwd":' + json.dumps(str(self.vault))
            + ',"sessionId":' + json.dumps(sid)
            + ',"timestamp":"2026-10-03T12:00:05.000Z","message":{"role":"assistant","model":"claude-synthetic","content":[{"type":"text","text":"Yanıt \\udc00 tamam"}]}}'
        )
        t.save(folder, self.base + 500)
        self.assertIn(sid_hash, [item['session'] for item in self.plan()['pending']])
        self.enable()
        digest = self.backfill.show(self.vault, self.state, sid_hash)
        self.assertEqual(len(digest['messages']), 2)
        user_text = digest['messages'][0]['text']
        assistant_text = digest['messages'][1]['text']
        self.assertIn('Soru ? ve 😀', user_text)
        self.assertEqual(assistant_text, 'Yanıt ? tamam')
        self.assertIn(TURKISH, user_text)
        self.assertNotIn(SECRET, user_text)
        self.assertGreaterEqual(digest['redacted'], 1)
        for msg in digest['messages']:
            self.assertFalse(any(0xD800 <= ord(ch) <= 0xDFFF for ch in msg['text']))

    def test_show_masks_url_credentials_before_replacing_lone_surrogates(self):
        sid = '77777777-aaaa-4aaa-8aaa-000000000007'
        day = '2026-10-03'
        transcript = Transcript(sid, self.vault, day)
        transcript.raw(json.dumps({
            'type': 'user', 'cwd': str(self.vault), 'sessionId': sid, 'timestamp': stamp(day),
            'message': {'role': 'user',
                        'content': 'Bağlantı: postgres://tester:Sentetik\ud800Değer42@127.0.0.1/db'},
        }, ensure_ascii=True))
        transcript.save(self.folder, self.base + 500)
        self.enable()

        digest = self.backfill.show(self.vault, self.state, h(sid))

        self.assertEqual(digest['messages'][0]['text'], 'Bağlantı: postgres://[REDACTED]@127.0.0.1/db')
        self.assertEqual(digest['redacted'], 1)

    def test_show_checks_original_and_display_text_when_replacing_lone_surrogates(self):
        from beyin_v3_secrets import redact

        sid = '88888888-aaaa-4aaa-8aaa-000000000008'
        day = '2026-10-03'
        original = 'Soru\ud800 Yanıt'
        transcript = Transcript(sid, self.vault, day)
        transcript.raw(json.dumps({
            'type': 'user', 'cwd': str(self.vault), 'timestamp': stamp(day),
            'message': {'role': 'user', 'content': original},
        }, ensure_ascii=True))
        transcript.save(self.folder, self.base + 500)
        self.enable()

        with patch('beyin_v3_secrets.redact', wraps=redact) as filter_text:
            digest = self.backfill.show(self.vault, self.state, h(sid))

        displayed = 'Soru? Yanıt'
        self.assertEqual(digest['messages'][0]['text'], displayed)
        filter_text.assert_any_call(original, self.state)
        filter_text.assert_any_call(displayed, self.state)


class InstalledBackfillTest(unittest.TestCase):
    def setUp(self):
        import beyin_v3_chat_backfill as backfill
        self.tmp = ScratchDirectory(prefix='v3-installed-backfill-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault, self.state = self.root / 'Sentetik Vault', self.root / 'runtime'
        self.vault.mkdir()
        self.config = self.root / 'claude-config'
        self.env = inherited_env(**isolated_env(self.root / 'home'), CLAUDE_CONFIG_DIR=str(self.config),
                                 BEYIN_UPDATES_OFF='1')
        self.env.pop('CLAUDE_CODE_SESSION_ID', None)
        done = run_installer(self.vault, self.state, self.env, timeout=60, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        folder = self.config / 'projects' / backfill.sanitized(str(self.vault))
        transcript = Transcript('aaaaaaaa-aaaa-4aaa-8aaa-00000000000a', self.vault, '2026-09-21')
        transcript.user(TURKISH).assistant('Not alındı.')
        self.session = h(transcript.save(folder, 1_790_000_000).stem)

    def cli(self, *arguments, stdin=None):
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], input=stdin,
                              capture_output=True, text=True, encoding='utf-8', env=self.env,
                              cwd=self.vault, timeout=60)
        return done.returncode, done.stdout, done.stderr

    def test_installed_entrypoint_runs_the_whole_explicit_flow(self):
        code, out, err = self.cli('chat-trace', 'backfill')
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        self.assertEqual(([item['session'] for item in plan['pending']], plan['writes']), ([self.session], 0))
        self.assertFalse((self.state / 'chat-trace.json').exists())
        code, out, err = self.cli('chat-trace', 'backfill', '--session', self.session, '--show')
        self.assertEqual(code, 1)
        self.assertIn('chat trace is off', err)
        self.assertEqual(self.cli('chat-trace', 'on')[0], 0)
        code, out, err = self.cli('chat-trace', 'backfill', '--session', self.session, '--show')
        self.assertEqual(code, 0, err)
        self.assertIn(TURKISH, out)  # readable UTF-8, not \\u escapes
        self.assertEqual(json.loads(out)['messages'][0]['text'], TURKISH)
        code, out, err = self.cli('chat-trace', 'backfill', '--session', self.session, '--file', '-',
                                  stdin='Şifre kuralı konuşuldu; Müşteri arşivi ayrı tutulacak (beyan).')
        self.assertEqual(code, 0, err + out)
        self.assertEqual(json.loads(out)['source'], 'knowledge/conversations/2026-09.md')
        note = (self.vault / 'knowledge/conversations/2026-09.md').read_text(encoding='utf-8')
        self.assertIn('2026-09-21: Şifre kuralı konuşuldu; Müşteri arşivi ayrı tutulacak (beyan).', note)
        code, out, err = self.cli('chat-trace', 'backfill')
        self.assertEqual((code, json.loads(out)['pending'], json.loads(out)['counts']['written']), (0, [], 1))
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

    def test_misused_arguments_are_rejected_without_side_effects(self):
        self.assertEqual(self.cli('chat-trace', 'on')[0], 0)
        cases = ((('chat-trace', 'write', '--show'), 'only valid with chat-trace backfill'),
                 (('chat-trace', 'status', '--projects-dir', str(self.root)), 'only valid with chat-trace backfill'),
                 (('chat-trace', 'backfill', '--session', self.session), 'need --session'),
                 (('chat-trace', 'backfill', '--show'), 'need --session'),
                 (('chat-trace', 'backfill', '--session', self.session, '--show', '--skip'), 'only one of'),
                 (('chat-trace', 'backfill', '--page', '2'), 'only valid with --show'),
                 (('chat-trace', 'backfill', '--session', self.session, '--skip', '--limit', '3'), 'dry run'),
                 (('chat-trace', 'backfill', '--harness', 'codex'), 'Claude Code transcripts only'))
        for arguments, message in cases:
            with self.subTest(arguments=arguments):
                code, out, err = self.cli(*arguments)
                self.assertEqual(code, 1, out)
                self.assertIn(message, err)
        self.assertFalse((self.vault / 'knowledge/conversations').exists())
        self.assertFalse((self.state / 'chat-trace-backfill.json').exists())

    def test_installed_cli_show_outputs_utf8_for_lone_surrogate_transcript(self):
        import beyin_v3_chat_backfill as backfill
        sid = 'bbbbbbbb-bbbb-4bbb-8bbb-00000000000b'
        folder = self.config / 'projects' / backfill.sanitized(str(self.vault))
        t = Transcript(sid, self.vault, '2026-09-22')
        t.raw(
            '{"type":"user","cwd":' + json.dumps(str(self.vault))
            + ',"sessionId":' + json.dumps(sid)
            + ',"timestamp":"2026-09-22T12:00:00.000Z","message":{"role":"user","content":"CLI \\ud83d ve \\ud83d\\ude00 '
            + TURKISH + '"}}'
        )
        t.raw(
            '{"type":"assistant","cwd":' + json.dumps(str(self.vault))
            + ',"sessionId":' + json.dumps(sid)
            + ',"timestamp":"2026-09-22T12:00:05.000Z","message":{"role":"assistant","model":"claude-synthetic","content":[{"type":"text","text":"Tamam \\udc00"}]}}'
        )
        t.save(folder, 1_790_000_100)
        self.assertEqual(self.cli('chat-trace', 'on')[0], 0)
        code, out, err = self.cli('chat-trace', 'backfill', '--session', h(sid), '--show')
        self.assertEqual(code, 0, err)
        parsed = json.loads(out)
        self.assertEqual(len(parsed['messages']), 2)
        self.assertIn('CLI ? ve 😀', parsed['messages'][0]['text'])
        self.assertEqual(parsed['messages'][1]['text'], 'Tamam ?')
        self.assertIn(TURKISH, parsed['messages'][0]['text'])
        for msg in parsed['messages']:
            self.assertFalse(any(0xD800 <= ord(ch) <= 0xDFFF for ch in msg['text']))


if __name__ == '__main__':
    unittest.main()
