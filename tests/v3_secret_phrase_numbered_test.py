"""Recovery phrases whose list numbers, not their layout, give the word order.

A backup card is often printed in two columns (1-12 | 13-24), and typed or OCR'd row by row,
or as a Markdown table. A numbered map can have its keys sorted as strings (1, 10, 11, 12, 2,
...), as a YAML or JSON dumper with sorted keys writes it. The words of such a phrase are all
there, but in another order than the phrase's, so the wallet check fails in document order.
3.25.0 masked every one of these whole; the check must read the words in their numbered order
too. An ordinary list in its own numbered order is read once, as before. Phrases come from
fixed seeds and hold no funds.
"""
from pathlib import Path
import hashlib
import json
import random
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import _BIP39_ENGLISH, redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

WORDS = _BIP39_ENGLISH.split()
SEEDS = range(60)


def phrase(size, seed):
    """A valid BIP39 phrase of size words, from a fixed seed."""
    rng = random.Random(seed)
    entropy = bytes(rng.randrange(256) for _ in range(size * 4 // 3))
    bits = size // 3
    value = (int.from_bytes(entropy, 'big') << bits
             | hashlib.sha256(entropy).digest()[0] >> (8 - bits))
    return [WORDS[value >> (11 * i) & 2047] for i in reversed(range(size))]


def card(words):
    """Two numbered columns, typed row by row."""
    half = len(words) // 2
    return '\n'.join(f'{i + 1}. {words[i]}    {i + 1 + half}. {words[i + half]}'
                     for i in range(half))


def table(words):
    half = len(words) // 2
    rows = ['| # | word | # | word |', '|---|---|---|---|']
    rows += [f'| {i + 1} | {words[i]} | {i + 1 + half} | {words[i + half]} |'
             for i in range(half)]
    return '\n'.join(rows)


def three_columns(words):
    third = len(words) // 3
    return '\n'.join('  '.join(f'{i + 1 + k * third}) {words[i + k * third]}' for k in range(3))
                     for i in range(third))


def sorted_lines(words):
    return '\n'.join(f'{k}: {v}' for k, v in sorted((str(i + 1), w) for i, w in enumerate(words)))


def sorted_json(words):
    return json.dumps({str(i + 1): w for i, w in enumerate(words)}, sort_keys=True)


def sorted_map(words):
    return json.loads(json.dumps({str(i + 1): w for i, w in enumerate(words)}, sort_keys=True))


TEXT = {
    'a two-column card, row by row': card,
    'a two-column card as a Markdown table': table,
    'a three-column card, row by row': three_columns,
    '"N: word" lines sorted as strings': sorted_lines,
    'a JSON map with keys sorted as strings': sorted_json,
    'a two-column card after a sentence': lambda words: 'Keep this card safe.\n' + card(words),
}

FACTS = {
    'a numbered map, keys sorted as strings': lambda words: {'words': sorted_map(words)},
    'the same map next to tags': lambda words: {'tags': ['music', 'video', 'travel'],
                                                'words': sorted_map(words)},
    'the same map with integer keys': lambda words: {
        'words': {i + 1: w for i, w in sorted(enumerate(words), key=lambda p: str(p[0] + 1))}},
}


class NumberedPhraseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def visible(self, text, words, frame=''):
        """Phrase words left in text; words of the frame around the phrase (a table header,
        a sentence) do not count."""
        def split(value):
            for mark in '|:",{}.':
                value = value.replace(mark, ' ')
            return set(value.split())
        left = split(text) - split(frame)
        return sum(word in left for word in words)

    def test_a_phrase_numbered_out_of_layout_order_is_masked(self):
        for name, make in TEXT.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = []
                    for seed in SEEDS:
                        words = phrase(size, seed)
                        text = make(words)
                        if (self.visible(redact(text, self.state)[0], words, make([]))
                                or secret_field({'text': text}, self.state, '') != 'text'):
                            missed.append(seed)
                    self.assertEqual(missed, [])

    def test_a_numbered_map_with_keys_out_of_order_is_refused(self):
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        for name, make in FACTS.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = [seed for seed in SEEDS if secret_field(
                        {'text': 'Not.', 'metadata': {'facts': make(phrase(size, seed))}},
                        self.state, '') is None]
                    self.assertEqual(missed, [])
                    for seed in (0, 1):
                        with self.assertRaises(Exception):
                            _safe(store, {'facts': make(phrase(size, seed))})

    def test_a_stored_note_does_not_keep_a_numbered_phrase(self):
        save(self.vault, {'secret_filter': True})
        for seed in (0, 1, 7):
            with self.subTest(seed=seed):
                words = phrase(24, seed)
                result = self.engine.note_create(f'notes/kart-{seed}.md', card(words) + '\n')
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertEqual(self.visible(stored, words), 0, stored)
                words = phrase(12, seed)
                result = self.engine.note_create(f'notes/harita-{seed}.md', 'Not.\n', metadata={
                    'facts': {'tags': ['music', 'video'], 'words': sorted_map(words)}})
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertGreaterEqual(result['redacted'], 1)
                self.assertEqual(sum(f'"{word}"' in stored or f' {word}\n' in stored
                                     for word in words), 0, stored)

    def test_a_value_that_starts_with_its_own_number_keeps_its_run(self):
        # A numbered map whose values carry their number as well ("1. shift") is still read
        # as one run, as before.
        for size in (12, 24):
            missed = [seed for seed in SEEDS if secret_field({'facts': {
                str(i + 1): f'{i + 1}. {w}' for i, w in enumerate(phrase(size, seed))}},
                self.state, '') is None]
            self.assertEqual(missed, [], size)

    def test_ordinary_numbered_lists_are_masked_about_as_often_as_plain_ones(self):
        rng = random.Random(1051)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        # The bounds leave room for sampling noise (another layout is another sequence).
        for size, extra in ((12, 0.12), (24, 0.08)):
            lists = [rng.sample(vocabulary, size) for _ in range(400)]

            def share(make):
                return sum(redact(make(words), self.state)[1] > 0 for words in lists) / len(lists)

            with self.subTest(size=size):
                plain = share(' '.join)
                # A list in its own numbered order is the same sequence as the plain list.
                in_order = share(
                    lambda words: '\n'.join(f'{i + 1}. {w}' for i, w in enumerate(words)))
                self.assertEqual(in_order, plain)
                # Out of layout order, the whole numbered list is checked once more, as one
                # phrase (not every window of it): one more chance of 1 in 16 at 12 words,
                # 1 in 256 at 24 (measured 5% -> 11% and 77% -> 77%). 3.25.0 masked all.
                self.assertLess(share(card) - plain, extra)
                self.assertLess(share(sorted_lines) - plain, extra)

    def test_masking_never_duplicates_or_reorders_text(self):
        # Windows found in the numbered order and in the layout order overlap; the masked text
        # must still be the input with some parts replaced, in order.
        for seed in range(20):
            for make in (card, table, sorted_lines):
                text = 'Yedek kart.\n' + make(phrase(24, seed)) + '\nSon satir.'
                result = redact(text, self.state)[0]
                pieces = result.split('[REDACTED]')
                at = 0
                for piece in pieces:
                    found = text.find(piece, at)
                    self.assertGreaterEqual(found, 0, (seed, result))
                    at = found + len(piece)
                self.assertTrue(result.startswith('Yedek kart.'))
                self.assertTrue(result.endswith('Son satir.'))


if __name__ == '__main__':
    unittest.main()
