#!/usr/bin/env python3
"""A "where were we" question brings the handoff in time even when the vault is too slow to search (#1534)."""
from contextlib import closing
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
import beyin_v3_passage as passage
import beyin_v3_sync as sync

NOTES = 80
HANDOFF = 'Devir: mercek ölçüldü, sıradaki adım ayna.'
CLIENTS = ('claude', 'codex', 'antigravity', 'hermes')
QUESTIONS = ('nerede kalmıştık nebula kalibrasyonunda', 'son oturumda nebula kalibrasyonu için ne yaptık',
             'where did we leave the nebula kalibrasyon work')
NAMED = ('Tersane Feneri', 'Kuzey Limanı', 'Metero Kampanya', 'Sarnıç')
ASKING = ('{} konusunda nerede kalmıştık', 'son oturumda {} için ne yaptık', 'geçen sefer {} hakkında ne karar verdik',
          'where did we leave the {} work', 'last session {}', 'son oturumda {} üzerinde neler konuştuk',
          '{} işinde kaldığımız yer neresiydi', 'what did we work on in {}', 'what were we doing on {} last time')


class RecallDeadlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sandbox = tempfile.TemporaryDirectory(prefix='v3-recall-deadline-')
        cls.addClassCleanup(sandbox.cleanup)
        root = Path(sandbox.name).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        files = {f'notes/n{number}.md': f'Bahçe sulama notu {number}.\n' for number in range(NOTES)}
        files['notes/nebula.md'] = 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.\n'
        for name in NAMED:
            files[f'adli/{name}.md'] = f'---\ntitle: {name}\n---\nToplantı kısa sürdü, bütçe konuşuldu.\n'
        files['adli/genel.md'] = '# Genel\n\nTersane ile fener konuşuldu, tersane fener üzerinde durduk.\n'
        files['Companion/Last-Session.md'] = f'# Son oturum\n\n## 2026-12-20 10:00 · nebula · abcdef12\n{HANDOFF}\n'
        files['Companion/Threads.md'] = '# Threads\n\n## Active Threads\n### Nebula\nNext: aynayı ölç.\n'
        files['Companion/Core.md'] = '# Kimlik\nKısa ve açık konuşur.\n'
        for name, text in files.items():
            path = cls.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        result = sync.SyncEngine(cls.vault, cls.state).sync()
        if result['status'] != 'succeeded':
            raise AssertionError(result)

    def ask(self, prompt, harness='claude', budget=hook.HOOK_BUDGET, delay=0.0):
        """(context the client gets, notes read from disk) of the real prompt hook; each note takes `delay` to read."""
        read, original, output = [], Path.read_bytes, io.StringIO()

        def slow(path):
            if path.parent.name == 'notes':
                read.append(path.name)
                time.sleep(delay)
            return original(path)
        payload = dict(hook_event_name='UserPromptSubmit', session_id='recall', event_id=f'{time.time_ns()}',
                       prompt=prompt, cwd=str(self.vault))
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', harness]
        umask = os.umask(0o077)
        try:
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    patch.object(sys, 'stdout', output), patch.object(Path, 'read_bytes', slow), \
                    patch.object(hook, 'HOOK_BUDGET', budget), \
                    patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
                hook.main()
        finally:
            os.umask(umask)
        answer = json.loads(output.getvalue())
        if harness == 'antigravity':
            return '\n'.join(step['ephemeralMessage'] for step in answer['injectSteps']), read
        return answer['hookSpecificOutput']['additionalContext'], read

    def test_a_slow_vault_still_gets_the_handoff(self):
        # Reading every note would take four seconds; the hook has one. A large vault has no saved passages yet.
        # A disk that keeps no change time (FAT, exFAT): no signature is trusted there and every note is read.
        self.enterContext(patch.object(runtime, '_has_change_time', return_value=False))
        for harness, question in [*((client, QUESTIONS[0]) for client in CLIENTS), *(('claude', q) for q in QUESTIONS[1:])]:
            with self.subTest(harness=harness, question=question):
                text, read = self.ask(question, harness, budget=1.0, delay=0.05)
                self.assertLess(len(set(read)), NOTES)
                self.assertIn(HANDOFF, text)
                self.assertIn('Next: aynayı ölç.', text)
                self.assertIn('[Related notes: the search ran out of time]', text)
                self.assertNotIn('[Related source:', text)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_a_budget_spent_before_the_search_still_gets_the_handoff(self):
        text, read = self.ask(QUESTIONS[0], budget=0)
        self.assertEqual(read, [])
        self.assertIn(HANDOFF, text)

    def test_a_vault_that_is_fast_enough_gets_what_it_got_before(self):
        real = companion.context
        for question in QUESTIONS:
            with self.subTest(question):
                limited, _ = self.ask(question, budget=60)
                with patch.object(companion, 'context', lambda *args, **kwargs: real(*args, **dict(kwargs, deadline=None))):
                    unlimited, _ = self.ask(question, budget=60)
                clock = companion.re.compile(r'now=[^;]*; ')
                self.assertEqual(clock.sub('', limited), clock.sub('', unlimited))
                self.assertIn('[Related source: notes/nebula.md]', limited)
                self.assertNotIn('ran out of time', limited)

    def related(self, question, budget=8000, large=True, hook_in=None, deadline=None):
        """(text, the related sources in it, every search made) of one opening; hook_in(strict) runs after a search."""
        store, calls = runtime.MemoryStore(self.state, self.vault, read_only=True), []
        real = store.context_for

        def context_for(harness, query, **kwargs):
            calls.append((query, bool(kwargs.get('strict'))))
            self.assertEqual(kwargs.get('deadline'), deadline)  # no search may outlast the hook
            result = real(harness, query, **kwargs)
            if hook_in:
                hook_in(calls[-1][1])
            return result
        with patch.object(store, 'context_for', context_for), \
                patch.object(companion, 'RELATED_WHOLE_NOTES', -1 if large else companion.RELATED_WHOLE_NOTES):
            text = companion.context(store, budget, '0' * 24, 'claude', question, deadline=deadline)
        return text, companion.re.findall(r'\[Related source: ([^\]]+)\]', text), calls

    def test_the_topic_of_a_question_is_what_is_left_of_it(self):
        for question, topic in (
                ('son oturumda Sunucu Planı için ne yaptık', 'Sunucu Planı için'), ('NEREDE KALMIŞTIK Nebula', 'Nebula'),
                ('where did we leave the Metero Kampanya work', 'the Metero Kampanya work'), ('nerede kalmıştık', ''),
                ('Geçen seferki İstanbul gezisi', 'İstanbul gezisi'), ('last sessions on Metero', 'on Metero'),
                ('ﬁnans raporunda kaldığımız yer', 'ﬁnans raporunda'), ('son oturumda ne yaptık', ''),
                ('Bahçe nerede kaldıkları', 'Bahçe nerede kaldıkları')):
            with self.subTest(question):
                self.assertEqual(companion.recall_topic(question), topic)
                self.assertEqual(companion.relevant(question), topic != question)

    def test_recall_does_not_offer_unrelated_notes_matching_we_or_time(self):
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        for name, text in (('market', 'We owe Derya €14 for tape.'),
                           ('cake', 'Pear cake next time: 90g sugar.'),
                           ('billing', 'Subject line: Uferraum invoice and test print receipt.')):
            path = self.vault / f'notes/{name}.md'
            path.write_text(text, encoding='utf-8')
            self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        for large in (False, True):
            with self.subTest(large=large):
                text, related, _ = self.related('Where were we?', large=large)
                self.assertIn(HANDOFF, text)
                self.assertEqual(related, [])
                _, related, _ = self.related('What wording did I use for the subject line last time?', large=large)
                self.assertIn('notes/billing.md', related)
                self.assertNotIn('notes/cake.md', related)

    def test_english_recall_preserves_words_that_start_like_a_cue(self):
        for question, word in (('What did we download last time?', 'download'),
                               ('What was my namespace last session?', 'namespace')):
            with self.subTest(question):
                self.assertIn(word, companion.recall_topic(question))

    def test_a_question_about_my_preferences_still_finds_them(self):
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        for name, text in (('tercihler', '# Tercihler\n\nTercihlerim: kısa cevap, koyu tema.'),
                           ('prefs', '# Preferences\n\nMy preferences: dark theme.')):
            path = self.vault / f'notes/{name}.md'
            path.write_text(text, encoding='utf-8')
            self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        for question, name in (('tercihlerim neler', 'tercihler'), ('what are my preferences', 'prefs')):
            for large in (False, True):
                with self.subTest(question, large=large):
                    self.assertIn(f'notes/{name}.md', self.related(question, large=large)[1])

    def test_a_large_vault_delivers_the_note_a_question_names_as_a_small_one_does(self):
        delivered = 0
        for name in NAMED:
            for asking in ASKING:
                question = asking.format(name)
                for budget in (2500, 5000, 8000):
                    with self.subTest(question=question, budget=budget):
                        _, small, _ = self.related(question, budget, large=False)
                        _, large, _ = self.related(question, budget)
                        if f'adli/{name}.md' in small:
                            delivered += 1
                            self.assertIn(f'adli/{name}.md', large)
                        self.assertGreaterEqual(bool(large), bool(small))
        self.assertGreater(delivered, len(NAMED) * len(ASKING))

    def test_a_large_vault_ranks_whole_notes_only_when_the_quick_search_is_not_enough(self):
        with patch.object(runtime, '_CountCache', side_effect=AssertionError('whole notes ranked')):
            _, related, calls = self.related('son oturumda Tersane Feneri için ne yaptık')
        self.assertIn('adli/Tersane Feneri.md', related)
        self.assertEqual(calls, [('Tersane Feneri için', True)])
        path = self.vault / 'adli/Kestane Sitesi.md'
        path.write_text('---\ntitle: Kestane Sitesi\n---\nEleventy ile yayınlanıyor.\n', encoding='utf-8')
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        _, related, calls = self.related('son oturumda Kestane sitesini ne yaptık')  # its name, in another case
        self.assertIn('adli/Kestane Sitesi.md', related)
        self.assertEqual([strict for _, strict in calls], [True])
        question = 'son oturumda mercek ile hangi bütçeyi konuştuk'
        _, _, calls = self.related(question, deadline=time.monotonic() + 60)
        self.assertEqual(calls, [('mercek ile hangi bütçeyi konuştuk', strict) for strict in (True, False)])
        for large in (False, True):  # nothing to look up: the handoff is the answer
            text, related, calls = self.related('nerede kalmıştık', large=large)
            self.assertEqual(calls, [])
            self.assertIn(HANDOFF, text)
            self.assertNotIn('ran out of time', text)

    def test_a_vault_is_large_by_what_its_notes_hold_not_by_its_files(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        store.context_for('claude', 'mercek', strict=True)
        pool = [record for record in store._records() if not record['source'].startswith('daily/')]
        held = sum(len(item[3]) + len(item[4]) for record in pool for item in passage._passages(record))
        self.assertEqual(passage.indexed_characters(self.state), held)
        index, old = self.state / passage.index_store.NAME, self.state / passage.CACHE_NAME
        size = index.stat().st_size
        with closing(sqlite3.connect(index, isolation_level=None)) as db:  # free pages, as after many edits
            db.execute('CREATE TABLE grown(data)')
            db.execute('INSERT INTO grown VALUES (zeroblob(20000000))')
            db.execute('DROP TABLE grown')
        self.assertGreater(index.stat().st_size, size + 19_000_000)
        old.write_bytes(bytes(20_000_000))
        self.addCleanup(old.unlink, missing_ok=True)
        for limit, whole in ((held, True), (held - 1, False)):
            with self.subTest(whole=whole), patch.object(companion, 'RELATED_WHOLE_NOTES', limit):
                _, _, calls = self.related('son oturumda Tersane Feneri için ne yaptık', large=False)
                self.assertEqual([strict for _, strict in calls], [not whole])
        passage.index_store.remove(self.state)  # no index yet: as before, whole notes in the time there is
        self.assertEqual(passage.indexed_characters(self.state), 0)

    def test_another_word_with_the_same_stem_is_not_the_note_a_question_names(self):
        # kulübe and kulüp share a stem: the quick answer "Kulüp" does not end the search.
        for name, text in (('Kulüp', 'Kulüp vernik astar günü yapıldı.'), ('Köpek evi', 'Kulübesini marangoz ölçtü.')):
            path = self.vault / f'adli/{name}.md'
            path.write_text(f'---\ntitle: {name}\n---\n{text}\n', encoding='utf-8')
            self.addCleanup(path.unlink)
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        sync.SyncEngine(self.vault, self.state).sync()
        text, _, calls = self.related('nerede kalmıştık, kulübesini vernik astar')
        self.assertEqual([strict for _, strict in calls], [True, False])
        self.assertIn('marangoz', text)

    def test_a_large_vault_shows_a_cut_note_as_a_small_one_does(self):
        # The cut marker is retrieval's own: without its uncut copy the line before it is taken for a label.
        path = self.vault / 'notes/uzun.md'
        path.write_text('# Pusula ayarı\n\n[ ] Pusula ayarı ' + 'uzun bir satır ' * 900 + '\n', encoding='utf-8')
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        small, _, _ = self.related('pusula ayarı için nerede kalmıştık', large=False)
        large, _, calls = self.related('pusula ayarı için nerede kalmıştık')
        self.assertEqual([strict for _, strict in calls], [True, False])
        self.assertIn('[ ] Pusula ayarı', small)
        self.assertIn('[ ] Pusula ayarı', large)

    def test_the_quick_answer_stands_when_the_time_ends_in_the_second_search(self):
        question = 'nerede kalmıştık nebula kalibrasyon planında'
        note = self.vault / 'notes/nebula.md'
        original, real = note.read_bytes(), runtime.MemoryStore._retrieve

        def late(*args, **kwargs):
            if not kwargs.get('strict'):
                raise runtime.ContextDeadlineExceeded
            return real(*args, **kwargs)
        with patch.object(runtime.MemoryStore, '_retrieve', late), patch.object(runtime, '_name_match_score', return_value=0):
            text, related, calls = self.related(question)
            self.assertEqual([strict for _, strict in calls], [True, False])
            self.assertEqual(related, ['notes/nebula.md'])
            self.assertNotIn('ran out of time', text)
            try:  # the note turns private while whole notes are ranked: the quick answer must not deliver it
                text, related, _ = self.related(question, hook_in=lambda strict: note.write_bytes(
                    b'---\nvisibility: private\n---\n' + original))
            finally:
                note.write_bytes(original)
            self.assertEqual(related, [])
            self.assertNotIn('önce mercek', text)
            text, related, _ = self.related('son oturumda bilinmeyen şey için ne yaptık')
            self.assertEqual(related, [])
            self.assertIn('[Related notes: the search ran out of time]', text)

    def test_only_the_time_limit_is_forgiven(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with patch.object(store, 'context_for', side_effect=OSError('disk')), self.assertRaises(OSError):
            companion.context(store, 5000, '0' * 24, 'claude', QUESTIONS[0], deadline=time.monotonic() + 60)

    def test_the_note_about_the_search_never_breaks_the_budget(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        shown = 0
        for budget in range(200, 1500, 25):
            text = companion.context(store, budget, '0' * 24, 'claude', QUESTIONS[0], deadline=time.monotonic() - 1)
            with self.subTest(budget):
                self.assertLessEqual(len(text), budget)
                shown += companion.RELATED_LATE in text
                self.assertEqual('ran out of time' in text, companion.RELATED_LATE in text)
        self.assertTrue(shown)


if __name__ == '__main__':
    unittest.main()
