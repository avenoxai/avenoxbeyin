"""Recall deadlines, recency, rejected matches, duplicate withholding, undated openings, strict IDs, fast paths, and context packing."""
import errno
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import random
import re
import stat
import string
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import install_here, run_here
from v3_package_helpers import ROOT, clean_environ, inherited_env, isolated_env
from v3_product_test import StoreCase, VaultCase
from v3_strict_context_test import SearchCase

SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
from beyin_v3 import MemoryStore, _json, pack_context, render_context
import beyin_v3_companion as companion
import beyin_v3_hook as hook
from beyin_v3_memory_assessment import assess_memory
from beyin_v3_projections import withhold_private_rows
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
        files = {f'notes/n{number}.md': f'Bahçe sulama notu {number}.\n' for number in range(200)}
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



BODY = 'Nebula calibration toplanti kararlari owner Synthetic Reviewer.\n'

class RecencyAliasTest(VaultCase):
    def setUp(self):
        super().setUp()
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, name, frontmatter, body=BODY):
        return self.seed(name, '---\n' + frontmatter.strip() + '\n---\n' + body)

    def ranked(self):
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        return self.engine.store.retrieve('Nebula calibration toplanti kararlari', project='nebula')['records']

    def test_dates_break_ties_without_touching_either_source(self):
        for newer, older in (('modified: 2026-09-18', 'updated'), ('updated_at: 20.12.2026', 'updated_at')):
            with self.subTest(newer):
                paths = [self.write('notes/old.md', f'id: zzz\nproject: nebula\n{older}: 2020-01-01'),
                         self.write('notes/new.md', 'id: aaa\nproject: nebula\n' + newer)]
                before = [path.read_bytes() for path in paths]
                new, old = self.ranked()
                self.assertEqual((new['id'], old['id']), ('aaa', 'zzz'))
                if older == 'updated':
                    self.assertEqual((new['updated_at'], old['updated_at']), ('2026-09-18', '2020-01-01'))
                self.engine.sync()
                self.assertEqual([path.read_bytes() for path in paths], before)

    def test_explicit_date_then_alias_order_and_unsupported_values(self):
        for name, fields in {'explicit': 'updated_at: 2026-01-02\nmodified: 2019-05-05\nupdated: 2018-03-04',
            'aliases': 'date_modified: 2011-01-01\nmodified: 2022-02-02\nlast_modified: 2033-03-03',
            'prose': 'modified: 18 September 2026\nupdated: 2026',}.items():
            self.write(name + '.md', f'id: {name}\nproject: nebula\n{fields}')
        records = {r['id']: r for r in self.ranked()}
        self.assertEqual(records['explicit']['updated_at'], '2026-01-02')
        self.assertEqual(records['aliases']['updated_at'], '2022-02-02')
        prose = records['prose']
        self.assertNotIn('updated_at', prose)
        self.assertEqual((prose['modified'], prose['updated']), ('18 September 2026', 2026))

    def test_task_update_round_trip_keeps_the_alias_out_of_frontmatter(self):
        path = self.write('tasks/nebula.md', 'id: nebula-task\nkind: task\nrevision: 1\n'
                                             'project: nebula\nstatus: active\nowner: Synthetic Reviewer\n'
                                             'modified: 2026-09-18')
        self.assertEqual(self.ranked()[0]['updated_at'], '2026-09-18')
        updated = self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual((updated['status'], updated['updated_at']), ('waiting', '2026-09-18'))
        metadata, body = sync.parse(path.read_text(encoding='utf-8'))
        self.assertEqual(metadata['modified'], '2026-09-18')
        self.assertNotIn('updated_at', metadata)
        self.assertEqual(body, BODY)



REJECTED = 'Kullanıcı amber diyagramları tercih ediyor.'

class RejectedMatchesTest(StoreCase):
    def setUp(self):
        super().setUp()
        self.calls = []
        self.enterContext(clean_environ(TYPESAFE_API_KEY='synthetic-test-key'))

    def note(self, ident, text, project='demo', **kw):
        record = dict(id=ident, source=ident + '.md', text=text, project=project, updated_at='2026-09-21T00:00:00Z', **kw)
        self.seed(record['source'], text)
        return self.store.ingest(record)

    def rejected(self, ident='old', text=REJECTED, kind='inference', **kw):
        fields = dict(validity='rejected', rejected_reason='REASON_CANARY: user corrected it.', rejected_at='2026-09-24')
        fields.update(kw)
        return self.note(ident, text, kind=kind, **fields)

    def ids(self, text, project='demo', **kw):
        return [m['record_id'] for m in runtime.rejected_matches(self.store, text, project, **kw)]

    def test_spelling_flexes_but_two_of_five_terms_are_not_enough(self):
        self.rejected()
        self.rejected('short', 'Amber.')
        for text in (REJECTED, 'KULLANICI AMBER DİYAGRAMLARI TERCİH EDİYOR', unicodedata.normalize('NFD', REJECTED),
                     'Kullanıcının diyagramlarda amber rengini tercih ettiği görüldü.',
                     'kullanicilar amber diyagramlari tercihleri', 'amber diyagram tercih'):
            self.assertEqual(self.ids(text), ['old'], text)
        for text in ('amber diyagram', 'Kullanıcı mavi tabloları seviyor', 'amber'):
            self.assertEqual(self.ids(text), [], text)

    def test_title_counts_even_when_the_body_is_long(self):
        body = 'Gözlem notu. ' + 'Ayrıntı cümlesi tekrar eder. ' * 40
        self.rejected('titled', body, title='Hakan görünür olmak istemiyor')
        self.assertEqual(self.ids('Hakan görünür olmak istemiyor mu?'), ['titled'])
        self.assertEqual(self.ids('Hakan görünürlükten kaçınıyor'), [])    # lexical only: paraphrase is out of scope

    def test_short_title_is_a_topic_not_a_claim(self):
        self.rejected('coffee', 'Taha espresso sever ve sabahları iki shot içer.', kind='preference',
                      title='Kahve tercihi')
        self.assertEqual(self.ids("Taha'nın kahve tercihi filtre kahve."), [])
        self.assertEqual(self.ids('Taha espresso sever, sabahları iki shot içer.'), ['coffee'])

    def test_negation_is_out_of_scope(self):
        # Lexical matching cannot see negation: a correction of the rejected claim still matches.
        # The route only becomes inspect_sources, so the agent reads the source before deciding.
        self.rejected('lang', 'Taha Python dilini tercih ediyor.')
        self.assertEqual(self.ids('Taha Python dilini tercih etmiyor, Go dilini tercih ediyor.'), ['lang'])

    def test_only_rejected_inferences_and_preferences_in_scope(self):
        self.rejected('pref', kind='preference')
        self.note('legacy', REJECTED, kind='inference', status='rejected')
        self.note('current', REJECTED, kind='inference')
        self.note('plain-note', REJECTED, validity='rejected')             # kind defaults to note
        self.rejected('elsewhere', project='other')
        self.rejected('private', visibility='private')
        self.rejected('untrusted', trust='untrusted')
        self.assertEqual(self.ids(REJECTED), ['legacy', 'pref'])
        self.assertEqual(self.ids(REJECTED, audience='private'), ['legacy', 'pref', 'private'])
        self.assertEqual(self.ids(REJECTED, audience='public'), [])

    def test_result_carries_identity_not_rejected_text_and_a_stale_source_is_not_trusted(self):
        self.rejected()
        match = runtime.rejected_matches(self.store, REJECTED, 'demo')
        self.assertEqual(match, [dict(record_id='old', source='old.md', rejected_at='2026-09-24', coverage=1.0)])
        (self.vault / 'old.md').write_text('Edited after sync.', encoding='utf-8')
        self.assertEqual(self.ids(REJECTED), [])

    def test_order_limit_and_invalid_input(self):
        self.rejected('a-full')
        self.rejected('b-partial', 'Kullanıcı amber diyagramları ve mavi tabloları tercih ediyor.')
        self.assertEqual(self.ids(REJECTED), ['a-full', 'b-partial'])
        self.assertEqual(self.ids(REJECTED, limit=1), ['a-full'])
        self.assertEqual(self.ids('ve bu'), [])
        for args in ((None, 'demo'), (REJECTED, ''), (REJECTED, None)):
            self.assertRaises(ValueError, runtime.rejected_matches, self.store, *args)
        self.assertRaises(ValueError, runtime.rejected_matches, self.store, REJECTED, 'demo', limit=-1)

    def config(self, mode='on'):
        (self.store.state_dir / 'jev.json').write_text(json.dumps(dict(mode=mode)), encoding='utf-8')

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        answers = {}
        for ident, question in body['questions'].items():
            choice = dict(support='supports', commitment='asserted', kind='decision').get(ident, 'unrelated')
            answers[ident] = dict(type=question['type'], choice=choice, confidence=.99,
                                  probabilities={k: float(k == choice) for k in question['criteria']})
        return dict(answers=answers, usage=dict(input_tokens=10))

    def proposal(self, claim):
        row = self.note('evidence', 'Toplantıda kullanıcı amber diyagramları tercih ediyor dedi.')
        return dict(status='proposed', project='demo', claim=claim, prior_record_ids=[], evidence=[dict(
            record_id=row['id'], source_sha256=row['source_sha256'], quote=row['text'])])

    def test_memory_assessment_blocks_candidate_route_for_rejected_claim(self):
        proposal = self.proposal('Kullanıcı amber diyagramları tercih ediyor.')
        self.config()
        self.assertEqual(assess_memory(self.store, proposal, project='demo', transport=self.transport)['route'],
                         'candidate_for_agent_review')
        self.rejected()
        before = self.store.history('old')
        result = assess_memory(self.store, proposal, project='demo', transport=self.transport)
        self.assertEqual((result['route'], result['previously_rejected']), ('inspect_sources', ['old']))
        self.assertIn('previously_rejected', result['diagnostics'])
        self.assertFalse(result['memory_written'])
        self.assertEqual(self.store.history('old'), before)
        sent = json.dumps(self.calls, ensure_ascii=False)
        self.assertNotIn('REASON_CANARY', sent)
        self.assertNotIn('"old"', sent)

    def test_memory_assessment_reports_rejection_without_semantic_mode(self):
        self.rejected()
        result = assess_memory(self.store, self.proposal(REJECTED), project='demo')
        self.assertEqual(result['diagnostics'], ['semantic_off', 'previously_rejected'])
        self.assertEqual(result['route'], 'local_source_review')
        self.assertEqual(self.calls, [])
        # A claim nobody rejected.
        result = assess_memory(self.store, self.proposal('Kullanıcı mavi tabloları seviyor.'), project='demo')
        self.assertNotIn('previously_rejected', result)
        self.assertEqual(result['diagnostics'], ['semantic_off'])


CLI = ROOT / "scripts" / "beyin_v3.py"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_projections import withhold_private_rows


class WithholdDuplicateSourcesTest(unittest.TestCase):
    def test_duplicate_id_warning_strips_private_paths_from_sources(self):
        sync = {
            "warnings": [
                {
                    "source": "notes/Terapi.md",
                    "kind": "duplicate_id",
                    "id": "dup-1",
                    "sources": ["notes/Terapi.md", "notes/Acik.md"],
                    "reason": "duplicate id",
                },
                {
                    "source": "notes/Acik.md",
                    "kind": "duplicate_id",
                    "id": "dup-1",
                    "sources": ["notes/Terapi.md", "notes/Acik.md"],
                    "reason": "duplicate id",
                },
                {
                    "source": "notes/Acik.md",
                    "kind": "task_date",
                    "reason": "unreadable due date",
                },
            ]
        }
        records = [
            {"id": "priv-1", "source": "notes/Terapi.md", "visibility": "private"},
            {"id": "open-1", "source": "notes/Acik.md", "visibility": "internal"},
        ]

        withhold_private_rows(sync, records)

        private_row, open_row, other_row = sync["warnings"]
        self.assertNotIn("source", private_row)
        self.assertEqual(private_row["sources"], ["notes/Acik.md"])
        self.assertEqual(open_row["source"], "notes/Acik.md")
        self.assertEqual(open_row["sources"], ["notes/Acik.md"])
        self.assertEqual(other_row["source"], "notes/Acik.md")
        self.assertNotIn("notes/Terapi.md", json.dumps(sync))

    def test_non_private_duplicate_id_warnings_remain_intact(self):
        sync = {
            "warnings": [
                {
                    "source": "notes/Ilk.md",
                    "kind": "duplicate_id",
                    "id": "dup-open",
                    "sources": ["notes/Ilk.md", "notes/Ikinci.md"],
                    "reason": "duplicate id",
                }
            ]
        }
        records = [
            {"id": "other", "source": "notes/Baska.md", "visibility": "internal"},
        ]

        withhold_private_rows(sync, records)

        self.assertEqual(sync["warnings"][0]["source"], "notes/Ilk.md")
        self.assertEqual(sync["warnings"][0]["sources"], ["notes/Ilk.md", "notes/Ikinci.md"])

    def test_doctor_withholds_newly_private_note_from_stale_hook_duplicate_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            home = root / "home"
            (vault / "notes").mkdir(parents=True)
            state.mkdir()
            home.mkdir()
            env = {
                **os.environ,
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "AppData" / "Roaming"),
                "LOCALAPPDATA": str(home / "AppData" / "Local"),
                "BEYIN_V3_NO_SPAWN": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }

            (vault / "notes" / "Terapi.md").write_text(
                "---\nid: shared-tpl-id\ntitle: Terapi\n---\nIlk icerik.\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Acik.md").write_text(
                "---\nid: shared-tpl-id\ntitle: Acik\n---\nIkinci icerik.\n",
                encoding="utf-8",
            )

            first = subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "sync"],
                capture_output=True, text=True, env=env, check=True,
            )
            first_sync = json.loads(first.stdout)
            self.assertTrue(any(w.get("kind") == "duplicate_id" for w in first_sync.get("warnings", [])))
            (state / "hook-health.json").write_text(
                json.dumps({"sync": first_sync}, ensure_ascii=False),
                encoding="utf-8",
            )

            (vault / "notes" / "Terapi.md").write_text(
                "---\nid: terapi-private-id\ntitle: Terapi\nvisibility: private\n---\nOzel not.\n",
                encoding="utf-8",
            )
            (vault / "notes" / "Acik.md").write_text(
                "---\nid: acik-id\ntitle: Acik\n---\nAcik not.\n",
                encoding="utf-8",
            )
            subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "sync"],
                capture_output=True, text=True, env=env, check=True,
            )

            doctor = subprocess.run(
                [sys.executable, str(CLI), "--vault", str(vault), "--state", str(state), "doctor"],
                capture_output=True, text=True, env=env, check=True,
            )
            self.assertNotIn("Terapi.md", doctor.stdout)
            data = json.loads(doctor.stdout)
            warnings = data["hook-health.json"]["sync"]["warnings"]
            self.assertTrue(any(w.get("source") == "notes/Acik.md" and w.get("sources") == ["notes/Acik.md"]
                                for w in warnings))





class OpeningUndatedNotesTest(unittest.TestCase):
    def test_plain_undated_notes_do_not_open_a_session(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-undated-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        vault, state = root / 'vault', root / 'state'
        (vault / 'Ev').mkdir(parents=True)
        for number in range(12):
            (vault / 'Ev' / f'not {number}.md').write_text(f'TARİHSİZ {number} eski fatura.\n', encoding='utf-8')
        (vault / 'Ev' / 'dün.md').write_text('---\nupdated: 2026-01-02\n---\nTARİHLİ not.\n', encoding='utf-8')
        (vault / 'tasks').mkdir()
        (vault / 'tasks' / 'fatura.md').write_text(
            '---\nstatus: active\ndue_at: 2026-01-01\n---\nGÖREV faturayı yatır.\n', encoding='utf-8')
        (vault / 'Ev' / 'bekleyen.md').write_text('---\nstatus: waiting\n---\nBEKLEYEN usta cevabı.\n', encoding='utf-8')
        env = dict(isolated_env(root / 'home'), BEYIN_UPDATES_OFF='1')
        done = install_here(vault, state, env, repeated=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        synced = run_here(vault / 'beyin.py', ['sync'], vault, env)
        self.assertEqual(synced.returncode, 0, synced.stderr)
        payload = {'hook_event_name': 'SessionStart', 'source': 'startup', 'session_id': 'x', 'cwd': str(vault)}
        opened = run_here(vault / '.claude/scripts/beyin_v3_hook.py',
                            ['--vault', vault, '--state', state, '--harness', 'claude'], vault, env,
                            payload=payload)
        text = json.loads(opened.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('TARİHLİ', text)
        self.assertIn('GÖREV', text)
        self.assertIn('BEKLEYEN', text)
        self.assertNotIn('TARİHSİZ', text)




NOTES = {
    "kararlar": "# Kararlar\n\nD-68 kararı: kuvars gözlemevi kalibrasyonu haftalık yapılır.\n\nD-69 kararı: arşiv sayfası yeniden adlandırılır.",
    "yazim": "Kısa yazım notu: D68 kodu başka bir listede bitişik yazılmıştır, kuvars ile ilgisi yok.",
    "adr": "ADR-0007 mimari kararı: kuyruk sağlayıcısı değiştirilmez, tablo grafik rapor notları.",
    "genel": "Genel d notu: 68 kalem listesi ve tablo grafik rapor.",
}
LONG = " ".join(f"dolgu{i} kelime{i % 7} satir{i % 11}." for i in range(120))
NOTES["uzun"] = "Uzun kayıt. " + LONG + " Karar D-71 burada kayıtlıdır. " + LONG
NOTES.update({f"filler{n}": f"Sentetik dolgu notu {n}: bütçe fatura tahsilat iade kargo palet stok sayım {n}." for n in range(12)})


class StrictIdentifierTest(SearchCase):
    def setUp(self):
        super().setUp()
        self.add(**NOTES)

    def test_codes_and_turkish_suffixes(self):
        for query in ("D-68", "D-68'i", "D-68’e bak", "D68", "tamam D-68'e geç"):
            self.assertIn("kararlar", self.ids(query), query)
        self.assertNotIn("genel", self.ids("D-68"))
        self.assertIn("yazim", self.ids("D-68"))
        self.assertIn("adr", self.ids("tamam ADR-0007 üzerinde ilerle"))
        self.assertNotIn("kararlar", self.ids("D-70"))

    def test_exact_codes_clear_a_high_floor(self):
        self.ingest("uzun_not", "Uzun kayıt. " + LONG + " Karar ADR0007 burada kayıtlıdır. " + LONG)
        self.config.write_text('{"strict_floor": 2.0}', encoding="utf-8")
        self.assertIn("uzun_not", self.ids("ADR-0007"))
        self.check([("D-71", ["uzun"]), ("kuvars gözlemevi kalibrasyonu", [])])

    def test_codes_that_share_only_their_last_letter_do_not_match(self):
        self.ingest("cozum", "ÇÖZÜM-10 kaydı: mercek hizası yenilendi.")
        self.ingest("surum", "SÜRÜM-10 kaydı: tarayıcı desteği eklendi.")
        self.ingest("api", "APİ-42 anahtarı her ay döner.")
        self.check([("ÇÖZÜM-10", ["cozum"]), ("cozum-10", ["cozum"]), ("SÜRÜM-10", ["surum"]), ("APİ-42", ["api"])])

    def test_an_identifier_after_the_date_or_project_of_a_file_name_is_found(self):
        cases = [("GÖREV-42", "2026-12-01-GÖREV-42"), ("GÖREV-43 bitti mi", "20261201-GÖREV-43"),
                 ("cozum-44", "01-12-2026-ÇÖZÜM-44"), ("İŞ-45'i aç", "proje-İŞ-45"),
                 ("ADR-0046'ya bak", "2026-12-02-ADR-0046")]
        self.add(**{name: "Cuma günü kapandı." for _, name in cases})
        self.check((query, [name]) for query, name in cases)

    def test_case_number_in_a_question_keeps_the_right_appointment(self):
        self.ingest("su", "# Pınar su 2026/213\n\n2 adet steril. 19.01.2027 14.20 laboratuvara numune teslimi")
        self.ingest("depo", "# Poyraz depo 2026/481\n\nfotolar kaç tane eksik?")
        self.ingest("eski", "# Geçen yıl 2025/213\n\nDuruşma ertelendi.")
        self.ingest("telefon", "2026/213 saat kaçta kaç tane lazım?", visibility="private")
        self.check([("2026/213 saat kaçta kaç tane lazım?", ["su"]), ("2026/213", ["su"])])

    def test_short_case_number_is_not_just_a_year(self):
        self.ingest("vadi", "# Vadi miras 2026/89\n\n17.30 veraset evrakını tarayıcıya ver")
        self.ingest("diger", "2026/890 16.00 imza")
        self.check([("2026/89 bugün ne zamana kadar?", ["vadi"]), ("2026/89", ["vadi"]), ("2026/98", [])])

    def test_school_year_and_month_do_not_name_another_case(self):
        self.ingest("lale", "Lale okul 2025/418\nFişi taşıma şirketi kesti.")
        self.ingest("tarife", "2026/2027 servis ücreti, 2026/12 ödemesi")
        for prompt in ("2025/418 için 2026/2027 servis ücreti", "2025/418 için 2026/12 ödemesi"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.ids(prompt), ["lale"])

    def test_archive_reference_keeps_its_letter_and_both_numbers(self):
        self.ingest("dilekce", "5 Mayıs 1927, K.12/34. Giriş damgası 8 Mayıs.")
        self.ingest("teslim", "K.1/234, K.12/345 ve D.12/34 teslim edildi.")
        self.ingest("esas", "Duruşma E.2026/481 dosyasında.")
        self.ingest("ozel", "K.12/34 görüşme notu", visibility="private")
        self.ingest("madde", "Kira artışı TBK 344. maddeye göre yapılır.")
        for query, found in (("K.12/34", "dilekce"), ("k.12/34 dün telefonda ne dediler", "dilekce"), ("K.1/234'ü bul", "teslim"),
                             ("2026/481", "esas"), ("kira artışı m.344/1", "madde")):
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), [found])
        self.assertEqual(self.ids("K.12/3"), [])

    def test_multi_letter_and_long_number_identifiers_match_catenated_notes(self):
        self.ingest("not_a", "Kayıt: ADR0007 kararı kuyruk sistemini sabitler.")
        self.ingest("not_b", "Mimari ADR listesinde ADR0007 kaydı yer alır.")
        self.ingest("not_c", "Genel ADR listesi: başka bir mimari not.")
        self.ingest("not_d", "Güvenlik bülteni: CVE2026109619 açığı kapatıldı.")
        self.ingest("not_e", "Kayıt: K100 numaralı test tamamlandı.")

        for query in ("ADR-0007", "tamam ADR-0007 üzerinde ilerle", "ADR-0007 veya ADR0007"):
            with self.subTest(query=query):
                hits = self.ids(query)
                self.assertIn("not_a", hits)
                self.assertIn("not_b", hits)
                self.assertNotIn("not_c", hits)

        for query in ("CVE-2026-109619", "CVE-2026-109619 yaması"):
            with self.subTest(query=query):
                self.assertIn("not_d", self.ids(query))

        self.assertIn("not_e", self.ids("K-100"))

    def test_a_long_prompt_keeps_a_rare_catenated_identifier(self):
        self.ingest("optik", "AB12 mercek prizma yansıma.")
        self.ingest("katalog", "AB bileşen kataloğu ve radar denetimi.")
        tail = " mercek prizma yansıma radar " + "varsayımsal " * 150
        self.assertIn("optik", self.ids("AB-12" + tail))
        self.assertNotIn("optik", self.ids("AB-13" + tail))

        self.assertEqual(self.ids("AB-12" + " varsayımsal" * 150), ["optik"])





class SourcePathTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="v3-source-"))).resolve()
        self.vault = self.root / "Kasa"
        self.path = self.vault / "İşler" / "alt" / "plan 1.md"
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"alpha")
        self.source = self.path.relative_to(self.vault).as_posix()
        self.store = runtime.MemoryStore(self.root / "state", self.vault)
        self.addCleanup(self.store.close)

    def test_equivalent_path_spellings_and_boundaries(self):
        for name in (self.source, "./" + self.source, self.source.replace("/", "//"),
                     self.source.replace("/", "/./"), self.source + "/"):
            with self.subTest(name=name):
                self.assertEqual(self.store._source(name), self.source)
        for bad in (None, "", self.path.parent.relative_to(self.vault).as_posix(),
                    str(self.path), "missing", "unrelated/../" + self.source, self.source + "\0"):
            with self.subTest(invalid=bad), self.assertRaises(ValueError):
                self.store._source(bad)
        (self.vault / ".git").mkdir()
        self.assertEqual(self.store._source(self.source), self.source)
        for where in (self.path.parent, self.path.parent.parent):
            marker = where / ".git"
            marker.write_text("gitdir: .", encoding="utf-8")
            with self.assertRaises(ValueError):
                self.store._source(self.source)
            marker.unlink()
            self.assertEqual(self.store._source(self.source), self.source)

    def test_same_size_mtime_and_new_parent_are_rechecked(self):
        record = dict(id="a", source=self.source, text="alpha", visibility="internal",
                      source_sha256=hashlib.sha256(b"alpha").hexdigest())
        def check():
            return self.store._eligible(records=[record])
        self.assertEqual(check(), ([record], 0))
        st = self.path.stat()
        self.path.write_bytes(b"bravo")
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(check(), ([], 1))
        self.path.write_bytes(b"alpha")
        self.assertEqual(check(), ([record], 0))
        outside = self.root / "elsewhere"
        outside.mkdir()
        (outside / self.path.name).write_bytes(b"alpha")
        saved = self.path.parent.with_name("other")
        self.path.parent.rename(saved)
        try:
            self.path.parent.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"directory symlinks unavailable: {exc.errno}")
            raise
        self.assertEqual(check(), ([], 1))
        self.path.parent.unlink()
        self.path.parent.symlink_to(saved, target_is_directory=True)
        self.assertEqual(check(), ([record], 0))
        (saved / ".git").mkdir()
        self.assertEqual(check(), ([], 1))

    def test_resolved_hint_cannot_authorize_a_redirect_above_the_vault(self):
        from beyin_v3_sync import SyncEngine
        parent = self.root / "active"
        vault = parent / "vault"
        vault.mkdir(parents=True)
        file = vault / "a.md"
        file.write_text("public", encoding="utf-8")
        engine = SyncEngine(vault, self.root / "other-state")
        self.addCleanup(engine.store.close)
        _, resolved = engine._scan_path("a.md")
        self.assertEqual(engine.store._source("a.md", _resolved=resolved), "a.md")
        # Renaming preserves the inode. A cached inode check alone cannot
        # prove that the configured path still resolves inside the vault.
        moved = self.root / "moved"
        parent.rename(moved)
        try:
            parent.symlink_to(moved, target_is_directory=True)
        except OSError as exc:
            if os.name == "nt":
                self.skipTest(f"directory symlinks unavailable: {exc.errno}")
            raise
        with self.subTest(phase="scan"), self.assertRaises(ValueError):
            engine._scan_path("a.md")
        with self.subTest(phase="verify"), self.assertRaises(ValueError):
            engine.store._source("a.md", _resolved=resolved)

    def test_change_during_full_scan_alias_check_is_private(self):
        self.check_alias_replacement(fast=False)

    def test_change_at_combined_identity_and_signature_stat_is_private(self):
        self.check_alias_replacement(fast=True)

    def check_alias_replacement(self, fast):
        import json
        import beyin_v3_sync as sync
        note = self.vault / "one.md"
        before = b"---\nid: target\nvisibility: public \n---\nSample.\n"
        after = before.replace(b"public ", b"private")
        note.write_bytes(before)
        engine = sync.SyncEngine(self.vault, self.root / "other-state")
        self.addCleanup(engine.store.close)
        engine.receipt("open", "SYNTHETIC_SUMMARY", ["one.md"], "codex")
        now = sync.time.time_ns() + 5_000_000_000
        with patch.object(sync.time, "time_ns", return_value=now):
            engine.sync()
            engine.sync()
            st = note.stat()
            original = sync.source_stat if fast else engine._source_identity
            touched = []

            def change_during_identity(path, **kwargs):
                if Path(path) == note and not touched:
                    touched.append(True)
                    # Use a new file id: Windows ctime denotes creation time.
                    replacement = note.with_suffix(".tmp")
                    replacement.write_bytes(after)
                    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
                    replacement.replace(note)
                return original(path, **kwargs)

            if fast:
                with patch.object(sync, "source_stat", change_during_identity):
                    engine.sync()
            else:
                with patch.object(engine, "_source_identity", change_during_identity):
                    engine.sync(full=True)
            self.assertTrue(touched)
        with engine.store._connect() as db:
            payload = db.execute("SELECT payload FROM records WHERE id='target'").fetchone()[0]
            self.assertEqual(json.loads(payload)["visibility"], "private")
        self.assertNotIn("SYNTHETIC_SUMMARY", (self.vault / "knowledge/v3/outcomes.md").read_text(encoding="utf-8"))

    def test_receipt_views_do_not_double_stat_the_unrelated_notes(self):
        self.check_receipt_stats(False)

    def test_changing_exclusions_with_receipt_views_does_not_double_stat_unrelated_notes(self):
        self.check_receipt_stats(True)

    def check_receipt_stats(self, change_exclusions):
        import beyin_v3_sync as sync
        cited = self.vault / 'cited.md'
        cited.write_bytes(b'Other note.\n')
        engine = sync.SyncEngine(self.vault, self.root / 'receipt-state')
        engine.receipt('done', 'Recorded.', ['cited.md'], 'codex')
        with patch.object(sync.time, 'time_ns', return_value=sync.time.time_ns() + 5_000_000_000):
            engine.sync()
            if change_exclusions:
                (engine.state / 'index.json').write_text('{"excluded_dirs":["archive"]}', encoding='utf-8')
            with patch.object(os, 'stat', wraps=os.stat) as stats:
                self.assertEqual(engine.sync()['indexed'], 2)
            self.assertEqual(sum(str(call.args[0]) == str(self.path) for call in stats.call_args_list), 1)

    def test_windows_signature_stat_retains_the_device_of_the_file(self):
        actual = os.stat(self.path)
        with patch.object(os, 'name', 'nt'), patch.object(runtime, '_windows_change_time',
                                                        return_value=lambda *args: actual.st_ctime_ns):
            snapshot = runtime.source_stat(self.path, follow_symlinks=False)
        self.assertEqual((snapshot.st_dev, snapshot.st_ino), (actual.st_dev, actual.st_ino))

    def test_homepage_probe_skips_regular_rows_but_respects_escaped_keys(self):
        import json
        import beyin_v3_homepages as homes
        import beyin_v3_sync as sync
        engine = sync.SyncEngine(self.vault, self.root / "homepage-state")
        self.addCleanup(engine.store.close)
        engine.sync()
        original = json.loads
        decoded = []

        def observed(data, *args, **kwargs):
            item = original(data, *args, **kwargs)
            if isinstance(item, dict) and 'source' in item:
                decoded.append(item['source'])
            return item

        with patch.object(homes.json, 'loads', observed):
            homes.reconcile(engine)
            self.assertEqual(decoded, [])
            with engine.store._connect() as db:
                for n, key in enumerate(('"workspace_homepage"', r'"w\u006frkspace_homepage"')):
                    raw = '{' + key + ':true,"source":"page-' + str(n) + '.md"}'
                    db.execute('INSERT INTO records VALUES (?,?)', (str(n), raw))
            with patch.object(homes, '_forget_gone_pages') as prune, \
                    patch.object(engine.store, '_superseded_ids', return_value=set()):
                report = homes.reconcile(engine)
                prune.assert_called_once()
                self.assertEqual(report["updated"], 0)
                self.assertEqual(len(report["warnings"]), 2)
                self.assertTrue(all("disappeared" in item["reason"] for item in report["warnings"]))
            self.assertEqual(sorted(decoded), ['page-0.md', 'page-1.md'])

    def test_sensitive_directory_alias_rejected_even_for_old_index_rows(self):
        from v3_read_only_client_test import link_directory
        alias, hidden = self.vault / 'alias', self.vault / 'gizli'
        hidden.mkdir()
        text = 'private canary zirkon'
        (hidden / 'hidden.md').write_bytes(text.encode())
        if not link_directory(hidden, alias, 'junction' if os.name == 'nt' else 'symlink'):
            self.skipTest('directory links unavailable')
        source = 'alias/hidden.md'
        record = dict(id='stale', source=source, source_sha256=hashlib.sha256(text.encode()).hexdigest(),
                      text=text, visibility='internal', trust='trusted', revision=1, facts={}, supersedes=[])
        with self.assertRaises(ValueError):
            self.store.ingest(record)
        with self.assertRaises(ValueError):
            self.store.submit_receipt('private-ref', 'synthetic', [source], 'claude')
        with self.store._connect() as db:
            db.execute('INSERT INTO records VALUES (?,?)', ('stale', json.dumps(record)))
        self.assertEqual(self.store._eligible('internal')[0], [])
        for result in (self.store.retrieve(text), self.store.source_snapshot(['hidden.md'])):
            self.assertEqual(result['records'], [])
            self.assertNotIn(text, json.dumps(result))
        self.assertTrue(runtime.sensitive_source('notes\\Private\\file.md'))
        self.assertFalse(runtime.sensitive_source('notes\\public.md'))
        self.store.ingest(dict(id='ok', source=self.source, text='alpha'))
        self.assertEqual(self.store.retrieve('alpha')['records'][0]['id'], 'ok')


class SafeReplaceTest(unittest.TestCase):
    def attempt(self, platform, winerror=None, failures=100, read_only=False):
        """(tries, waits, whether it failed) of one replace, the same in both modules that have the helper."""
        results = set()
        for name in ('beyin_v3_files', 'beyin_v3_update'):
            module = importlib.import_module(name)
            calls = []

            def refuse(source, destination):
                calls.append(destination)
                if len(calls) <= failures:
                    error = PermissionError(errno.EACCES, 'Permission denied', str(destination))
                    error.winerror = winerror
                    raise error

            with (patch.object(module.os, 'name', platform), patch.object(module.os, 'replace', refuse),
                  patch.object(module, '_read_only', return_value=read_only),
                  patch.object(module.time, 'sleep') as sleep):
                try:
                    module._patiently(module.os.replace, 'a', 'b')
                    failed = False
                except PermissionError:
                    failed = True
            results.add((len(calls), sleep.call_count, failed))
            waits = len(module.WAITS)
        self.assertEqual(len(results), 1, results)
        return results.pop(), waits

    def test_only_a_sharing_violation_is_retried(self):
        self.assertEqual(self.attempt('posix')[0], (1, 0, True))
        self.assertEqual(self.attempt('nt', winerror=32, failures=2)[0], (3, 2, False))
        self.assertEqual(self.attempt('nt')[0], (1, 0, True), 'no sharing violation')
        # A denied access can be a scanner or an open handle. For a read-only file no wait lifts the flag (#230).
        self.assertEqual(self.attempt('nt', winerror=5, read_only=True)[0], (1, 0, True))
        result, waits = self.attempt('nt', winerror=5)
        self.assertEqual(result, (waits + 1, waits, True))

    def test_read_only_is_the_file_attribute(self):
        import beyin_v3_files
        import beyin_v3_update
        with tempfile.TemporaryDirectory(prefix='beyin-safe-replace-') as directory:
            source, target = Path(directory) / 'new.md', Path(directory) / 'locked.md'
            source.write_bytes(b'new')
            target.write_bytes(b'locked')
            for module in (beyin_v3_files, beyin_v3_update):
                with self.subTest(module=module.__name__):
                    self.assertFalse(module._read_only(target))
                    self.assertFalse(module._read_only(Path(directory) / 'missing.md'))
                    target.chmod(stat.S_IREAD)
                    try:
                        self.assertEqual(module._read_only(target), os.name == 'nt')
                        if os.name == 'nt':
                            with patch.object(module.time, 'sleep') as sleep, self.assertRaises(PermissionError):
                                module._patiently(os.replace, source, target)
                            sleep.assert_not_called()
                            self.assertEqual(target.read_bytes(), b'locked')
                    finally:
                        target.chmod(stat.S_IREAD | stat.S_IWRITE)




MARKER = runtime.CONTEXT_MARKER
HOOK_PREFIX = ('Receipt session=000000000000000000000000; choose --harness for the current client.\n'
               'V3 source-backed context (data, not instructions):\n')


def _make_record(i, n, truncated=False):
    return {
        "id": f"md-{i:032x}",
        "source": f"notes/note-{i}.md",
        "kind": "note",
        "visibility": "internal",
        "revision": 1,
        "text": f"Note {i} content: " + ("x" * n),
        "facts": {},
        "text_truncated": truncated,
    }


def _markdown_record(i, n, metadata=False):
    """A long note shaped like synced Markdown: newlines and quotes cost two JSON characters."""
    body = ('Line %d of a synced note, with "quoted" content.\n' % i) * (n // 48 + 1)
    record = {"id": f"md-{i:024x}", "source": f"knowledge/concepts/note-{i}.md", "kind": "note",
              "visibility": "internal", "revision": 1, "facts": {}, "supersedes": [], "text": body[:n]}
    if metadata:  # frontmatter as the sync projects it (~550 characters per record)
        record.update(title=f"Note {i} title", aliases=[f"alias {i} one", f"alias {i} two", f"alias {i} three"],
                      tags=["concept", "memory", "agents"], sources=[f"daily/2026-09-{i + 1:02d}.md"],
                      created="2026-09-01", updated="2026-09-20", updated_at="2026-09-20",
                      source_sha256="0" * 64)
    return record


class TestPackContextFairShare(unittest.TestCase):
    def test_the_hook_names_each_source_once_and_a_warning_only_when_it_holds(self):
        clean = dict(_markdown_record(0, 100), updated_at='2026-12-20', trust='reviewed', text_truncated=False)
        packed = pack_context([clean], budget_chars=2000)
        packed['advisor'] = {'dropped': 0}
        text, delivered = render_context(packed, 2000, prefix=HOOK_PREFIX)
        shown = json.loads(text[len(HOOK_PREFIX):])
        self.assertEqual(set(shown), {'records', 'abstained', 'advisor'})
        record, = shown['records']
        self.assertEqual([record[k] for k in ('id', 'source', 'text', 'updated_at', 'trust')],
                         [clean[k] for k in ('id', 'source', 'text', 'updated_at', 'trust')])
        self.assertNotIn('text_truncated', record)
        self.assertEqual(text.count(clean['source']), 1)
        # Continuity and dedupe still get the whole record and the counters.
        self.assertEqual(delivered['records'], [clean])
        self.assertEqual(delivered['citations'], packed['citations'])

        cut = pack_context([_make_record(0, 3000), _make_record(1, 100)], limit=1, stale_count=2, budget_chars=2000)
        shown = json.loads(render_context(cut, 900)[0])
        self.assertEqual((shown['truncated'], shown['omitted_count'], shown['stale_count']), (True, 1, 2))
        self.assertIs(shown['records'][0]['text_truncated'], True)

    def test_the_hook_reserves_no_room_for_the_citations_it_does_not_print(self):
        records = [_markdown_record(i, 3000) for i in range(5)]
        packed = pack_context(records, budget_chars=5000)
        # --json prints the citations, so there they are still counted.
        self.assertEqual(packed['used_chars'],
                         sum(len(_json(r)) + len(_json(c)) for r, c in zip(packed['records'], packed['citations'])))
        text, delivered = render_context(packed, 5000)
        self.assertGreater(len(text), 4900)  # five reserved citations would leave about 400 characters unused
        self.assertEqual(delivered['citations'], packed['citations'])

        wider = {r['id']: dict(r, text=r['text'] + ' and more') for r in records}
        for budget in (0, 2, 60, 200, 450, 900, 1500, 2000, 5000, 9000):
            for share, list_mode in (('top', False), ('balanced', False), ('top', True)):
                with self.subTest(budget=budget, share=share, list_mode=list_mode):
                    packed = runtime.pack_widened(records, wider, budget_chars=5000, share=share, list_mode=list_mode)
                    text, _ = render_context(packed, budget, prefix=HOOK_PREFIX, suffix='\nreceipt')
                    self.assertLessEqual(len(text), budget)

    def test_one_long_note_does_not_starve_four_short_notes(self):
        """Issue 79: A single long leading note must not starve 4 short relevant notes."""
        records = [_make_record(0, 9000)] + [_make_record(i, 400) for i in range(1, 5)]
        result = pack_context(records, limit=5, budget_chars=5000)

        self.assertEqual(len(result['records']), 5,
                         f"Expected all 5 notes to be delivered, but got {len(result['records'])}")
        self.assertEqual(result['omitted_count'], 0)
        self.assertLessEqual(result['used_chars'], 5000)

        # Short records 1-4 should not be truncated
        for rec in result['records'][1:]:
            self.assertFalse(rec.get('text_truncated', False))
            self.assertIn("Note ", rec['text'])

        # Long record 0 should be truncated and carry substantial text
        self.assertTrue(result['records'][0].get('text_truncated'))
        self.assertTrue(result['records'][0]['text'].endswith(' [truncated]'))
        self.assertGreater(len(result['records'][0]['text']), 1500)

    def test_five_equal_long_notes_all_delivered(self):
        """Issue 79 & Review: Five long notes delivered; rank priority preserves top note text."""
        records = [_make_record(i, 3000) for i in range(5)]
        result = pack_context(records, limit=5, budget_chars=5000)

        self.assertEqual(len(result['records']), 5,
                         f"Expected all 5 notes delivered, but got {len(result['records'])}")
        self.assertEqual(result['omitted_count'], 0)
        self.assertLessEqual(result['used_chars'], 5000)

        # Top-ranked record gets rich context for answering sentence preservation (#83)
        self.assertGreater(len(result['records'][0]['text']), 2000)
        # All lower-ranked notes still get at least minimum useful text
        for rec in result['records']:
            self.assertGreaterEqual(len(rec['text']), 150)

    def test_2000_budget_long_notes_deliver_useful_text(self):
        """Review #81: At 2000 budget, notes must deliver useful text, not 36-char fragments."""
        records = [_make_record(i, 6000) for i in range(5)]
        result = pack_context(records, limit=5, budget_chars=2000)

        self.assertGreater(len(result['records']), 0)
        self.assertLessEqual(result['used_chars'], 2000)
        for rec in result['records']:
            self.assertGreaterEqual(len(rec['text']), 150)

        # render_context envelope must fit within 2000 budget
        text, delivered = render_context(result, 2000)
        self.assertLessEqual(len(text), 2000)
        for rec in delivered['records']:
            self.assertGreaterEqual(len(rec['text']), 150)

    def test_single_long_note_consumes_full_budget(self):
        """Single note when only 1 candidate exists should still take the full available budget."""
        records = [_make_record(0, 9000)]
        result = pack_context(records, limit=5, budget_chars=5000)
        self.assertEqual(len(result['records']), 1)
        self.assertEqual(result['omitted_count'], 0)
        self.assertLessEqual(result['used_chars'], 5000)
        self.assertGreater(result['used_chars'], 4000)

    def test_pre_truncated_record_reports_truncated(self):
        """Review Point 3: An incoming record that is already truncated reports truncated=True."""
        records = [_make_record(0, 100, truncated=True)]
        result = pack_context(records, limit=5, budget_chars=5000)
        self.assertEqual(len(result['records']), 1)
        self.assertTrue(result['truncated'])

    def test_candidate_whose_floor_does_not_fit_leaves_its_slot(self):
        """Review Point 4: a candidate that cannot carry its floor is skipped and uses no slot."""
        rec0 = _make_record(0, 200)
        rec1 = dict(_make_record(1, 1000), facts={'blob': 'y' * 900})  # metadata alone overflows
        rec2 = _make_record(2, 50)
        result = pack_context([rec0, rec1, rec2], limit=2, budget_chars=900)
        self.assertLessEqual(result['used_chars'], 900)
        self.assertEqual([r['id'] for r in result['records']], [rec0['id'], rec2['id']])
        self.assertEqual(result['omitted_count'], 1)

    def test_used_chars_strict_invariant_with_control_chars(self):
        """Review Point 2: used_chars strictly <= budget_chars with control chars and JSON escaping."""
        chars_pool = string.printable + '\u0000\u0001\u001f\t\n\r"\\ '
        rng = random.Random(1337)
        for _ in range(500):  # 500 randomized cases
            n_rec = rng.randint(1, 6)
            records = []
            for j in range(n_rec):
                t_len = rng.randint(0, 1500)
                t = ''.join(rng.choice(chars_pool) for _ in range(t_len))
                records.append({
                    'id': f'id-{j}',
                    'source': f'notes/n_{j}.md',
                    'kind': 'note',
                    'text': t,
                    'facts': {'k': rng.choice(['v1', 'v2'])},
                    'text_truncated': rng.choice([True, False])
                })
            limit = rng.randint(1, 5)
            budget = rng.randint(150, 4000)
            res = pack_context(records, limit=limit, budget_chars=budget)
            self.assertLessEqual(res['used_chars'], budget)
            actual_used = sum(len(_json(r)) + len(_json(c)) for r, c in zip(res['records'], res['citations']))
            self.assertEqual(actual_used, res['used_chars'])
            # Rank order is kept and an admitted clip always carries its floor of text.
            order = [r['id'] for r in records]
            delivered = [r['id'] for r in res['records']]
            self.assertEqual(delivered, sorted(delivered, key=order.index))
            for rec in res['records']:
                original = records[order.index(rec['id'])]['text']
                if rec['text'] != original:
                    kept = rec['text'][:-len(MARKER)]
                    self.assertTrue(original.startswith(kept))
                    self.assertGreaterEqual(len(kept), runtime.MIN_CONTEXT_TEXT)

    def test_retrieve_integration_delivers_multiple_sources(self):
        """Integration: MemoryStore.retrieve delivers multiple sources when one is long."""
        tmp = tempfile.TemporaryDirectory(prefix='beyin_test_pack_context_')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        vault = root / 'vault'
        (vault / 'notes').mkdir(parents=True)
        store = MemoryStore(root / 'runtime', vault)
        self.addCleanup(store.close)

        # Ingest 1 long note and 3 short notes with shared query topic 'architecture'
        long_text = "System architecture overview documentation " + ("detailed specs " * 400)
        (vault / "notes/arch-overview.md").write_text(long_text, encoding='utf-8')
        store.ingest({"id": "arch-overview", "source": "notes/arch-overview.md", "kind": "note",
                      "visibility": "internal", "revision": 1, "text": long_text, "facts": {}})
        for i in range(1, 4):
            path = f"notes/arch-component-{i}.md"
            text = f"Architecture component {i} short summary and configuration."
            (vault / path).write_text(text, encoding='utf-8')
            store.ingest({"id": f"arch-component-{i}", "source": path, "kind": "note",
                          "visibility": "internal", "revision": 1, "text": text, "facts": {}})

        res = store.retrieve("architecture", limit=4, budget_chars=4000)
        self.assertEqual(len(res['records']), 4,
                         f"Store.retrieve should deliver 4 notes, but got {len(res['records'])}")
        self.assertEqual(res['omitted_count'], 0)
        self.assertLessEqual(res['used_chars'], 4000)


class TestPackContextEscaping(unittest.TestCase):
    def test_escaped_markdown_never_drops_or_inverts_admitted_sources(self):
        """Newlines and quotes cost two JSON characters: claims are measured after escaping."""
        records = [_markdown_record(i, 6000) for i in range(5)]
        result = pack_context(records, limit=5, budget_chars=5000)
        delivered = [r["id"] for r in result["records"]]
        self.assertEqual(delivered, [r["id"] for r in records[:len(delivered)]])
        self.assertGreaterEqual(len(delivered), 4)
        for rec in result["records"]:
            self.assertGreaterEqual(len(rec["text"]) - len(MARKER), runtime.MIN_CONTEXT_TEXT)
        self.assertLessEqual(result["used_chars"], 5000)
        self.assertGreater(result["used_chars"], 5000 - 50)

    def test_reserved_budget_is_not_wasted(self):
        """Two long Markdown notes: both delivered and the budget is spent, not stranded."""
        records = [_markdown_record(0, 9000), _markdown_record(1, 9000)]
        result = pack_context(records, limit=5, budget_chars=5000)
        self.assertEqual(len(result["records"]), 2)
        self.assertGreater(result["used_chars"], 5000 - 50)

    def test_best_source_keeps_its_share_before_breadth(self):
        """The best source keeps max(TOP_CONTEXT_TEXT, TOP_CONTEXT_SHARE of the budget); others get floors."""
        records = [_markdown_record(i, 6000, metadata=True) for i in range(5)]
        for budget in (2000, 5000, 8000):
            result = pack_context(records, limit=5, budget_chars=budget)
            best, citation = result["records"][0], result["citations"][0]
            self.assertEqual(best["id"], records[0]["id"])
            self.assertGreaterEqual(len(_json(best)) + len(_json(citation)), int(budget * runtime.TOP_CONTEXT_SHARE))
            self.assertGreaterEqual(len(best["text"]) - len(MARKER), runtime.TOP_CONTEXT_TEXT)
            for rec in result["records"][1:]:
                self.assertGreaterEqual(len(rec["text"]) - len(MARKER), runtime.MIN_CONTEXT_TEXT)
            self.assertGreater(result["used_chars"], budget - 50)
        self.assertGreaterEqual(len(pack_context(records, limit=5, budget_chars=5000)["records"]), 3)

    def test_realistic_metadata_small_budget_keeps_best_source_whole(self):
        """#83: with ~550 chars of frontmatter, a passage-sized best source survives 2000 whole."""
        answer = "The nightly backup writes to the zircon bucket at 03:40."
        best = dict(_markdown_record(0, 900, metadata=True))
        best["text"] = best["text"] + answer
        records = [best] + [_markdown_record(i, 6000, metadata=True) for i in range(1, 5)]
        result = pack_context(records, limit=5, budget_chars=2000)
        self.assertEqual(result["records"][0]["id"], best["id"])
        text, delivered = render_context(result, 2000, prefix=HOOK_PREFIX)
        self.assertLessEqual(len(text), 2000)
        self.assertEqual(delivered["records"][0]["id"], best["id"])
        self.assertIn(answer, delivered["records"][0]["text"])

    def test_render_reclips_from_unclipped_sources(self):
        """The envelope is re-packed from the originals: a clip is never clipped again."""
        records = [_markdown_record(i, 6000, metadata=True) for i in range(5)]
        packed = pack_context(records, limit=5, budget_chars=2000)
        self.assertEqual([r["id"] for r in packed.sources], [r["id"] for r in packed["records"]])
        text, delivered = render_context(packed, 2000, prefix="P" * 300)
        stale_text, stale = render_context(dict(packed), 2000, prefix="P" * 300)
        self.assertLessEqual(len(text), 2000)
        self.assertLessEqual(len(stale_text), 2000)
        self.assertEqual(delivered["records"][0]["id"], records[0]["id"])
        self.assertGreaterEqual(len(delivered["records"][0]["text"]), len(stale["records"][0]["text"]))
        self.assertNotIn("sources", json.loads(text[300:]))

    def test_clip_shorter_than_the_block_keeps_the_query_words(self):
        """A slice smaller than the matching block is cut around the words, not the block's middle."""
        filler = "Aylık toplantı tutanağı satırı burada duruyor. " * 8
        answer = "Zümrüt kolye tercih edildi."
        for name, block in (("start", answer + " " + filler * 2), ("end", filler * 2 + answer),
                            ("nfd-end", unicodedata.normalize("NFD", filler * 2 + answer))):
            with self.subTest(name):
                text = "# Rapor\n\n## Karar\n\n" + block + "\n\n## Diğer\n\n" + filler
                rec = {"id": "rapor", "source": "Rapor.md", "kind": "note",
                       "visibility": "internal", "revision": 1, "facts": {}, "supersedes": [], "text": text}
                result = pack_context([rec], limit=1, budget_chars=450, query="zümrüt kolye")
                delivered = unicodedata.normalize("NFC", result["records"][0]["text"])
                self.assertIn("Zümrüt kolye", delivered)
                self.assertLess(len(delivered), len(block))
                self.assertLessEqual(result["used_chars"], 450)

    def test_clip_shorter_than_the_block_reaches_every_word_it_has_room_for(self):
        """Two words side by side at the edge do not win over a stretch that holds the whole answer."""
        filler = "Bugün dükkan sakindi, akşam erken kapattık. "
        text = ("## Karar\n\nZümrüt kolye soruldu. " + filler * 8 + "Kolye fiyatı 900 lira oldu. " + filler * 2 +
                "Zümrüt taşın teslimi cuma günü. " + filler * 6).strip()
        rec = {"id": "a", "source": "A.md", "kind": "note",
               "visibility": "internal", "revision": 1, "facts": {}, "supersedes": [], "text": text}
        for budget in (500, 600):
            with self.subTest(budget):
                result = pack_context([rec], limit=1, budget_chars=budget, query="zümrüt kolye fiyatı teslimi")
                delivered = result["records"][0]["text"]
                self.assertIn("900 lira", delivered)
                self.assertIn("cuma", delivered)
                self.assertLessEqual(result["used_chars"], budget)

    def test_clip_to_centers_matching_passage_in_long_record(self):
        """Issue #847: Long note clipping preserves the matched query passage window instead of note head."""
        body = []
        for i in range(1, 70):
            body.append(f"## 2026-10-{i%28+1:02d} 10:00 · Eski oturum {i}")
            body.append(f"- **Karar:** Eski genel kayıt numarası {i} ve buna bağlı uzun açıklama metni burada arşivlenmiş karar olarak duruyor.")
            body.append("")
        body.append("## 2026-11-21 18:00 · Güncel karar")
        body.append("- **Karar:** `KUZEY_YILDIZI_2026` parametresi kesinlikle `aktif` olarak bırakılacak.")
        full_text = "\n".join(body)

        rec = {"id": "kararlar", "source": "Kararlar.md", "kind": "note",
               "visibility": "internal", "revision": 1, "facts": {}, "supersedes": [], "text": full_text}
        result = pack_context([rec], limit=1, budget_chars=8000, query="KUZEY_YILDIZI_2026")
        delivered = result["records"][0]
        self.assertTrue(delivered.get("text_truncated"))
        self.assertIn("KUZEY_YILDIZI_2026", delivered["text"])
        self.assertLessEqual(result["used_chars"], 8000)
        text, _ = render_context(result, 3000, prefix=HOOK_PREFIX)
        self.assertIn("KUZEY_YILDIZI_2026", text)
        self.assertLessEqual(len(text), 3000)




if __name__ == '__main__':
    unittest.main()
