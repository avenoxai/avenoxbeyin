"""Recovery phrases written the way a reader sees them, and phrase labels from the name list.

The secret probe reads text as it renders: invisible characters, Markdown escapes and numeric
character references are dropped or decoded before any rule runs. The phrase detector must
see the same text everywhere it decides something: the words of a run, the list numbers of a
card (written as `&#49;` or with a zero-width character after them), the one-word entries of a
map, and the label key above a list. A passphrase is a secret name, and a run of list words
named one is masked whole like a named recovery phrase. A list number counts in any digit
glyph that str.isdigit() accepts (superscript, circled, parenthesized), in a key, in a value
of its own and in text. Phrases come from fixed seeds and hold no funds.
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
from beyin_v3_secrets import _BIP39_ENGLISH, redact, secret_field  # noqa: E402

WORDS = _BIP39_ENGLISH.split()
SEEDS = range(40)


def phrase(size, seed):
    """A valid BIP39 phrase of size words, from a fixed seed."""
    rng = random.Random(seed)
    entropy = bytes(rng.randrange(256) for _ in range(size * 4 // 3))
    bits = size // 3
    value = (int.from_bytes(entropy, 'big') << bits
             | hashlib.sha256(entropy).digest()[0] >> (8 - bits))
    return [WORDS[value >> (11 * i) & 2047] for i in reversed(range(size))]


def broken(words):
    """The phrase with its last word changed: it fails the check, so only a label masks it."""
    return words[:-1] + ['zoo' if words[-1] != 'zoo' else 'abandon']


def rows(words):
    """A two-column backup card read row by row: 1 and 7, 2 and 8, ..."""
    half = len(words) // 2
    return [(words[i], words[i + half]) for i in range(half)]


def ref(text):
    return ''.join(f'&#{ord(c)};' for c in text)


def every_other_letter_as_ref(word):
    return ''.join(f'&#{ord(c)};' if i % 2 else c for i, c in enumerate(word))


TEXT = {
    'zero-width space between the words': lambda w: ' ​'.join(w),
    'zero-width space inside each word': lambda w: ' '.join(x[:2] + '​' + x[2:] for x in w),
    'soft hyphen inside each word': lambda w: ' '.join(x[:2] + '­' + x[2:] for x in w),
    'combining grapheme joiner inside': lambda w: ' '.join(x[:1] + '͏' + x[1:] for x in w),
    'letters as character references': lambda w: ' '.join(every_other_letter_as_ref(x) for x in w),
    'space as a character reference': lambda w: '&#32;'.join(w),
    'no-break space as a hex reference': lambda w: '&#xA0;'.join(w),
    'escaped full stop between the words': lambda w: '\\.'.join(w),
    'escaped list numbers': lambda w: '\n'.join(f'{i}\\. {x}' for i, x in enumerate(w, 1)),
    'card, numbers as decimal references': lambda w: '\n'.join(
        f'{ref(str(i))}. {a}  {ref(str(i + len(w) // 2))}. {b}' for i, (a, b) in enumerate(rows(w), 1)),
    'card, numbers as hex references': lambda w: '\n'.join(
        ''.join(f'&#x{ord(d):x};' for d in str(i)) + f' {a} {b}' for i, (a, b) in enumerate(rows(w), 1)),
    'card, zero-width space after each number': lambda w: '\n'.join(
        f'{i}​. {a} {b}' for i, (a, b) in enumerate(rows(w), 1)),
}

# Card order (1, 7, 2, 8, ...): the wallet check fails, so only the numbers between the rows
# or the one-word entries make the run whole.
FACTS = {
    'array, numbers as character references between rows': lambda w: [
        x for i, (a, b) in enumerate(rows(w), 1) for x in (ref(str(i)), a, b)],
    'array, numbers with a zero-width space between rows': lambda w: [
        x for i, (a, b) in enumerate(rows(w), 1) for x in (f'{i}​', a, b)],
    'records, row number as a character reference': lambda w: [
        {'row': ref(str(i)), 'words': f'{a} {b}'} for i, (a, b) in enumerate(rows(w), 1)],
    'records, row number with a word joiner': lambda w: [
        {'row': f'{i}⁠', 'words': f'{a} {b}'} for i, (a, b) in enumerate(rows(w), 1)],
    # Letter keys with no digit, sorted into another order than the phrase's; the one-word
    # entries are counted as the probe shows them.
    'one-word map, letters as references, keys sorted': lambda w: json.loads(json.dumps({
        'q' + chr(97 + (i * 7) % 26): every_other_letter_as_ref(x)
        for i, x in enumerate(w)}, sort_keys=True)),
}

LABELS = ('passphrase: ', 'Passphrase:\n', 'GPG_PASSPHRASE=', 'pass phrase = ', 'Pass-phrase: ')


class ComposedPhraseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'

    def visible(self, text, words):
        out = text.lower()
        return [x for x in words if len(x) > 4 and x not in 'redacted' and x in out]

    def test_a_phrase_written_with_hidden_characters_is_masked(self):
        for name, make in TEXT.items():
            for size in (12, 24):
                with self.subTest(shape=name, size=size):
                    missed = []
                    for seed in SEEDS:
                        words = phrase(size, seed)
                        text = make(words)
                        if (self.visible(redact(text, self.state)[0], words[1:-1])
                                or secret_field({'text': text}, self.state, '') != 'text'):
                            missed.append(seed)
                    self.assertEqual(missed, [])

    def test_a_card_numbered_through_a_reference_or_hidden_character_is_refused(self):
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

    def test_a_label_key_with_a_hidden_character_still_names_the_list(self):
        for key in ('se​ed', 'mne&#109;onic', 'kurtarma­_kelimeleri', 'recovery\\_phrase'):
            for size in (12, 24):
                with self.subTest(key=key, size=size):
                    missed = [seed for seed in SEEDS if secret_field(
                        {'facts': {key: broken(phrase(size, seed))}}, self.state, '') is None]
                    self.assertEqual(missed, [])

    def test_a_list_named_a_passphrase_is_masked_whole(self):
        for label in LABELS:
            for size in (12, 24):
                with self.subTest(label=label, size=size):
                    missed = []
                    for seed in SEEDS:
                        words = broken(phrase(size, seed))
                        text = label + ' '.join(words)
                        if self.visible(redact(text, self.state)[0], words[1:]):
                            missed.append(seed)
                    self.assertEqual(missed, [])
        for key in ('passphrase', 'gpg_passphrase', 'Pass Phrase'):
            with self.subTest(key=key):
                missed = [seed for seed in SEEDS if secret_field(
                    {'facts': {key: broken(phrase(12, seed))}}, self.state, '') is None]
                self.assertEqual(missed, [])

    def test_a_label_made_of_list_words_names_the_run_it_heads(self):
        # seed, secret, pass and phrase are list words: with only a space, a dash or a line
        # break after them, the label is the head of the run, and still names it.
        for label in ('Seed phrase\n', 'seed phrase - ', 'Secret phrase\n', 'pass phrase ',
                      'SEED PHRASE\n'):
            for size in (12, 24):
                with self.subTest(label=label, size=size):
                    missed = []
                    for seed in SEEDS:
                        words = broken(phrase(size, seed))
                        text = label + ' '.join(words)
                        if (self.visible(redact(text, self.state)[0], words[1:])
                                or secret_field({'text': text}, self.state, '') != 'text'):
                            missed.append(seed)
                    self.assertEqual(missed, [])

    def test_turkish_key_labels_and_keywords_do_not_name_a_list(self):
        # "Özel anahtar kelimeler" are special keywords; a key label is not a phrase label, so
        # a keyword list after it is masked only as often as the same list alone.
        rng = random.Random(7105)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        lists = [rng.sample(vocabulary, 12) for _ in range(150)]
        alone = sum(redact(' '.join(words), self.state)[1] > 0 for words in lists)
        self.assertLess(alone, len(lists) * 0.15)
        for label in ('Özel anahtar kelimeler: ', 'Gizli anahtar kelimeler: ',
                      'Anahtar kelimeler: ', 'API anahtarı ile aranan kelimeler: '):
            with self.subTest(label=label):
                flagged = sum(redact(label + ' '.join(words), self.state)[1] > 0 for words in lists)
                self.assertEqual(flagged, alone)
                self.assertIsNone(secret_field({'facts': {'özel_anahtar_kelimeler': [
                    'music', 'video', 'travel', 'health', 'family', 'work', 'home', 'food',
                    'sport', 'news', 'game', 'movie']}}, self.state, ''))

    def test_an_ordinary_list_with_hidden_characters_is_not_masked_more_often(self):
        rng = random.Random(7106)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        lists = [rng.sample(vocabulary, 12) for _ in range(150)]
        plain = sum(secret_field({'facts': {'tags': words}}, self.state, '') is not None
                    for words in lists)
        hidden = sum(secret_field({'facts': {'tags': [w[:2] + '​' + w[2:] for w in words]}},
                                  self.state, '') is not None for words in lists)
        self.assertEqual(hidden, plain)
        self.assertLess(plain, len(lists) * 0.15)


SUPERSCRIPT = dict(zip('0123456789', '⁰¹²³⁴⁵⁶⁷⁸⁹'))


def superscript(n):
    return ''.join(SUPERSCRIPT[d] for d in str(n))


def circled(n):
    # ① to ㉔, as a card numbered this way is written (⑩ and up are not isdigit() digits).
    return chr(0x2460 + n - 1) if n <= 20 else chr(0x3251 + n - 21)


def circled_digits(n):
    return ''.join('⓪' if d == '0' else chr(0x2460 + int(d) - 1) for d in str(n))


def parenthesized(n):
    return ''.join('⓪' if d == '0' else chr(0x2474 + int(d) - 1) for d in str(n))


GLYPHS = {'superscript': superscript, 'circled': circled, 'circled digits': circled_digits,
          'parenthesized': parenthesized,
          'superscript as a reference': lambda n: ref(superscript(n))}

GLYPH_FACTS = {
    'row lists under numbered keys': lambda w, g: {g(i): [a, b] for i, (a, b) in enumerate(rows(w), 1)},
    'row strings under numbered keys': lambda w, g: {g(i): f'{a} {b}' for i, (a, b) in enumerate(rows(w), 1)},
    'keys sorted as strings': lambda w, g: json.loads(json.dumps(
        {f'word{g(i)}': x for i, x in enumerate(w, 1)}, sort_keys=True)),
    'numbers between the rows of an array': lambda w, g: [
        x for i, (a, b) in enumerate(rows(w), 1) for x in (g(i), a, b)],
    'records with a row number': lambda w, g: [
        {'row': g(i), 'words': f'{a} {b}'} for i, (a, b) in enumerate(rows(w), 1)],
}
GLYPH_TEXT = {
    'card, number before each row': lambda w, g: '\n'.join(
        f'{g(i)} {a} {b}' for i, (a, b) in enumerate(rows(w), 1)),
    'card, both columns numbered': lambda w, g: '\n'.join(
        f'{g(i)}. {a} {g(i + len(w) // 2)}. {b}' for i, (a, b) in enumerate(rows(w), 1)),
}


class DigitGlyphTest(unittest.TestCase):
    """Review 7 nit 1: a key numbered with a digit outside ASCII was missed (47 of 50 at 12
    words) because the numbered-key test looked for \\d only. The same holds for a value
    that is only such a number and for a list number in text."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'

    def test_the_digit_class_is_what_isdigit_accepts_and_enclosed_numbers(self):
        import re
        import beyin_v3_secrets as secrets
        digit = re.compile(secrets._PHRASE_DIGIT)
        enclosed = set(range(0x2460, 0x249c)) | set(range(0x24ea, 0x2500)) | set(
            range(0x2776, 0x2794)) | set(range(0x3251, 0x3260)) | set(range(0x32b1, 0x32c0))
        self.assertEqual([hex(code) for code in range(0x110000)
                          if bool(digit.fullmatch(chr(code)))
                          != (chr(code).isdigit() or code in enclosed)], [])

    def test_a_card_numbered_with_digit_glyphs_is_refused(self):
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        for glyph, number in GLYPHS.items():
            for name, make in GLYPH_FACTS.items():
                for size in (12, 24):
                    with self.subTest(glyph=glyph, shape=name, size=size):
                        missed = [seed for seed in SEEDS if secret_field(
                            {'text': 'Not.', 'metadata': {'facts': make(phrase(size, seed), number)}},
                            self.state, '') is None]
                        self.assertEqual(missed, [])
                        with self.assertRaises(Exception):
                            _safe(store, {'facts': make(phrase(size, 0), number)})

    def test_a_text_card_numbered_with_digit_glyphs_is_masked(self):
        for glyph, number in GLYPHS.items():
            for name, make in GLYPH_TEXT.items():
                for size in (12, 24):
                    with self.subTest(glyph=glyph, shape=name, size=size):
                        missed = []
                        for seed in SEEDS:
                            words = phrase(size, seed)
                            text = make(words, number)
                            if self.visible(redact(text, self.state)[0], words):
                                missed.append(seed)
                        self.assertEqual(missed, [])

    def visible(self, text, words):
        out = text.lower()
        return [x for x in words if len(x) > 4 and x not in 'redacted' and x in out]

    def test_a_footnote_mark_on_a_word_does_not_make_a_list_whole(self):
        # A superscript glued to a word is part of that word, as a digit is: the word is not
        # a list word, and a plain list keeps its checked rate.
        rng = random.Random(7107)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        lists = [rng.sample(vocabulary, 12) for _ in range(150)]
        plain = sum(redact(' '.join(words), self.state)[1] > 0 for words in lists)
        marked = sum(redact(' '.join(words[:5] + [words[5] + '¹'] + words[6:]), self.state)[1] > 0
                     for words in lists)
        self.assertLessEqual(marked, plain)


if __name__ == '__main__':
    unittest.main()
