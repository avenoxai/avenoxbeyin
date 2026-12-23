"""Dotted-name ranking priority in strict passage search (Refs #1235)."""
import unittest
from tests import v3_passage_test

passage = v3_passage_test.passage
PAD = 'Ek teknik ayrıntılar ve bağlam notları bu bölümde tutulur. ' * 6


class SearchDottedNamePriorityTest(v3_passage_test.Vault):
    def test_exact_beats_subpart_beats_scattered(self):
        cases = [
            (('api.fxtwitter.com', 'https://api.fxtwitter.com/user/status/1'),
             ('api.fxtwitter.com', 'fxtwitter.com api', 'Fxtwitter api notu.')),
            (('next.config.ts',), ('next.config.ts ayarı', 'next.config.mjs ts ayarı', 'Next ts config baktım.')),
        ]
        for idx, (queries, (exact_txt, part_txt, loose_txt)) in enumerate(cases):
            self.ingest(f'e{idx}', f'# Tam\n\n{exact_txt}. {PAD}', f'notes/e{idx}.md', updated_at='2026-09-10T10:00:00Z')
            self.ingest(f'p{idx}', f'# Parça\n\n{part_txt}. {PAD}', f'notes/p{idx}.md', updated_at='2026-09-20T10:00:00Z')
            self.ingest(f's{idx}', f'# Kısa\n\n{loose_txt}', f'notes/s{idx}.md', updated_at='2026-10-01T10:00:00Z')
            for query in queries:
                with self.subTest(query=query):
                    self.assertEqual(self.sources(query), [f'notes/e{idx}.md', f'notes/p{idx}.md', f'notes/s{idx}.md'])
        self.assertEqual(passage.loose_ranking(self.store, 'next.config.ts', limit=3)[:2], ['e1', 'p1'])

    def test_two_label_domain_and_cctld_guards(self):
        for i in range(10):
            self.ingest(f'bg{i}', f'# Arka {i}\n\nFarklı proje konusu {i}.', f'notes/bg{i}.md')
        self.ingest('ex', f'# Ana\n\nDoğrudan fxtwitter.com. {PAD}', 'notes/ex.md', updated_at='2026-09-10T10:00:00Z')
        self.ingest('sub', f'# Alt\n\nJSON için api.fxtwitter.com. {PAD}', 'notes/sub.md', updated_at='2026-09-20T10:00:00Z')
        self.ingest('sc', '# Kısa\n\nFxtwitter notu.', 'notes/sc.md', updated_at='2026-10-01T10:00:00Z')
        self.assertEqual(self.sources('fxtwitter.com'), ['notes/ex.md', 'notes/sub.md', 'notes/sc.md'])
        self.ingest('bbc', f'# Haber\n\nKaynak www.bbc.co.uk/news adresi. {PAD}', 'notes/bbc.md', updated_at='2026-09-20T10:00:00Z')
        self.ingest('uk', '# Kısa\n\nBbc news example.co.uk notu.', 'notes/uk.md', updated_at='2026-10-01T10:00:00Z')
        self.assertEqual(self.sources('https://www.bbc.co.uk/news'), ['notes/bbc.md', 'notes/uk.md'])

    def test_section_selection_admission_and_closed_task_gates(self):
        text = f'# Rehber\n\n## Genel\n\nNext ts config özeti.\n\n## Ayar\n\nÜretimde next.config.ts strictMode açık. {PAD}\n'
        self.ingest('guide', text, 'notes/guide.md')
        self.assertIn('strictMode açık', passage.context_for(self.store, 'claude', 'next.config.ts', budget_chars=900)['records'][0]['text'])
        self.ingest('closed', '# Eski\n\nTamamlandı: next.config.ts.', 'tasks/old.md', kind='task', status='done', updated_at='2026-10-01T10:00:00Z')
        self.assertEqual(self.sources('next.config.ts'), ['notes/guide.md', 'tasks/old.md'])
        self.assertEqual(self.sources('https://api.fxtwitter.com/user/status/1'), [])

    def test_unicode_names_stay_whole_and_versions_are_not_names(self):
        self.assertEqual(passage._query_dotted_names('türkçe.com dosya.çalışma.py İŞLEM.dev v3.24.0'),
                         ('türkçe.com', 'dosya.çalışma.py', 'işlem.dev'))
        for name in ('e.com', 'ma.py'):
            exact, partial = passage._compile_dotted_patterns((name,))[0]
            for pattern in (exact, partial):
                self.assertIsNone(pattern.search('türkçe.com dosya.çalışma.py'))
        names = passage._query_dotted_names('İŞLEM.dev')
        patterns = passage._compile_dotted_patterns(names)
        record = {'id': 'x', 'text': 'işlem.dev'}
        self.assertEqual(passage._dotted_match_score((record, '', 0, len(record['text']), ''), patterns, {}), 2)

    def test_metadata_is_scored_once_and_does_not_hide_a_better_passage(self):
        record = {'id': 'guide', 'title': 'next.config', 'text': 'prefix next.config.ts'}
        patterns = passage._compile_dotted_patterns(('next.config.ts',))
        cache = {}
        for end, expected in ((6, 1), (len(record['text']), 2), (6, 1)):
            self.assertEqual(passage._dotted_match_score((record, '', 0, end, ''), patterns, cache), expected)
        self.assertEqual(cache, {'guide': (1,)})

    def test_attached_link_cannot_steal_a_thematic_query(self):
        self.ingest('guide', 'İşlemci sıcaklık ölçümü için iki dakika bekle.', 'notes/a.md')
        self.ingest('media', 'İşlemci https://www.example.com/play/foo', 'notes/b.md', title='Example')
        self.ingest('hidden', 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar',
                    'notes/private.md', visibility='private')
        prompt = 'İşlemci sıcaklık ölçümü https://www.example.com/play/bar'
        for result in (self.strict(prompt), self.store.retrieve(prompt, strict=True),
                       self.store.retrieve(prompt, explicit=True)):
            self.assertEqual([r['id'] for r in result['records']], ['guide', 'media'])
        self.assertEqual(self.sources('https://www.example.com/play/foo'), ['notes/b.md'])
        self.assertEqual(self.sources('Example https://www.example.com/play/foo')[0], 'notes/b.md')

    def test_explicit_dotted_name_uses_only_already_admitted_records(self):
        self.ingest('manual', 'The runtime uses maple.site.json during startup.', 'notes/a.md')
        self.ingest('filler', 'Site maple json', 'notes/b.md')
        self.ingest('hidden', 'maple.site.json', 'notes/c.md', visibility='private')
        for flags in ({}, {'list_mode': True}):
            result = self.store.retrieve('maple.site.json', explicit=True, **flags)
            self.assertEqual([r['id'] for r in result['records']], ['manual', 'filler'])
        self.assertEqual(self.store.retrieve('venus.harbor.dev', explicit=True)['records'], [])

    def test_query_dotted_names_and_subparts(self):
        for query, expected in [
            ('https://api.fxtwitter.com/user/status/1', ('api.fxtwitter.com',)),
            ('https://www.bbc.co.uk/news', ('bbc.co.uk',)),
            ('https://user.name@example.com/path/config.json', ('example.com', 'config.json')),
            ('http://192.168.1.5:8080/x sürüm 3.24.0 oran 0.20', ()),
            ("api.fxtwitter.com'den ve next.config.ts", ('api.fxtwitter.com', 'next.config.ts')),
        ]:
            self.assertEqual(passage._query_dotted_names(query), expected)
        self.assertEqual((passage._dotted_subparts('bbc.co.uk'), passage._dotted_subparts('news.bbc.co.uk')),
                         ((), ('bbc.co.uk', 'news.bbc')))


class MixedPassageInstallTest(v3_passage_test.Vault):
    def test_old_core_keeps_evidence_and_stale_source_gates(self):
        """A partial update can leave the 3.25.2 core beside a new passage reader."""
        import importlib.util
        import sys
        import types
        from unittest.mock import patch

        self.ingest('guide', '# Quartz\n\nQuartz calibration owner Alpha.', 'notes/guide.md')
        core = v3_passage_test.runtime
        legacy = types.ModuleType('beyin_v3')
        optional = {'_detail_terms', '_specific_names', '_link_topic', '_link_weight',
                    'asks_about_topic', 'empty_question', 'strip_query_fillers', 'blank_person_form'}
        legacy.__dict__.update({key: value for key, value in vars(core).items() if key not in optional})
        spec = importlib.util.spec_from_file_location('mixed_passage', passage.__file__)
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {'beyin_v3': legacy}):
            spec.loader.exec_module(module)
            query = 'Quartz calibration owner'
            result = module.context_for(self.store, 'codex', query)
            self.assertEqual([row['id'] for row in result['records']], ['guide'])
            self.assertEqual(module.loose_ranking(self.store, query), ['guide'])
            (self.vault / 'notes/guide.md').write_text('changed', encoding='utf-8')
            self.assertEqual(module.context_for(self.store, 'codex', query)['records'], [])


if __name__ == '__main__':
    unittest.main()
