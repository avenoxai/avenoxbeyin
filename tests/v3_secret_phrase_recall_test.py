"""Recovery-phrase detector recall next to ordinary list words.

A real phrase often sits next to other words that are also on the BIP39 list: a sibling tag
list or enum values in the same facts, a short label without a colon ("Private key phrase"),
a sentence after it ("Keep this paper copy safe"). Every such phrase must still be found,
refused outside the vault and masked in a stored note, while ordinary word lists in the same
layouts stay text. A single fixed phrase proves little (a phrase can pass by chance through
a longer window), so recall is measured over many generated phrases. They come from fixed
seeds and hold no funds.
"""
from pathlib import Path
import hashlib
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


STRUCTURED = {
    'tags before the list': lambda p: {'tags': ['music', 'video', 'travel'], 'kelimeler': p},
    'enum values after the list': lambda p: {'kelimeler': p, 'status': 'open', 'area': 'health',
                                             'size': 'small', 'type': 'task', 'owner': 'team'},
    'a sentence before the list': lambda p: {'note': 'Keep this paper copy safe', 'list': p},
    'lists on both sides': lambda p: {'a': ['music', 'video', 'travel', 'home'], 'b': p,
                                      'c': ['open', 'high', 'small', 'team', 'phone']},
    'two halves next to tags': lambda p: {'tags': ['music', 'video'], 'parts': [p[:6], p[6:]]},
}
TEXT = {
    'a label without a colon': lambda p: 'Private key phrase ' + ' '.join(p),
    'seed phrase at the start': lambda p: 'seed phrase ' + ' '.join(p),
    'a sentence after it': lambda p: ' '.join(p) + '. Keep this paper copy safe',
    'a sentence before it': lambda p: 'Keep this paper copy safe. ' + ' '.join(p),
    'a list line before it': lambda p: 'music video travel\n' + ' '.join(p),
    'a line after it': lambda p: ' '.join(p) + '\nKeep this paper copy safe',
    'in lines of four, then a line': lambda p: '\n'.join(
        ' '.join(p[i:i + 4]) for i in range(0, len(p), 4)) + '\nkeep this paper copy safe',
}


# Ordinary list words to put next to a phrase. The shapes below hold more of them than the
# detector's margins (_PHRASE_SLACK before, _PHRASE_TAIL after a phrase), so they measure
# the layout, not a constant.
FILL = ['music', 'video', 'travel', 'home', 'open', 'health', 'small', 'task', 'team', 'phone']
ENUM = dict(zip(('status', 'area', 'size', 'type', 'owner', 'place', 'device', 'season'),
                ('open', 'health', 'small', 'task', 'team', 'office', 'phone', 'winter')))
# The phrase as separate values (one key per word, numbered keys, its own lists) next to
# tags and enum values, however many: the structure of the value gives its edges.
SPLIT = {
    'one key per word, then enum values': lambda p: {
        **{f'w{n}': w for n, w in enumerate(p, 1)}, **ENUM},
    'enum values, then one key per word': lambda p: {
        **ENUM, **{f'kelime_{n}': w for n, w in enumerate(p, 1)}},
    'a numbered map with enum values in it': lambda p: {
        'kelimeler': {**{str(n): w for n, w in enumerate(p, 1)}, **ENUM}},
    'many tags, then two halves under their own keys': lambda p: {
        'tags': FILL[:8], 'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'two halves under their own keys, then enum values': lambda p: {
        'first': p[:len(p) // 2], 'second': p[len(p) // 2:], **ENUM},
    'tags, the phrase list, enum values': lambda p: {
        'tags': FILL[:8], 'kelimeler': p, **ENUM},
}
# Text with punctuation at the phrase's edge, however many list words are around it.
PUNCTUATED = {
    'a comma lead-in, then a comma list': lambda p: (
        'paper copy, keep safe, never share, home office, ' + ', '.join(p)),
    'a table cell before cells of one word': lambda p: (
        '| ' + ' '.join(p) + ' | ' + ' | '.join(FILL) + ' |'),
    'a sentence, then the phrase in a cell': lambda p: (
        '| keep this paper copy safe | ' + ' '.join(p) + ' |'),
    'a semicolon list after the phrase': lambda p: ' '.join(p) + '; ' + '; '.join(FILL),
}


class RecoveryPhraseRecallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def test_a_phrase_list_next_to_ordinary_values_is_refused(self):
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        for name, make in STRUCTURED.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = [seed for seed in SEEDS if secret_field(
                        {'text': 'Not.', 'metadata': {'facts': make(phrase(size, seed))}},
                        self.state, '') is None]
                    self.assertEqual(missed, [])
                    with self.assertRaises(Exception):
                        _safe(store, {'facts': make(phrase(size, 7))})

    def test_a_stored_note_does_not_keep_the_phrase(self):
        save(self.vault, {'secret_filter': True})
        for n, (name, make) in enumerate(STRUCTURED.items()):
            for seed in (7, 11, 23):
                with self.subTest(shape=name, seed=seed):
                    words = phrase(12, seed)
                    result = self.engine.note_create(f'notes/r{n}-{seed}.md', 'Not.\n',
                                                     metadata={'facts': make(words)})
                    self.assertGreaterEqual(result['redacted'], 1)
                    stored = (self.vault / result['source']).read_text(encoding='utf-8')
                    self.assertFalse(all(f'"{word}"' in stored or f' {word}' in stored
                                         for word in words[1:-1]), stored)
        # The ordinary values around it stay.
        result = self.engine.note_create('notes/etiket.md', 'Not.\n', metadata={
            'facts': STRUCTURED['tags before the list'](phrase(12, 7))})
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn('travel', stored)

    def test_a_phrase_in_text_next_to_list_words_is_masked(self):
        for name, make in TEXT.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = []
                    for seed in SEEDS:
                        words = phrase(size, seed)
                        text = make(words)
                        filtered, _ = redact(text, self.state)
                        left = filtered.replace('.', ' ').split()
                        if sum(word in left for word in words[2:-2]) > 2:
                            missed.append(seed)
                        elif secret_field({'text': text}, self.state, '') != 'text':
                            missed.append(seed)
                    self.assertEqual(missed, [])
        # The sentence around it stays. A window that ends a few words into it can pass the
        # check by chance too; those words are masked with the phrase, the last one never.
        kept = 0
        for seed in SEEDS:
            filtered, _ = redact(' '.join(phrase(12, seed)) + '. Keep this paper copy safe',
                                 self.state)
            self.assertTrue(filtered.endswith(' safe'), filtered)
            kept += filtered == '[REDACTED]. Keep this paper copy safe'
        self.assertGreater(kept, len(SEEDS) * 0.7)

    def missed_in_text(self, make, size):
        """Seeds whose phrase is not masked by redact() or not named by secret_field()."""
        missed = []
        for seed in SEEDS:
            words = phrase(size, seed)
            text = make(words)
            left = redact(text, self.state)[0].replace('.', ' ').replace(',', ' ').split()
            if (sum(word in left for word in words[2:-2]) > 2
                    or secret_field({'text': text}, self.state, '') != 'text'):
                missed.append(seed)
        return missed

    def test_a_phrase_split_next_to_any_number_of_values_is_refused(self):
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        save(self.vault, {'secret_filter': True})
        for n, (name, make) in enumerate(SPLIT.items()):
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = [seed for seed in SEEDS if secret_field(
                        {'text': 'Not.', 'metadata': {'facts': make(phrase(size, seed))}},
                        self.state, '') is None]
                    self.assertEqual(missed, [])
                    for seed in (0, 7):
                        with self.assertRaises(Exception):
                            _safe(store, {'facts': make(phrase(size, seed))})
            for seed in (0, 7, 11):
                with self.subTest(shape=name, stored=seed):
                    words = phrase(12, seed)
                    result = self.engine.note_create(f'notes/s{n}-{seed}.md', 'Not.\n',
                                                     metadata={'facts': make(words)})
                    stored = (self.vault / result['source']).read_text(encoding='utf-8')
                    self.assertGreaterEqual(result['redacted'], 1)
                    self.assertLessEqual(sum(f'"{word}"' in stored for word in words[1:-1]), 2,
                                         stored)
                    # The tags and enum values around it stay.
                    self.assertIn('"small"', stored)

    def test_a_phrase_with_punctuation_at_its_edge_is_masked(self):
        for name, make in PUNCTUATED.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    self.assertEqual(self.missed_in_text(make, size), [])

    def test_a_phrase_flush_with_a_short_unpunctuated_sentence_is_masked(self):
        # No punctuation, line or label between the phrase and the words next to it: a phrase
        # at the start or the end of the run may have up to _PHRASE_FLUSH other list words on
        # the other side (English prose rarely strings more of them together).
        from beyin_v3_secrets import _PHRASE_FLUSH
        self.assertGreaterEqual(_PHRASE_FLUSH, 5)
        for count in range(_PHRASE_FLUSH + 1):
            words = FILL[:count]
            for name, make in (
                    ('before it', lambda p: ' '.join(words + p)),
                    ('after it', lambda p: ' '.join(p + words)),
                    ('a line of them, then rows of three', lambda p: '\n'.join(
                        [' '.join(words)] * bool(words)
                        + [' '.join(p[i:i + 3]) for i in range(0, len(p), 3)]))):
                for size in (12, 24):
                    with self.subTest(shape=name, words=count, size=size):
                        self.assertEqual(self.missed_in_text(make, size), [])
        for text in ('keep this safe ', 'keep this paper copy safe '):
            with self.subTest(text=text):
                self.assertEqual(self.missed_in_text(lambda p: text + ' '.join(p), 12), [])
                self.assertEqual(self.missed_in_text(lambda p: ' '.join(p) + ' ' + text, 12), [])

    def test_ordinary_lists_in_the_new_layouts_stay_mostly_text(self):
        # The flush places and the comma, cell and structure seams give an ordinary list a few
        # more chances, never one per word. Measured over random list words.
        rng = random.Random(1211)

        def words(size):
            return [rng.choice(WORDS) for _ in range(size)]

        for name, make, limit in (
                ('40 words in a row', lambda: ' '.join(words(40)), 0.06),
                ('30 words, one per line', lambda: '\n'.join(words(30)), 0.1),
                ('a comma list of 20', lambda: ', '.join(words(20)), 0.2),
                ('comma items of one to three words', lambda: ', '.join(
                    ' '.join(words(rng.randint(1, 3))) for _ in range(10)), 0.25),
                # 13 to 20 list words with no seam are the weak spot: the flush places are a
                # large share of their windows (about one in five is taken for a phrase).
                ('table rows of three cells', lambda: '\n'.join(
                    '| ' + ' | '.join(words(3)) + ' |' for _ in range(6)), 0.3)):
            with self.subTest(layout=name):
                hits = sum(redact(make(), self.state)[1] > 0 for _ in range(300))
                self.assertLess(hits, 300 * limit)
        for name, make, limit in (
                ('a list of 30 records', lambda: {'items': [{'name': w} for w in words(30)]}, 0.12),
                ('records of one to three values', lambda: {'items': [
                    dict(zip('abc', words(rng.randint(1, 3)))) for _ in range(10)]}, 0.3),
                ('lists of two to six words', lambda: {
                    key: words(rng.randint(2, 6)) for key in 'pqrst'}, 0.3)):
            with self.subTest(layout=name):
                hits = sum(secret_field({'metadata': {'facts': make()}}, self.state, '') is not None
                           for _ in range(300))
                self.assertLess(hits, 300 * limit)

    def test_ordinary_lists_in_the_same_layouts_stay_text(self):
        # The same layouts filled with random list words: the extra places a phrase may start
        # or end must not turn ordinary lists back into phrases.
        rng = random.Random(1210)

        def words(size):
            return [rng.choice(WORDS) for _ in range(size)]

        for name, make, limit in (
                ('one per line', lambda: '\n'.join(words(40)), 0.1),
                ('bulleted', lambda: '\n'.join('- ' + w for w in words(30)), 0.1),
                ('one per sentence', lambda: '. '.join(words(30)) + '.', 0.15),
                ('lines of three', lambda: '\n'.join(' '.join(words(3)) for _ in range(8)), 0.15),
                ('lines of mixed size', lambda: '\n'.join(' '.join(words(rng.choice((2, 3, 5))))
                                                          for _ in range(7)), 0.15),
                ('short sentences', lambda: '. '.join(' '.join(words(rng.randint(4, 8)))
                                                      for _ in range(4)) + '.', 0.2)):
            with self.subTest(layout=name):
                hits = sum(redact(make(), self.state)[1] > 0 for _ in range(300))
                self.assertLess(hits, 300 * limit)
        for name, make, limit in (
                ('tags and a list', lambda: {'tags': words(3), 'list': words(12)}, 0.15),
                ('a list and enum values', lambda: dict(
                    {'list': words(12)}, **{f'k{n}': w for n, w in enumerate(words(5))}), 0.15),
                ('a list of objects', lambda: {'items': [{'name': w} for w in words(30)]}, 0.1),
                ('objects with two values', lambda: {'items': [
                    {'name': a, 'kind': b} for a, b in zip(words(15), words(15))]}, 0.1)):
            with self.subTest(layout=name):
                hits = sum(secret_field({'metadata': {'facts': make()}}, self.state, '') is not None
                           for _ in range(300))
                self.assertLess(hits, 300 * limit)


if __name__ == '__main__':
    unittest.main()
