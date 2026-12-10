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
        blob = json.loads((self.store.state_dir / passage.CACHE_NAME).read_text(encoding='utf-8'))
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
