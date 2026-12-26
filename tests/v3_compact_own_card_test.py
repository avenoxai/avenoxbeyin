#!/usr/bin/env python3
"""After compaction a session gets its own handoff card back, not only the newest one."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import isolated_env, patient_hook

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
sys.path.insert(0, str(SCRIPTS))

SESSION = 'own-card-session'
SHORT = hashlib.sha256(SESSION.encode()).hexdigest()[:8]
MARKER = 'Next: re-render shot 25 with the arm out of frame (marker otter-own).'
HEADER = "This session's own handoff card"
UNIT = 'Çalışma ölçümü ığdır. '
ROOMY_MARKER = 'Next: marker otter-roomy.'
# The receipt header carries the wall clock to the minute; two openings may straddle a minute.
CLOCK = re.compile(r'now=[^;]*; ')
CHECKPOINT_HEADING = (f'## 2026-11-27 01:05 · video · {SHORT} <!-- beyin-checkpoint:{"a" * 64}:{"b" * 64} -->\n'
                      f'- {MARKER}\n<!-- /beyin-checkpoint:{"a" * 64} -->\n')


def last_session(own_first=False, filler=240):
    other = ('## 2026-11-27 01:30 · other · A parallel session wrote this card last · aaaaaaaa\n'
             '- What: parallel work. ' + 'Filler sentence for the newest card. ' * filler + '\n')
    own = (f'## 2026-11-27 01:05 · video · Rendered the second episode · {SHORT}\n'
           f'- What: rendered and sent the video.\n- {MARKER}\n')
    cards = own + '\n' + other if own_first else other + '\n' + own
    return '# Last session\n\n' + cards + '\n## Previous sessions\n- older\n'


def roomy_last_session():
    """Own card second, two older cards below it: a roomier budget can reapportion the card away."""
    return ('# Last session\n\n'
            '## 2026-11-27 01:30 · other · Parallel · aaaaaaaa\n- What: ' + UNIT * 20 + '\n\n'
            f'## 2026-11-27 01:05 · video · Own · {SHORT}\n- What: \n- {ROOMY_MARKER}\n\n'
            '## 2026-11-20 00:00 · old · Old 0 · cccccc00\n- ' + UNIT * 40 + '\n\n'
            '## 2026-11-21 01:00 · old · Old 1 · cccccc11\n- ' + UNIT * 40 + '\n\n'
            '## Previous sessions\n- older\n')


def own_handoff_card(*args, **kwargs):
    from beyin_v3_companion import own_handoff_card as find
    return find(*args, **kwargs)


class OwnHandoffCardTest(unittest.TestCase):
    def test_finds_the_session_card_below_the_top(self):
        card = own_handoff_card(last_session(), SHORT)
        self.assertIsNotNone(card)
        self.assertIn(MARKER, card)
        self.assertNotIn('parallel session', card)
        self.assertNotIn('Previous sessions', card)

    def test_top_card_is_already_in_the_opening(self):
        self.assertIsNone(own_handoff_card(last_session(own_first=True), SHORT))

    def test_unknown_or_short_session_finds_nothing(self):
        self.assertIsNone(own_handoff_card(last_session(), 'bbbbbbbb'))
        self.assertIsNone(own_handoff_card(last_session(), SHORT[:4]))

    def test_a_long_card_is_bounded(self):
        text = last_session().replace(MARKER, MARKER + ' ' + 'x' * 5000)
        card = own_handoff_card(text, SHORT, limit=600)
        self.assertLessEqual(len(card), 700)
        self.assertIn('[truncated: read source]', card)

    def test_a_checkpoint_card_heading_still_names_the_session(self):
        # `beyin.py checkpoint` puts its replay marker after the digest in the heading.
        text = last_session().split('## 2026-11-27 01:05', 1)[0] + CHECKPOINT_HEADING
        card = own_handoff_card(text, SHORT)
        self.assertIsNotNone(card)
        self.assertIn(MARKER, card)


class CompactHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-compact-card-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault = root / 'vault'
        self.state = root / 'state'
        self.companion = self.vault / '🔮 850-Companion'
        self.companion.mkdir(parents=True)
        self.env = isolated_env(root / 'home')
        self.write(last_session())

    def write(self, text):
        (self.companion / 'Last-Session.md').write_text(text, encoding='utf-8', newline='\n')
        from beyin_v3_sync import SyncEngine
        SyncEngine(self.vault, self.state).sync()

    def opening(self, source):
        payload = {'hook_event_name': 'SessionStart', 'session_id': SESSION, 'source': source,
                   'event_id': 'evt-start', 'cwd': str(self.vault)}
        result = subprocess.run([sys.executable, str(patient_hook(self.vault.parent, HOOK)), '--vault', str(self.vault), '--state', str(self.state),
                                 '--harness', 'claude'], input=json.dumps(payload), capture_output=True,
                                text=True, encoding='utf-8', env=self.env, check=True, timeout=120)
        return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_compaction_brings_back_the_session_card(self):
        text = self.opening('compact')
        self.assertIn(HEADER, text)
        self.assertIn(MARKER, text)
        self.assertLessEqual(len(text.encode('utf-16-le')) // 2, 10000)

    def test_compaction_brings_back_the_session_receipt(self):
        # A parallel session wrote the newest receipt: this session lost its own result and got the other's.
        from beyin_v3_parallel import receipt_session
        from beyin_v3_sync import SyncEngine
        self.write(last_session(filler=2))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        (self.vault / 'plan.md').write_text('Plan.\n', encoding='utf-8')
        engine.sync()
        engine.receipt('ortak', 'Paralel oturumun işi bitti.', ['plan.md'], 'claude', session='paralel')
        self.assertIn('Paralel oturumun işi bitti.', self.opening('compact'))  # nothing of its own yet
        engine.receipt('kendi', 'Menü altta kalacak. Açık: form ekranı.', ['plan.md'], 'claude',
                       session=receipt_session(SESSION))
        engine.receipt('ortak-2', 'Paralel oturum bir iş daha bitirdi.', ['plan.md'], 'claude', session='paralel')
        text = self.opening('compact')
        self.assertIn('Menü altta kalacak. Açık: form ekranı.', text)
        self.assertNotIn('Paralel oturum bir iş daha bitirdi.', text)
        self.assertIn('Paralel oturum bir iş daha bitirdi.', self.opening('startup'))

    def test_a_fresh_start_is_unchanged(self):
        self.assertNotIn(HEADER, self.opening('startup'))

    def test_a_private_last_session_stays_out(self):
        # The opening never shows a private Last-Session.md; the compact card must not either.
        self.write('---\nvisibility: private\n---\n' + last_session())
        text = self.opening('compact')
        self.assertNotIn(HEADER, text)
        self.assertNotIn(MARKER, text)

    def test_a_card_the_opening_already_shows_is_not_repeated(self):
        self.write(last_session(filler=2))
        text = self.opening('compact')
        self.assertEqual(text.count(MARKER), 1)
        self.assertNotIn(HEADER, text)

    def test_a_card_in_a_crlf_file_is_not_repeated_either(self):
        # The opening shows the file with LF line ends (#1847); the card has to be compared the same way.
        self.write(last_session(filler=2).replace('\n', '\r\n'))
        text = self.opening('compact')
        self.assertEqual(text.count(MARKER), 1)
        self.assertNotIn(HEADER, text)

    def test_a_card_the_opening_already_shows_costs_no_opening_room(self):
        # #1409: the room reserved for the copy came back only after the opening was drawn,
        # so a later card was cut shorter than in a fresh start.
        third = ('## 2026-11-26 12:00 · older · An older card · cccccccc\n- '
                 + 'Third card sentence. ' * 400 + '\n')
        self.write(last_session(filler=2).replace('\n## Previous sessions',
                                                  '\n' + third + '\n## Previous sessions'))
        startup, compact = self.opening('startup'), self.opening('compact')
        self.assertEqual(compact.count(MARKER), 1)
        self.assertNotIn(HEADER, compact)
        self.assertEqual(CLOCK.sub('', compact), CLOCK.sub('', startup))

    def test_a_roomier_opening_over_the_client_measure_keeps_the_copy(self):
        # A roomier opening over Claude Code's UTF-16 measure is drawn again smaller, which can
        # cut the card; the copy then has to stay, or the session loses its open step (#1420).
        (self.state / 'companion-context.json').write_text('{"schema": 1, "context_chars": 9500}',
                                                          encoding='utf-8', newline='\n')
        own = f'## 2026-11-27 01:05 · video · Rendered the second episode · {SHORT}\n- {MARKER}\n'
        for filler in (380, 430, 480):
            with self.subTest(filler=filler):
                other = ('## 2026-11-27 01:30 · other · A parallel session wrote this card last · aaaaaaaa\n'
                         '- What: parallel work. ' + ('Filler ' + '\U0001F3AC' * 8 + '. ') * filler + '\n')
                self.write('# Last session\n\n' + other + '\n' + own + '\n## Previous sessions\n- older\n')
                text = self.opening('compact')
                self.assertEqual(text.count(MARKER), 1)
                self.assertLessEqual(len(text.encode('utf-16-le')) // 2, 10000)

    def budget(self, chars):
        (self.state / 'companion-context.json').write_text(json.dumps({'schema': 1, 'context_chars': chars}),
                                                          encoding='utf-8', newline='\n')

    def test_a_roomier_opening_that_drops_the_card_keeps_the_first_one(self):
        # One-line rules fit whole only in the roomier budget and push the card out of it;
        # the first opening and its card stay (#1420).
        (self.companion / 'Kurallar.md').write_text(
            '# Kurallar\n\n' + ''.join(f'- Kural {k}: {UNIT.strip()}\n' for k in range(120)),
            encoding='utf-8', newline='\n')
        self.write(roomy_last_session())
        for chars in range(4943, 5059, 23):
            with self.subTest(chars=chars):
                self.budget(chars)
                self.assertEqual(self.opening('compact').count(ROOMY_MARKER), 1)

    def test_usage_records_belong_to_the_shown_opening(self):
        # The roomier opening can add a knowledge map the first one left out; usage is
        # recorded for the text shown, not for the first render (#1420).
        knowledge = self.vault / 'knowledge'
        knowledge.mkdir()
        (knowledge / 'index.md').write_text('# Index\n\n' + ''.join(f'- [[topic-{k}]] {UNIT}\n' for k in range(50)),
                                            encoding='utf-8', newline='\n')
        self.write(roomy_last_session())
        usage = self.state / 'note-usage.sqlite3'
        for chars in range(1463, 1612, 37):
            with self.subTest(chars=chars):
                self.budget(chars)
                if usage.exists():
                    usage.unlink()
                text = self.opening('compact')
                self.assertEqual(text.count(ROOMY_MARKER), 1)
                shown = set(re.findall(r'\n\[(?:Related source|Knowledge map): ([^\]\n]+)\]\n', text))
                recorded = set()
                if usage.exists():
                    with closing(sqlite3.connect(usage)) as db:
                        recorded = {row[0] for row in db.execute('SELECT source FROM notes')}
                self.assertEqual(recorded, shown)

    def test_a_checkpoint_written_card_comes_back(self):
        from beyin_v3_checkpoint import run_checkpoint
        from beyin_v3_sync import SyncEngine
        self.write('# Last session\n\n## Previous sessions\n- older\n')
        sync = SyncEngine(self.vault, self.state)
        run_checkpoint(sync, self.vault, self.state, {'card': {'label': 'video', 'body': '- ' + MARKER}},
                       harness='claude', session=SESSION)
        path = self.companion / 'Last-Session.md'
        current = path.read_text(encoding='utf-8')
        newer = ('## 2099-01-01 09:00 · other · A parallel session wrote this card last · aaaaaaaa\n'
                 '- What: parallel work. ' + 'Filler sentence for the newest card. ' * 240 + '\n\n')
        self.write(current.replace('# Last session\n\n', '# Last session\n\n' + newer, 1))
        text = self.opening('compact')
        self.assertIn(HEADER, text)
        self.assertIn(MARKER, text)


if __name__ == '__main__':
    unittest.main()
