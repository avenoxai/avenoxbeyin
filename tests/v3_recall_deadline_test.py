#!/usr/bin/env python3
"""A "where were we" question brings the handoff in time even when the vault is too slow to search (#1534)."""
import io
import json
import os
from pathlib import Path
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
        # Reading every note would take four seconds; the hook has one, and reads what it delivers.
        for harness, question in [*((client, QUESTIONS[0]) for client in CLIENTS), *(('claude', q) for q in QUESTIONS[1:])]:
            with self.subTest(harness=harness, question=question):
                text, read = self.ask(question, harness, budget=1.0, delay=0.05)
                self.assertLess(len(set(read)), NOTES)
                self.assertIn(HANDOFF, text)
                self.assertIn('Next: aynayı ölç.', text)
                self.assertIn('[Related source: notes/nebula.md]', text)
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

    def related(self, question, budget=8000, deadline=None):
        """(text, the related sources in it, every search made) of one opening."""
        store, calls = runtime.MemoryStore(self.state, self.vault, read_only=True), []
        real = store.context_for

        def context_for(harness, query, **kwargs):
            calls.append(query)
            self.assertEqual(kwargs.get('deadline'), deadline)  # no search may outlast the hook
            return real(harness, query, **kwargs)
        with patch.object(store, 'context_for', context_for):
            text = companion.context(store, budget, '0' * 24, 'claude', question, deadline=deadline)
        return text, companion.re.findall(r'\[Related source: ([^\]]+)\]', text), calls

    def test_a_recipe_or_another_person_does_not_reopen_the_session(self):
        for question, reopens in (('4 kişilik mercimek çorbası tarifi verir misin?', False), ('Kişiliğim hakkında ne biliyorsun?', True),
                                  ("Tarkan'ın kim olduğunu açıkla", False), ('Senin kim olduğunu anlat', True),
                                  ('Kim olduğunu hatırlıyor musun?', True)):
            with self.subTest(question):
                self.assertEqual(companion.relevant(question), reopens)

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
        text, related, _ = self.related('Where were we?')
        self.assertIn(HANDOFF, text)
        self.assertEqual(related, [])
        _, related, _ = self.related('What wording did I use for the subject line last time?')
        self.assertEqual(related[0], 'notes/billing.md')

    def test_a_question_about_open_work_is_about_the_handoff(self):
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        folder = self.vault / 'İşler'
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        for name, text in (('itiraz', 'Ali aradı, ödemeyi hallettik.'), ('piknik', 'Bu hafta sonu köfteyi Selin alacak.')):
            (folder / f'{name}.md').write_text(text, encoding='utf-8')
            self.addCleanup((folder / f'{name}.md').unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        for question, found in (('Geçen hafta neler yaptık, açık işler var mı?', []), ('Projelerde nerede kaldık?', []),
                                ('İtiraz işinde nerede kalmıştık?', ['İşler/itiraz.md']),
                                ('Geçen hafta piknik için ne yaptık?', ['İşler/piknik.md'])):
            with self.subTest(question):
                text, related, _ = self.related(question)
                self.assertIn(HANDOFF, text)
                self.assertEqual(related, found)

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
            with self.subTest(question):
                self.assertIn(f'notes/{name}.md', self.related(question)[1])

    def test_the_note_a_question_names_comes_first(self):
        for name in NAMED:
            for asking in ASKING:
                with self.subTest(question=asking.format(name)):
                    self.assertEqual(self.related(asking.format(name))[1][0], f'adli/{name}.md')

    def test_one_search_for_the_topic_and_none_without_a_topic(self):
        path = self.vault / 'adli/Kestane Sitesi.md'
        path.write_text('---\ntitle: Kestane Sitesi\n---\nEleventy ile yayınlanıyor.\n', encoding='utf-8')
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        _, related, calls = self.related('son oturumda Kestane sitesini ne yaptık')  # its name, in another case
        self.assertEqual((related[0], calls), ('adli/Kestane Sitesi.md', ['Kestane sitesini']))
        text, related, calls = self.related('nerede kalmıştık')  # nothing to look up: the handoff is the answer
        self.assertEqual(calls, [])
        self.assertIn(HANDOFF, text)
        self.assertNotIn('ran out of time', text)

    def test_another_word_with_the_same_stem_is_not_the_note_a_question_names(self):
        # kulübe and kulüp share a stem.
        for name, text in (('Kulüp', 'Kulüp vernik astar günü yapıldı.'), ('Köpek evi', 'Kulübesini marangoz ölçtü.')):
            path = self.vault / f'adli/{name}.md'
            path.write_text(f'---\ntitle: {name}\n---\n{text}\n', encoding='utf-8')
            self.addCleanup(path.unlink)
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        sync.SyncEngine(self.vault, self.state).sync()
        text, _, _ = self.related('nerede kalmıştık, kulübesini vernik astar')
        self.assertIn('marangoz', text)

    def test_a_cut_note_keeps_the_line_before_the_cut(self):
        # The cut marker is retrieval's own: without its uncut copy the line before it is taken for a label.
        path = self.vault / 'notes/uzun.md'
        path.write_text('# Pusula ayarı\n\n[ ] Pusula ayarı ' + 'uzun bir satır ' * 900 + '\n', encoding='utf-8')
        self.addCleanup(sync.SyncEngine(self.vault, self.state).sync)
        self.addCleanup(path.unlink)
        sync.SyncEngine(self.vault, self.state).sync()
        self.assertIn('[ ] Pusula ayarı', self.related('pusula ayarı için nerede kalmıştık')[0])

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
