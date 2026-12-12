"""Recovery-phrase detector recall next to ordinary list words.

A real phrase often sits next to other words that are also on the BIP39 list: a sibling tag
list or enum values in the same facts, a short label without a colon ("Private key phrase"),
a sentence after it ("Keep this paper copy safe"). The plain run rule (the first form of
this detector, never in a published release) masked every run of twelve list words whole,
so it caught all of these. The checksum rule must not lose any of them: every
window of a phrase length that passes a wallet check is a phrase, wherever it sits in a
longer run, and the values of a request are read in order as one sequence. The differential
property below checks that against the plain run rule at every offset. Recall is measured over
many generated phrases; they come from fixed seeds and hold no funds.
"""
from pathlib import Path
import hashlib
import hmac
import random
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import (  # noqa: E402
    _BIP39_ENGLISH, _PHRASE_RUN, _PHRASE_TOKEN, _RECOVERY_PHRASE, recovery_phrase_spans, redact,
    secret_field)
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


def electrum(size, rng):
    """An Electrum seed (same word list, HMAC-SHA512 version prefix) of size words."""
    while True:
        words = [rng.choice(WORDS) for _ in range(size)]
        version = hmac.new(b'Seed version', ' '.join(words).encode(), hashlib.sha512).hexdigest()
        if version.startswith(('01', '100', '101', '102')):
            return words


def base_ranges(text):
    """Character ranges the plain run rule masked: every stretch of twelve list words or more in a
    candidate run, whole, with no check."""
    listed = set(WORDS)
    for run in _PHRASE_RUN.finditer(text):
        tokens = list(_PHRASE_TOKEN.finditer(text, run.start(), run.end()))
        start = 0
        for stop in range(len(tokens) + 1):
            if stop == len(tokens) or tokens[stop].group().lower() not in listed:
                if stop - start >= 12:
                    yield tokens[start].start(), tokens[stop - 1].end()
                start = stop + 1


def covers(ranges, start, end):
    """True when the union of ranges covers start:end."""
    for low, high in sorted(ranges):
        if low > start:
            return False
        start = max(start, high)
        if start >= end:
            return True
    return start >= end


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
    # Review 3: list words on both sides, no punctuation.
    'three words before, one after': lambda p: 'keep this safe ' + ' '.join(p) + ' now',
    'one word before, five after': lambda p: 'please ' + ' '.join(p) + ' keep this paper copy safe',
}


# Ordinary list words to put next to a phrase, more of them than a phrase has words.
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
    # Review 3: parts the same size as the sibling tag list.
    'six tags, then two halves of six under their own keys': lambda p: {
        'tags': FILL[:6], 'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'four tags, rows of four under their own keys, enum values': lambda p: {
        'tags': FILL[:4], **{f'row{n}': p[i:i + 4] for n, i in enumerate(range(0, len(p), 4), 1)},
        'status': 'open', 'area': 'health'},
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
                    self.assertEqual(self.missed_in_text(make, size), [])
        # A window that reaches into the sentence after it can pass the check by chance; those
        # words are masked with the phrase (masking too much is the smaller harm). Measured:
        # the sentence stays whole in about two cases out of three.
        kept = sum(redact(' '.join(phrase(12, seed)) + '. Keep this paper copy safe',
                          self.state)[0] == '[REDACTED]. Keep this paper copy safe'
                   for seed in SEEDS)
        self.assertGreater(kept, len(SEEDS) * 0.5)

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

    def test_a_phrase_with_punctuation_at_its_edge_is_masked(self):
        for name, make in PUNCTUATED.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    self.assertEqual(self.missed_in_text(make, size), [])


# Text layouts for the differential property: the run's words (before + phrase + after) laid
# out as one line, a sentence, a comma list, one word per table cell, the phrase in one cell,
# lines of three and lines of four.
LAYOUTS = {
    'in a row': lambda before, p, after: ' '.join(before + p + after),
    'a sentence': lambda before, p, after: (' '.join(before + p + after)).capitalize() + '.',
    'a comma list': lambda before, p, after: ', '.join(before + p + after),
    'one word per cell': lambda before, p, after: '| ' + ' | '.join(before + p + after) + ' |',
    'the phrase in one cell': lambda before, p, after: (
        '| ' + ' | '.join(before + [' '.join(p)] + after) + ' |'),
    'lines of three': lambda before, p, after: '\n'.join(
        ' '.join((before + p + after)[i:i + 3]) for i in range(0, len(before + p + after), 3)),
    'lines of four': lambda before, p, after: '\n'.join(
        ' '.join((before + p + after)[i:i + 4]) for i in range(0, len(before + p + after), 4)),
}
# Structured shapes: the phrase as its own list, as two halves under their own keys, as one
# key per word, as a numbered map, as rows of four, or as one string.
PLACED = {
    'its own list': lambda p: {'kelimeler': p},
    'two halves': lambda p: {'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'one key per word': lambda p: {f'w{n}': w for n, w in enumerate(p, 1)},
    'a numbered map': lambda p: {'kelimeler': {str(n): w for n, w in enumerate(p, 1)}},
    'rows of four': lambda p: {f'row{n}': p[i:i + 4] for n, i in enumerate(range(0, len(p), 4), 1)},
    'one string': lambda p: {'not': ' '.join(p)},
}
TAG_WORDS = ['music', 'video', 'travel', 'home', 'open', 'health', 'small', 'task', 'team',
             'phone', 'family', 'work']
ENUM_KEYS = ['status', 'area', 'size', 'type', 'owner', 'place', 'device', 'season', 'level',
             'mood', 'stage', 'tone']
ENUM_VALUES = ['open', 'health', 'small', 'task', 'team', 'office', 'phone', 'winter', 'high',
               'happy', 'review', 'calm']


def phrases(rng):
    """(name, words) for one phrase of every length: BIP39 12 to 24, Electrum 12 and 13."""
    for size in (12, 15, 18, 21, 24):
        yield f'bip39-{size}', phrase(size, rng.randrange(1 << 30))
    for size in (12, 13):
        yield f'electrum-{size}', electrum(size, rng)


class RecoveryPhraseFloorTest(unittest.TestCase):
    """The recall floor, by construction: every phrase the plain run rule masked is masked here."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'

    def test_every_phrase_the_old_rule_masked_in_text_is_masked(self):
        rng = random.Random(2105)
        checked, missed = 0, []
        for total in range(12, 41):
            for name, words in phrases(rng):
                for offset in range(total - len(words) + 1):
                    before = [rng.choice(WORDS) for _ in range(offset)]
                    after = [rng.choice(WORDS) for _ in range(total - len(words) - offset)]
                    for layout, make in LAYOUTS.items():
                        text = make(before, words, after)
                        # Every word is one token, so the phrase is tokens offset to
                        # offset + len(words).
                        tokens = list(_PHRASE_TOKEN.finditer(text))
                        self.assertEqual(len(tokens), total)
                        start, end = tokens[offset].start(), tokens[offset + len(words) - 1].end()
                        if not covers(list(base_ranges(text)), start, end):
                            continue
                        checked += 1
                        spans = [match.span() for match in _RECOVERY_PHRASE.finditer(text)]
                        if not covers(spans, start, end):
                            missed.append((name, layout, offset, total, text))
        # Every offset of every length in runs of 12 to 40 words, in every layout.
        self.assertEqual(checked, 2266 * len(LAYOUTS))
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')

    def test_every_phrase_the_old_rule_masked_in_a_request_is_masked(self):
        rng = random.Random(2106)
        checked, missed = 0, []
        for tags in range(13):
            for enums in range(13):
                for name, words in phrases(rng):
                    for shape, place in PLACED.items():
                        value = {'tags': TAG_WORDS[:tags], **place(words),
                                 **dict(zip(ENUM_KEYS[:enums], ENUM_VALUES[:enums]))}
                        if shape == 'one string':
                            phrase_paths = {('not',)}
                        else:
                            phrase_paths = {path for path in _leaf_paths(place(words))}
                        # The plain run rule read every value in order, one per line, and masked any
                        # stretch of twelve list words or more.
                        leaves = list(_leaves(value))
                        joined = '\n'.join(text for _, text in leaves)
                        offsets, offset = {}, 0
                        for path, text in leaves:
                            offsets[path] = (offset, offset + len(text))
                            offset += len(text) + 1
                        first = min(offsets[path][0] for path in phrase_paths)
                        last = max(offsets[path][1] for path in phrase_paths)
                        if not covers(list(base_ranges(joined)), first, last):
                            continue
                        checked += 1
                        found = {}
                        for run in recovery_phrase_spans(value):
                            for path, low, high in run:
                                found.setdefault(path, []).append((low, high))
                        if len(leaves) == 1:  # a single string is read on its own
                            found = {path: [match.span() for match in _RECOVERY_PHRASE.finditer(text)]
                                     for path, text in leaves}
                        for path in phrase_paths:
                            length = offsets[path][1] - offsets[path][0]
                            if not covers(found.get(path, []), 0, length):
                                missed.append((name, shape, tags, enums))
                                break
                        if checked % 9 == 0 and secret_field(
                                {'metadata': {'facts': value}}, self.state, '') is None:
                            missed.append((name, shape, tags, enums, 'secret_field'))
        self.assertEqual(checked, 13 * 13 * 7 * len(PLACED))
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')


def _leaves(value, path=()):
    """(path, string) for every string value in document order, as the plain run rule read them."""
    if isinstance(value, str):
        if value.strip() and not value.strip().isdecimal():
            yield path, value
    elif isinstance(value, dict):
        for name, child in value.items():
            yield from _leaves(child, (*path, name))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from _leaves(child, (*path, index))


def _leaf_paths(value):
    return [path for path, _ in _leaves(value)]


if __name__ == '__main__':
    unittest.main()
