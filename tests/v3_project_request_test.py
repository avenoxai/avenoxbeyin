#!/usr/bin/env python3
"""A query naming the selected project plus one of its notes (#1549). Synthetic vault, no model."""
import json
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402

PROJECT = 'lale-bahce'
TARGET = 'projects/lale-bahce/Kararlar.md'
DIARY = 'projects/lale-bahce/Saha.md'


class ProjectRequestTest(unittest.TestCase):
    def setUp(self):
        unhurried = patch.object(passage, 'BUILD_SECONDS', 60)
        unhurried.start()
        self.addCleanup(unhurried.stop)
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-project-request-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        (self.vault / '.beyin-projects.json').write_text(json.dumps({
            'folders': {'projects/lale-bahce': PROJECT, 'projects/deniz': 'deniz'},
            'shared_unscoped': True}), encoding='utf-8')
        self.store = runtime.MemoryStore(Path(self.tmp.name) / 'runtime', self.vault)
        self.addCleanup(self.store.close)
        for i in range(10):
            self.note(f'ortak-{i}.md', f'# Ortak kararlar {i}\n\nKararlar ve rapor {i}.\n')
        self.note('projects/deniz/Kararlar.md', '# Deniz kararlar\n\nMercan iskelesi yenileme kararları.\n')
        self.note(DIARY, '# Saha\n\nBugün rapor yazıldı, kuvars taşındı.\n\n## Işık ölçümü\n\nGölge azaldı.\n')

    def note(self, source, text, **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        self.store.ingest(dict({'id': source, 'kind': 'note', 'visibility': 'internal', 'text': text, 'facts': {},
                                'source': source, 'updated_at': '2026-09-20T10:00:00Z'}, **extra))

    def decision(self, **extra):
        self.note(TARGET, '# Lale Bahçe kararlar\n\nPlanlama ve tasarım kararları.\n', **extra)

    def sources(self, query, project=PROJECT, **kwargs):
        return [r['source'] for r in self.store.context_for('claude', query, project=project, strict=True,
                                                            **kwargs)['records']]

    def test_project_name_and_note_name_find_the_projects_note(self):
        self.decision()
        for query in ('Lale Bahce kararlar', 'lale-bahce kararları', 'lalebahce kararlar', 'Lale Bahçemizin kararlarımız'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [TARGET])

    def test_turkish_suffixes_capitals_and_decomposed_letters(self):
        self.decision()
        for query in ("Lale Bahçe'nin kararları", 'Lale Bahçe’deki kararlarımız', 'LALE BAHÇE KARARLARI',
                      'LALE BAHÇENİN KARARLARI', "LALE BAHÇE'NİN KARARLARINI"):
            for form in ('NFC', 'NFD'):
                with self.subTest(query=query, form=form):
                    self.assertEqual(self.sources(unicodedata.normalize(form, query)), [TARGET])
        self.note('projects/isik/Kararlar.md', '# Kararlar\n\nLamba seçildi.\n', project='ışık-istasyonu')
        for query in ('IŞIK İSTASYONU KARARLARI', 'Işık İstasyonu’nun kararları', 'ışık istasyonu kararlar'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query, 'ışık-istasyonu'), ['projects/isik/Kararlar.md'])

    def test_a_name_many_notes_share_asks_for_none_of_them(self):
        for i in range(40):  # common enough that the word alone stays below the floor
            self.note(f'gorusme-{i}.md', f'# Toplantı {i}\n\nKonuşma {i}.\n')
        own = [f'projects/lale-bahce/toplanti-{i}.md' for i in range(6)]
        for source in own[:5]:
            self.note(source, '# Toplantı\n\nÇay içildi.\n')
        self.assertEqual(sorted(self.sources('Lale Bahçe toplantı')), own[:5])
        self.note(own[5], '# Toplantı\n\nÇay içildi.\n')
        for query in ('Lale Bahçe toplantı', 'Lale Bahçe toplantı yap'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [])

    def test_words_outside_the_name_leave_the_ordinary_search_alone(self):
        # A heading, a request ("göster") or a question word is not in the note's name.
        self.decision()
        for i in range(10):  # common enough that a word alone stays below the floor
            self.note(f'gunce-{i}.md', f'# Günce {i}\n\nIşık ve test notu {i}.\n')
        self.note('projects/lale-bahce/Deneme.md', '# Deneme\n\n## Test\n\nKonuşma.\n')
        for query in ('Lale Bahçe ışık', 'Lale Bahçe test et', 'Lale Bahçe kararlarını göster', 'Lale Bahçe kararları neler?'):
            with self.subTest(query=query), patch.object(passage, '_project_request', return_value=[]):
                before = self.sources(query)
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), before)

    def test_a_request_word_that_is_the_topic_is_kept(self):
        for word in ('Kontrol', 'Konu', 'Dosya'):
            for siblings in (1, 5):
                with self.subTest(word=word, siblings=siblings):
                    for i in range(siblings):
                        self.note(f'projects/lale-bahce/liste-{i}.md', f'# Alan{i} listesi\n\nMadde {i}.\n')
                    target = f'projects/lale-bahce/{word} listesi.md'
                    self.note(target, f'# {word} listesi\n\nBirinci madde.\n')
                    self.assertEqual(self.sources(f'Lale Bahçe {word.lower()} listesi'), [target])

    def test_a_topic_found_only_in_a_body_is_not_replaced_by_a_partial_name(self):
        self.note('projects/lale-bahce/Haftalik.md', '# Haftalık\n\nKontrol listesi burada duruyor.\n')
        self.note('projects/lale-bahce/Teslim listesi.md', '# Teslim listesi\n\nBirinci madde.\n')
        self.assertEqual(self.sources('Lale Bahçe kontrol listesi'), ['projects/lale-bahce/Haftalik.md'])

    def test_a_long_word_after_an_apostrophe_stays_whole(self):
        for i in range(40):
            self.note(f'mimari-{i}.md', f'# Architecture {i}\n\nNot {i}.\n')
        self.note('projects/lale-bahce/Architecture.md', '# Architecture\n\nBir çizim.\n')
        self.assertEqual(self.sources("Lale Bahçe l'architecture"), ['projects/lale-bahce/Architecture.md'])

    def test_a_note_name_comes_before_headings_of_other_notes(self):
        self.decision()
        self.note('projects/lale-bahce/Toplanti.md', '# Toplantı\n\n## Kararlar\n\nÇay alınacak.\n')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])

    def test_the_section_whose_body_matches_comes_along(self):
        # The note's name is in every section, so the short one ranks first.
        self.note(TARGET, '# Kayıtlar\n\n## Kısa\n\nTamam.\n\n## Boş\n\nHenüz yok, sonra bakılacak bir konu.\n\n'
                          '## Uzun\n\nSon kararlar şunlar: ' + 'fidan seçimi, sulama düzeni, çit boyası; ' * 8 + '\n')
        text = self.store.context_for('claude', 'Lale Bahce kararlar', project=PROJECT, strict=True)['records'][0]['text']
        self.assertIn('Son kararlar şunlar', text)

    def test_shared_notes_do_not_push_the_projects_note_out(self):
        self.decision()
        for i in range(120):  # makes "karar" rare enough for shared notes to pass the floor
            self.note(f'diger-{i}.md', f'# Konu{i}\n\nBaşka{i} metin{i}.\n')
        self.assertGreater(len(self.sources('kararlar')), 1)
        found = self.sources('Lale Bahce kararlar')
        self.assertEqual(found[0], TARGET)
        self.assertEqual(len(found), len(set(found)))
        self.assertLessEqual(len(found), 5)
        self.assertEqual(self.sources('Lale Bahce kararlar', limit=1), [TARGET])
        self.assertEqual(self.sources('Lale Bahce kararlar', limit=0), [])

    def test_unrelated_queries_stay_empty(self):
        self.decision()
        for query in ('Lale Bahce', 'kararlar', 'Lale kararlar', 'Lale Bahce kuvars fiyordu', 'Lale Bahce rapor',
                      'Lale Bahce kararlar fiyordu', 'Lale Bahce güncelle', 'Lale Bahce devam', 'Deniz kararlar',
                      'Deniz mercan iskelesi yenileme', 'Lale Bahce projects'):
            with self.subTest(query=query):
                self.assertEqual(self.sources(query), [])

    def test_gates_still_apply(self):
        for extra in ({'visibility': 'private'}, {'trusted': False}, {'project': 'deniz'},
                      {'status': 'archived'}):
            with self.subTest(extra=extra):
                self.decision(id='gate-' + next(iter(extra)), **extra)
                self.assertNotIn(TARGET, self.sources('Lale Bahce kararlar'))
        self.decision()
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])
        (self.vault / TARGET).write_text('# Değişti\n', encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])

    def test_strict_exclude_still_applies(self):
        self.decision()
        (self.store.state_dir / passage.CONFIG_NAME).write_text(
            json.dumps({'strict_exclude': ['projects/lale-bahce/']}), encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])

    def test_records_with_their_own_project_need_no_scope_file(self):
        (self.vault / '.beyin-projects.json').unlink()
        self.decision(project=PROJECT)
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])


if __name__ == '__main__':
    unittest.main()
