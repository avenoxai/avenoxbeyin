#!/usr/bin/env python3
"""One note cannot make the per-turn passage index overrun the hook budget.

A cold build is checked against its deadline only between records, so the work of a single
record must be bounded on its own: its metadata tokens (title, aliases, facts) are copied into
every passage, its passage count and its indexed text must not grow without limit, and the
result must fit the cache so the next turn does not repeat the work.
"""
import json
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402

QUERY = 'kuantum toplantisi ne zaman?'
OK_TEXT = '# Kuantum toplantisi\nkuantum toplantisi persembe saat 14te.\n'
# Far above the ~0.1 s a bounded record costs, far below the tens of seconds an unbounded one
# took; a loaded CI machine stays well inside it.
SECONDS = 8.0
# Per passage: metadata plus the tokens of one block. An unbounded title put about 1,200 here.
PASSAGE_TOKENS = 700
RECORD_PASSAGES = 4096
# Serialized size of one record's cache entry. A bounded worst case is a few MB, so many hostile
# notes still fit CACHE_MAX_BYTES together; an unbounded heading or metadata word took 40-180 MB.
ENTRY_BYTES = 8 * 1024 * 1024  # unchanged per-record bound as the total cache grows


def _words(rng, count):
    return ' '.join(''.join(rng.choice('abcdefghijklmnoprstuvyz') for _ in range(rng.randint(4, 9)))
                    for _ in range(count))


class PassageBuildBoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-passage-bound-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.store = runtime.MemoryStore(root / 'runtime', self.vault)
        self.addCleanup(self.store.close)
        self.ingest('ok', OK_TEXT, 'notes/ok.md')

    def ingest(self, id, text, source, **extra):
        (self.vault / source).write_bytes(text.encode('utf-8'))
        record = dict({'id': id, 'kind': 'note', 'visibility': 'internal', 'text': text, 'facts': {},
                       'source': source, 'updated_at': '2026-09-20T10:00:00Z'}, **extra)
        return self.store.ingest(record)

    def turn(self):
        started = time.monotonic()
        context = self.store.context_for('claude', QUERY, strict=True)
        return context, time.monotonic() - started

    def cached_entry(self, record_id):
        path = self.store.state_dir / passage.CACHE_NAME
        self.assertTrue(path.is_file(), 'the passage cache was never written, so every turn rebuilds it')
        blob = json.loads(path.read_text(encoding='utf-8'))
        record = next(r for r in self.store._records() if r['id'] == record_id)
        entry = blob['records'].get(passage._key(record))
        self.assertIsNotNone(entry, 'the planted record must be persisted, or every turn rebuilds it')
        return record, entry

    def assert_bounded(self, record_id):
        context, elapsed = self.turn()
        self.assertIn('notes/ok.md', [r['source'] for r in context['records']])
        self.assertLess(elapsed, SECONDS, f'one note held the per-turn build for {elapsed:.1f}s')
        record, entry = self.cached_entry(record_id)
        self.assertLessEqual(len(entry), RECORD_PASSAGES)
        self.assertLessEqual(max(len(item[3].split()) for item in entry), PASSAGE_TOKENS)
        self.assertLessEqual(len(json.dumps(entry, ensure_ascii=False)), ENTRY_BYTES)
        # The next turn reads the persisted entry instead of tokenising the note again.
        context, elapsed = self.turn()
        self.assertIn('notes/ok.md', [r['source'] for r in context['records']])
        self.assertLess(elapsed, SECONDS)
        return record, entry

    def test_long_title_over_many_tiny_paragraphs(self):
        rng = random.Random(3)
        title = _words(rng, 8 * 1024 // 7)
        body = '\n\n'.join('x' for _ in range(120 * 1024 // 3))
        self.ingest('planted', body + '\n', 'notes/planted.md', title=title)
        record, entry = self.assert_bounded('planted')
        # Every part of the note is still covered by some passage, in order.
        self.assertEqual(entry[0][1], 0)
        self.assertEqual(entry[-1][2], len(record['text'].rstrip()))
        self.assertTrue(all(a[1] <= b[1] for a, b in zip(entry, entry[1:])))

    def test_large_aliases_and_facts(self):
        rng = random.Random(5)
        facts = {f'k{i}': _words(rng, 40) for i in range(200)}
        aliases = [_words(rng, 25) for _ in range(32)]
        body = '\n\n'.join(f'satir {i}' for i in range(20000))
        title = _words(rng, 50)
        self.ingest('planted', body + '\n', 'notes/planted.md', title=title, facts=facts, aliases=aliases)
        _record, entry = self.assert_bounded('planted')
        # The name is kept first when the metadata is cut: the title still finds every passage.
        named = passage._passage_tokens(title)
        self.assertTrue(all(named <= set(item[3].split()) for item in entry))

    def test_one_very_large_note(self):
        rng = random.Random(7)
        paragraphs, size = [], 0
        while size < 3_000_000:
            paragraphs.append(_words(rng, rng.randint(20, 150)) + '.')
            size += len(paragraphs[-1]) + 2
        self.ingest('planted', '\n\n'.join(paragraphs) + '\n', 'notes/planted.md', title='Buyuk not')
        record, entry = self.assert_bounded('planted')
        self.assertLessEqual(entry[-1][2], passage.PASSAGE_TEXT_CHARS)
        self.assertGreater(entry[-1][2], passage.PASSAGE_TEXT_CHARS // 2)

    def test_long_heading_path_over_many_tiny_paragraphs(self):
        # No frontmatter at all: the heading path of every block is the amplifier.
        rng = random.Random(11)
        text = ('# ' + _words(rng, 2500) + '\n## ' + _words(rng, 2500) + '\n\n' +
                '\n\n'.join('x' for _ in range(1000)) + '\n')
        self.ingest('planted', text, 'notes/planted.md')
        _record, entry = self.assert_bounded('planted')
        self.assertLessEqual(max(len(item[0]) for item in entry), 2 * passage.HEAD_TITLE_CHARS + 3)

    def test_long_metadata_words(self):
        # A few very long words fit any token count cap; their length must be bounded too.
        rng = random.Random(13)
        long = lambda n: ''.join(rng.choice('abcdefghij') for _ in range(n))
        title = 'kuantumsuz ' + ' '.join(long(4000) for _ in range(4))
        aliases = [long(160) for _ in range(32)]
        facts = {f'f{i}': long(4000) for i in range(4)}
        body = '\n\n'.join('x' for _ in range(5000)) + '\n'
        for copy in range(2):
            self.ingest(f'planted{copy}', body + f'\ncopy {copy}\n', f'notes/planted{copy}.md',
                        title=title, aliases=aliases, facts=facts)
        self.assert_bounded('planted0')
        # Both planted notes are persisted together: the cache is written, not rebuilt every turn.
        _record, entry = self.cached_entry('planted1')
        self.assertLessEqual(len(json.dumps(entry, ensure_ascii=False)), ENTRY_BYTES)
        self.assertTrue(all('kuantumsuz' in item[3].split() for item in entry))

    def test_small_note_does_not_amplify(self):
        # A few kilobytes of one-character blocks under long headings, with a title at every
        # metadata cap: the copies of heading and title tokens must not grow the entry to megabytes,
        # or a handful of such notes would keep the whole cache from being written.
        rng = random.Random(19)
        word = lambda: ''.join(rng.choice('abcdefghijklmnoprstuvyz') for _ in range(15))
        heading = lambda: ' '.join(word() for _ in range(10))
        text = ('# ' + heading() + '\n## ' + heading() + '\n\n' + '\n\n'.join('x' for _ in range(1024)) + '\n')
        title = ' '.join(word() for _ in range(400))
        self.ingest('planted', text, 'notes/planted.md', title=title)
        _record, entry = self.assert_bounded('planted')
        # Relative to the note itself, not a flat allowance per note.
        self.assertLessEqual(len(json.dumps(entry, ensure_ascii=False)), 8 * (len(text) + len(title)))

    def test_many_small_notes_still_fit_the_cache(self):
        # Each note is a few kilobytes: a title at the metadata caps, two long headings and a
        # handful of one-character paragraphs. A per-record allowance that does not shrink with the
        # note let every one of them cost hundreds of kilobytes, so a couple of hundred such notes
        # kept the whole cache from being written and strict retrieval pending on every turn.
        rng = random.Random(23)
        notes = []
        for number in range(200):
            text = ('# ' + _words(rng, 40)[:160] + '\n## ' + _words(rng, 40)[:160] + '\n\n' +
                    '\n\n'.join('x' for _ in range(80)) + '\n')
            notes.append({'id': f'planted{number}', 'source': f'notes/planted{number:03d}.md',
                          'title': _words(rng, 400), 'text': text, 'aliases': [], 'facts': {}})
        notes.append({'id': 'ok', 'source': 'notes/ok.md', 'title': 'Kuantum toplantisi', 'text': OK_TEXT,
                      'aliases': [], 'facts': {}})
        state = self.store.state_dir
        passage.build(state, notes, write=True)
        path = state / passage.CACHE_NAME
        self.assertTrue(path.is_file(), 'the passage cache was never written, so every turn rebuilds it')
        blob = json.loads(path.read_text(encoding='utf-8'))
        self.assertIn('pool', blob, 'the complete index must be persisted')
        self.assertEqual(len(blob['records']), len(notes))
        # Within a small multiple of what was planted, like an ordinary vault of the same size.
        planted = sum(len(note['text']) + len(note['title']) for note in notes)
        stored = sum(len(json.dumps(entry, ensure_ascii=False)) for entry in blob['records'].values())
        self.assertLessEqual(stored, 8 * planted)
        # The next build reads every entry instead of tokenising the notes again.
        started = time.monotonic()
        index = passage.build(state, notes, write=True, deadline=time.monotonic() - 1)
        self.assertLess(time.monotonic() - started, SECONDS)
        self.assertEqual(index.sources, len(notes))

    def test_heading_copies_are_measured_as_stored(self):
        # The cache stores each heading path JSON-escaped and UTF-8 encoded, and its size cap is in
        # bytes. A heading of control characters (no tokens, six bytes each once escaped) or of
        # emoji (four bytes each) is small as text but large as stored; its copies must be bounded
        # by what is stored, not by its length in characters.
        control = [c for c in range(1, 32) if c not in (8, 9, 10, 11, 12, 13, 28, 29, 30, 31)]
        titles = {'control': ''.join(chr(control[i % len(control)]) for i in range(160)),
                  'emoji': '\U0001F600' * 160}
        for name, title in titles.items():
            text = ('# ' + title + '\n## ' + title + '\n\n' +
                    '\n\n'.join(f'w{i:05d} ' + 'a' * 43 for i in range(1024)) + '\n')
            self.ingest(name, text, f'notes/{name}.md')
            record, entry = self.assert_bounded(name)
            self.assertEqual(record['text'], text)
            stored = len(json.dumps(entry, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            self.assertLessEqual(stored, 8 * len(text.encode('utf-8')), f'{name}: the entry amplifies its note')

    def test_many_notes_with_escaped_headings_still_fit_the_cache(self):
        # Forty notes of that shape next to an ordinary one: the cache is written, within its byte
        # cap, and read back on the next build, so strict retrieval does not stay pending.
        control = [c for c in range(1, 32) if c not in (8, 9, 10, 11, 12, 13, 28, 29, 30, 31)]
        title = ''.join(chr(control[i % len(control)]) for i in range(160))
        notes = []
        for number in range(40):
            head = title if number % 4 else '\U0001F600' * 160
            text = ('# ' + head + '\n## ' + head + '\n\n' +
                    '\n\n'.join(f'n{number:02d}w{i:05d} ' + 'a' * 40 for i in range(1024)) + '\n')
            notes.append({'id': f'planted{number}', 'source': f'notes/planted{number:02d}.md',
                          'title': f'p{number}', 'text': text, 'aliases': [], 'facts': {}})
        notes.append({'id': 'ok', 'source': 'notes/ok.md', 'title': 'Kuantum toplantisi', 'text': OK_TEXT,
                      'aliases': [], 'facts': {}})
        state = self.store.state_dir
        passage.build(state, notes, write=True)
        path = state / passage.CACHE_NAME
        self.assertTrue(path.is_file(), 'the passage cache was never written, so every turn rebuilds it')
        self.assertLessEqual(path.stat().st_size, passage.CACHE_MAX_BYTES)
        blob = passage._read_cache(path)
        self.assertIsNotNone(blob, 'the cache that was written is rejected when it is read')
        self.assertIn('pool', blob, 'the complete index must be persisted')
        self.assertEqual(len(blob['records']), len(notes))
        index = passage.build(state, notes, write=True, deadline=time.monotonic() - 1)
        self.assertEqual(index.sources, len(notes))

    def test_large_cache_avoids_wide_json_and_keeps_dense_unicode_when_needed(self):
        path = self.store.state_dir / passage.CACHE_NAME
        blob = dict(version=passage.CACHE_VERSION, params=passage._PARAMS,
                    records={str(i): 'Çalışma 🧭' for i in range(2000)})
        passage._write_cache(path, blob)
        self.assertTrue(path.read_bytes().isascii())
        self.assertEqual(passage._read_cache(path), blob)
        path.unlink()
        cap = len(json.dumps(blob, ensure_ascii=False, separators=(',', ':')).encode())
        with mock.patch.object(passage, 'CACHE_MAX_BYTES', cap):
            passage._write_cache(path, blob)
            self.assertEqual(passage._read_cache(path), blob)

    def test_written_cache_is_always_readable(self):
        # The write side compares the cache with the same byte cap as the read side: a cache under
        # the cap in characters but over it in bytes must not be written only to be rejected on
        # every read (each turn would then start cold).
        text = '# ' + '\U0001F600' * 160 + '\n\n' + '\n\n'.join(f'satir {i}' for i in range(200)) + '\n'
        notes = [{'id': 'emoji', 'source': 'notes/emoji.md', 'title': 'Emoji', 'text': text,
                  'aliases': [], 'facts': {}}]
        state = self.store.state_dir
        path = state / passage.CACHE_NAME
        passage.build(state, notes, write=True)
        data = path.read_text(encoding='utf-8')
        chars, size = len(data), len(data.encode('utf-8'))
        self.assertLess(chars, size)
        path.unlink()
        cap = (chars + size) // 2
        with mock.patch.object(passage, 'CACHE_MAX_BYTES', cap):
            passage.build(state, notes, write=True)
            if path.exists():
                self.assertLessEqual(path.stat().st_size, cap)
                self.assertIsNotNone(passage._read_cache(path), 'a written cache must also be readable')

    def test_ordinary_long_notes_are_not_merged(self):
        # Meeting logs and FAQs: hundreds of dated or question headings, one to three short
        # paragraphs under each, a short title. Their heading copies are about as large as their
        # text, so every block stays its own passage.
        rng = random.Random(29)
        parts = ['# Ekip toplanti notlari 2026\n']
        for number in range(333):
            parts.append(f'## 2026-{1 + number % 12:02d}-{1 + number % 28:02d} Haftalik ekip toplantisi ve '
                         f'kararlar {number}\n')
            parts.extend(_words(rng, rng.randint(15, 35)) + '.\n' for _ in range(3))
        log = '\n'.join(parts)
        parts = ['# Sik sorulan sorular ve destek ekibinin hazirladigi ayrintili yanitlar, surum 2026\n']
        for number in range(500):
            parts.append(f'## Soru {number}: ' + _words(rng, 14)[:80] + '\n')
            parts.append(_words(rng, rng.randint(25, 45)) + '.\n')
        faq = '\n'.join(parts)
        lists = '# Alisveris\n\n' + '\n\n'.join(f'- {_words(rng, 5)}' for _ in range(200)) + '\n'
        for id, text, title in (('log', log, 'Ekip toplanti notlari'), ('faq', faq, 'Sik sorulan sorular'),
                                ('list', lists, 'Haftalik alisveris listesi ve ev isleri plani')):
            self.ingest(id, text, f'notes/{id}.md', title=title, aliases=['ikinci ad'], facts={'durum': 'acik'})
            record = next(r for r in self.store._records() if r['id'] == id)
            entry = passage._passages(record)
            self.assertEqual([item[:3] for item in entry], [list(span) for span in passage.split_blocks(record['text'])],
                             f'{id}: an ordinary note was merged')

    def test_matched_paragraph_survives_merging(self):
        # A chat export kept as one note: thousands of short messages, then a pasted document of
        # long paragraphs. Merging must keep passages short, so the paragraph that matches is the
        # one delivered within an ordinary context budget.
        rng = random.Random(17)
        messages = [f'**{rng.choice(["Ali", "Ayse", "Can"])}:** ' + _words(rng, rng.randint(2, 8))
                    for _ in range(8000)]
        document = [_words(rng, rng.randint(120, 140)) + '.' for _ in range(40)]
        for position in (21, 29):
            document[position] = (_words(rng, 60) + f' Zeplin{position} bakimi carsamba gunu hangar{position} '
                                  'numarada yapilacak. ' + _words(rng, 60) + '.')
        text = ('# Sohbet\n\n' + '\n\n'.join(messages) + '\n\n## Yapistirilan belge\n\n' +
                '\n\n'.join(document) + '\n')
        self.ingest('chat', text, 'notes/chat.md', title='Sohbet disa aktarimi')
        for index in range(3):
            self.ingest(f'other{index}', f'# Not {index}\nzeplin bakimi hakkinda genel bilgi {_words(rng, 30)}\n',
                        f'notes/other{index}.md')
        record = next(r for r in self.store._records() if r['id'] == 'chat')
        entry = passage._passages(record)
        self.assertLessEqual(len(entry), 1024)
        self.assertLessEqual(max(item[2] - item[1] for item in entry),
                             2 * (passage.BLOCK_TARGET + passage.BLOCK_OVERLAP))
        for position in (21, 29):
            context = self.store.context_for('claude', f'zeplin{position} bakimi hangar{position} ne zaman?',
                                             strict=True, budget_chars=5000)
            chat = [r for r in context['records'] if r['source'] == 'notes/chat.md']
            self.assertTrue(chat, f'the chat note is not delivered for paragraph {position}')
            self.assertIn(f'hangar{position} numarada', chat[0]['text'])

    def test_ordinary_note_is_indexed_as_before(self):
        rng = random.Random(9)
        text = '# Baslik\n\n' + '\n\n'.join(_words(rng, 40) for _ in range(30)) + '\n'
        self.ingest('plain', text, 'notes/plain.md', title='Plain', aliases=['ikinci ad'], facts={'durum': 'acik'})
        record = next(r for r in self.store._records() if r['id'] == 'plain')
        spans = passage.split_blocks(record['text'])
        entry = passage._passages(record)
        self.assertEqual([item[:3] for item in entry], [list(span) for span in spans])
        meta = passage._passage_tokens(record['source'] + ' Plain ikinci ad ' + runtime._json(record['facts']))
        for item in entry:
            self.assertTrue(meta <= set(item[3].split()))


if __name__ == '__main__':
    unittest.main()
