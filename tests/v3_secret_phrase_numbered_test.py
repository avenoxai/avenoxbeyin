"""Recovery phrases in a numbered or keyed layout: masked whole, as the plain run rule did.

A backup card is often printed in two columns (1-12 | 13-24), and typed or OCR'd row by row,
or as a Markdown table. A numbered map can have its keys sorted as strings (1, 10, 11, 12, 2,
...; word1, word10, ...), as a YAML or JSON dumper with sorted keys writes it, and a set of
records has no order of its own. The words of such a phrase are all there, but in another
order than the phrase's, so the wallet check fails in document order. Reading the order back
from the numbers failed five review rounds (numbers inside keys, a number one level above
the word, two numbered groups in one request), so it is not done: a run of twelve list words
or more that is numbered, laid out as a card, or made of one word per key or record is masked
whole, without the check, exactly as the plain run rule masked it. In a request, a number between the
values of a run (a number field of a record, a number key one level above a row, numbers
between the words of an array) counts like a digit between the words of a text run. The differential property below
generates such layouts from independent choices and checks that every phrase the plain run rule masked
in them is masked here. Phrases come from fixed seeds and hold no funds.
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
from beyin_v3_secrets import (  # noqa: E402
    _BIP39_ENGLISH, _PHRASE_TOKEN, _RECOVERY_PHRASE, recovery_phrase_spans, redact, secret_field)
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


def sorted_keys(mapping):
    return json.loads(json.dumps(mapping, sort_keys=True))


def card_rows(words):
    """(row number, left word, right word) of a two-column card."""
    half = len(words) // 2
    return [(i + 1, words[i], words[i + half]) for i in range(half)]


def card_order(words):
    """(number, word) in the order a two-column card is read row by row."""
    return [(n + k * (len(words) // 2), w)
            for n, a, b in card_rows(words) for k, w in enumerate((a, b))]


TEXT = {
    'a two-column card, row by row': card,
    'a two-column card as a Markdown table': table,
    'a three-column card, row by row': three_columns,
    '"N: word" lines sorted as strings': sorted_lines,
    'a JSON map with keys sorted as strings': sorted_json,
    'a two-column card after a sentence': lambda words: 'Keep this card safe.\n' + card(words),
    # Review 5: a numbered list of three list words right above the card (1-3 twice).
    'a numbered tag list above the card': lambda words: '1. music\n2. video\n3. travel\n' + card(words),
    'a numbered tag list below the card': lambda words: card(words) + '\n1. music\n2. video\n3. travel',
    'a two-column card without numbers': lambda words: '\n'.join(
        f'{words[i]}    {words[i + len(words) // 2]}' for i in range(len(words) // 2)),
    'numbers after the words, on one line': lambda words: ' '.join(
        f'{w} ({n})' for n, w in sorted(((str(i + 1), w) for i, w in enumerate(words)))),
}

FACTS = {
    'a numbered map, keys sorted as strings': lambda words: {'words': sorted_map(words)},
    'the same map next to tags': lambda words: {'tags': ['music', 'video', 'travel'],
                                                'words': sorted_map(words)},
    'the same map with integer keys': lambda words: {
        'words': {i + 1: w for i, w in sorted(enumerate(words), key=lambda p: str(p[0] + 1))}},
    # Review 5: the number inside the key, one level above the word, or repeated next door.
    'keys word1..wordN sorted as strings': lambda words: {
        'words': sorted_keys({f'word{i + 1}': w for i, w in enumerate(words)})},
    'keys kelime_1..kelime_N sorted as strings': lambda words: sorted_keys(
        {f'kelime_{i + 1}': w for i, w in enumerate(words)}),
    'a number key above a record': lambda words: {
        'words': sorted_keys({str(i + 1): {'word': w} for i, w in enumerate(words)})},
    'records sorted by their number as a string': lambda words: {'words': [
        {'n': n, 'w': w} for n, w in sorted((str(i + 1), w) for i, w in enumerate(words))]},
    'a small numbered map next to the phrase map': lambda words: {
        'tags': {'1': 'music', '2': 'video', '3': 'travel'}, 'words': sorted_map(words)},
    # Review 6: the row number as a sibling value (an int or a decimal string, which is not
    # read as a word), or as a key one level above a row of two words.
    'records with an int row number and a row string': lambda words: {'card': [
        {'row': n, 'words': f'{a} {b}'} for n, a, b in card_rows(words)]},
    'records with a string row number and a row string': lambda words: {'card': [
        {'row': str(n), 'words': f'{a} {b}'} for n, a, b in card_rows(words)]},
    'records with an int row number after a row list': lambda words: {'card': [
        {'words': [a, b], 'row': n} for n, a, b in card_rows(words)]},
    'a number key above a record with a row string': lambda words: {'card': {
        str(n): {'words': f'{a} {b}'} for n, a, b in card_rows(words)}},
    'a number key above a record with a row list': lambda words: {'card': {
        str(n): {'row': [a, b]} for n, a, b in card_rows(words)}},
    'a flat array, string numbers between the words': lambda words: {'card': [
        part for n, a, b in card_rows(words)
        for part in (str(n), a, str(n + len(words) // 2), b)]},
    'a flat array, int numbers between the words': lambda words: {'card': [
        part for n, a, b in card_rows(words) for part in (n, a, n + len(words) // 2, b)]},
    'records with an int number and a one-word list, in card order': lambda words: {'card': [
        {'n': n, 'w': [w]} for n, w in card_order(words)]},
    'records with a string number and a one-word list, sorted as strings': lambda words: {
        'card': [{'n': n, 'w': [w]} for n, w in sorted(
            (str(i + 1), w) for i, w in enumerate(words))]},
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

    def test_a_numbered_or_keyed_list_is_masked_whole_like_before(self):
        # The price of reading no numbers: an ordinary list of twelve list words or more that
        # is numbered, laid out as a card, or kept one word per key is masked whole, as by
        # the plain run rule. A plain list of the same words is still told apart by the check.
        rng = random.Random(1051)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        for size in (12, 24):
            lists = [rng.sample(vocabulary, size) for _ in range(200)]
            with self.subTest(size=size):
                plain = sum(redact(' '.join(words), self.state)[1] > 0 for words in lists)
                self.assertLess(plain, len(lists) * (0.15 if size == 12 else 0.9))
                for make in (card, sorted_lines,
                             lambda words: '\n'.join(f'{i + 1}. {w}' for i, w in enumerate(words))):
                    self.assertTrue(all(redact(make(words), self.state)[1] for words in lists))
                for words in lists[:20]:
                    self.assertIsNotNone(secret_field({'facts': {
                        f'k{i}': w for i, w in enumerate(words)}}, self.state, ''))
                    # A number between two halves of the list is a list number (review 6).
                    self.assertIsNotNone(secret_field({'facts': {
                        'tags': words[:size // 2], 'count': 3, 'labels': words[size // 2:]}},
                        self.state, ''))
                # A number before or after the list is not between its words: still checked.
                framed = sum(secret_field({'facts': {'year': 2024, 'tags': words, 'count': 3}},
                                          self.state, '') is not None for words in lists)
                self.assertEqual(framed, sum(secret_field({'facts': {'tags': words}}, self.state, '')
                                             is not None for words in lists))
        # Fewer than twelve entries leave the rest of the run to the check.
        self.assertIsNone(secret_field({'facts': {
            'tags': ['music', 'video', 'travel', 'health', 'family', 'work', 'home', 'food',
                     'sport', 'news', 'game', 'movie'],
            'status': 'open', 'area': 'health', 'size': 'small'}}, self.state, ''))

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



# Independent choices for the differential property: where the number stands and how it is
# written, zero padding, numeric or string-sorted order, one column, two columns or one line,
# and a second numbered group of 0 to 12 list words above or below the phrase (text); a key
# prefix, zero padding, sorted or not, the word as a value, in a record under the key, in a
# list of records or in rows of two, and a second numbered map before or after (requests).
NUMBER_BEFORE = ('{n}. ', '{n}) ', '({n}) ', '#{n} ', '{n}: ', '[{n}] ', '{n} - ', '{n}.')
NUMBER_AFTER = (' ({n})', ' {n}', ' [{n}]', ' #{n}', ' -{n}', ' {n}.', ' {n},')
COLUMN_GAPS = ('    ', '\t', ' | ', '  ')
KEY_PREFIXES = ('', 'word', 'kelime_', 'w', '#', 'no.')
TAG_WORDS = ['music', 'video', 'travel', 'home', 'open', 'health', 'small', 'task', 'team',
             'phone', 'family', 'work', 'food', 'sport', 'news', 'game']


def numbers(count, pad, as_strings):
    """The labels 1..count, zero padded or not, in numeric or string order (as indexes)."""
    labels = [str(n).zfill(len(str(count))) if pad else str(n) for n in range(1, count + 1)]
    order = sorted(range(count), key=lambda i: labels[i]) if as_strings else list(range(count))
    return labels, order


def text_case(rng, words):
    """A numbered phrase in text: (text, [(start, end) of every phrase word])."""
    after = rng.random() < 0.5
    form = rng.choice(NUMBER_AFTER if after else NUMBER_BEFORE)
    pad, as_strings = rng.random() < 0.5, rng.random() < 0.5
    layout = rng.choice(('one per line', 'two columns', 'one line'))
    gap = rng.choice(COLUMN_GAPS)

    def items(chosen, flag):
        labels, order = numbers(len(chosen), pad, as_strings)
        for i in order:
            mark = form.format(n=labels[i])
            yield [(chosen[i], flag), mark] if after else [mark, (chosen[i], flag)]

    def lines(chosen, flag):
        cells = list(items(chosen, flag))
        if layout == 'one line':
            return [[part for cell in cells for part in cell + [' ']]]
        if layout == 'one per line':
            return cells
        half = (len(cells) + 1) // 2
        return [cells[i] + ([gap] + cells[i + half] if i + half < len(cells) else [])
                for i in range(half)]

    body = lines(words, True)
    extra = rng.randrange(13)
    if extra:
        group = lines([rng.choice(TAG_WORDS) for _ in range(extra)], False)
        body = group + body if rng.random() < 0.5 else body + group
    text, spans = '', []
    for line in body:
        for part in line:
            if isinstance(part, tuple):
                if part[1]:
                    spans.append((len(text), len(text) + len(part[0])))
                part = part[0]
            text += part
        text += '\n'
    return text, spans


def request_case(rng, words):
    """A numbered or keyed phrase in a request: (facts, paths of the phrase words)."""
    prefix = rng.choice(KEY_PREFIXES)
    pad, as_strings = rng.random() < 0.5, rng.random() < 0.5
    shape = rng.choice(('value', 'record', 'records', 'numbered rows', 'rows',
                        'number field', 'number key above a row', 'numbers between'))
    # Review 6: the number as an int or as a string, the row as one string or a list, the
    # number field before or after the row.
    as_int, row_string, number_first = (rng.random() < 0.5 for _ in range(3))

    def label(text):
        return int(text) if as_int else text

    def numbered(chosen):
        labels, order = numbers(len(chosen), pad, as_strings)
        half = (len(chosen) + 1) // 2
        rows = [chosen[i:i + 1] + chosen[i + half:i + half + 1] for i in range(half)]
        if shape == 'numbers between':
            # A flat array, each word after its number, read row by row as on the card.
            return [part for i in range(half) for k in (i, i + half) if k < len(chosen)
                    for part in (label(labels[k]), chosen[k])]
        if shape in ('number field', 'number key above a row'):
            labels, order = numbers(half, pad, as_strings)
            cells = [' '.join(row) if row_string else row for row in rows]
            if shape == 'number key above a row':
                return {prefix + labels[i]: ({'words': cells[i]} if row_string else {'row': cells[i]})
                        for i in order}
            return [({'row': label(labels[i]), 'words': cells[i]} if number_first
                     else {'words': cells[i], 'row': label(labels[i])}) for i in order]
        if shape == 'record':
            return {prefix + labels[i]: {'word': chosen[i]} for i in order}
        if shape == 'records':
            return [{'n': labels[i], 'w': chosen[i]} for i in order]
        if shape in ('numbered rows', 'rows'):
            if shape == 'rows':
                return rows
            labels, order = numbers(half, pad, as_strings)
            return {prefix + labels[i]: rows[i] for i in order}
        return {prefix + labels[i]: chosen[i] for i in order}

    facts = {'words': numbered(words)}
    extra = rng.randrange(13)
    if extra:
        group = numbered([rng.choice(TAG_WORDS) for _ in range(extra)])
        facts = ({'tags': group, **facts} if rng.random() < 0.5 else {**facts, 'tags': group})
    return facts


class NumberedLayoutFloorTest(unittest.TestCase):
    """Every phrase word the plain run rule masked in a numbered or keyed layout is masked here."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'

    def test_every_phrase_word_the_old_rule_masked_in_numbered_text_is_masked(self):
        from v3_secret_phrase_recall_test import base_ranges, covers, phrases
        rng = random.Random(1055)
        checked, whole, missed = 0, 0, []
        for _ in range(500):
            for name, words in phrases(rng):
                text, spans = text_case(rng, words)
                old = list(base_ranges(text))
                flagged = [span for span in spans if covers(old, *span)]
                if not flagged:
                    continue
                checked += 1
                whole += len(flagged) == len(spans)
                new = [match.span() for match in _RECOVERY_PHRASE.finditer(text)]
                if not all(covers(new, *span) for span in flagged):
                    missed.append((name, text))
                elif checked % 25 == 0 and secret_field({'text': text}, self.state, '') != 'text':
                    missed.append((name, text, 'secret_field'))
        self.assertGreater(whole, 1500)
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')

    def test_every_phrase_the_old_rule_masked_in_a_keyed_request_is_masked(self):
        from v3_secret_phrase_recall_test import _leaves, base_ranges, covers, phrases
        rng = random.Random(1056)
        checked, missed = 0, []
        for _ in range(500):
            for name, words in phrases(rng):
                facts = request_case(rng, words)
                leaves = list(_leaves(facts))
                offsets, offset = {}, 0
                for path, text in leaves:
                    offsets[path] = (offset, offset + len(text))
                    offset += len(text) + 1
                old = list(base_ranges('\n'.join(text for _, text in leaves)))
                flagged = [path for path, _ in leaves
                           if path[0] == 'words' and covers(old, *offsets[path])]
                if not flagged:
                    continue
                checked += 1
                found = {}
                for run in recovery_phrase_spans(facts):
                    for path, low, high in run:
                        found.setdefault(path, []).append((low, high))
                if not all(covers(found.get(path, []), 0, offsets[path][1] - offsets[path][0])
                           for path in flagged):
                    missed.append((name, facts))
                elif checked % 25 == 0 and secret_field(
                        {'metadata': {'facts': facts}}, self.state, '') is None:
                    missed.append((name, facts, 'secret_field'))
        self.assertGreater(checked, 3000)
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')


if __name__ == '__main__':
    unittest.main()
