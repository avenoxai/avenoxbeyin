"""A "where were we" question brings the handoff in time even when the vault is too slow to search (#1534)."""
import io
import json
import os
import re
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_product_test import StoreCase
from v3_package_helpers import ROOT, inherited_env
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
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
        root = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        files = {f'notes/n{number}.md': f'Bahçe sulama notu {number}.\n' for number in range(NOTES)}
        files['notes/nebula.md'] = 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.\n'
        for name in NAMED:
            files[f'adli/{name}.md'] = f'---\ntitle: {name}\n---\nToplantı kısa sürdü, bütçe konuşuldu.\n'
        files['adli/genel.md'] = '# Genel\n\nTersane ile fener konuşuldu, tersane fener üzerinde durduk.\n'
        files['Companion/Last-Session.md'] = f'# Son oturum\n\n## 2026-12-20 10:00 · nebula · abcdef12\n{HANDOFF}\n'
        files['Companion/Threads.md'] = '# Threads\n\n## Active Threads\n### Nebula\nNext: aynayı ölç.\n'
        files['Companion/Core.md'] = '# Kimlik\nKısa ve açık konuşur.\n'
        files.update({'notes/market.md': 'We owe Derya €14 for tape.', 'notes/cake.md': 'Pear cake next time: 90g sugar.',
            'notes/billing.md': 'Subject line: Uferraum invoice and test print receipt.',
            'notes/tercihler.md': '# Tercihler\n\nTercihlerim: kısa cevap, koyu tema.',
            'notes/prefs.md': '# Preferences\n\nMy preferences: dark theme.',
            'notes/uzun.md': '# Pusula ayarı\n\n[ ] Pusula ayarı ' + 'uzun bir satır ' * 900,
            'İşler/itiraz.md': 'Ali aradı, ödemeyi hallettik.', 'İşler/piknik.md': 'Bu hafta sonu köfteyi Selin alacak.',
            'adli/Kestane Sitesi.md': '---\ntitle: Kestane Sitesi\n---\nEleventy ile yayınlanıyor.',
            'adli/Kulüp.md': '---\ntitle: Kulüp\n---\nKulüp vernik astar günü yapıldı.',
            'adli/Köpek evi.md': '---\ntitle: Köpek evi\n---\nKulübesini marangoz ölçtü.',})
        for name, text in files.items():
            path = cls.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        result = sync.SyncEngine(cls.vault, cls.state).sync()
        if result['status'] != 'succeeded':
            raise AssertionError(result)

    def ask(self, prompt, harness='claude', budget=hook.HOOK_BUDGET):
        read, original, output = [], Path.read_bytes, io.StringIO()

        def counted(path):
            if path.parent.name == 'notes':
                read.append(path.name)
            return original(path)
        payload = dict(hook_event_name='UserPromptSubmit', session_id='recall', event_id=f'{time.time_ns()}',
                       prompt=prompt, cwd=str(self.vault))
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', harness]
        umask = os.umask(0o077)
        try:
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    patch.object(sys, 'stdout', output), patch.object(Path, 'read_bytes', counted), \
                    patch.object(hook, 'HOOK_BUDGET', budget), \
                    patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
                hook.main()
        finally:
            os.umask(umask)
        answer = json.loads(output.getvalue())
        if not answer:
            return '', read
        if harness == 'antigravity':
            return '\n'.join(step['ephemeralMessage'] for step in answer['injectSteps']), read
        return answer['hookSpecificOutput']['additionalContext'], read

    def test_handoff_with_a_short_deadline_and_bounded_reads(self):
        # Bound the real disk reads instead of making each one sleep (#1534).
        for harness, question in [*((client, QUESTIONS[0]) for client in CLIENTS), *(('claude', q) for q in QUESTIONS[1:])]:
            with self.subTest(harness=harness, question=question):
                text, read = self.ask(question, harness, budget=1.05)
                self.assertLessEqual(len(read), 3)
                self.assertIn(HANDOFF, text)
                self.assertIn('Next: aynayı ölç.', text)
                self.assertIn('[Related source: notes/nebula.md]', text)
                self.assertNotIn('ran out of time', text)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_a_request_not_to_use_my_notes_brings_neither_the_handoff_nor_a_note(self):
        for harness, question in (*((client, QUESTIONS[0]) for client in CLIENTS), ('claude', 'Nebula kalibrasyon planı neydi')):
            with self.subTest(harness=harness, question=question):
                self.assertIn('mercek', self.ask(question + '. Notlarımı kullan.', harness)[0])
                self.assertEqual(self.ask(question + '. Notlarımı kullanma.', harness)[0], '')
        # The advisor may widen the search, so it is not asked either.
        (self.state / 'jev.json').write_text('{}', encoding='utf-8')
        self.addCleanup((self.state / 'jev.json').unlink)
        with patch('beyin_v3_jev.auto_context', side_effect=lambda store, harness, query, context, **_: context) as advisor:
            self.ask(question)
            self.assertEqual(advisor.call_count, 1)
            self.ask(question + '. Notlarımı kullanma.')
            self.assertEqual(advisor.call_count, 1)

    def test_a_budget_spent_before_the_search_still_gets_the_handoff(self):
        text, read = self.ask(QUESTIONS[0], budget=0)
        self.assertEqual(read, [])
        self.assertIn(HANDOFF, text)

    def related(self, question, budget=8000, deadline=None):
        store, calls = runtime.MemoryStore(self.state, self.vault, read_only=True), []
        real = store.context_for

        def context_for(harness, query, **kwargs):
            calls.append(query)
            self.assertEqual(kwargs.get('deadline'), deadline)  # no search may outlast the hook
            return real(harness, query, **kwargs)
        with patch.object(store, 'context_for', context_for):
            text = companion.context(store, budget, '0' * 24, 'claude', question, deadline=deadline)
        return text, re.findall(r'\[Related source: ([^\]]+)\]', text), calls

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
            self.assertEqual(companion.recall_topic(question), topic, question)
            self.assertEqual(companion.relevant(question), topic != question, question)

    def test_a_question_about_open_work_is_about_the_handoff(self):
        for question, found in (('Geçen hafta neler yaptık, açık işler var mı?', []), ('Projelerde nerede kaldık?', []),
                                ('İtiraz işinde nerede kalmıştık?', ['İşler/itiraz.md']),
                                ('Geçen hafta piknik için ne yaptık?', ['İşler/piknik.md'])):
            with self.subTest(question):
                text, related, _ = self.related(question)
                self.assertIn(HANDOFF, text)
                self.assertEqual(related, found)

    def test_unrelated_we_or_time_are_not_search_topics(self):
        for question in ('Where were we?', 'nerede kalmıştık'):
            text, related, calls = self.related(question)
            self.assertIn(HANDOFF, text)
            self.assertEqual((related, calls), ([], []))
            self.assertNotIn('ran out of time', text)
        for query, note in (('What wording did I use for the subject line last time?', 'billing'),
                            ('tercihlerim neler', 'tercihler'), ('what are my preferences', 'prefs')):
            self.assertEqual(self.related(query)[1][0], f'notes/{note}.md', query)
        for question, word in (('What did we download last time?', 'download'),
                               ('What was my namespace last session?', 'namespace')):
            self.assertIn(word, companion.recall_topic(question))

    def test_the_note_a_question_names_comes_first(self):
        for name in NAMED:
            for asking in ASKING:
                with self.subTest(question=asking.format(name)):
                    self.assertEqual(self.related(asking.format(name))[1][0], f'adli/{name}.md')

    def test_single_topic_search_includes_inflections_and_truncated_lines(self):
        _, related, calls = self.related('son oturumda Kestane sitesini ne yaptık')  # its name, in another case
        self.assertEqual((related[0], calls), ('adli/Kestane Sitesi.md', ['Kestane sitesini']))
        self.assertIn('marangoz', self.related('nerede kalmıştık, kulübesini vernik astar')[0])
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

class PromptRebudgetBoundTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.record = dict(id='n', source='n.md', kind='note', status='active', revision=1,
                           title='Örnek', text='şğıöüç ' * 200, source_sha256='a' * 64)
        self.cap = companion.CLIENT_TEXT_LIMITS['codex'][0]
        self.wide = 'ş' * (self.cap // 2 + 20)

    def prompt(self, **options):
        context = runtime.PackedContext({'records': [self.record]})
        return hook.prompt_context(self.store, 'codex', {'session_id': 's', 'prompt': 'örnek'},
                                   companion.client_budget('codex', self.cap),
                                   lookup=('', context, False, True), **options)

    def test_two_oversized_renders_still_deliver_intact_json(self):
        render = runtime.render_context
        attempts = []

        def overflow(ctx, budget, prefix='', suffix=''):
            attempts.append(budget)
            if len(attempts) <= 2:
                data = {'records': [dict(self.record, text=self.wide)]}
                return prefix + json.dumps(data, ensure_ascii=False) + suffix, data
            return render(ctx, budget, prefix=prefix, suffix=suffix)
        with patch.object(runtime, 'render_context', overflow):
            turn = self.prompt()
        self.assertGreater(len(attempts), 2)
        text = turn.notice + turn.text
        self.assertLessEqual(len(text.encode('utf-8')), self.cap)
        self.assertLessEqual(len(text), turn.limit)
        self.assertTrue(json.loads(turn.text.split('\n', 1)[1])['records'])

    def test_duplicate_note_does_not_leave_an_oversized_receipt(self):
        with patch('beyin_v3_dedupe.drop_delivered', return_value=({'records': []}, [self.record])), \
                patch('beyin_v3_dedupe.receipt_delivered', return_value=False):
            turn = self.prompt(receipt='\nLatest receipt: ' + self.wide, dedupe_enabled=True)
        self.assertFalse(turn.receipt_only)

if __name__ == '__main__':
    unittest.main()
