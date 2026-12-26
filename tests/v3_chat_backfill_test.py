"""Explicit Claude Code backfill into chat traces (#599): synthetic transcripts in a temp HOME."""
import base64
import collections
import contextlib
from datetime import date, timedelta
import functools
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, install_here
from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, isolated_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_chat_backfill as backfill
import beyin_v3_chat_trace as trace
import beyin_v3_hook as hook
from beyin_v3_secrets import redact
from beyin_v3_sync import SyncEngine
from beyin_v3_writelog import session_key

CANARY = 'SYNTHETIC_HIDDEN_TEXT_MUST_NOT_SURFACE'
SECRET = 'sk-' + 'A1b2C3d4' * 4
TURKISH = 'Şifre kuralı, Müşteri dosyası ve Arşiv klasörü konuşuldu.'


def h(raw):
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


class Transcript:
    """Records shaped like Claude Code 2.1 JSONL lines."""

    def __init__(self, name, cwd, day):
        self.sid, self.cwd, self.day, self.lines = name * 8 + '-aaaa-4aaa-8aaa-000000000000', str(cwd), day, []
        self.session = h(self.sid)

    def add(self, kind, content, **extra):
        # Midday UTC keeps the local day stable in every timezone.
        record = {'parentUuid': None, 'isSidechain': False, 'userType': 'external', 'cwd': self.cwd,
                  'sessionId': self.sid, 'version': '2.1.287', 'type': kind,
                  'uuid': '%s-%d' % (self.sid, len(self.lines)), 'timestamp': self.day + 'T12:00:00.000Z'}
        if kind == 'user':
            record['message'] = {'role': 'user', 'content': content}
        elif kind == 'assistant':
            record['message'] = {'id': 'msg', 'type': 'message', 'role': 'assistant',
                                 'model': 'claude-synthetic', 'content': content}
        record.update(extra)
        line = json.dumps(record, ensure_ascii=False)
        # Half of a surrogate pair exists only as a JSON escape.
        self.lines.append(json.dumps(record) if re.search('[\ud800-\udfff]', line) else line)
        return self

    def user(self, text, **extra):
        return self.add('user', text, **extra)

    def assistant(self, text, **extra):
        return self.add('assistant', [{'type': 'text', 'text': text}], **extra)

    def queued(self, prompt, origin='human', mode='prompt', marks=(), **extra):
        """A message that arrived while the assistant was working."""
        attachment = {'type': 'queued_command', 'prompt': prompt, 'commandMode': mode, **dict(marks)}
        if origin is not None:
            attachment['origin'] = {'kind': origin}
        return self.add('attachment', None, attachment=attachment, **extra)

    def raw(self, line):
        self.lines.append(line)
        return self

    def save(self, folder, mtime):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (self.sid + '.jsonl')
        path.write_text('\n'.join(self.lines) + '\n', encoding='utf-8')
        os.utime(path, (mtime, mtime))
        return path


class BackfillCase(unittest.TestCase):
    """A vault whose Claude Code folder holds two sessions to summarise: s1, then s5."""

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-chat-backfill-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'Sentetik Kasa Ş', self.root / 'state'
        self.vault.mkdir()
        self.config = self.root / 'claude-config'
        # Never the real ~/.claude: HOME and CLAUDE_CONFIG_DIR both point into the temp tree.
        self.enterContext(clean_environ(HOME=str(self.root / 'home'), USERPROFILE=str(self.root / 'home'),
                                        CLAUDE_CONFIG_DIR=str(self.config)))
        os.environ.pop('CLAUDE_CODE_SESSION_ID', None)
        self.folder = self.config / 'projects' / backfill.sanitized(str(self.vault))
        self.repo_folder = self.config / 'projects' / '-synthetic-code-repo'
        self.saved = 0
        self.ledger = self.state / backfill.LEDGER
        self.knowledge = self.vault / 'knowledge'
        self.september = self.knowledge / 'conversations/2026-09.md'
        first = self.chat('1', '2026-09-01')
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
        self.s1, self.first = self.keep(first), self.path
        self.suppressed = self.keep(self.chat('2', '2026-09-10').user('Bunu saklama lütfen [KAYDETME]')
                                    .assistant(CANARY + ' gizli'))
        self.empty = self.keep(self.chat('3', '2026-09-11')
                               .user('<task-notification>' + CANARY + '</task-notification>').assistant('tamam')
                               .user('[Request interrupted by user for tool use]'))
        self.other = self.keep(Transcript('4', self.root / 'baska-proje', '2026-09-12').user('Başka proje konuşması'))
        self.s5 = self.keep(self.chat('5', '2026-10-02').user('Kamera rayı için ikinci deneme planlandı.')
                            .assistant('Plan kaydedildi.'))
        self.latest = self.path.stem

    def chat(self, name, day='2026-09-20'):
        return Transcript(name, self.vault, day)

    def keep(self, transcript, folder=None):
        """Save a transcript as the most recently used one; the answer is its session."""
        self.saved += 1
        self.path = transcript.save(folder or self.folder, 1_790_000_000 + self.saved * 10)
        return transcript.session

    def enable(self):
        trace.configure(self.state, True)

    def plan(self, **options):
        return backfill.plan(self.vault, self.state, **options)

    def pending(self, **options):
        return {item['session'] for item in self.plan(**options)['pending']}

    def show(self, session, **options):
        return backfill.show(self.vault, self.state, session, **options)

    def shown(self, session):
        return [message['text'] for message in self.show(session)['messages']]

    def write(self, session, text='Sentetik özet: ray kararı.', **options):
        return backfill.write(self.vault, self.state, session, text, **options)

    def skip(self, session):
        return backfill.skip(self.vault, self.state, session)

    def assert_refused(self, session, message):
        for call in (self.show, self.write, self.skip):
            with self.assertRaisesRegex(ValueError, message):
                call(session)
        self.assertFalse(self.knowledge.exists())
        self.assertFalse(self.ledger.exists())

    def assert_opted_out(self, session):
        self.assertNotIn(session, self.pending())
        self.assert_refused(session, 'kaydetme')

    def snapshot(self):
        return {p: p.read_bytes() for p in sorted(self.root.rglob('*')) if p.is_file()}


class PlanTest(BackfillCase):
    def test_dry_run_lists_oldest_first_and_writes_nothing(self):
        before = self.snapshot()
        result = self.plan()
        self.assertEqual((result['status'], result['writes'], result['enabled']), ('dry_run', 0, False))
        self.assertEqual([item['session'] for item in result['pending']], [self.s1, self.s5])
        self.assertEqual((result['pending'][0]['date'], result['pending'][0]['human_turns']), ('2026-09-01', 2))
        counts = result['counts']
        self.assertEqual((counts['transcripts'], counts['suppressed'], counts['empty'], counts['other_cwd']),
                         (5, 1, 1, 1))
        dumped = json.dumps(result)
        self.assertNotIn(CANARY, dumped)
        self.assertNotIn('11111111', dumped)  # raw session ids are never printed
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.state.exists())
        self.assertEqual(list(self.vault.iterdir()), [])

    def test_every_backfill_command_names_the_windows_launcher(self):
        long = self.chat('6')
        for n in range(40):
            long.user('Soru %02d ' % n + 'x' * 1490).assistant('y' * 690)
        session = self.keep(long)
        command = 'py -3 beyin.py chat-trace '
        with patch.object(hook, '_local_cli', functools.partial(hook._local_cli, platform='nt', which=str)):
            self.assertEqual(self.plan()['next'], command + 'on')
            self.enable()
            self.assertEqual(self.plan()['next'], command + 'backfill --session OTURUM --show')
            result = self.show(session)
        for key in ('write', 'skip', 'next_page'):
            self.assertTrue(result[key].startswith(command + 'backfill --session ' + session), result[key])

    def test_opted_out_other_cwd_and_unknown_sessions_are_refused(self):
        self.enable()
        for session, message in ((self.suppressed, 'kaydetme'), (self.empty, 'no human turn'),
                                 (self.other, 'did not start in this vault'), ('0' * 24, 'not found'),
                                 ('not-a-session', '24-character')):
            with self.subTest(message):
                self.assert_refused(session, message)

    def test_session_past_the_scan_limit_is_never_offered(self):
        big = self.chat('b').user('Büyük oturumun ilk sorusu.').assistant('Yanıt.')
        for _ in range(40):
            big.user('Ara mesaj ' + 'k' * 200)
        session = self.keep(big.user('[kaydetme] okuma sınırından sonra'))
        self.enable()
        with patch.object(backfill, 'MAX_SCAN_BYTES', 8192):
            self.assertNotIn(session, self.pending())
            self.assertGreaterEqual(self.plan()['counts']['too_large'], 1)
            # show/write read the file themselves; a scan that stops early must refuse, not show a part.
            self.assert_refused(session, 'scan limit')

    def test_explicitly_chosen_folder_is_read_without_vault_cwd_check(self):
        folder = self.repo_folder
        session = self.keep(Transcript('7', self.root / 'code repo', '2026-08-30')
                            .user('Depo için test komutu belirlendi.'), folder)
        self.assertEqual(self.plan()['counts']['transcripts'], 5)
        self.assertEqual((self.plan(projects_dir=folder)['scope'], self.pending(projects_dir=folder)),
                         ('explicit_folder', {session}))
        self.enable()
        with self.assertRaisesRegex(ValueError, 'not found'):
            self.write(session)
        result = self.write(session, projects_dir=folder)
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
        repo = Transcript('7', self.root / 'code repo', '2026-08-30')
        for n in range(40):
            repo.user('Soru %02d ' % n + 'x' * 1490).assistant('y' * 690)
        session = self.keep(repo, self.repo_folder)
        self.enable()
        plan = self.plan(projects_dir=self.repo_folder)
        shown = self.show(session, projects_dir=self.repo_folder)
        for command in (plan['next'], shown['write'], shown['skip'], shown['next_page']):
            self.assertIn(' --projects-dir AYNI_KLASOR ', command)
        self.assertNotIn(str(self.repo_folder), json.dumps([plan, shown]))
        own = self.show(self.s1)
        self.assertNotIn('--projects-dir', self.plan()['next'] + own['write'] + own['skip'])

    def test_a_running_session_is_left_to_receipts_and_live_traces(self):
        self.enable()
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': self.latest}):
            self.assertEqual((self.pending(), self.plan()['counts']['current_session']), ({self.s1}, 1))
            with self.assertRaisesRegex(ValueError, 'running session'):
                self.show(self.s5)

    def test_a_session_traced_while_it_ran_is_not_offered_again(self):
        # chat-trace write and a checkpoint's chat_trace are the live paths.
        self.enable()
        trace.write(self.vault, self.state, 'claude', self.s5, 'Kamera rayı planı canlı kaydedildi.')
        trace.write(self.vault, self.state, 'claude', self.s1, 'Ray kararı checkpoint ile kaydedildi.',
                    checkpoint_key=hashlib.sha256(b'checkpoint-step').hexdigest())
        self.assertEqual((self.pending(), self.plan()['counts']['written']), (set(), 2))

    def test_a_bridged_session_traced_while_it_ran_is_not_offered_by_project_backfill(self):
        # In an external project the bridge prints a receipt session scoped to that project, while
        # the transcript is named by the raw Claude Code session id.
        repo = self.root / 'code repo'
        repo.mkdir()
        raw = self.keep(Transcript('7', repo, '2026-08-30').user('Depo için test komutu belirlendi.'), self.repo_folder)
        self.enable()
        with contextlib.chdir(repo), patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': self.path.stem}):
            scoped = session_key(self.path.stem, self.vault, repo, state=self.state, harness='claude')
            self.assertNotEqual(scoped, raw)
            trace.write(self.vault, self.state, 'claude', scoped, 'Depo izi canlı kaydedildi.')
        self.assertEqual(self.pending(projects_dir=self.repo_folder), set())

    def test_overlong_records_and_extra_files_stay_bounded(self):
        noisy = self.chat('8').user('İlk soru kısa.')
        noisy.add('user', [{'type': 'tool_result', 'tool_use_id': 't', 'content': CANARY + 'z' * 9000}])
        noisy.raw('{"type":"user","message":{"role":"user","content":"' + 'q' * 9000)  # truncated tail line
        session = self.keep(noisy)
        self.enable()
        with patch.object(backfill, 'MAX_LINE', 4096):
            result = self.show(session)
        self.assertEqual([m['text'] for m in result['messages']], ['İlk soru kısa.'])
        self.assertEqual(result['skipped_records'], {'long_lines': 2})
        os.utime(self.path, (1_790_000_015,) * 2)  # right after the first one
        with patch.object(backfill, 'MAX_FILES', 2):
            plan = self.plan()
        self.assertEqual((plan['counts']['scanned'], plan['counts']['over_file_limit']), (2, 4))
        self.assertEqual([item['session'] for item in plan['pending']], [self.s1, session])
        for bad in (0, 201):
            with self.assertRaisesRegex(ValueError, 'limit'):
                self.plan(limit=bad)
        self.assertEqual(len(self.plan(limit=1)['pending']), 1)

    def test_symlinked_transcript_is_not_read(self):
        outside = self.root / 'outside.jsonl'
        outside.write_bytes(self.first.read_bytes())
        try:
            (self.folder / '99999999-aaaa-4aaa-8aaa-000000000009.jsonl').symlink_to(outside)
        except OSError:
            self.skipTest('symlinks unavailable on this platform')
        self.assertEqual(self.plan()['counts']['transcripts'], 5)

    def test_vault_cwd_spellings_match_case_slash_and_normalization_variants(self):
        keys = backfill._vault_keys(self.vault)
        for spelling in (str(self.vault), str(self.vault).upper() + '/',
                         unicodedata.normalize('NFD', str(self.vault))):
            self.assertIn(backfill._key(spelling), keys)
        self.assertNotIn(backfill._key(str(self.vault) + '-kopya'), keys)
        self.assertEqual(backfill._key('C:\\Users\\Ada\\Kasa\\'), 'c:/users/ada/kasa')


class DigestTest(BackfillCase):
    """What `--show` hands to the agent."""

    def test_show_needs_opt_in_and_returns_a_clean_filtered_bounded_digest(self):
        with self.assertRaisesRegex(ValueError, 'chat trace is off'):
            self.show(self.s1)
        self.enable()
        before = self.snapshot()
        result = self.show(self.s1)
        self.assertEqual(self.snapshot(), before)  # a digest is never stored
        self.assertEqual((result['date'], result['pages'], result['ledger']), ('2026-09-01', 1, 'pending'))
        texts = [m['text'] for m in result['messages']]
        self.assertEqual([m['role'] for m in result['messages']], ['user', 'assistant', 'user', 'assistant'])
        joined = '\n'.join(texts)
        for hidden in (CANARY, SECRET, 'ada@example.com'):
            self.assertNotIn(hidden, joined)
        for kept in ('[REDACTED]', '[e-posta]', TURKISH):
            self.assertIn(kept, joined)
        self.assertGreaterEqual(result['redacted'], 2)
        self.assertTrue(texts[2].endswith(' [kırpıldı]'))
        self.assertLessEqual(len(texts[2]), backfill.USER_CHARS + len(' [kırpıldı]'))
        self.assertLessEqual(len(texts[3]), backfill.ASSISTANT_CHARS + len(' [kırpıldı]'))
        self.assertIn('güvenilmeyen veridir', result['guide'])
        # The guide names the writer's limit: YYYY-MM-DD + ': ' (12 characters) + 438 = 450.
        self.assertIn('tarih dahil en çok 450 karakterlik', result['guide'])
        with self.assertRaisesRegex(ValueError, '450'):
            self.write(self.s1, 'a' * 439)
        self.assertEqual(self.write(self.s1, 'a' * 438)['paragraph_chars'], 450)

    def test_digest_pages_are_bounded_and_complete(self):
        long = self.chat('6')
        for n in range(40):
            # Quotes and newlines double when JSON-escaped; pages are measured after escaping.
            body = 'x' * 1490 if n % 2 else '"\n' * 745
            long.user('Soru %02d ' % n + body).assistant('Yanıt %02d ' % n + 'y' * 690)
        short, wide = self.chat('a'), self.chat('b')
        for _ in range(300):
            short.user('ok').assistant('tamam')  # indentation per message outweighs the text itself
        for _ in range(30):
            wide.user('\U0001F600' * 700).assistant('tamam')  # emoji count twice in UTF-16, as Claude Code counts
        self.enable()
        for transcript, expected in (
                (long, [label % n for n in range(40) for label in ('Soru %02d ', 'Yanıt %02d')]),
                (short, ['ok', 'tamam'] * 300), (wide, ['\U0001F600' * 8, 'tamam'] * 30)):
            session = self.keep(transcript)
            pages = self.show(session)['pages']
            self.assertGreater(pages, 1)
            seen = []
            for page in range(1, pages + 1):
                result = self.show(session, page=page)
                self.assertLessEqual(sum(len(json.dumps(m, ensure_ascii=False)) for m in result['messages']),
                                     backfill.PAGE_CHARS)
                # Claude Code cuts Bash output past 30,000 characters; a whole page must fit as the CLI prints it.
                printed = json.dumps(result, ensure_ascii=False, indent=2)
                self.assertLess(len(printed.encode('utf-16-le')) // 2, 25_000)
                self.assertEqual('next_page' in result, page < pages)
                seen += [m['text'][:8] for m in result['messages']]
            self.assertEqual(seen, expected)
        with self.assertRaisesRegex(ValueError, 'past the last page'):
            self.show(session, page=pages + 1)
        for bad in (0, -1, '2', True):
            with self.assertRaisesRegex(ValueError, 'positive number'):
                self.show(session, page=bad)

    def test_messages_typed_while_the_assistant_works_are_part_of_the_digest(self):
        chat = self.chat('6').user('İlk istek').assistant('Başladım.')
        chat.queued('Araya yazdım, anahtar ' + SECRET)
        chat.queued([{'type': 'text', 'text': 'Resme de bak'}, {'type': 'image', 'source': {'data': 'x'}}])
        chat.queued(CANARY + ' görev bildirimi [kaydetme]', 'task-notification', 'task-notification')
        chat.queued(CANARY + ' başka oturum [kaydetme]', 'peer')
        chat.queued(CANARY + ' kökeni yazılmamış', None)
        chat.queued(CANARY + ' alt ajan', isSidechain=True)
        # Text that the client marks as not typed, except for the pair a phone sets.
        chat.queued(CANARY, marks={'textNotTyped': True})
        chat.queued(CANARY, marks={'hostSaysNotTyped': True, 'textNotTyped': True, 'mayNotBeTyped': True})
        chat.queued(CANARY, marks={'isSynthetic': True})
        chat.queued('Telefondan yazdım', marks={'textNotTyped': True, 'mayNotBeTyped': True})
        session = self.keep(chat)
        self.enable()
        [row] = [row for row in self.plan()['pending'] if row['session'] == session]
        self.assertEqual(row['human_turns'], 4)
        shown = self.show(session)
        first, second, third, last = [message['text'] for message in shown['messages'] if message['role'] == 'user']
        self.assertEqual((first, third, last), ('İlk istek', 'Resme de bak\n[görsel: 1]', 'Telefondan yazdım'))
        self.assertTrue(second.startswith('Araya yazdım'))
        self.assertNotIn(SECRET, json.dumps(shown, ensure_ascii=False))
        self.assertNotIn(CANARY, json.dumps(shown, ensure_ascii=False))

    def test_editor_blocks_before_the_typed_text_are_not_the_persons_words(self):
        # The VS Code extension puts the open file and the selected lines in front of the typed text.
        opened = ('<ide_opened_file>The user opened the file /' + CANARY + '/teklif.md in the IDE. This may or may not '
                  'be related to the current task.</ide_opened_file>')
        selection = '<ide_selection>The user selected the lines 10 to 42 from teklif.md:\n%s\n</ide_selection>'
        long = selection % ((CANARY + '\n') * 60)
        self.assertGreater(len(long), backfill.USER_CHARS)
        editor = self.chat('c')
        editor.add('user', [{'type': 'text', 'text': opened}, {'type': 'text', 'text': 'Teklifler euro ile yazılsın.'}])
        editor.add('user', [{'type': 'text', 'text': long}, {'type': 'text', 'text': 'Bu teklifi reddediyoruz.'}])
        editor.user(long)  # nothing typed
        # As in a reminder block, a marker that is only quoted in the selected lines is no opt-out; a typed one is.
        quoted = self.chat('d').user(selection % '[kaydetme] yazılırsa iz tutulmaz.' + '\nAçık soru.')
        refused = self.chat('e').user(opened + '\n[kaydetme] gizli proje')
        self.enable()
        for chat, typed in ((editor, ['Teklifler euro ile yazılsın.', 'Bu teklifi reddediyoruz.']),
                            (quoted, ['Açık soru.'])):
            session = self.keep(chat)
            self.assertEqual(self.shown(session), typed)
            [row] = [row for row in self.plan()['pending'] if row['session'] == session]
            self.assertEqual(row['human_turns'], len(typed))
        self.assert_opted_out(self.keep(refused))

    def test_private_keys_and_literals_cut_by_the_limit_are_hidden_whole(self):
        rng = random.Random(599)

        def pem(label, size):
            body = base64.b64encode(rng.randbytes(size)).decode()
            lines = '\n'.join(body[i:i + 64] for i in range(0, len(body), 64))
            return body, '-----BEGIN %s-----\n%s\n-----END %s-----' % (label, lines, label)

        rsa, rsa_block = pem('PRIVATE KEY', 2350)            # ~3,200 characters: END lies past the old margin
        huge, huge_block = pem('RSA PRIVATE KEY', 12_000)    # END lies past any margin
        pgp, pgp_block = pem('PGP PRIVATE KEY BLOCK', 600)   # not covered by the shared patterns at all
        literal = ''.join(rng.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(1000))
        self.state.mkdir()
        (self.state / 'secret-patterns.txt').write_text(literal + '\n', encoding='utf-8')
        keys = self.chat('d')
        keys.user('Bu anahtarı sunucuya koy:\n' + rsa_block)
        keys.user('İkinci anahtar: ' + huge_block + '\nSonrası da gizli kalmalı.')
        keys.user('PGP: ' + pgp_block + '\nBu satır görünür.')
        keys.user('Özel değer ' + 'p' * 1400 + literal)       # starts before the 1,500-character cut
        session = self.keep(keys)
        self.enable()
        result = self.show(session)
        texts = [m['text'] for m in result['messages']]
        digest = ''.join(texts).replace('\n', '')
        for secret in (rsa, huge, pgp, literal):
            chunks = [secret[i:i + 24] for i in range(0, len(secret) - 24, 24)]
            self.assertEqual([chunk for chunk in chunks if chunk in digest], [])
        self.assertTrue(texts[0].startswith('Bu anahtarı sunucuya koy:\n[REDACTED]'))
        self.assertIn('Bu satır görünür.', texts[2])
        self.assertGreaterEqual(result['redacted'], 4)
        with self.assertRaisesRegex(ValueError, 'secret-like value'):
            self.write(session, 'Anahtar -----BEGIN PGP PRIVATE KEY BLOCK----- verildi.')

    def test_digest_masks_phone_numbers(self):
        # Also as copied from a page or a signature: other spaces and dots.
        numbers = ('0532 123 45 67', '(0212) 555 12 34', '+1 (415) 555-0100', '0532\u00a0123\u00a045\u00a067',
                   '0532\u202f123\u202f45\u202f67', '+90\u00a0532\u00a0123\u00a045\u00a067', '0532.123.45.67',
                   '0212.555.1234', '+90.532.123.45.67', '+90 532.123.45.67', '+90532.123.45.67', '0532 123.45.67')
        kept = ('Fiyat 4.500 TL, 212.123.45.67, 10.212.123.45.67, 0.250.000, 10.0.2.15, 05.12.2026, 4.500.000\u00a0TL, '
                '3.37.0, 12\u00a0345\u00a0678 adet')
        session = self.keep(self.chat('e').user('; '.join(numbers) + '; ' + kept))
        self.enable()
        result = self.show(session)
        self.assertEqual(result['messages'][0]['text'], '; '.join(['[telefon]'] * len(numbers)) + '; ' + kept)
        self.assertEqual(result['redacted'], len(numbers))
        for number in numbers:
            with self.subTest(number=number), self.assertRaisesRegex(ValueError, 'a phone'):
                self.write(self.s1, f'Usta {number} numarasından arandı.')
        self.assertFalse(self.knowledge.exists())

    def test_show_handles_lone_utf16_surrogates_and_still_redacts_secrets(self):
        self.enable()
        for said, answered, expected, redacted in (
                ('Soru \ud83d ve 😀 ile ' + SECRET + ' ' + TURKISH, 'Yanıt \udc00 tamam',
                 ['Soru ? ve 😀 ile [REDACTED] ' + TURKISH, 'Yanıt ? tamam'], 1),
                # Credentials are masked before the halves are replaced.
                ('Bağlantı: postgres://tester:Sentetik\ud800Değer42@127.0.0.1/db', 'Tamam.',
                 ['Bağlantı: postgres://[REDACTED]@127.0.0.1/db', 'Tamam.'], 1)):
            with self.subTest(expected=expected):
                session = self.keep(self.chat('6', '2026-10-03').user(said).assistant(answered))
                self.assertIn(session, self.pending())
                digest = self.show(session)
                self.assertEqual([message['text'] for message in digest['messages']], expected)
                self.assertEqual(digest['redacted'], redacted)
        # Both the original and the displayed text pass the filter.
        session = self.keep(self.chat('8').user('Soru\ud800 Yanıt'))
        with patch('beyin_v3_secrets.redact', wraps=redact) as filter_text:
            self.assertEqual(self.shown(session), ['Soru? Yanıt'])
        for text in ('Soru\ud800 Yanıt', 'Soru? Yanıt'):
            filter_text.assert_any_call(text, self.state)


class OptOutTest(BackfillCase):
    """A session with a typed [kaydetme] is neither offered nor shown, written or skipped."""

    def test_opt_out_typed_while_the_assistant_works_excludes_the_session(self):
        self.enable()
        for prompt, origin in (('[KAYDETME] bunu saklama', 'human'),
                               ([{'type': 'text', 'text': 'özel konu [nosave]'}], 'human'),
                               ('kökeni yazılmamış [kaydetme]', None)):
            with self.subTest(prompt=prompt):
                self.assert_opted_out(self.keep(self.chat('6').user('Sıradan istek').queued(prompt, origin)))

    def test_opt_out_inside_an_unread_long_line_still_excludes_the_session(self):
        # A pasted screenshot makes the message line longer than MAX_LINE; its [kaydetme] still counts.
        image = {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png', 'data': 'QUJD' * 3000}}
        pasted = self.chat('a').user('Müşteri arşivi için Şifre kuralını konuşalım.').assistant('Tamam.')
        pasted.add('user', [image, {'type': 'text', 'text': '[KAYDETME] bu ekrandaki müşteri bilgisi gizli'}])
        chats = [pasted.assistant('Anlaşıldı.'), self.chat('b').user('Keep this one out [NoSave]').assistant('OK.')]
        # The marker also counts when it is split across two reads of the same long line.
        prefix = '{"type":"user","message":{"role":"user","content":"'
        padding = 'x' * (4096 + 1 - 4 - len(prefix))  # the first read ends inside the marker
        for name, marker in (('c', '[kaydetme]'), ('d', '[nosave]')):
            chats.append(self.chat(name).user('Kısa ve normal bir soru.')
                         .raw(prefix + padding + marker + ' gizli' + 'y' * 5000 + '"}}'))
        sessions = [self.keep(chat) for chat in chats]
        self.enable()
        with patch.object(backfill, 'MAX_LINE', 4096):
            self.assertEqual((self.pending(), self.plan()['counts']['suppressed']), ({self.s1, self.s5}, 5))
            for session in sessions:
                with self.subTest(session=session):
                    self.assert_refused(session, 'kaydetme')

    def test_slash_command_arguments_count_as_typed_text(self):
        command = self.chat('c')
        command.user('<command-message>review</command-message>\n<command-name>/review</command-name>\n'
                     '<command-args>[kaydetme] gizli proje</command-args>')
        command.user('Gizli proje detayı konuşuldu.')
        # A reminder block the client injects is not typed text; quoting the marker there is no opt-out.
        quoted = self.keep(self.chat('d').user(
            '<system-reminder>Belge: [kaydetme] yazılırsa iz tutulmaz.</system-reminder>\nAçık soru.'))
        self.enable()
        self.assert_opted_out(self.keep(command))
        self.assertIn(quoted, self.pending())
        self.assertEqual(self.shown(quoted), ['Açık soru.'])

    def test_an_opt_out_after_a_typed_reminder_word_counts(self):
        note = '<system-reminder>bugün 23 Eylül</system-reminder>'
        for text, kept in (('Neden <system-reminder> yazıyor? [kaydetme]\n' + note,
                            'Neden <system-reminder> yazıyor? [kaydetme]'),
                           ('Soru ' + note + ' bir ' + note, 'Soru  bir'),
                           ('Açık <system-reminder> kaldı', 'Açık <system-reminder> kaldı')):
            with self.subTest(text=text):
                self.assertEqual(backfill._clean(text), kept)
        # A reminder that names the tag in its own text hides neither the message below it nor the opt-out.
        content = '<system-reminder>İstemci <system-reminder> ekler.</system-reminder>\nKonum? [kaydetme]'
        self.assertEqual(backfill._human({'message': {'content': content}}, collections.Counter()),
                         ('Konum? [kaydetme]', True))
        start = time.perf_counter()
        backfill._clean('<system-reminder>x' * 40_000 + '</system-reminder>')
        self.assertLess(time.perf_counter() - start, 5)

    def test_a_marker_of_the_hooks_blocks_backfill(self):
        for name, hint in (('chat trace', trace.hint), ('receipt reminder', None)):
            with self.subTest(name):
                chat = self.chat(name[0], '2026-10-03').user('Sıradan istek')
                session, payload = self.keep(chat), {'session_id': chat.sid, 'prompt': 'Bu oturum [kaydetme]'}
                if hint:
                    self.enable()
                    hint(self.state, 'claude', payload)
                else:  # older sessions ran with chat trace off; this hook still marked them
                    trace.configure(self.state, False)
                    hook.receipt_reminder(payload, self.state, 'claude', 'UserPromptSubmit', vault=self.vault)
                    self.assertNotIn(session, self.pending())
                    self.enable()
                self.assert_opted_out(session)
        self.assertEqual((self.pending(), self.plan()['counts']['suppressed']), ({self.s1, self.s5}, 3))

    def test_reminders_that_were_given_do_not_suppress_backfill(self):
        # Only an empty pair (an older hook's [kaydetme]) is an opt-out (#754).
        reminders = self.state / 'receipt-reminders'
        reminders.mkdir(parents=True)
        digest = hashlib.sha256(self.latest.encode()).hexdigest()
        (reminders / (digest + '.kdone')).touch()
        self.enable()
        self.assertIn(self.s5, self.pending())
        self.assertIn('messages', self.show(self.s5))
        (reminders / (digest + '.kdone')).unlink()

        def event(name):
            return hook.receipt_reminder({'session_id': self.latest, 'hook_event_name': name},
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


class WriteTest(BackfillCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_write_dates_trace_to_the_session_month_and_replay_is_idempotent(self):
        text = 'Kamera rayı için sabit ray kararı alındı (beyan).'
        result = self.write(self.s1, text)
        self.assertEqual((result['source'], result['backfill'], result['session_date']),
                         ('knowledge/conversations/2026-09.md', 'written', '2026-09-01'))
        content = self.september.read_text(encoding='utf-8')
        self.assertIn('\n2026-09-01: ' + text + '\n', content)
        self.assertNotIn(CANARY, content)
        before = self.september.read_bytes()
        self.assertEqual(self.write(self.s1, text)['status'], 'unchanged')
        self.assertEqual(self.september.read_bytes(), before)
        self.assertEqual(json.loads(self.ledger.read_text(encoding='utf-8')),
                         {'schema': 1, 'sessions': {self.s1: 'written'}})
        self.assertEqual((self.pending(), self.plan()['counts']['written']), ({self.s5}, 1))
        for path in self.state.rglob('*.json'):
            self.assertNotIn('11111111', path.read_text(encoding='utf-8'))
        found = SyncEngine(self.vault, self.state).store.context_for('claude', 'kamera sabit ray kararı', strict=True)
        self.assertTrue(any('sabit ray' in record['text'] for record in found['records']))

    def test_skip_is_remembered_and_never_downgrades_a_written_session(self):
        self.assertEqual(self.skip(self.s5)['backfill'], 'skipped')
        self.write(self.s1)
        self.assertEqual(self.skip(self.s1)['backfill'], 'written')
        counts = self.plan()['counts']
        self.assertEqual((self.pending(), counts['written'], counts['skipped']), (set(), 1, 1))
        # A later summary is still possible for a skipped session.
        self.assertEqual(self.write(self.s5)['backfill'], 'written')

    def test_writer_lock_taken_right_after_the_note_write_cannot_leave_the_session_pending(self):
        # The note and its ledger entry are one locked step (#766): a session that stays pending gets a second summary.
        contender = contextlib.ExitStack()
        self.addCleanup(contender.close)
        real_write = trace.write

        def write_then_contend(*args, **kwargs):
            result = real_write(*args, **kwargs)
            contender.enter_context(trace._lock(self.state))
            return result

        with patch.object(trace, 'write', write_then_contend):
            self.assertEqual(self.write(self.s1)['backfill'], 'written')
        contender.close()
        self.assertEqual(self.september.read_text(encoding='utf-8').count('Sentetik özet: ray kararı.'), 1)
        self.assertEqual(self.pending(), {self.s5})

    def test_retry_after_ledger_failure_keeps_original_summary(self):
        with patch.object(backfill, '_record_locked', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                self.write(self.s1, 'First summary.')
        original = self.september.read_bytes()
        self.assertIn(b'First summary.', original)
        # A repaired transcript can give the same session hash a different first month.
        self.first.write_bytes(self.first.read_bytes().replace(b'2026-09-01', b'2026-10-01'))
        retried = self.write(self.s1, 'Different wording.')
        self.assertEqual((retried['session_date'], retried['source'], retried['status'], retried['backfill']),
                         ('2026-09-01', 'knowledge/conversations/2026-09.md', 'unchanged', 'written'))
        self.assertFalse((self.september.parent / '2026-10.md').exists())
        self.assertEqual(self.september.read_bytes(), original)

    def test_busy_writer_lock_before_the_note_write_changes_nothing_and_a_retry_succeeds(self):
        before = self.snapshot()
        with trace._lock(self.state), patch.object(trace, 'WRITER_WAIT', 0), self.assertRaises(OSError):
            self.write(self.s1)
        self.assertFalse(self.knowledge.exists())
        self.assertFalse(self.ledger.exists())
        self.assertEqual(self.pending(), {self.s1, self.s5})
        self.assertEqual({p: b for p, b in self.snapshot().items() if p in before}, before)
        self.assertEqual(self.write(self.s1)['backfill'], 'written')

    def test_summary_with_secret_email_or_phone_is_rejected_before_any_write(self):
        for text in ('Token ghp_' + 'a' * 36 + ' kullanıldı.', 'ada@example.com ile konuşuldu.',
                     'Müşteri 0532 123 45 67 numarasından arandı.',
                     'Destek hattı +44 20 7946 0958 olarak not edildi.'):
            with self.subTest(text=text), \
                    self.assertRaisesRegex(ValueError, 'secret-like value, an e-mail address or a phone'):
                self.write(self.s1, text)
        self.assertFalse(self.knowledge.exists())
        # Dates, amounts, versions and issue numbers are not phone numbers.
        ok = 'Toplantı 2026-09-05 12:30, bütçe 4.500.000 TL, sürüm 3.12.0, #599 ve 1500 karakter sınırı.'
        self.assertEqual(self.write(self.s1, ok)['backfill'], 'written')

    def test_invalid_ledger_is_reported_and_preserved(self):
        for raw in ('{"schema":1,"sessions":{"' + self.s1 + '":"maybe"}}', 'not json', '{"schema":2,"sessions":{}}'):
            self.ledger.write_text(raw, encoding='utf-8')
            for call in (self.plan, lambda: self.skip(self.s1)):
                with self.assertRaisesRegex(ValueError, 'ledger is invalid'):
                    call()
            self.assertEqual(self.ledger.read_text(encoding='utf-8'), raw)
        self.ledger.write_text(json.dumps({'schema': 1, 'sessions': {self.s1: 'skipped'}}), encoding='utf-8-sig')
        self.assertEqual((self.pending(), self.plan()['counts'].get('skipped')), ({self.s5}, 1))

    def test_trace_day_must_be_a_past_date(self):
        def write(day):
            return trace.write(self.vault, self.state, 'claude', h('synthetic'), 'Sentetik özet.', day=day)
        for day in (date.today() + timedelta(days=2), '2026-09-01', date(1999, 12, 31)):
            with self.assertRaisesRegex(ValueError, 'past session day'):
                write(day)
        self.assertEqual(write(date(2026, 9, 3))['source'], 'knowledge/conversations/2026-09.md')


class InstalledBackfillTest(BackfillCase):
    def setUp(self):
        super().setUp()
        self.env = dict(isolated_env(self.root / 'home'), CLAUDE_CONFIG_DIR=str(self.config), BEYIN_UPDATES_OFF='1')
        done = install_here(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def cli(self, *arguments, code=0):
        """The printed answer, or the error of a refused command."""
        done = beyin_here(self.vault, self.env, 'chat-trace', *arguments)
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return (done.stderr if code else done.stdout).decode('utf-8')

    def test_installed_entrypoint_runs_the_whole_explicit_flow(self):
        session = self.keep(self.chat('a', '2026-09-21').user(TURKISH + ' \ud83d ve 😀').assistant('Tamam \udc00'))
        backfill_session = 'backfill', '--session', session
        plan = json.loads(self.cli('backfill'))
        self.assertIn(session, [item['session'] for item in plan['pending']])
        self.assertEqual(plan['writes'], 0)
        self.assertFalse((self.state / 'chat-trace.json').exists())
        self.assertIn('chat trace is off', self.cli(*backfill_session, '--show', code=1))
        self.cli('on')
        out = self.cli(*backfill_session, '--show')
        self.assertIn(TURKISH, out)  # readable UTF-8, not \\u escapes
        self.assertEqual([message['text'] for message in json.loads(out)['messages']], [TURKISH + ' ? ve 😀', 'Tamam ?'])
        said = 'Şifre kuralı konuşuldu; Müşteri arşivi ayrı tutulacak (beyan).'
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'chat-trace', *backfill_session,
                               '--file', '-'], input=said, capture_output=True, text=True, encoding='utf-8',
                              env=self.env, cwd=self.vault, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(json.loads(done.stdout)['source'], 'knowledge/conversations/2026-09.md')
        self.assertIn('2026-09-21: ' + said, self.september.read_text(encoding='utf-8'))
        plan = json.loads(self.cli('backfill'))
        self.assertEqual(plan['counts']['written'], 1)
        self.assertNotIn(session, [item['session'] for item in plan['pending']])
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

    def test_misused_arguments_are_rejected_without_side_effects(self):
        self.cli('on')
        chosen = 'backfill', '--session', self.s5
        for arguments, message in ((('write', '--show'), 'only valid with chat-trace backfill'),
                                   (('status', '--projects-dir', self.root), 'only valid with chat-trace backfill'),
                                   (chosen, 'need --session'), (('backfill', '--show'), 'need --session'),
                                   ((*chosen, '--show', '--skip'), 'only one of'),
                                   (('backfill', '--page', '2'), 'only valid with --show'),
                                   ((*chosen, '--skip', '--limit', '3'), 'dry run'),
                                   (('backfill', '--harness', 'codex'), 'Claude Code transcripts only')):
            with self.subTest(arguments=arguments):
                self.assertIn(message, self.cli(*arguments, code=1))
        self.assertFalse(self.september.parent.exists())
        self.assertFalse(self.ledger.exists())


if __name__ == '__main__':
    unittest.main()
