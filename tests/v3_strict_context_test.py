#!/usr/bin/env python3
"""Strict automatic context: per-turn injection only on meaningful lexical matches."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from v3_package_helpers import isolated_path, patient_hook

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
spec = importlib.util.spec_from_file_location('v3_strict_evaluator', ROOT / 'scripts/evaluate_v3.py')
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)

LONG_LOG = ('Session log. ' + ' '.join(f'filler{i}' for i in range(400)) +
            ' The team discussed the screenshot problem and the deploy calendar and the budget.')
SHORT_NOTE = 'Quartz observatory calibration: the GoPlus quota is wasted because every candidate is rescanned.'
OTHER_NOTE = 'Grocery list for the weekend: apples, bread, olive oil.'


class StrictRetrieveTest(unittest.TestCase):
    def setUp(self):
        self.module = evaluator.load_runtime()
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-strict-test-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = self.module.MemoryStore(root / 'runtime', self.vault)
        self.addCleanup(lambda: evaluator.close_store(self.store))
        self.ingest('daily-log', LONG_LOG, 'daily/2026-09-11.md')
        self.ingest('quota-note', SHORT_NOTE, 'knowledge/goplus-quota.md')
        self.ingest('grocery', OTHER_NOTE, 'notes/grocery.md')

    def ingest(self, id, text, source):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        self.store.ingest({'id': id, 'kind': 'note', 'status': 'active', 'visibility': 'internal',
                           'text': text, 'facts': {}, 'source': source, 'updated_at': '2026-09-18T10:00:00Z'})

    def sources(self, query, **kwargs):
        return [record['source'] for record in self.store.retrieve(query, **kwargs)['records']]

    def test_wrappers_do_not_remove_explicit_topic_with_the_same_stem(self):
        self.assertEqual(self.module._strict_query_tokens('not notlarda'), {'not'})
        self.assertEqual(self.module._strict_query_tokens('konu konusunda'), {'konu'})
        self.assertEqual(self.module._strict_query_tokens('hakkında Quartz notlarda'), {'quartz'})
        self.assertIn('clientserver', self.module._strict_query_tokens('client-server hakkında'))

    def test_common_turkish_question_forms_leave_only_the_topic(self):
        for query in ('Quartz hakkında ne var', 'Quartz hakkında NELER VAR?', 'Quartz hakkındaki notlar neler',
                      'notlarımda Quartz ile ilgili ne yazıyor', 'kayıtlarda Quartz konusundaki notlarımızdaki',
                      'Quartz hakkında ne yazmıştım', 'Quartz ile ilgili ne yazmışım', 'Quartz hakkında ne yazdım',
                      'Quartz hakkında ne biliyorsun'):
            with self.subTest(query=query):
                terms = self.module._strict_query_tokens(query) - self.module.STOPWORDS
                self.assertEqual(terms - {'not'}, {'quartz'})
        self.assertEqual(self.module._strict_query_tokens('ne var'), {'ne'})
        # "var" and "yazıyor" are topics unless they close the question "ne ...".
        self.assertIn('var', self.module._strict_query_tokens('JavaScript var let farkı'))
        self.assertIn('kayit', self.module._strict_query_tokens('kayıt kayıtlarda'))

    def test_question_form_does_not_hide_a_note_or_add_an_unrelated_one(self):
        self.ingest('unrelated', 'Depoda üç kapı var, anahtar bende.', 'notes/depo.md')
        for query in ('Quartz hakkında neler biliyoruz', 'Quartz hakkında ne var',
                      'Quartz hakkındaki notlarımda ne yazıyor'):
            for passages in (True, False):
                with self.subTest(query=query, passages=passages):
                    self.store.STRICT_PASSAGES = passages
                    context = self.store.context_for('claude', query, strict=True)
                    self.assertEqual([record['source'] for record in context['records']],
                                     ['knowledge/goplus-quota.md'])
        for passages in (True, False):
            self.store.STRICT_PASSAGES = passages
            for query, expected in (('ne var', []), ('var kapı', ['notes/depo.md'])):
                with self.subTest(query=query, passages=passages):
                    context = self.store.context_for('claude', query, strict=True)
                    self.assertEqual([record['source'] for record in context['records']], expected)

    def test_wrapper_words_stay_when_the_notes_are_not_asked_about_a_topic(self):
        asks = self.module.asks_about_topic
        for query in ('Quartz hakkında ne var', 'Quartz konusundaki kararlar', 'Quartz ile ilgili neler var',
                      "Quartz'la ilgili ne yazıyor", 'notlarımda Quartz', 'kayıtlarda Quartz', 'Suna hakkında ne biliyoruz',
                      'su faturası hakkında ne var'):
            with self.subTest(query=query):
                self.assertTrue(asks(query))
        for query in ('klasörde neler var', 'ekranda ne yazıyor', 'Hakkında sayfasını güncelle', 'ilgili testleri çalıştır',
                      'şimdi ilgili dosyayı aç', 'dosya ne hakkında', 'bu hata hakkında ne biliyoruz',
                      'şu dosya hakkında ne var', 'onunla ilgili notlarda ne var', 'bunların hakkında ne biliyoruz'):
            with self.subTest(query=query):
                self.assertFalse(asks(query))
        self.assertIn('var', self.module._strict_query_tokens('JavaScript var hakkında ne biliyoruz'))
        # Hatırla and --strip-fillers share this text; a title made of these words keeps them.
        self.assertEqual(self.module.strip_query_fillers('Ne Var Ne Yok'), 'Ne Var Ne Yok')

    def test_everyday_question_does_not_bring_a_note_that_shares_one_word(self):
        self.ingest('folders', 'Klasör düzeni: indirilenler her cuma boşaltılır.', 'notes/klasor.md')
        self.ingest('errors', 'Hata kodları tabloda duruyor.', 'notes/hatalar.md')
        self.ingest('moments', '# Neler\n\nHaftanın güzel anları bu sayfaya yazılır.', 'notes/neler.md')
        self.ingest('column', '# Ne Var Ne Yok\n\nKöşe yazısı cuma günü çıkıyor.', 'notes/kose.md')
        for query, expected in (('klasörde ne var', []), ('klasörde neler var', []), ('neler klasörlendi', []),
                                ('bu hata hakkında ne biliyoruz', []), ('hatada ne yazıyor', []),
                                ('bu hata hakkında ne yazmıştım', []), ('ne yazmıştım', []),
                                ('neler var', []), ('ne var ne yok', []), ('notlarda neler var', []),
                                ('klasör hakkında ne var', ['notes/klasor.md']),
                                ('Neler', ['notes/neler.md']),
                                ('Neler sayfasına haftayı ekle', ['notes/neler.md']),
                                ('Ne Var Ne Yok köşesi', ['notes/kose.md'])):
            with self.subTest(query=query):
                context = self.store.context_for('claude', query, strict=True)
                self.assertEqual([record['source'] for record in context['records']], expected)

    def test_strict_retrieval_preserves_topic_shared_with_a_wrapper(self):
        self.ingest('topic-note', 'Konu bilgisi burada.', 'notes/topic.md')
        self.assertEqual(self.sources('konu', strict=True), ['notes/topic.md'])
        self.assertEqual(self.sources('konu konusunda', strict=True), ['notes/topic.md'])

    def test_single_shared_word_is_not_a_match_in_strict_mode(self):
        self.assertEqual(self.sources('is the budget approved', strict=False), ['daily/2026-09-11.md'])
        self.assertEqual(self.sources('is the budget approved', strict=True), [])

    def test_daily_logs_are_excluded_from_strict_context_only(self):
        query = 'screenshot problem and deploy calendar'
        self.assertIn('daily/2026-09-11.md', self.sources(query, strict=False))
        self.assertEqual(self.sources(query, strict=True), [])

    def test_meaningful_match_survives_strict_mode(self):
        self.assertEqual(self.sources('why is the GoPlus quota wasted', strict=True), ['knowledge/goplus-quota.md'])

    def test_strict_keep_overrides_strict_exclude(self):
        (self.store.state_dir / 'retrieval.json').write_text(
            json.dumps({'strict_exclude': ['knowledge/'], 'strict_keep': ['knowledge/']}), encoding='utf-8')
        self.assertEqual(self.sources('why is the GoPlus quota wasted', strict=True), ['knowledge/goplus-quota.md'])

    def test_strict_keep_matches_whole_path_components(self):
        kept = 'proj/İstanbul Arşivi/Kurallar.md'
        sibling = 'project/Kurallar.md'
        self.ingest('project-rules', 'Quartz rollback uses the amber switch.', kept)
        self.ingest('sibling-rules', 'Quartz rollback uses the violet switch.', sibling)
        for prefix in ('proj', 'proj\\İstanbul Arşivi\\', kept, ''):
            with self.subTest(prefix=prefix):
                (self.store.state_dir / 'retrieval.json').write_text(json.dumps({
                    'strict_exclude': ['proj/', 'project/'], 'strict_keep': [prefix],
                }, ensure_ascii=False), encoding='utf-8')
                expected = [kept] if prefix else []
                query = 'quartz rollback switch'
                self.assertEqual(self.sources(query, strict=True), expected)
                context = self.store.context_for('claude', query, strict=True)
                self.assertEqual([record['source'] for record in context['records']], expected)

    def test_strict_abstains_when_nothing_relates(self):
        result = self.store.retrieve('thanks that was great', strict=True)
        self.assertEqual(result['records'], [])
        self.assertTrue(result['abstained'])

    def test_explicit_retrieve_keeps_default_behaviour(self):
        self.assertEqual(self.sources('is the budget approved'), ['daily/2026-09-11.md'])


class StrictHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-strict-hook-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        home = root / 'home'
        home.mkdir()
        self.env = {'HOME': str(home), 'USERPROFILE': str(home), 'APPDATA': str(home / 'appdata'),
                    'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(root), 'TMP': str(root),
                    'PATH': isolated_path(), 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1',
                    'BEYIN_V3_NO_SPAWN': '1'}
        for key in ('SYSTEMROOT', 'WINDIR'):
            if key in os.environ:
                self.env[key] = os.environ[key]
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        from beyin_v3_sync import SyncEngine
        note = self.vault / 'knowledge/goplus-quota.md'
        note.parent.mkdir(parents=True)
        note.write_text(SHORT_NOTE, encoding='utf-8')
        log = self.vault / 'daily/2026-09-11.md'
        log.parent.mkdir(parents=True)
        log.write_text(LONG_LOG, encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()

    def invoke(self, prompt):
        payload = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'strict-session',
                   'event_id': 'strict-' + prompt[:8], 'cwd': str(self.vault), 'prompt': prompt}
        result = subprocess.run([sys.executable, str(patient_hook(self.vault.parent, HOOK)), '--vault', str(self.vault), '--state', str(self.state),
                                 '--harness', 'claude'], input=json.dumps(payload), capture_output=True,
                                text=True, env=self.env, check=True)
        return json.loads(result.stdout)

    def test_prompt_without_meaningful_match_injects_nothing(self):
        self.assertEqual(self.invoke('thanks that was great'), {})
        self.assertEqual(self.invoke('is the budget approved'), {})

    def test_prompt_with_meaningful_match_injects_source_backed_context(self):
        context = self.invoke('why is the GoPlus quota wasted')['hookSpecificOutput']['additionalContext']
        self.assertIn('knowledge/goplus-quota.md', context)
        self.assertNotIn('daily/2026-09-11.md', context)


if __name__ == '__main__':
    unittest.main()
