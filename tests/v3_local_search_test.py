#!/usr/bin/env python3
"""Local search over the index: word counts, order, a project's own note, and folders a note may have left."""
import itertools
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402


class SearchFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-local-search-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(self.store.close)

    def note(self, source, text, **extra):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        self.store.ingest(dict({'id': source, 'kind': 'note', 'visibility': 'internal', 'text': text, 'facts': {},
                                'source': source, 'updated_at': '2026-09-20T10:00:00Z'}, **extra))


class CandidateCountsTest(SearchFixture):
    """Word counts of whole notes are reused by later hook processes, and never change an answer."""

    def setUp(self):
        super().setUp()
        self.cache = self.store.state_dir / 'token-counts.json'
        self.add('one', 'Quartz mirror calibration calibration. Kitapların metni.',
                 aliases=['observatory'], facts={'lens': 'blue'})
        self.add('two', 'Quartz calibration mirror mirror mirror.', source='telescope-guide.md')

    def add(self, ident, text, source=None, **extra):
        self.note(source or ident + '.md', text, id=ident, title=ident, project='alpha', **extra)

    def reader(self):
        """A later process: a new read-only store over the same state."""
        return runtime.MemoryStore(self.store.state_dir, self.vault, read_only=True)

    def cached_notes(self, call):
        """The answer, and how many notes had to be counted for it."""
        real, seen = runtime._token_counts, []
        prefixes = tuple(record['text'] + ' ' for record in self.store._records())

        def spy(text):
            if text.startswith(prefixes):
                seen.append(text)
            return real(text)
        with patch.object(runtime, '_token_counts', side_effect=spy):
            result = call()
        return result, len(seen)

    def assertSameAsUncached(self, query, **params):
        # Disable reuse only; the original count computation is the oracle.
        with patch.object(runtime._CountCache, 'counts', lambda _, text: runtime._token_counts(text)):
            expected = self.reader().candidates(query, **params)
        self.assertEqual(self.store.candidates(query, **params), expected)
        self.assertEqual(self.reader().candidates(query, **params), expected)

    def change(self, ident, **fields):
        """Change a record behind the engine's back."""
        with self.store._connect() as db:
            record = json.loads(db.execute('SELECT payload FROM records WHERE id=?', (ident,)).fetchone()[0])
            db.execute('UPDATE records SET payload=? WHERE id=?', (runtime._json(dict(record, **fields)), ident))

    def test_new_read_only_store_reuses_counts_without_tokenising_notes(self):
        expected, cold = self.cached_notes(lambda: self.store.candidates('quartz mirror'))
        self.assertGreater(cold, 0)
        self.assertEqual(self.cached_notes(lambda: self.reader().candidates('quartz mirror')), (expected, 0))

    def test_query_mutations_and_filename_salience_do_not_pollute_counts(self):
        for query in ('quartz mirror', 'telescope guide', 'kitabım metin', 'observatory lens',
                      'what is the status', 'quartz mirror'):
            with self.subTest(query=query):
                self.assertSameAsUncached(query)

    def test_cached_counts_keep_first_seen_key_order(self):
        text = 'zeta alpha zeta beta calibration mirror'
        expected = list(runtime._token_counts(text).items())
        cache = runtime._CountCache(self.store.state_dir)
        self.assertEqual(list(cache.counts(text).items()), expected)
        cache.save()
        self.assertEqual(list(runtime._CountCache(self.store.state_dir).counts(text).items()), expected)

    def test_index_changes_invalidate_even_with_the_same_revision(self):
        self.store.candidates('quartz mirror')
        text = 'Changed calibration observatory.'
        for fields in ({'text': text}, {'facts': {'lens': 'green'}}, {'aliases': ['dome']},
                       {'title': 'New calibration'}, {'source': 'quartz-mirror.md'}):
            with self.subTest(fields=fields):
                source = fields.get('source', 'one.md')
                (self.vault / source).write_bytes(text.encode())
                self.change('one', source_sha256=runtime.hashlib.sha256(text.encode()).hexdigest(), **fields)
                _, missed = self.cached_notes(lambda: self.store.candidates('quartz mirror'))
                self.assertGreater(missed, 0)

    def test_warm_cache_reapplies_freshness_visibility_trust_scope_and_supersession(self):
        self.store.candidates('quartz mirror')
        (self.vault / 'one.md').write_text('External edit.', encoding='utf-8')
        self.assertEqual([r['id'] for r in self.reader().candidates('quartz mirror')], ['two'])
        for fields in ({'visibility': 'private'}, {'trust': 'untrusted'}, {'project': 'beta'}):
            with self.subTest(fields=fields):
                self.change('two', **fields)
                self.assertEqual(self.reader().candidates('quartz mirror', project='alpha'), [])
                self.change('two', visibility='internal', trust='reviewed', project='alpha')
        self.assertEqual([r['id'] for r in self.reader().candidates('quartz mirror')], ['two'])
        self.add('new', 'Quartz mirror calibration replacement.', supersedes=['two'])
        self.assertEqual([r['id'] for r in self.reader().candidates('quartz mirror')], ['new'])

    def test_read_only_miss_does_not_create_or_update_cache(self):
        self.reader().candidates('quartz mirror')
        self.assertFalse(self.cache.exists())
        self.store.candidates('quartz mirror')
        before = self.cache.read_bytes(), self.cache.stat().st_mtime_ns
        self.reader().candidates('telescope guide')
        self.assertEqual((self.cache.read_bytes(), self.cache.stat().st_mtime_ns), before)

    def test_cached_and_uncached_topical_retrieval_keep_all_gate_combinations(self):
        for ident, fields in (('public', {'visibility': 'public'}), ('private', {'visibility': 'private'}),
                              ('waiting', {'status': 'waiting'}), ('archived', {'status': 'archived'}),
                              ('untrusted', {'trust': 'untrusted'})):
            self.add(ident, f'Quartz mirror calibration {ident} guide.', **fields)
        for project, audience, statuses, strict in itertools.product(
                (None, 'alpha', 'beta'), ('public', 'internal', 'private'),
                (None, ('active',), ('waiting',)), (False, True)):
            params = dict(project=project, audience=audience, statuses=statuses, strict=strict)
            with self.subTest(**params):
                self.assertSameAsUncached('quartz mirror', **params)

    def test_a_damaged_old_or_oversized_cache_is_a_miss_and_is_rebuilt(self):
        text = 'Quartz mirror calibration calibration.'
        expected = self.store.candidates('quartz mirror')
        original = self.cache.read_text(encoding='utf-8')
        saved = json.loads(original)
        invalid_entry = dict(saved, records={key: {'quartz': True} for key in saved['records']})
        for blob in ('', '{', '[]', '{}', original.replace(runtime._counts_version(), 'old'),
                     json.dumps(invalid_entry), '[' * 10000 + '0' + ']' * 10000):
            with self.subTest(blob=blob[:20], length=len(blob)):
                self.cache.write_text(blob, encoding='utf-8')
                counts = runtime._CountCache(self.store.state_dir).counts(text)
                self.assertEqual(counts, runtime._token_counts(text))
                actual, misses = self.cached_notes(lambda: self.reader().candidates('quartz mirror'))
                self.assertEqual(actual, expected)
                self.assertGreater(misses, 0)
                self.assertEqual(self.cache.read_text(encoding='utf-8'), blob)
                self.assertEqual(self.store.candidates('quartz mirror'), expected)
                self.assertEqual(json.loads(self.cache.read_text(encoding='utf-8')), saved)
        with patch.object(runtime._CountCache, 'MAX_BYTES', 1):
            actual, misses = self.cached_notes(lambda: self.reader().candidates('quartz mirror'))
        self.assertEqual(actual, expected)
        self.assertGreater(misses, 0)

    def test_write_failure_only_costs_performance_and_cleans_temporary_file(self):
        expected = self.reader().candidates('quartz mirror')
        with patch.object(runtime.os, 'replace', side_effect=OSError('synthetic lock')):
            self.assertEqual(self.store.candidates('quartz mirror'), expected)
        self.assertEqual(list(self.store.state_dir.glob('.token-counts-*')), [])


class NonStrictRankTest(SearchFixture):
    """Non-strict retrieval ranks by BM25 over stem counts, so a long hub note cannot win every query."""

    def ids(self, query, **kwargs):
        return [r['id'] for r in self.store._retrieve(query, candidate_only=True, **kwargs)]

    def test_a_focused_note_outranks_a_hub_that_shares_more_terms(self):
        # The hub is newer, so it would also win any tie on updated_at.
        self.note('projects/hub.md', 'Project hub. ' + ' '.join(f'topic{i}' for i in range(400)) +
                  ' Mentions in passing: deploy, calendar, budget.', id='hub', updated_at='2026-10-01T10:00:00Z')
        self.note('knowledge/deploy-calendar.md', 'Deploy calendar: releases go out on Tuesdays after the freeze.',
                  id='target')
        self.note('notes/grocery.md', 'Grocery list for the weekend: apples, bread, olive oil.', id='grocery')
        # The hub shares all three terms, the target two; a raw count puts the hub first.
        self.assertEqual(self.ids('deploy calendar budget')[:2], ['target', 'hub'])
        self.assertEqual([r['id'] for r in self.store.candidates('deploy calendar budget')][:2], ['target', 'hub'])
        # Ordering changes, recall does not: a single shared term still qualifies, but not in a strict search.
        self.assertEqual(self.ids('budget'), ['hub'])
        self.assertEqual(self.ids('budget', strict=True), [])

    def test_note_about_a_term_outranks_one_that_mentions_it(self):
        # The note about rollbacks has the larger vocabulary, so a presence-only weight
        # prefers the short mention; only how often the terms occur tells them apart.
        self.note('notes/weekly-sync.md', 'Weekly sync: hiring, offsite, rollback plan.', id='mention',
                  updated_at='2026-10-02T10:00:00Z')
        self.note('knowledge/rollback.md', 'Rollback plan. Rollback the release first; rollback order matters. Each '
                  'rollback is verified, and the rollback plan names an owner, a window, the schema, '
                  'the cache, the queue, the dashboards and the pager rotation.', id='about')
        self.assertEqual(self.ids('rollback plan')[:2], ['about', 'mention'])


PROJECT = 'lale-bahce'
OWN = 'projects/lale-bahce/'
TARGET = OWN + 'Kararlar.md'


class ProjectRequestTest(SearchFixture):
    """A query naming the selected project plus one of its notes (#1549)."""

    def setUp(self):
        super().setUp()
        unhurried = patch.object(passage, 'BUILD_SECONDS', 60)
        unhurried.start()
        self.addCleanup(unhurried.stop)
        self.scopes({'projects/lale-bahce': PROJECT, 'projects/deniz': 'deniz'})
        for i in range(10):
            self.note(f'ortak-{i}.md', f'# Ortak kararlar {i}\n\nKararlar ve rapor {i}.\n')
        self.note('projects/deniz/Kararlar.md', '# Deniz kararlar\n\nMercan iskelesi yenileme kararları.\n')
        self.note(OWN + 'Saha.md',
                  '# Saha\n\nBugün rapor yazıldı, kuvars taşındı.\n\n## Işık ölçümü\n\nGölge azaldı.\n')

    def scopes(self, folders):
        (self.vault / '.beyin-projects.json').write_text(
            json.dumps({'folders': folders, 'shared_unscoped': True}), encoding='utf-8')

    def decision(self, **extra):
        self.note(TARGET, '# Lale Bahçe kararlar\n\nPlanlama ve tasarım kararları.\n', **extra)

    def sources(self, query, project=PROJECT, **kwargs):
        return [r['source'] for r in self.store.context_for('claude', query, project=project, strict=True,
                                                            **kwargs)['records']]

    def test_project_name_and_note_name_find_the_projects_note(self):
        self.decision()
        self.note('projects/isik/Kararlar.md', '# Kararlar\n\nLamba seçildi.\n', project='ışık-istasyonu')
        for project, target, queries in (
                (PROJECT, TARGET, ('Lale Bahce kararlar', 'lale-bahce kararları', 'lalebahce kararlar',
                                   'Lale Bahçemizin kararlarımız', "Lale Bahçe'nin kararları",
                                   'Lale Bahçe’deki kararlarımız', 'LALE BAHÇE KARARLARI', 'LALE BAHÇENİN KARARLARI',
                                   "LALE BAHÇE'NİN KARARLARINI")),
                ('ışık-istasyonu', 'projects/isik/Kararlar.md',
                 ('IŞIK İSTASYONU KARARLARI', 'Işık İstasyonu’nun kararları', 'ışık istasyonu kararlar'))):
            for query, form in itertools.product(queries, ('NFC', 'NFD')):
                with self.subTest(query=query, form=form):
                    self.assertEqual(self.sources(unicodedata.normalize(form, query), project), [target])

    def test_a_name_many_notes_share_asks_for_none_of_them(self):
        for i in range(40):  # common enough that the word alone stays below the floor
            self.note(f'gorusme-{i}.md', f'# Toplantı {i}\n\nKonuşma {i}.\n')
        own = [OWN + f'toplanti-{i}.md' for i in range(6)]
        for source in own[:5]:
            self.note(source, '# Toplantı\n\nÇay içildi.\n')
        self.assertEqual(sorted(self.sources('Lale Bahçe toplantı')), own[:5])
        self.note(own[5], '# Toplantı\n\nÇay içildi.\n')
        for query in ('Lale Bahçe toplantı', 'Lale Bahçe toplantı yap'):
            self.assertEqual(self.sources(query), [], query)

    def test_words_outside_the_name_leave_the_ordinary_search_alone(self):
        # A heading, a request ("göster") or a question word is not in the note's name.
        self.decision()
        for i in range(10):  # common enough that a word alone stays below the floor
            self.note(f'gunce-{i}.md', f'# Günce {i}\n\nIşık ve test notu {i}.\n')
        self.note(OWN + 'Deneme.md', '# Deneme\n\n## Test\n\nKonuşma.\n')
        for query in ('Lale Bahçe ışık', 'Lale Bahçe test et', 'Lale Bahçe kararlarını göster',
                      'Lale Bahçe kararları neler?'):
            with self.subTest(query=query):
                with patch.object(passage, '_project_request', return_value=[]):
                    before = self.sources(query)
                self.assertEqual(self.sources(query), before)

    def test_a_request_word_that_is_the_topic_is_kept(self):
        for word, siblings in itertools.product(('Kontrol', 'Konu', 'Dosya'), (1, 5)):
            with self.subTest(word=word, siblings=siblings):
                for i in range(siblings):
                    self.note(OWN + f'liste-{i}.md', f'# Alan{i} listesi\n\nMadde {i}.\n')
                target = OWN + f'{word} listesi.md'
                self.note(target, f'# {word} listesi\n\nBirinci madde.\n')
                self.assertEqual(self.sources(f'Lale Bahçe {word.lower()} listesi'), [target])

    def test_a_topic_found_only_in_a_body_is_not_replaced_by_a_partial_name(self):
        self.note(OWN + 'Haftalik.md', '# Haftalık\n\nKontrol listesi burada duruyor.\n')
        self.note(OWN + 'Teslim listesi.md', '# Teslim listesi\n\nBirinci madde.\n')
        self.assertEqual(self.sources('Lale Bahçe kontrol listesi'), [OWN + 'Haftalik.md'])

    def test_a_long_word_after_an_apostrophe_stays_whole(self):
        for i in range(40):
            self.note(f'mimari-{i}.md', f'# Architecture {i}\n\nNot {i}.\n')
        self.note(OWN + 'Architecture.md', '# Architecture\n\nBir çizim.\n')
        self.assertEqual(self.sources("Lale Bahçe l'architecture"), [OWN + 'Architecture.md'])

    def test_a_note_name_comes_before_headings_of_other_notes(self):
        self.decision()
        self.note(OWN + 'Toplanti.md', '# Toplantı\n\n## Kararlar\n\nÇay alınacak.\n')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])

    def test_the_section_whose_body_matches_comes_along(self):
        # The note's name is in every section, so the short one ranks first.
        self.note(TARGET, '# Kayıtlar\n\n## Kısa\n\nTamam.\n\n## Boş\n\nHenüz yok, sonra bakılacak bir konu.\n\n'
                          '## Uzun\n\nSon kararlar şunlar: ' + 'fidan seçimi, sulama düzeni, çit boyası; ' * 8 + '\n')
        found = self.store.context_for('claude', 'Lale Bahce kararlar', project=PROJECT, strict=True)['records']
        self.assertIn('Son kararlar şunlar', found[0]['text'])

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
        for extra in ({'visibility': 'private'}, {'trusted': False}, {'project': 'deniz'}, {'status': 'archived'}):
            with self.subTest(extra=extra):
                self.decision(id='gate-' + next(iter(extra)), **extra)
                self.assertNotIn(TARGET, self.sources('Lale Bahce kararlar'))
        self.decision()
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])
        excluded = self.store.state_dir / passage.CONFIG_NAME
        excluded.write_text(json.dumps({'strict_exclude': [OWN]}), encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])
        excluded.write_text('{}', encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])
        (self.vault / TARGET).write_text('# Değişti\n', encoding='utf-8')
        self.assertEqual(self.sources('Lale Bahce kararlar'), [])

    def test_records_with_their_own_project_need_no_scope_file(self):
        (self.vault / '.beyin-projects.json').unlink()
        self.decision(project=PROJECT)
        self.assertEqual(self.sources('Lale Bahce kararlar'), [TARGET])


QUERY = 'nebula kalibrasyon planı'


def link_folder(link, target):
    """A folder link that needs no privilege: a junction on Windows, a symlink elsewhere."""
    if os.name == 'nt':
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def unlink_folder(link):
    os.rmdir(link) if os.name == 'nt' else link.unlink()


class FolderMemoryTest(SearchFixture):
    """One prompt looks at each folder once, and still leaves out every note it left out before (#1534)."""

    def link_file(self, link, target):
        try:
            link.symlink_to(target)
        except OSError as error:
            if getattr(error, 'winerror', None) == 1314:
                self.skipTest('file symlinks need a privilege on this Windows machine')
            raise

    def move(self, source, target):
        """Move a folder and leave a link to its new place."""
        target.parent.mkdir(exist_ok=True)
        os.replace(self.vault / source, target)
        link_folder(self.vault / source, target)

    def index(self, *sources):
        for source in sources:
            path = self.vault / source
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f'---\nid: {path.stem}\nkind: note\n---\nNebula kalibrasyon planı: {path.stem} aynası.\n',
                            encoding='utf-8')
        engine = sync.SyncEngine(self.vault, self.root / 'state')
        now = time.time_ns
        for minute in (0, 1):  # the second sync reads the same signatures again and settles them
            with patch.object(sync.time, 'time_ns', side_effect=lambda: now() + minute * 60_000_000_000):
                self.assertEqual(engine.sync()['status'], 'succeeded')
        self.store = engine.store
        self.records, _ = self.store._signed_records()
        self.assertEqual({r['source'] for r in self.records}, set(sources))

    def eligible(self, records=None, unchanged=lambda record, path: True):
        """The gate with every signature trusted: only the look at the path can leave a note out."""
        found, stale = self.store._eligible(records=self.records if records is None else records, unchanged=unchanged)
        return {record['id'] for record in found}, stale

    def assertLeftOut(self, *ids):
        every = {record['id'] for record in self.records}
        for unchanged in (lambda record, path: True, None):
            with self.subTest(signatures=unchanged is not None):
                self.assertEqual(self.eligible(unchanged=unchanged), (every - set(ids), len(ids)))
        delivered = self.store.context_for('claude', QUERY, strict=True, limit=50, budget_chars=20000)
        self.assertEqual({record['id'] for record in delivered['records']}, every - set(ids))

    def test_each_folder_is_looked_at_once(self):
        self.index(*(f'a/b/c/d/n{number}.md' for number in range(40)))
        records, unchanged = self.store._signed_records()
        self.assertIsNotNone(unchanged)
        looked = []

        def counted(read):
            def record(path, *args, **kwargs):
                looked.append(os.fspath(path).replace(os.sep, '/'))
                return read(path, *args, **kwargs)
            return record
        with patch.object(os, 'lstat', counted(os.lstat)), patch.object(os, 'stat', counted(os.stat)):
            found, stale = self.eligible(records, unchanged)
        self.assertEqual((len(found), stale), (40, 0))
        for folder in ('a', 'a/b', 'a/b/c', 'a/b/c/d'):
            self.assertEqual(looked.count((self.vault / folder).as_posix()), 1, folder)
            self.assertLessEqual(looked.count((self.vault / folder / '.git').as_posix()), 1, folder)
        # The note itself is never remembered: it can be replaced by a link at any moment.
        self.assertEqual({looked.count((self.vault / record['source']).as_posix()) for record in self.records}, {1})

    def test_links_out_of_the_vault(self):
        self.index('kalan/a.md', 'kalan/b.md', 'giden/alt/c.md', 'giden/alt/d.md')
        outside = self.root / 'dis'
        self.move('giden', outside / 'giden')
        self.assertLeftOut('c', 'd')
        os.replace(self.vault / 'kalan/b.md', outside / 'b.md')
        self.link_file(self.vault / 'kalan/b.md', outside / 'b.md')
        self.assertLeftOut('b', 'c', 'd')

    def test_a_note_moved_into_a_private_folder_with_a_link_left_behind(self):
        self.index('konu/a.md', 'konu/b.md', 'dizin/alt/c.md', 'dizin/alt/d.md', 'arsiv/e.md')
        private = self.vault / 'private'
        self.move('dizin', private / 'dizin')
        self.move('arsiv', self.vault / 'eski')  # an ordinary folder stays readable
        self.assertLeftOut('c', 'd')
        os.replace(self.vault / 'konu/b.md', private / 'b.md')
        self.link_file(self.vault / 'konu/b.md', Path('../private/b.md'))
        self.assertLeftOut('b', 'c', 'd')

    def test_nested_repositories(self):
        self.index('kalan/a.md', 'depo/alt/b.md', 'depo/alt/c.md', 'modul/d.md', 'ust/depo/e.md', 'ust/f.md')
        (self.vault / '.git').mkdir()  # the vault's own repository hides nothing
        (self.vault / 'depo/.git').mkdir()
        (self.vault / 'modul/.git').write_text('gitdir: ../.git/modules/modul\n', encoding='utf-8')
        (self.vault / 'ust/depo/.git').mkdir()
        self.assertLeftOut('b', 'c', 'd', 'e')

    def test_a_repository_marked_by_a_dangling_link(self):
        self.index('kalan/a.md', 'depo/b.md')
        self.link_file(self.vault / 'depo/.git', 'yok')
        self.assertLeftOut('b')

    @unittest.skipUnless(os.name == 'posix', 'needs POSIX permissions')
    @unittest.skipIf(hasattr(os, 'geteuid') and os.geteuid() == 0, 'root reads every folder')
    def test_unreadable_missing_and_replaced_paths(self):
        self.index('kalan/a.md', 'kilit/b.md', 'yok/c.md', 'klasor/d.md')
        (self.vault / 'yok/c.md').unlink()
        (self.vault / 'yok').rmdir()
        (self.vault / 'klasor/d.md').unlink()
        (self.vault / 'klasor/d.md').mkdir()
        locked = self.vault / 'kilit'
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        self.assertLeftOut('b', 'c', 'd')

    def test_odd_paths_in_the_index_get_the_full_checks(self):
        self.index('dir/a.md', 'Şehir İ/ğ.md')
        outside = self.root / 'x.md'
        outside.write_text('outside', encoding='utf-8')
        record = next(r for r in self.records if r['id'] == 'a')
        for source in ('../x.md', str(outside), str(self.vault / 'dir/a.md'), 'dir/../dir/a.md', 'dir', '.', '..',
                       '', None, 5, 'dir/a.md\x00', 'yok/a.md'):
            with self.subTest(source):
                self.assertEqual(self.eligible([dict(record, source=source)])[0], set())
        # Another spelling of an ordinary note was accepted before and still is.
        for source in ('dir//a.md', './dir/a.md', 'dir/./a.md', 'dir/a.md'):
            with self.subTest(source):
                self.assertEqual(self.eligible([dict(record, source=source)]), ({'a'}, 0))
        self.assertLeftOut()

    def test_the_shortcut_never_vouches_for_a_path_the_full_checks_refuse(self):
        self.index('dir/a.md', 'dir/b.c.md', 'Şehir İ/ğ.md')
        outside = self.root / 'x.md'
        outside.write_text('outside', encoding='utf-8')
        plain, link = self.store._plain_sources(), self.store._link_check()
        for source in ('dir/a.md', 'dir/b.c.md', 'Şehir İ/ğ.md'):
            self.assertTrue(plain(source), source)
        for source in ('../x.md', '..\\x.md', 'dir\\..\\..\\x.md', 'dir/..\\../x.md', 'dir\\a.md', 'dir/a.md.',
                       'dir/a.md ', 'dir /a.md', 'dir./a.md', '.. /x.md', '.../x.md', 'dir/a.md::$DATA', 'dir/a.md:x',
                       'C:x.md', 'C:/x.md', str(outside), '/x.md', 'dir', 'NUL', 'dir/NUL', 'dir/CON.md', 'dir/yok.md'):
            with self.subTest(source):
                if plain(source):
                    self.assertEqual(self.store._source(source), source)
                    link(source)
                if os.name == 'nt':
                    self.assertFalse(plain(source))

    def test_a_vault_reached_through_a_link_gets_the_full_checks(self):
        self.index('dir/a.md')
        self.move('', self.root / 'moved')
        self.assertEqual(self.eligible(), (set(), 1))

    def assertCheckedAgain(self, change):
        """`change` runs while passages are ranked; the bytes at the old path stay the same."""
        self.index('kalan/a.md', 'konu/b.md')
        original, passes = passage.build, []

        def build(*args, **kwargs):
            passes.append(1)
            if len(passes) == 1:
                change()
            return original(*args, **kwargs)
        with patch.object(passage, 'build', build):
            result = self.store.context_for('claude', QUERY, strict=True)
        self.assertEqual({record['id'] for record in result['records']}, {'a'})
        self.assertEqual(len(passes), 2)  # the first answer was refused and the second search looked again

    def test_the_check_before_delivery_sees_a_folder_moved_away(self):
        self.assertCheckedAgain(lambda: self.move('konu', self.vault / 'private/konu'))

    def test_the_check_before_delivery_sees_a_new_repository(self):
        self.assertCheckedAgain(lambda: (self.vault / 'konu/.git').mkdir())

    def test_a_folder_swapped_in_the_middle_of_a_pass(self):
        # A search remembers the folder but checks again before delivery, so nothing behind the swap arrives.
        self.index(*(f'konu/n{number}.md' for number in range(6)))
        outside, folder = self.root / 'dis', self.vault / 'konu'
        judge = runtime.effective_visibility
        for strict in (True, False):
            seen = []

            def swapping(record):
                seen.append(1)
                if len(seen) == 4:
                    self.move('konu', outside)
                return judge(record)
            with self.subTest(strict=strict), patch.object(runtime, 'effective_visibility', swapping):
                result = self.store.context_for('claude', QUERY, strict=strict, limit=20, budget_chars=20000)
                self.assertEqual(result['records'], [])
            unlink_folder(folder)
            os.replace(outside, folder)

    def test_two_prompts_in_one_process_share_nothing(self):
        self.index('kalan/a.md', 'konu/b.md')
        self.assertLeftOut()
        self.move('konu', self.vault / 'private/konu')
        self.assertLeftOut('b')


if __name__ == '__main__':
    unittest.main()
