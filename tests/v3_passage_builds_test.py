#!/usr/bin/env python3
"""The saved passage index: bounded builds, progress between turns, exact counts, rebuilds, configuration.

Synthetic vaults only.
"""
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_passage_store as index_store  # noqa: E402
import beyin_v3_sync as sync  # noqa: E402
from v3_passage_test import FILLER, RICH, Vault  # noqa: E402


def saved_docs(state, format=None):
    """The documents of the index file; none when there is no sound file of this format."""
    snapshot, _status = index_store.read(state, format or passage._FORMAT)
    return snapshot.docs if snapshot else []


class ConfigAndCacheTest(Vault):
    def test_configured_floor_and_exclusions(self):
        self.ingest('arch', 'Zirkon kovası yedekleme arşiv kaydı.', '📦 900-Archive/eski.md')
        self.assertEqual(self.sources('zirkon kovası yedekleme'), ['📦 900-Archive/eski.md'])
        self.configure(strict_exclude=['📦 900-Archive/'])
        self.assertEqual(self.sources('zirkon kovası yedekleme'), [])
        self.configure(strict_floor=1.9)
        self.assertEqual(self.sources('zirkon kovası yedekleme'), [])
        (self.store.state_dir / passage.CONFIG_NAME).write_text('{not json', encoding='utf-8')
        self.assertEqual(self.sources('zirkon kovası yedekleme'), ['📦 900-Archive/eski.md'])  # invalid: defaults
        self.configure(strict_exclude=['📦 900-ARCHIVE\\'], strict_floor='x')
        # The list extends V3's own paths; it cannot drop them. Windows separators and case fold.
        self.assertEqual(passage.settings(self.store.state_dir),
                         {'floor': passage.FLOOR, 'exclude': ('daily/', 'receipts/', '📦 900-ARCHIVE/')})
        self.assertEqual(self.sources('zirkon kovası yedekleme'), [])
        self.configure(strict_exclude=[])
        self.ingest('log', 'Zirkon kovası yedekleme günlük kaydı.', 'daily/2026-09-21.md')
        self.assertEqual(self.sources('zirkon kovası yedekleme'), ['📦 900-Archive/eski.md'])

    def test_exclusion_matches_decomposed_unicode_paths(self):
        decomposed = unicodedata.normalize('NFD', 'Arşiv Öğeleri/eski.md')
        self.ingest('arch', 'Zirkon kovası yedekleme arşiv kaydı.', decomposed)
        self.assertEqual(self.sources('zirkon kovası yedekleme'), [decomposed])
        self.configure(strict_exclude=[unicodedata.normalize('NFC', 'arşiv öğeleri/')])
        self.assertEqual(self.sources('zirkon kovası yedekleme'), [])

    def test_index_is_private_and_rebuilt_when_damaged_or_foreign(self):
        self.ingest('rich', RICH, 'projects/kuzey.md')
        query, state = 'yedekleme zirkon kovası hangisiydi', self.store.state_dir
        first = self.strict(query)
        path = state / index_store.NAME
        self.assertEqual(len(saved_docs(state)), 1)
        if os.name == 'posix':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.write_bytes(b'\x80\x04garbage')
        self.assertEqual(self.strict(query), first)
        self.assertEqual(len(saved_docs(state)), 1)
        # Another tokenizer's file is sound but says nothing about this one's words.
        with patch.object(passage, '_FORMAT', 'another-tokenizer'), \
                patch.object(passage, '_passages', return_value=[['sahte', 0, 5, 'zirkon kova yedekleme', '']]):
            self.strict(query)
        self.assertEqual(len(saved_docs(state, 'another-tokenizer')), 1)
        self.assertEqual(self.strict(query), first)
        self.assertEqual(len(saved_docs(state)), 1)

    def old_index(self, probe_tokens, change):
        """The index as a release with other word rules would leave it: its stems, under its own probe."""
        params = [passage.BLOCK_TARGET, passage.BLOCK_OVERLAP,
                  hashlib.sha256(' '.join(sorted(probe_tokens)).encode()).hexdigest()[:16]]
        self.assertNotEqual(params, passage._PARAMS)
        real = passage._passages

        def older(record):
            return [[head, start, end, change(tokens), only] for head, start, end, tokens, only in real(record)]
        with patch.object(passage, '_FORMAT', json.dumps([*json.loads(passage._FORMAT)[:3], params], separators=(',', ':'))), \
                patch.object(passage, '_passages', older):
            self.assertTrue(passage.build(self.store.state_dir, self.store._records()).saved)

    def test_an_index_with_the_stems_of_an_older_release_is_rebuilt(self):
        probe = 'Kütüphanesindeki notlarımızı güncellediler; running tests quickly İstanbul ŞEHİR 2026'
        later = probe + ' kurulmalı metni claude'
        newest = later + ' çalışıyor devri claude-mem'
        for release, tokens, note, query, stems in (
                ('3.11.0', runtime._tokens(probe), 'Mem0 kurulmasın; yerel hafıza yeterli.',
                 'Mem0 kurulmalı mı', {'kurul': 'kurulmas'}),
                ('3.12.0', runtime._tokens(later), 'Zirkon servisi her gece çalışır.',
                 'zirkon çalışıyor mu', {'calist': 'calisir'}),
                ('3.30.0, before the schwa fold', passage._passage_tokens(newest + ' D-68'),
                 'Məktəb üçün şənbə günü seçildi.', 'mekteb senbe', {'mektep': 'm kt b', 'senb': 's nb'}),
                ('3.32.0, before the identifier fold', passage._passage_tokens(newest + ' məktəb D-68'),
                 'GÖREV-42 kaydı cuma günü kapandı.', 'GÖREV-42', {'gorev-42': 'rev-42', 'gorev42': 'rev42'}),
                ('before the -ki rule', passage._passage_tokens(newest + ' məktəb GÖREV-42 2026-12-01-ADR-42 D-68'),
                 'Kutudakini Selin aldı.', 'kutudaki Selin', {'kutu': 'kutudak'})):
            with self.subTest(release=release):
                self.store = runtime.MemoryStore(self.root / release, self.vault)
                self.ingest('note', note, 'knowledge/note.md')
                self.old_index(tokens, lambda text: ' '.join(stems.get(word, word) for word in text.split()))
                self.assertEqual(self.sources(query), ['knowledge/note.md'])

    def test_changed_record_is_reindexed(self):
        self.ingest('a', 'Zirkon kovası için karar.', 'knowledge/a.md')
        self.assertEqual(self.sources('kobalt deposu'), [])
        self.store.update_task('a', 1, {'text': 'Kobalt deposu için karar.'})
        self.assertEqual(self.sources('kobalt deposu'), ['knowledge/a.md'])

    def test_cold_index_is_built_in_bounded_steps(self):
        for i in range(3):
            self.ingest(f'n{i}', f'# Not {i}\n\n' + FILLER + f'\n\n## Yedekleme\n\nZirkon kovası yedekleme ayarı {i}.',
                        f'knowledge/n{i}.md')
        note_level = self.store.retrieve('zirkon kovası yedekleme', strict=True)
        with patch.object(passage, 'BUILD_SECONDS', -1.0):  # every call may tokenise one record only
            for step in (1, 2):
                self.assertEqual(self.strict('zirkon kovası yedekleme'), note_level)  # pending: old path
                self.assertEqual(len(saved_docs(self.store.state_dir)), step)
            finished = self.strict('zirkon kovası yedekleme')
        self.assertEqual(len(saved_docs(self.store.state_dir)), 3)
        self.assertNotEqual(finished, note_level)
        self.assertEqual(finished, self.strict('zirkon kovası yedekleme'))
        self.assertTrue(all(r['text'].lstrip('# ').startswith('Not ') for r in finished['records']))


class IndexCase(unittest.TestCase):
    """An empty vault and a state folder, with the build limits of a real turn."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-passage-index-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.cache = self.state / index_store.NAME

    def ingest(self, store, id, text, source, **extra):
        path = self.vault / source
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        store.ingest(dict({'id': id, 'kind': 'note', 'visibility': 'internal', 'text': text, 'facts': {},
                           'source': source, 'updated_at': '2026-09-20T10:00:00Z'}, **extra))


QUARTZ = 'quartz observatory calibration'
RECORDS = 6


class ProgressTest(IndexCase):
    """A read-only store (a hook turn while a sync is pending) and warm() keep what they have built."""

    def setUp(self):
        super().setUp()
        self.store = runtime.MemoryStore(self.state, self.vault)
        for number in range(RECORDS):
            self.ingest(self.store, f'n{number}', f'Quartz observatory calibration number {number} uses a zircon '
                        f'reference {number}.', f'knowledge/note-{number}.md')
        self.ingest(self.store, 'd1', 'Quartz daily line.', 'daily/2026-09-20.md')
        self.assertFalse(self.cache.exists())

    def turn(self, **options):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        return passage.context_for(store, 'claude', QUARTZ, **options)

    def notes(self):
        return [record for record in self.store._eligible()[0] if record['id'] != 'd1']

    def assert_reused(self):
        """A turn takes the saved index as it is: no record is tokenised again, nothing is rewritten."""
        with patch.object(passage, '_passages', side_effect=AssertionError('rebuilt')), \
                patch.object(index_store, 'save', side_effect=AssertionError('rewritten')):
            return self.turn()

    def test_complete_index_is_reused_without_rewriting(self):
        expected = self.turn()
        self.assertTrue(expected['records'])
        original = self.cache.read_bytes()
        self.assertEqual(self.assert_reused(), expected)
        self.assertEqual(self.cache.read_bytes(), original)

    def test_note_fallback_does_not_keep_the_pending_build_alive(self):
        retrieve = self.store._retrieve
        active = []

        def fallback(*args, **kwargs):
            active.append(isinstance(sys.exception(), passage.IndexPending))
            return retrieve(*args, **kwargs)

        with patch.object(passage, 'BUILD_SECONDS', -1), patch.object(self.store, '_retrieve', fallback):
            result = passage.context_for(self.store, 'claude', QUARTZ, fallback_pending=True)
        self.assertTrue(result['records'])
        self.assertEqual(active, [False], 'the traceback retains the whole cache during note ranking')

    def test_progress_survives_between_read_only_turns(self):
        database = (self.state / 'memory.sqlite3').read_bytes()
        with patch.object(passage, 'BUILD_SECONDS', -1.0):  # one record of progress per turn
            for done in range(1, RECORDS):
                with self.assertRaises(passage.IndexPending):
                    self.turn(strict=True)
                self.assertEqual(len(saved_docs(self.state)), done)
            context = self.turn(strict=True)
        self.assertTrue(context['records'])
        self.assertEqual((self.state / 'memory.sqlite3').read_bytes(), database)

    def test_frequencies_count_only_the_given_pool(self):
        notes, words = self.notes(), {'quartz', 'observat', 'zircon', '1', 'yok'}
        with runtime._context_budget(time.monotonic() + 30):
            for step in (1, 2):
                with self.assertRaises(passage.IndexPending) as pending:
                    passage.build(self.state, notes, seconds=-1)
                self.assertEqual(pending.exception.cached, step - 1)  # the records it found saved
                snapshot, _status = index_store.read(self.state, passage._FORMAT, words)
                self.assertEqual((snapshot.postings['quartz'][2], len(snapshot.docs)), (step, step))
            # A record that left between turns takes its counts along, before and after it is dropped.
            for whole in (False, True, True):
                actual = passage.build(self.state, notes[1:], words=words, whole=whole)
                expected = passage.build(self.root / 'empty', notes[1:], write=False, words=words)
                self.assertEqual(actual.source_df, expected.source_df)
                self.assertEqual(actual.block_df, expected.block_df)
                self.assertEqual(actual.total, expected.total)

    def test_unwritable_cache_is_only_slower(self):
        blocked = patch.object(index_store.os, 'open', side_effect=PermissionError('read-only state'))
        with blocked, patch.object(passage, 'BUILD_SECONDS', -1.0), self.assertRaises(passage.IndexPending):
            self.turn(strict=True)
        # warm() ends after the first step that could not be saved.
        with blocked, patch.object(passage, 'WARM_STEP_SECONDS', -1.0), \
                patch.object(passage, 'build', wraps=passage.build) as build:
            self.assertEqual(passage.warm(self.store)['status'], 'pending')
        self.assertEqual(build.call_count, 1)
        self.assertFalse(self.cache.exists())

    def test_warm_steps_checkpoint_until_the_turn_pool_is_complete(self):
        written = []
        original = index_store.save

        def write(*args):
            saved = original(*args)
            written.append(len(saved_docs(self.state)))
            return saved

        # One record per step: every step must keep its progress for the next one.
        with patch.object(passage, 'WARM_STEP_SECONDS', -1.0), patch.object(index_store, 'save', write):
            result = passage.warm(self.store)
        self.assertEqual(result['status'], 'complete')
        self.assertEqual(result['records'], RECORDS)  # daily/ stays out, as on the turn path
        self.assertEqual(written, list(range(1, RECORDS + 1)))
        self.assertTrue(self.assert_reused()['records'])


OK_TEXT = '# Kuantum toplantisi\nkuantum toplantisi persembe saat 14te.\n'
# Far above the ~0.1 s a bounded record costs, far below the tens of seconds an unbounded one took.
SECONDS = 8.0
PASSAGE_TOKENS = 700  # metadata plus the tokens of one block; an unbounded title put about 1,200 here
RECORD_PASSAGES = 4096
ENTRY_BYTES = 8 * 1024 * 1024  # of one record's cache entry; an unbounded heading or word took 40-180 MB
LETTERS = 'abcdefghijklmnoprstuvyz'
CONTROL = [c for c in range(1, 32) if c not in (8, 9, 10, 11, 12, 13, 28, 29, 30, 31)]
CONTROL_TITLE = ''.join(chr(CONTROL[i % len(CONTROL)]) for i in range(160))


def _words(rng, count):
    return ' '.join(''.join(rng.choices(LETTERS, k=rng.randint(4, 9))) for _ in range(count))


def _entry_size(entry):
    return len(json.dumps(entry, ensure_ascii=False))


class BuildBoundTest(IndexCase):
    """One note cannot make the per-turn index overrun the hook budget.

    A cold build looks at its deadline only between records, so the passages, the metadata copied into
    each of them and the stored size of a single record are bounded, and the result fits the cache.
    """

    def setUp(self):
        super().setUp()
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.plant('ok', OK_TEXT)

    def plant(self, id, text, **extra):
        self.ingest(self.store, id, text, f'notes/{id}.md', **extra)

    def record(self, id):
        return next(record for record in self.store._records() if record['id'] == id)

    def turn(self):
        started = time.monotonic()
        context = self.store.context_for('claude', 'kuantum toplantisi ne zaman?', strict=True)
        elapsed = time.monotonic() - started
        self.assertIn('notes/ok.md', [r['source'] for r in context['records']])
        self.assertLess(elapsed, SECONDS, f'one note held the per-turn build for {elapsed:.1f}s')

    def cached_entry(self, id):
        snapshot, status = index_store.read(self.state, passage._FORMAT)
        self.assertEqual(status, 'ok', 'the passage index was never written, so every turn rebuilds it')
        record = self.record(id)
        doc = snapshot.by_key.get(bytes.fromhex(passage._key(record)))
        self.assertIsNotNone(doc, 'the planted record must be persisted, or every turn rebuilds it')
        entry = passage._passages(record)
        self.assertEqual(snapshot.passage_count(doc), len(entry))
        self.assertLessEqual(_entry_size(entry), ENTRY_BYTES)
        return record, entry

    def assert_bounded(self, id):
        self.turn()
        record, entry = self.cached_entry(id)
        self.assertLessEqual(len(entry), RECORD_PASSAGES)
        self.assertLessEqual(max(len(item[3].split()) for item in entry), PASSAGE_TOKENS)
        self.turn()  # reads the saved entry instead of tokenising the note again
        return record, entry

    def test_long_title_over_many_tiny_paragraphs(self):
        body = '\n\n'.join('x' for _ in range(120 * 1024 // 3))
        self.plant('planted', body + '\n', title=_words(random.Random(3), 8 * 1024 // 7))
        record, entry = self.assert_bounded('planted')
        # Every part of the note is still covered by some passage, in order.
        self.assertEqual(entry[0][1], 0)
        self.assertEqual(entry[-1][2], len(record['text'].rstrip()))
        self.assertTrue(all(a[1] <= b[1] for a, b in zip(entry, entry[1:])))

    def test_large_aliases_and_facts(self):
        rng = random.Random(5)
        title = _words(rng, 50)
        self.plant('planted', '\n\n'.join(f'satir {i}' for i in range(20000)) + '\n', title=title,
                   facts={f'k{i}': _words(rng, 40) for i in range(200)}, aliases=[_words(rng, 25) for _ in range(32)])
        _record, entry = self.assert_bounded('planted')
        # The name is kept first when the metadata is cut: the title still finds every passage.
        named = passage._passage_tokens(title)
        self.assertTrue(all(named <= set(item[3].split()) for item in entry))

    def test_one_very_large_note(self):
        rng = random.Random(7)
        paragraphs, size = [], 0
        while size < 1.5 * passage.PASSAGE_TEXT_CHARS:
            paragraphs.append(_words(rng, rng.randint(20, 150)) + '.')
            size += len(paragraphs[-1]) + 2
        self.plant('planted', '\n\n'.join(paragraphs) + '\n', title='Buyuk not')
        _record, entry = self.assert_bounded('planted')
        self.assertLessEqual(entry[-1][2], passage.PASSAGE_TEXT_CHARS)
        self.assertGreater(entry[-1][2], passage.PASSAGE_TEXT_CHARS // 2)

    def test_long_heading_path_over_many_tiny_paragraphs(self):
        # No frontmatter at all: the heading path of every block is the amplifier.
        rng = random.Random(11)
        self.plant('planted', '# ' + _words(rng, 2500) + '\n## ' + _words(rng, 2500) + '\n\n' +
                   '\n\n'.join('x' for _ in range(1000)) + '\n')
        _record, entry = self.assert_bounded('planted')
        self.assertLessEqual(max(len(item[0]) for item in entry), 2 * passage.HEAD_TITLE_CHARS + 3)

    def test_long_metadata_words(self):
        # A few very long words fit any token count cap; their length must be bounded too.
        rng = random.Random(13)
        long = lambda n: ''.join(rng.choices('abcdefghij', k=n))
        fields = dict(title='kuantumsuz ' + ' '.join(long(4000) for _ in range(4)),
                      aliases=[long(160) for _ in range(32)], facts={f'f{i}': long(4000) for i in range(4)})
        body = '\n\n'.join('x' for _ in range(5000)) + '\n'
        for copy in range(2):
            self.plant(f'planted{copy}', body + f'\ncopy {copy}\n', **fields)
        self.assert_bounded('planted0')
        # Both planted notes are persisted together: the cache is written, not rebuilt every turn.
        _record, entry = self.cached_entry('planted1')
        self.assertTrue(all('kuantumsuz' in item[3].split() for item in entry))

    def test_small_note_does_not_amplify(self):
        # One-character blocks under long headings, with a title at every metadata cap: the entry
        # stays within a small multiple of the note itself, not within a flat allowance.
        rng = random.Random(19)
        words = lambda count: ' '.join(''.join(rng.choices(LETTERS, k=15)) for _ in range(count))
        text = '# ' + words(10) + '\n## ' + words(10) + '\n\n' + '\n\n'.join('x' for _ in range(1024)) + '\n'
        title = words(400)
        self.plant('planted', text, title=title)
        _record, entry = self.assert_bounded('planted')
        self.assertLessEqual(_entry_size(entry), 8 * (len(text) + len(title)))

    def assert_saved_together(self, notes):
        """All notes and an ordinary one fit the cache; the next build reads every entry back."""
        notes = [{'id': f'planted{number}', 'source': f'notes/planted{number:03d}.md', 'title': title, 'text': text,
                  'aliases': [], 'facts': {}} for number, (title, text) in enumerate(notes)]
        notes.append({'id': 'ok', 'source': 'notes/ok.md', 'title': 'Kuantum toplantisi', 'text': OK_TEXT,
                      'aliases': [], 'facts': {}})
        passage.build(self.state, notes, write=True)
        self.assertEqual(len(saved_docs(self.state)), len(notes), 'the complete index must be persisted')
        started = time.monotonic()
        index = passage.build(self.state, notes, write=True, seconds=-1)
        self.assertLess(time.monotonic() - started, SECONDS)
        self.assertEqual(index.sources, len(notes))
        return notes

    def test_many_small_notes_still_fit_the_cache(self):
        # Titles at the metadata caps, two long headings, a handful of one-character paragraphs.
        rng = random.Random(23)
        notes = self.assert_saved_together([
            (_words(rng, 400), '# ' + _words(rng, 40)[:160] + '\n## ' + _words(rng, 40)[:160] + '\n\n' +
             '\n\n'.join('x' for _ in range(80)) + '\n') for _ in range(100)])
        planted = sum(len(note['text']) + len(note['title']) for note in notes)
        self.assertLessEqual(sum(_entry_size(passage._passages(note)) for note in notes), 8 * planted)

    def test_heading_copies_are_measured_as_stored(self):
        # The cache stores each heading path JSON-escaped and UTF-8 encoded: a control character takes
        # six bytes there and an emoji four, so the copies are bounded by bytes, not by characters.
        for name, title in (('control', CONTROL_TITLE), ('emoji', '\U0001F600' * 160)):
            text = ('# ' + title + '\n## ' + title + '\n\n' +
                    '\n\n'.join(f'w{i:05d} ' + 'a' * 43 for i in range(1024)) + '\n')
            self.plant(name, text)
            record, entry = self.assert_bounded(name)
            self.assertEqual(record['text'], text)
            stored = len(json.dumps(entry, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            self.assertLessEqual(stored, 8 * len(text.encode('utf-8')), f'{name}: the entry amplifies its note')

    def test_many_notes_with_escaped_headings_still_fit_the_cache(self):
        notes = []
        for number in range(40):
            head = CONTROL_TITLE if number % 4 else '\U0001F600' * 160
            notes.append((f'p{number}', '# ' + head + '\n## ' + head + '\n\n' +
                          '\n\n'.join(f'n{number:02d}w{i:05d} ' + 'a' * 40 for i in range(1024)) + '\n'))
        self.assert_saved_together(notes)

    def test_ordinary_long_notes_are_not_merged(self):
        # Hundreds of dated or question headings, one to three short paragraphs under each: their
        # heading copies are about as large as their text, so every block stays its own passage.
        rng = random.Random(29)
        log = ['# Ekip toplanti notlari 2026\n']
        for number in range(333):
            log.append(f'## 2026-{1 + number % 12:02d}-{1 + number % 28:02d} Haftalik ekip toplantisi ve '
                       f'kararlar {number}\n')
            log.extend(_words(rng, rng.randint(15, 35)) + '.\n' for _ in range(3))
        faq = ['# Sik sorulan sorular ve destek ekibinin hazirladigi ayrintili yanitlar, surum 2026\n']
        for number in range(500):
            faq.append(f'## Soru {number}: ' + _words(rng, 14)[:80] + '\n')
            faq.append(_words(rng, rng.randint(25, 45)) + '.\n')
        lists = '# Alisveris\n\n' + '\n\n'.join(f'- {_words(rng, 5)}' for _ in range(200)) + '\n'
        plain = '# Baslik\n\n' + '\n\n'.join(_words(rng, 40) for _ in range(30)) + '\n'
        for id, text, title in (('log', '\n'.join(log), 'Ekip toplanti notlari'),
                                ('faq', '\n'.join(faq), 'Sik sorulan sorular'), ('plain', plain, 'Plain'),
                                ('list', lists, 'Haftalik alisveris listesi ve ev isleri plani')):
            with self.subTest(id=id):
                self.plant(id, text, title=title, aliases=['ikinci ad'], facts={'durum': 'acik'})
                record = self.record(id)
                entry = passage._passages(record)
                self.assertEqual([item[:3] for item in entry],
                                 [list(span) for span in passage.split_blocks(record['text'])])
                facts = runtime._json(record['facts'])
                meta = passage._passage_tokens(f'{record["source"]} {title} ikinci ad ' + facts)
                self.assertTrue(all(meta <= set(item[3].split()) for item in entry))

    def test_matched_paragraph_survives_merging(self):
        # A chat export kept as one note: thousands of short messages, then a pasted document of long
        # paragraphs. Merged passages stay short enough to deliver the paragraph that matches.
        rng = random.Random(17)
        messages = [f'**{rng.choice(["Ali", "Ayse", "Can"])}:** ' + _words(rng, rng.randint(2, 8))
                    for _ in range(4000)]
        document = [_words(rng, rng.randint(120, 140)) + '.' for _ in range(40)]
        for position in (21, 29):
            document[position] = (_words(rng, 60) + f' Zeplin{position} bakimi carsamba gunu hangar{position} '
                                  'numarada yapilacak. ' + _words(rng, 60) + '.')
        self.plant('chat', '# Sohbet\n\n' + '\n\n'.join(messages) + '\n\n## Yapistirilan belge\n\n' +
                   '\n\n'.join(document) + '\n', title='Sohbet disa aktarimi')
        for index in range(3):
            self.plant(f'other{index}', f'# Not {index}\nzeplin bakimi hakkinda genel bilgi {_words(rng, 30)}\n')
        entry = passage._passages(self.record('chat'))
        self.assertLessEqual(len(entry), 1024)
        self.assertLessEqual(max(item[2] - item[1] for item in entry),
                             2 * (passage.BLOCK_TARGET + passage.BLOCK_OVERLAP))
        for position in (21, 29):
            context = self.store.context_for('claude', f'zeplin{position} bakimi hangar{position} ne zaman?',
                                             strict=True, budget_chars=5000)
            chat = [r for r in context['records'] if r['source'] == 'notes/chat.md']
            self.assertTrue(chat, f'the chat note is not delivered for paragraph {position}')
            self.assertIn(f'hangar{position} numarada', chat[0]['text'])


WORDS = ('nebula kalibrasyon mercek ayna bahçe sulama domates plan karar toplantı quartz anchor İstanbul şehir '
         'ölçüm rapor sürüm taslak müşteri fatura').split()
LOOKUPS = passage._lookups(passage._tokens(' '.join(WORDS)))


def note(number, text, **fields):
    return dict(dict(id=f'n{number}', revision=1, source=f'notes/n{number}.md', title=f'Not {number}', aliases=[],
                     facts={}, text=text, source_sha256=hashlib.sha256(text.encode()).hexdigest()), **fields)


class FrequencyTest(IndexCase):
    """One changed note corrects the saved index instead of counting the whole vault again (#1534).

    The counts decide which notes a prompt gets, so a corrected index must equal a full count exactly.
    """

    def full(self, pool, words):
        """The index of the same notes with nothing saved."""
        return passage.build(self.root / 'none', pool, write=False, words=words)

    def assertSameIndex(self, index, pool, words=LOOKUPS):
        expected = self.full(pool, words)
        self.assertEqual(index.block_df, expected.block_df)
        self.assertEqual(index.source_df, expected.source_df)
        self.assertEqual((index.total, index.sources), (expected.total, expected.sources))
        found, wanted = ([(index_.passage(at)[:4], tokens.count(' '), words.intersection(tokens.split()))
                          for at, tokens in index_.candidates(sorted(words), 1, ())] for index_ in (index, expected))
        self.assertEqual([row for row in found if row[2]], [row for row in wanted if row[2]])  # memory lists all

    def text(self, rng):
        return '\n\n'.join(rng.choice(('', '## ' + rng.choice(WORDS) + '\n')) + ' '.join(rng.choices(WORDS, k=rng.randint(0, 30)))
                           for _ in range(rng.randint(1, 4)))

    def change(self, rng, pool, number):
        """One edit, deletion, new note, move, metadata change or reordering of the pool."""
        kind = rng.choice(('edit', 'edit', 'edit', 'delete', 'add', 'move', 'title', 'order', 'nothing', 'back'))
        at = rng.randrange(len(pool)) if pool else None
        if kind == 'add' or at is None:
            pool.insert(rng.randint(0, len(pool)), note(number, self.text(rng)))
        elif kind == 'delete':
            self.lost = pool.pop(at)
        elif kind == 'edit':
            self.lost = pool[at]
            pool[at] = note(0, self.text(rng), id=pool[at]['id'], source=pool[at]['source'])
        elif kind == 'move':
            pool[at] = dict(pool[at], source=f'tasindi/{number}.md')
        elif kind == 'title':
            pool[at] = dict(pool[at], title=self.text(rng)[:60], aliases=rng.sample(WORDS, 2), facts={'k': rng.choice(WORDS)})
        elif kind == 'order':
            rng.shuffle(pool)
        elif kind == 'back' and self.lost is not None and self.lost['id'] not in {record['id'] for record in pool}:
            pool.append(self.lost)

    def test_random_changes_equal_a_full_count(self):
        for seed in range(int(os.environ.get('BEYIN_FREQUENCY_SEEDS', '4'))):
            rng = random.Random(seed)
            self.lost = None
            self.cache.unlink(missing_ok=True)
            pool = [note(number, self.text(rng)) for number in range(rng.choice((2, 30, 60)))]
            for step in range(40):
                for number in range(rng.choice((0, 1, 1, 1, 2, 12))):
                    self.change(rng, pool, 1000 + step * 20 + number)
                # A project or another audience ranks its own part of the same notes.
                whole = rng.random() < .8
                asked = pool if whole else [record for record in pool if rng.random() < .5]
                hook, write, stopped = rng.random() < .7, rng.random() < .9, rng.random() < .15
                with self.subTest(seed=seed, step=step, hook=hook, write=write, stopped=stopped):
                    token = runtime._context_deadline.set(time.monotonic() + 600 if hook else None)
                    try:
                        index = passage.build(self.state, asked, write=write, seconds=-1 if stopped else None,
                                              words=LOOKUPS, whole=whole)
                    except passage.IndexPending:
                        continue
                    finally:
                        runtime._context_deadline.reset(token)
                    self.assertSameIndex(index, asked)

    def prompt(self, pool):
        """(index, how many notes were tokenised) of one prompt."""
        with patch.object(passage, '_passages', wraps=passage._passages) as tokenise:
            index = passage.build(self.state, pool, words=LOOKUPS, whole=True)
        return index, tokenise.call_count

    def test_one_change_costs_one_note(self):
        pool = [note(number, f'nebula kalibrasyon {number}') for number in range(200)]
        self.assertEqual(self.prompt(pool)[1], 200)
        edited = [note(0, 'mercek değişti'), *pool[1:]]
        for name, changed, notes in (('nothing', pool, 0), ('edited', edited, 1), ('deleted', pool[1:], 0),
                                     ('added', [*pool[1:], note(900, 'yeni ayna')], 1),
                                     ('moved', [dict(pool[1], source='arsiv/n1.md'), *pool[2:]], 1)):
            with self.subTest(name):
                index, tokenised = self.prompt(changed)
                self.assertEqual(tokenised, notes)
                self.assertSameIndex(index, changed)
                saved = self.cache.read_bytes()
                index, tokenised = self.prompt(changed)
                self.assertEqual((tokenised, self.cache.read_bytes()), (0, saved))
                self.assertSameIndex(index, changed)

    def synced(self, notes):
        """The engine of the vault with these notes, after its first sync."""
        for name, text in notes.items():
            (self.vault / f'{name}.md').write_text(text + '\n', encoding='utf-8')
        engine = sync.SyncEngine(self.vault, self.state)
        engine.sync()
        return engine

    def asked(self):
        """(sources, saved index) of one read-only prompt with room for its whole build."""
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        result = store.context_for('claude', 'nebula kalibrasyon planı', strict=True, deadline=time.monotonic() + 600)
        return [record['source'] for record in result['records']], store

    def test_edits_left_unsaved_do_not_pile_up_against_the_time_limit(self):
        """One edit before every prompt, a locked index and reading that takes longer than BUILD_SECONDS."""
        notes = {f'n{number}': f'Bahçe sulama notu {number}, domates ve biber.' for number in range(20)}
        engine = self.synced({**notes, 'hedef': 'Nebula kalibrasyon planı: önce mercek ölçülür.'})
        now, slow = [0.0], dict(read=10.0, _key=1.0, _passages=0.0)

        def late(name, module=passage):
            real = getattr(module, name)

            def call(*args, **kwargs):
                now[0] += slow[name]
                return real(*args, **kwargs)
            return patch.object(module, name, call)

        def prompt():
            sources, store = self.asked()
            self.assertEqual(sources, ['hedef.md'])
            return store._passage_index is not None

        def edit(number, text):
            (self.vault / f'n{number}.md').write_text(f'{text} {number}.\n', encoding='utf-8')
        self.assertTrue(prompt())
        clock = type('Clock', (), {'monotonic': staticmethod(lambda: now[0])})
        with late('read', index_store), late('_key'), late('_passages'), patch.object(passage, 'time', clock), \
                patch.object(index_store, 'save', return_value=False):
            for number in range(12):
                edit(number, 'Bahçe sulama notu düzeltildi')
                engine.sync()
                with self.subTest(edit=number + 1):
                    self.assertTrue(prompt(), 'the prompt had no passage index and ranked whole notes')
            slow['_passages'] = 10.0  # the limit still stops what takes long itself
            for number in range(3):
                edit(number, 'Bahçe sulama notu yine düzeltildi')
            engine.sync()
            self.assertFalse(prompt())

    def test_a_note_that_leaves_the_pool_leaves_the_counts(self):
        """The real path: notes edited, deleted, moved and made private between prompts of one synced vault."""
        def body(number, visibility='internal'):
            return (f'---\nid: n{number}\nkind: note\nvisibility: {visibility}\n---\n'
                    f'Nebula kalibrasyon planı {number}: gizlisözcük{number} aynası.')
        engine = self.synced({f'n{number}': body(number) for number in range(30)})
        notes = [self.vault / f'n{number}.md' for number in range(30)]

        def prompt():
            _sources, store = self.asked()
            index = store._passage_index[1]
            self.assertSameIndex(index, passage.pool(store, store._eligible()[0]), index.words)
            return set(re.findall(rb'gizlisozcuk\d+', self.cache.read_bytes()))
        self.assertIn(b'gizlisozcuk3', prompt())
        (self.vault / 'arsiv').mkdir()
        for change in (lambda: notes[3].write_text('Nebula kalibrasyon planı artık başka.\n', encoding='utf-8'),
                       notes[4].unlink, lambda: os.replace(notes[5], self.vault / 'arsiv/n5.md'),
                       lambda: notes[6].write_text(body(6, 'private') + '\n', encoding='utf-8')):
            change()
            prompt()  # the edited file is stale until the sync: it already left the pool
            engine.sync()
            words = prompt()
        self.assertEqual(words & {b'gizlisozcuk3', b'gizlisozcuk4', b'gizlisozcuk6'}, set())
        self.assertIn(b'gizlisozcuk5', words)

    def test_a_small_project_leaves_the_index_of_the_whole_vault(self):
        pool = [note(number, f'nebula mercek {number}') for number in range(400)]
        new = note(900, 'yeni proje notu')

        def build(asked, vault, whole=False):
            """(notes in the index, notes tokenised) of one prompt."""
            rows = {id(record): hashlib.sha256(repr(record).encode()).digest() for record in vault}
            with patch.object(passage, '_passages', wraps=passage._passages) as tokenise, \
                    runtime._context_budget(time.monotonic() + 600):
                index = passage.build(self.state, asked, words=LOOKUPS, payloads=rows, whole=whole, records=vault)
            self.assertSameIndex(index, asked)
            return len(index_store.read(self.state, passage._FORMAT)[0].docs), tokenise.call_count
        self.assertEqual(build(pool, pool, whole=True), (400, 400))
        vault = [*pool, new]
        self.assertEqual(build([*pool[:20], new], vault), (401, 1))
        self.assertEqual(build(vault, vault, whole=True), (401, 0))
        # Prompts of a project alone still take out the words of notes that were deleted, hidden or edited.
        vault = [note(0, 'mercek degisti'), *pool[1:300], new]
        self.assertEqual(build([vault[0], new], vault), (301, 1))
        self.assertEqual(build(vault, vault, whole=True), (301, 0))

    def test_a_warm_up_reads_no_unchanged_note_and_leaves_no_old_version(self):
        now = time.time_ns
        engine = self.synced({f'n{number}': f'Nebula kalibrasyon planı {number}.' for number in range(12)})
        with patch.object(sync.time, 'time_ns', side_effect=lambda: now() + 60_000_000_000):
            engine.sync()  # the second sync settles the signatures
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        passage.warm(store)
        # A version no note holds any more, as another project's prompt or a stopped step can leave behind.
        old = passage._passages(note(99, 'eskisozcuk'))
        self.assertTrue(index_store.save(self.state, passage._FORMAT, 'ok', [(b'x' * 32, b'', old)]))
        self.assertIn(b'eskisozcuk', self.cache.read_bytes())
        read = []
        original = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda path: read.append(path.suffix) or original(path)):
            self.assertEqual(passage.warm(store)['status'], 'complete')
        self.assertNotIn('.md', read)
        self.assertNotIn(b'eskisozcuk', self.cache.read_bytes())
        self.assertEqual(len(saved_docs(self.state)), 12)
        (self.vault / 'n3.md').write_text('---\nvisibility: private\n---\nNebula kalibrasyon planı 3.\n',
                                          encoding='utf-8')
        passage.warm(store)  # not synced yet: its signature no longer holds, so it is read and left out
        self.assertEqual(len(saved_docs(self.state)), 11)


if __name__ == '__main__':
    unittest.main()
