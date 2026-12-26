"""Wallet recovery phrases: every real one is masked, ordinary word lists mostly stay text.

A BIP39 phrase has 12, 15, 18, 21 or 24 list words and a checksum, an Electrum seed a version prefix.
Every window of such a length that passes the check is masked, wherever it sits in a longer run; the
values of a request are read in order as one sequence. A run of twelve list words or more that has a
phrase label, a number between its words, a card layout or one word per key or record is masked whole,
without the check, because its words may stand in another order than the phrase's.

The phrases come from fixed seeds or public test vectors and hold no funds.
"""
from collections import Counter
import hashlib
import hmac
import html
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import types
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
from beyin_v3_jev import _safe  # noqa: E402
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import (  # noqa: E402
    _BIP39_ENGLISH, _PHRASE_DIGIT, _PHRASE_RUN, _PHRASE_TOKEN, _RECOVERY_PHRASE, OutsideSecretRefused,
    recovery_phrase_spans, redact, secret_field)
from beyin_v3_sync import SyncEngine  # noqa: E402
from v3_in_process import run_here  # noqa: E402
from v3_package_helpers import inherited_env, isolated_env, run_python  # noqa: E402

WORDS = _BIP39_ENGLISH.split()
VALUE = 'Synth3ticValue99'
PHRASE_12 = 'legal winner thank year wave sausage worth useful legal winner thank yellow'.split()
PHRASE_24 = ['abandon'] * 23 + ['art']
ELECTRUM_12 = 'wild father tree among universe such mobile favorite target dynamic credit identify'.split()

SEEDS = range(60)
REQUEST_SEEDS = range(12)  # reading a request costs far more than reading a text
WHOLE_SEEDS = range(5)  # masked whole without the check: the words themselves decide nothing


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


def phrases(rng):
    """(name, words) for one phrase of every length: BIP39 12 to 24, Electrum 12 and 13."""
    for size in (12, 15, 18, 21, 24):
        yield f'bip39-{size}', phrase(size, rng.randrange(1 << 30))
    for size in (12, 13):
        yield f'electrum-{size}', electrum(size, rng)


def broken(words):
    """The phrase with its last word changed: it fails the check, so only a label masks it."""
    return words[:-1] + ['zoo' if words[-1] != 'zoo' else 'abandon']


def ref(text):
    return ''.join(f'&#{ord(c)};' for c in text)


def every_other_letter_as_ref(word):
    return ''.join(f'&#{ord(c)};' if i % 2 else c for i, c in enumerate(word))


def sorted_keys(mapping):
    """The mapping as a YAML or JSON dumper with sorted keys writes it: 1, 10, 11, 12, 2, ..."""
    return json.loads(json.dumps(mapping, sort_keys=True))


def numbered(words):
    return {str(n): w for n, w in enumerate(words, 1)}


def by_string(words):
    """(number, word), ordered by the number as a string."""
    return sorted((str(n), w) for n, w in enumerate(words, 1))


def rows(words):
    """(row number, left word, right word) of a two-column backup card."""
    half = len(words) // 2
    return [(i + 1, words[i], words[i + half]) for i in range(half)]


def card(words):
    """Two numbered columns, typed row by row."""
    return '\n'.join(f'{n}. {a}    {n + len(words) // 2}. {b}' for n, a, b in rows(words))


def table(words):
    return '\n'.join(['| # | word | # | word |', '|---|---|---|---|']
                     + [f'| {n} | {a} | {n + len(words) // 2} | {b} |' for n, a, b in rows(words)])


def three_columns(words):
    third = len(words) // 3
    return '\n'.join('  '.join(f'{i + 1 + k * third}) {words[i + k * third]}' for k in range(3))
                     for i in range(third))


def lines(words):
    return '\n'.join(f'{n}. {w}' for n, w in enumerate(words, 1))


def sorted_lines(words):
    return '\n'.join(f'{n}: {w}' for n, w in by_string(words))


# Ordinary list words to put next to a phrase, more of them than a phrase has words.
FILL = ['music', 'video', 'travel', 'home', 'open', 'health', 'small', 'task', 'team', 'phone']
ENUM = dict(zip(('status', 'area', 'size', 'type', 'owner', 'place', 'device', 'season'),
                ('open', 'health', 'small', 'task', 'team', 'office', 'phone', 'winter')))

# A phrase in its own order next to other list words: only the check tells where it starts.
TEXT = {
    'a label without a colon': lambda p: 'Private key phrase ' + ' '.join(p),
    'seed phrase at the start': lambda p: 'seed phrase ' + ' '.join(p),
    'a sentence after it': lambda p: ' '.join(p) + '. Keep this paper copy safe',
    'a sentence before it': lambda p: 'Keep this paper copy safe. ' + ' '.join(p),
    'a list line before it': lambda p: 'music video travel\n' + ' '.join(p),
    'a line after it': lambda p: ' '.join(p) + '\nKeep this paper copy safe',
    'in lines of four, then a line': lambda p: '\n'.join(
        ' '.join(p[i:i + 4]) for i in range(0, len(p), 4)) + '\nkeep this paper copy safe',
    'three words before, one after': lambda p: 'keep this safe ' + ' '.join(p) + ' now',
    'one word before, five after': lambda p: 'please ' + ' '.join(p) + ' keep this paper copy safe',
    'a comma lead-in, then a comma list': lambda p: (
        'paper copy, keep safe, never share, home office, ' + ', '.join(p)),
    'a table cell before cells of one word': lambda p: (
        '| ' + ' '.join(p) + ' | ' + ' | '.join(FILL) + ' |'),
    'a sentence, then the phrase in a cell': lambda p: (
        '| keep this paper copy safe | ' + ' '.join(p) + ' |'),
    'a semicolon list after the phrase': lambda p: ' '.join(p) + '; ' + '; '.join(FILL),
}
FACTS = {
    'tags before the list': lambda p: {'tags': ['music', 'video', 'travel'], 'kelimeler': p},
    'enum values after the list': lambda p: {'kelimeler': p, 'status': 'open', 'area': 'health',
                                             'size': 'small', 'type': 'task', 'owner': 'team'},
    'a sentence before the list': lambda p: {'note': 'Keep this paper copy safe', 'list': p},
    'lists on both sides': lambda p: {'a': ['music', 'video', 'travel', 'home'], 'b': p,
                                      'c': ['open', 'high', 'small', 'team', 'phone']},
    'two halves next to tags': lambda p: {'tags': ['music', 'video'], 'parts': [p[:6], p[6:]]},
    'one key per word, then enum values': lambda p: {
        **{f'w{n}': w for n, w in enumerate(p, 1)}, **ENUM},
    'enum values, then one key per word': lambda p: {
        **ENUM, **{f'kelime_{n}': w for n, w in enumerate(p, 1)}},
    'a numbered map with enum values in it': lambda p: {'kelimeler': {**numbered(p), **ENUM}},
    'many tags, then two halves under their own keys': lambda p: {
        'tags': FILL[:8], 'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'two halves under their own keys, then enum values': lambda p: {
        'first': p[:len(p) // 2], 'second': p[len(p) // 2:], **ENUM},
    'tags, the phrase list, enum values': lambda p: {
        'tags': FILL[:8], 'kelimeler': p, **ENUM},
    'six tags, then two halves of six under their own keys': lambda p: {
        'tags': FILL[:6], 'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'four tags, rows of four under their own keys, enum values': lambda p: {
        'tags': FILL[:4], **{f'row{n}': p[i:i + 4] for n, i in enumerate(range(0, len(p), 4), 1)},
        'status': 'open', 'area': 'health'},
}

# Numbered, or laid out as a card: the words are not in the order of the phrase, so nothing but the
# layout masks them.
CARD_TEXT = {
    'a two-column card, row by row': card,
    'a two-column card as a Markdown table': table,
    'a three-column card, row by row': three_columns,
    '"N: word" lines sorted as strings': sorted_lines,
    'a JSON map with keys sorted as strings': lambda w: json.dumps(sorted_keys(numbered(w))),
    'a two-column card after a sentence': lambda w: 'Keep this card safe.\n' + card(w),
    'a numbered tag list above the card': lambda w: '1. music\n2. video\n3. travel\n' + card(w),
    'a numbered tag list below the card': lambda w: card(w) + '\n1. music\n2. video\n3. travel',
    'a two-column card without numbers': lambda w: '\n'.join(f'{a}    {b}' for _, a, b in rows(w)),
    'numbers after the words, on one line': lambda w: ' '.join(f'{x} ({n})' for n, x in by_string(w)),
    'numbers as decimal references': lambda w: '\n'.join(
        f'{ref(str(n))}. {a}  {ref(str(n + len(w) // 2))}. {b}' for n, a, b in rows(w)),
    'numbers as hex references': lambda w: '\n'.join(
        ''.join(f'&#x{ord(d):x};' for d in str(n)) + f' {a} {b}' for n, a, b in rows(w)),
    'zero-width space after each number': lambda w: '\n'.join(f'{n}\u200b. {a} {b}' for n, a, b in rows(w)),
}
CARD_FACTS = {
    'a numbered map, keys sorted as strings': lambda w: {'words': sorted_keys(numbered(w))},
    'the same map next to tags': lambda w: {'tags': ['music', 'video', 'travel'],
                                            'words': sorted_keys(numbered(w))},
    'the same map with integer keys': lambda w: {'words': {int(n): x for n, x in by_string(w)}},
    'keys word1..wordN sorted as strings': lambda w: {
        'words': sorted_keys({f'word{i + 1}': x for i, x in enumerate(w)})},
    'keys kelime_1..kelime_N sorted as strings': lambda w: sorted_keys(
        {f'kelime_{i + 1}': x for i, x in enumerate(w)}),
    'a number key above a record': lambda w: {
        'words': sorted_keys({str(i + 1): {'word': x} for i, x in enumerate(w)})},
    'records sorted by their number as a string': lambda w: {
        'words': [{'n': n, 'w': x} for n, x in by_string(w)]},
    'a small numbered map next to the phrase map': lambda w: {
        'tags': {'1': 'music', '2': 'video', '3': 'travel'}, 'words': sorted_keys(numbered(w))},
    'records with an int row number and a row string': lambda w: {'card': [
        {'row': n, 'words': f'{a} {b}'} for n, a, b in rows(w)]},
    'records with a string row number and a row string': lambda w: {'card': [
        {'row': str(n), 'words': f'{a} {b}'} for n, a, b in rows(w)]},
    'records with an int row number after a row list': lambda w: {'card': [
        {'words': [a, b], 'row': n} for n, a, b in rows(w)]},
    'a number key above a record with a row string': lambda w: {'card': {
        str(n): {'words': f'{a} {b}'} for n, a, b in rows(w)}},
    'a number key above a record with a row list': lambda w: {'card': {
        str(n): {'row': [a, b]} for n, a, b in rows(w)}},
    'a flat array, string numbers between the words': lambda w: {'card': [
        part for n, a, b in rows(w) for part in (str(n), a, str(n + len(w) // 2), b)]},
    'a flat array, int numbers between the words': lambda w: {'card': [
        part for n, a, b in rows(w) for part in (n, a, n + len(w) // 2, b)]},
    'records with an int number and a one-word list, in card order': lambda w: {'card': [
        {'n': n + k * (len(w) // 2), 'w': [x]} for n, a, b in rows(w) for k, x in enumerate((a, b))]},
    'records with a string number and a one-word list, sorted as strings': lambda w: {
        'card': [{'n': n, 'w': [x]} for n, x in by_string(w)]},
    'an array, numbers as character references between rows': lambda w: [
        x for n, a, b in rows(w) for x in (ref(str(n)), a, b)],
    'an array, numbers with a zero-width space between rows': lambda w: [
        x for n, a, b in rows(w) for x in (f'{n}\u200b', a, b)],
    'records, row number as a character reference': lambda w: [
        {'row': ref(str(n)), 'words': f'{a} {b}'} for n, a, b in rows(w)],
    'records, row number with a word joiner': lambda w: [
        {'row': f'{n}\u2060', 'words': f'{a} {b}'} for n, a, b in rows(w)],
    'values that start with their own number': lambda w: {
        str(n): f'{n}. {x}' for n, x in enumerate(w, 1)},
    # Letter keys with no digit, sorted into another order than the phrase's.
    'one-word map, letters as references, keys sorted': lambda w: sorted_keys({
        'q' + chr(97 + (i * 7) % 26): every_other_letter_as_ref(x) for i, x in enumerate(w)}),
}

# The words as a reader sees them, not as a plain pattern does.
HIDDEN_TEXT = {
    'zero-width space between the words': lambda w: ' \u200b'.join(w),
    'zero-width space inside each word': lambda w: ' '.join(x[:2] + '\u200b' + x[2:] for x in w),
    'soft hyphen inside each word': lambda w: ' '.join(x[:2] + '\u00ad' + x[2:] for x in w),
    'combining grapheme joiner inside': lambda w: ' '.join(x[:1] + '\u034f' + x[1:] for x in w),
    'letters as character references': lambda w: ' '.join(every_other_letter_as_ref(x) for x in w),
    'space as a character reference': lambda w: '&#32;'.join(w),
    'no-break space as a hex reference': lambda w: '&#xA0;'.join(w),
    'escaped full stop between the words': lambda w: '\\.'.join(w),
    'escaped list numbers': lambda w: '\n'.join(f'{i}\\. {x}' for i, x in enumerate(w, 1)),
}


def digits(zero, one):
    """Numbers written with one glyph per digit."""
    return lambda n: ''.join(chr(zero) if d == '0' else chr(one + int(d) - 1) for d in str(n))


def superscript(n):
    return str(n).translate(str.maketrans('0123456789', '⁰¹²³⁴⁵⁶⁷⁸⁹'))


def circled(n):
    # ① to ㉔, as a card numbered this way is written (⑩ and up are not isdigit() digits).
    return chr(0x2460 + n - 1) if n <= 20 else chr(0x3251 + n - 21)


GLYPHS = {'superscript': superscript, 'circled': circled, 'circled digits': digits(0x24ea, 0x2460),
          'parenthesized': digits(0x24ea, 0x2474),
          'superscript as a reference': lambda n: ref(superscript(n))}
GLYPH_FACTS = {
    'row lists under numbered keys': lambda w, g: {g(n): [a, b] for n, a, b in rows(w)},
    'row strings under numbered keys': lambda w, g: {g(n): f'{a} {b}' for n, a, b in rows(w)},
    'keys sorted as strings': lambda w, g: sorted_keys({f'word{g(i)}': x for i, x in enumerate(w, 1)}),
    'numbers between the rows of an array': lambda w, g: [x for n, a, b in rows(w) for x in (g(n), a, b)],
    'records with a row number': lambda w, g: [{'row': g(n), 'words': f'{a} {b}'} for n, a, b in rows(w)],
}
GLYPH_TEXT = {
    'card, number before each row': lambda w, g: '\n'.join(f'{g(n)} {a} {b}' for n, a, b in rows(w)),
    'card, both columns numbered': lambda w, g: '\n'.join(
        f'{g(n)}. {a} {g(n + len(w) // 2)}. {b}' for n, a, b in rows(w)),
}

# With only a space, a dash or a line break after it, a label made of list words is the head of the run.
LABELS = ('passphrase: ', 'Passphrase:\n', 'GPG_PASSPHRASE=', 'pass phrase = ', 'Pass-phrase: ',
          'Seed phrase\n', 'seed phrase - ', 'Secret phrase\n', 'pass phrase ', 'SEED PHRASE\n')
LABEL_KEYS = ('se\u200bed', 'mne&#109;onic', 'kurtarma\u00ad_kelimeleri', 'recovery\\_phrase',
              'passphrase', 'gpg_passphrase', 'Pass Phrase')

KNOWN_PHRASES = (
    'Cüzdan kurtarma kelimeleri: ' + ' '.join(PHRASE_12),
    'seed phrase: ' + ' '.join(PHRASE_12),
    'mnemonic = "' + ' '.join(PHRASE_12) + '"',
    ' '.join(PHRASE_12),
    ' '.join(PHRASE_12).upper(),
    ' '.join(PHRASE_24),
    ' '.join(ELECTRUM_12),
    lines(PHRASE_12),
    lines(ELECTRUM_12),
    '\n'.join('- ' + word for word in PHRASE_12),
    ', '.join(PHRASE_12),
    'MNEMONIC=' + '_'.join(PHRASE_12),
    # List words right next to the phrase do not hide it.
    'main ' + ' '.join(PHRASE_12) + ' keep safe',
    'open high ' + ' '.join(ELECTRUM_12),
    ' '.join(PHRASE_24) + '. Never share this, keep it safe.',
    ' '.join(PHRASE_12) + '\nAlso write this copy',
    ' '.join(PHRASE_12) + '\n\n' + ' '.join(ELECTRUM_12),
    ' '.join(PHRASE_12).replace('thank year', 'thank\u200b year', 1).replace('worth', 'wo\u200brth'),
    # A phone keyboard capitalizes the first word of every sentence and line.
    ' '.join(PHRASE_12).capitalize(),
    '\n'.join(word.title() for word in PHRASE_12),
    '\n'.join(f'{n}. {word.title()}' for n, word in enumerate(PHRASE_12, 1)),
    'Kurtarma kelimeleri:\n' + ' '.join(PHRASE_12).capitalize(),
    ' '.join(PHRASE_12).title(),
    'Legal winner thank year wave sausage. Worth useful legal winner thank yellow.',
    # A Markdown table, a web page with no-break spaces, a JSON array, other numbers and separators.
    '\n'.join(f'| {n} | {word} |' for n, word in enumerate(PHRASE_12, 1)),
    '\u00a0'.join(PHRASE_12),
    '\u3000'.join(PHRASE_12),
    '\r'.join(PHRASE_12),
    '[' + ', '.join(f'"{word}"' for word in PHRASE_12) + ']',
    '{"mnemonic": [' + ', '.join(f'"{word}"' for word in PHRASE_12) + ']}',
    ' '.join(f'({n}) {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'- {n}. {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'{n} - {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'#{n} {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'{n:03d} {word}' for n, word in enumerate(PHRASE_12, 1)),
    '; '.join(PHRASE_12),
    ' | '.join(PHRASE_12),
    ' / '.join(PHRASE_12),
    # An Obsidian callout or a blockquote starts every line with `>`.
    '> [!warning] Cüzdan kurtarma kelimeleri\n> ' + ' '.join(PHRASE_12[:6]) + '\n> ' + ' '.join(PHRASE_12[6:]),
    '\n'.join(f'> {n}. {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join('> > ' + word for word in PHRASE_12),
    '\n'.join('>' + word for word in PHRASE_12),
    '\r\n'.join('> - ' + word for word in PHRASE_12),
    # A number with a colon (a YAML map), and typographic dashes and bullets.
    'kelimeler:\n' + '\n'.join(f'  {n}: {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'{n} – {word}' for n, word in enumerate(PHRASE_12, 1)),
    '\n'.join(f'{n} — {word}' for n, word in enumerate(PHRASE_12, 1)),
    ' · '.join(PHRASE_12),
    '\n'.join('◦ ' + word for word in PHRASE_12),
    '\n'.join('▪ ' + word for word in PHRASE_12),
    # A numbered JSON map, as front matter stores one, compact and indented.
    json.dumps(numbered(PHRASE_12)),
    json.dumps(numbered(PHRASE_12), indent=4),
)
KNOWN_FACTS = (
    {'kurtarma_kelimeleri': PHRASE_12},
    {'seed': [word.title() for word in PHRASE_12]},
    {'yedek': [{'kelimeler': PHRASE_12}]},
    {'yedek': [PHRASE_12[:6], PHRASE_12[6:]]},
    {'kelimeler': [f'{n}. {word}' for n, word in enumerate(PHRASE_12, 1)]},
    {'kelimeler': numbered(PHRASE_12)},
    {'kurtarma_kelimeleri': numbered(PHRASE_12)},
    {'kurtarma': [{'no': n, 'kelime': word} for n, word in enumerate(PHRASE_12, 1)]},
    {'kurtarma': [{'no': str(n), 'kelime': word} for n, word in enumerate(PHRASE_12, 1)]},
    {f'kelime_{n}': word for n, word in enumerate(PHRASE_12, 1)},
    {'ilk': PHRASE_12[:6], 'son': PHRASE_12[6:]},
    # A masked element before the words must not stop the words from being read.
    {'cuzdan': ['Şifre: ' + VALUE, *PHRASE_12]},
    {'cuzdan': {'sifre': VALUE, **numbered(PHRASE_12)}},
)

# Ordinary lists whose every word happens to be on the BIP39 list.
TAGS = ['music', 'video', 'travel', 'health', 'family', 'work', 'home', 'food', 'sport',
        'news', 'game', 'movie']
GROCERY = ['milk', 'bread', 'cheese', 'egg', 'apple', 'butter', 'sugar', 'salt', 'rice',
           'fish', 'chicken', 'onion']
ENUM_FACTS = {'status': 'open', 'priority': 'high', 'area': 'health', 'type': 'task',
              'owner': 'team', 'step': 'review', 'size': 'small', 'risk': 'high',
              'feel': 'happy', 'season': 'winter', 'device': 'phone', 'place': 'office'}
# Everyday words that are on the BIP39 list, the stuff of tag and enum lists.
TAG_VOCABULARY = """angry animal apple art aunt autumn baby banana beach bike biology bird book
bread brother budget bus busy butter cable calm camera car cat charge cheese chicken child city
close cloud code coffee country cousin dance desert design dinner doctor dog door draft dream egg
energy family father fish fitness flight focus food forest friend game garden gift habit happy
health high history holiday home horse hospital hotel idea idle island juice kitchen language
laptop large later learn lemon lesson light love lunch math milk morning mother mountain movie
music nature news note nurse ocean office onion open orange paper party pencil phone photo pizza
potato print project rain rent report review rice ride river room run sad salad salt school
science screen sister skill sleep small snow solar sport spring student sugar summer sunny swim
task taxi team ticket tired today tomato train travel trip uncle video walk water weather wedding
window winter work""".split()
# The share of ordinary lists of n list words that is still masked, as stated in
# docs/v3/PREFERENCES.md: a window of 12 words passes the BIP39 check once in 16, longer ones once
# in 32 to 256, an Electrum window about once in 215.
STATED_SHARE = {12: 0.07, 16: 0.35, 20: 0.57, 24: 0.76, 40: 0.97}

ORDINARY_TEXT = (
    *(text for words in (TAGS, GROCERY, list(ENUM_FACTS.values()))
      for text in (' '.join(words), ', '.join(words), '\n'.join('- ' + w for w in words),
                   'Etiketler: ' + ', '.join(words))),
    # Eleven wordlist words, one short of a phrase, in any case or layout.
    ' '.join(PHRASE_12[:11]),
    ' '.join(word.title() for word in PHRASE_12[:11]),
    '\n'.join(f'| {n} | {word} |' for n, word in enumerate(PHRASE_12[:11], 1)),
    # English prose: function words such as "the", "to" and "we" are not BIP39 words.
    'We need to review the budget and plan the next release with the whole team after lunch today.',
    'The Legal Winner Of The Year Was Thanked With A Wave And A Sausage.',
    'Kasım ayında yeni cüzdan uygulamasını deneyip kurtarma ifadesini kağıda yazmayı planlıyorum.',
    # Mixed case and glued words are not phrase words.
    'LEgal WInner THank YEar WAve SAusage WOrth USeful LEgal WInner THank YEllow',
    'use_mnemonic = True',
    'random seed = 42',
)
# Lists keep the order their author gave them, so the wallet check can tell them apart.
ORDINARY_FACTS = (
    {'tags': TAGS},
    {'alisveris': GROCERY},
    {'renkler': ['blue', 'green', 'yellow', 'orange', 'black', 'pink'],
     'malzeme': ['milk', 'bread', 'cheese', 'egg', 'apple', 'butter']},
    # Fewer than twelve one-word entries next to a list: the run is still checked.
    {'tags': TAGS[:8], 'status': 'open', 'area': 'health', 'size': 'small'},
    {'tags': TAGS, 'status': 'open', 'area': 'health', 'size': 'small'},
    # Special keywords are not a phrase label.
    {'özel_anahtar_kelimeler': TAGS},
    {'etiketler': PHRASE_12[:11], 'renkler': ['red', 'blue', 'green'], 'sayilar': [1, 2, 3]},
    {'etiketler': PHRASE_12[:11], 'durum': ['none', 'expired']},
    {'harita': numbered(PHRASE_12[:11])},
    {'kayitlar': [{'no': n, 'kelime': word} for n, word in enumerate(PHRASE_12[:11], 1)]},
)
# Twelve one-word entries or more of a map or of records have no order of their own: masked whole.
ENTRY_FACTS = (
    ENUM_FACTS,
    {f'bayrak_{n}': value for n, value in enumerate(['true', 'false', 'true', 'true', 'false',
                                                     'false', 'true', 'false', 'true', 'true',
                                                     'false', 'true'], 1)},
    {'aylar': [{'durum': 'open', 'oncelik': 'high', 'alan': 'health'},
               {'durum': 'open', 'oncelik': 'high', 'alan': 'family'},
               {'durum': 'open', 'oncelik': 'small', 'alan': 'travel'},
               {'durum': 'open', 'oncelik': 'high', 'alan': 'work'}]},
)


class PhraseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.store = types.SimpleNamespace(state_dir=self.state)

    def field(self, facts):
        return secret_field({'text': 'Not.', 'metadata': {'facts': facts}}, self.state, '')

    def create(self, name, text, **options):
        """(result, stored text) of a new note."""
        result = self.engine.note_create(f'notes/{name}.md', text, **options)
        return result, (self.vault / result['source']).read_text(encoding='utf-8')

    def words_of(self, text):
        """The words a reader sees in text, with how often."""
        shown = html.unescape(text.replace('\\', ''))
        shown = ''.join(c for c in shown if c != '\u034f' and unicodedata.category(c) != 'Cf')
        return Counter(re.findall('[a-z]+', shown.lower()))

    def visible(self, text, words, frame=''):
        """Phrase words left in text, beyond those of the frame around the phrase."""
        return sorted((self.words_of(text) - self.words_of(frame)).keys() & set(words))

    def assert_text_masked(self, make, seeds, change=lambda words: words):
        for size in (12, 24):
            missed = []
            for seed in seeds:
                words = change(phrase(size, seed))
                text = make(words)
                if (self.visible(redact(text, self.state)[0], words, make([]))
                        or secret_field({'text': text}, self.state, '') != 'text'):
                    missed.append(seed)
            self.assertEqual(missed, [], size)

    def assert_facts_refused(self, make, seeds):
        for size in (12, 24):
            self.assertEqual([seed for seed in seeds if self.field(make(phrase(size, seed))) is None], [], size)
            for seed in (0, 1):
                with self.assertRaises(ValueError):
                    _safe(self.store, {'facts': make(phrase(size, seed))})


class RecoveryPhraseTest(PhraseCase):
    def test_a_phrase_in_text_is_masked_in_every_layout(self):
        for shapes in (TEXT, CARD_TEXT, HIDDEN_TEXT):
            for name, make in shapes.items():
                with self.subTest(shape=name):
                    self.assert_text_masked(make, SEEDS)
        for glyph, number in GLYPHS.items():
            for name, make in GLYPH_TEXT.items():
                with self.subTest(glyph=glyph, shape=name):
                    self.assert_text_masked(lambda words: make(words, number), REQUEST_SEEDS)
        # A window that reaches into the sentence after the phrase can pass the check by chance; the
        # sentence stays whole in about two cases out of three.
        kept = sum(redact(' '.join(phrase(12, seed)) + '. Keep this paper copy safe',
                          self.state)[0] == '[REDACTED]. Keep this paper copy safe'
                   for seed in SEEDS)
        self.assertGreater(kept, len(SEEDS) * 0.5)

    def test_a_phrase_in_a_request_is_refused_in_every_layout(self):
        for name, make in FACTS.items():
            with self.subTest(shape=name):
                self.assert_facts_refused(make, REQUEST_SEEDS)
        for name, make in CARD_FACTS.items():
            with self.subTest(shape=name):
                self.assert_facts_refused(make, WHOLE_SEEDS)
        for glyph, number in GLYPHS.items():
            for name, make in GLYPH_FACTS.items():
                with self.subTest(glyph=glyph, shape=name):
                    self.assert_facts_refused(lambda words: make(words, number), WHOLE_SEEDS)

    def test_a_stored_note_does_not_keep_the_phrase(self):
        save(self.vault, {'secret_filter': True})
        for n, (name, make) in enumerate(FACTS.items()):
            for seed in (0, 7, 11):
                with self.subTest(shape=name, seed=seed):
                    words = phrase(12, seed)
                    result, stored = self.create(f'r{n}-{seed}', 'Not.\n', metadata={'facts': make(words)})
                    self.assertGreaterEqual(result['redacted'], 1)
                    self.assertLessEqual(sum(f'"{word}"' in stored or f' {word}' in stored
                                             for word in words[1:-1]), 2, stored)
        # The ordinary values around it stay.
        _, stored = self.create('etiket', 'Not.\n', metadata={
            'facts': FACTS['tags before the list'](phrase(12, 7))})
        self.assertIn('travel', stored)
        for seed in (0, 1, 7):
            with self.subTest(card=seed):
                words = phrase(24, seed)
                _, stored = self.create(f'kart-{seed}', card(words) + '\n')
                self.assertEqual(self.visible(stored, words), [], stored)
                words = phrase(12, seed)
                result, stored = self.create(f'harita-{seed}', 'Not.\n', metadata={
                    'facts': {'tags': ['music', 'video'], 'words': sorted_keys(numbered(words))}})
                self.assertGreaterEqual(result['redacted'], 1)
                self.assertFalse(any(f'"{word}"' in stored or f' {word}\n' in stored for word in words), stored)

    def test_a_label_masks_a_list_that_fails_the_check(self):
        for label in LABELS:
            with self.subTest(label=label):
                self.assert_text_masked(lambda words: label + ' '.join(words), SEEDS, broken)
        for key in LABEL_KEYS:
            for size in (12, 24):
                with self.subTest(key=key, size=size):
                    self.assertEqual([seed for seed in WHOLE_SEEDS if secret_field(
                        {'facts': {key: broken(phrase(size, seed))}}, self.state, '') is None], [])
        for text in ('Seed phrase: ' + ' '.join(TAGS), 'Kurtarma kelimeleri:\n' + lines(TAGS),
                     '> [!warning] Cüzdan kurtarma kelimeleri\n> ' + ' '.join(GROCERY),
                     'mnemonic: abstract absurd ' + ' '.join(PHRASE_12[:-1])):
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                for word in ('movie', 'onion', 'absurd', 'sausage'):
                    self.assertNotIn(word, filtered)
        for facts in ({'seed': TAGS}, {'kurtarma_kelimeleri': numbered(TAGS)},
                      {'mnemonic': [{'no': n, 'kelime': w} for n, w in enumerate(GROCERY, 1)]}):
            with self.subTest(facts=facts):
                self.assertTrue(self.field(facts))

    def test_known_phrases_are_masked_whole(self):
        save(self.vault, {'secret_filter': True})
        for n, text in enumerate(KNOWN_PHRASES):
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                _, stored = self.create(f'cuzdan-{n}', text + '\n')
                self.assertIn('[REDACTED]', stored)
                for word in ('sausage', 'useful', 'yellow', 'abandon', 'universe', 'identify'):
                    self.assertNotIn(word, filtered.lower())
                    self.assertNotIn(word, stored.lower())
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
        self.assertEqual(redact('Yedek: ' + ' '.join(PHRASE_12) + '. Kasada saklı.', self.state),
                         ('Yedek: [REDACTED]. Kasada saklı.', 1))

    def test_a_request_that_holds_a_phrase_is_masked_or_refused(self):
        save(self.vault, {'secret_filter': True})
        for n, facts in enumerate(KNOWN_FACTS):
            with self.subTest(facts=facts):
                found = self.field(facts)
                self.assertIsNotNone(found)
                self.assertTrue(found.startswith('metadata.facts'), found)
                with self.assertRaises(ValueError):
                    _safe(self.store, {'facts': facts})
                result, stored = self.create(f'liste-{n}', 'Cüzdan yedeği.\n', metadata={'facts': facts})
                for word in ('sausage', 'useful', 'yellow', VALUE.lower()):
                    self.assertNotIn(word, stored.lower())
                self.assertIn('[REDACTED]', stored)
                self.assertGreaterEqual(result['redacted'], 1)
        for n, facts in enumerate(ENTRY_FACTS):
            with self.subTest(facts=facts):
                self.assertIsNotNone(self.field(facts))
                result, _ = self.create(f'girdi-{n}', 'Not.\n', metadata={'facts': facts})
                self.assertGreaterEqual(result['redacted'], 1)
        self.engine.secret_policy = 'refuse'
        for n, facts in enumerate(KNOWN_FACTS):
            with self.subTest(refused=facts):
                with self.assertRaises(OutsideSecretRefused):
                    self.create(f'ret-{n}', 'Cüzdan yedeği.\n', metadata={'facts': facts})
                self.assertFalse((self.vault / f'notes/ret-{n}.md').exists())

    def test_the_answer_names_the_field_and_never_a_word_of_the_phrase(self):
        self.assertEqual(secret_field(list(PHRASE_12), self.state, '--tag'), '--tag')
        self.assertEqual(secret_field(tuple(PHRASE_12), self.state, 'stdin'), 'stdin')
        self.assertEqual(self.field({'kelimeler': numbered(PHRASE_12)}), 'metadata.facts.kelimeler')
        found = secret_field({'source': 'notes/x.md', 'text': 'Kurtarma: ' + ' '.join(PHRASE_12[:6]),
                              'metadata': {'title': ' '.join(PHRASE_12[6:])}}, self.state, '')
        self.assertTrue(found)
        self.assertNotIn('sausage', found)
        self.assertTrue(secret_field({f'kelime_{n}': w for n, w in enumerate(PHRASE_12, 1)}, self.state, ''))

    def test_only_the_phrase_is_masked_and_the_rest_keeps_its_order(self):
        save(self.vault, {'secret_filter': True})
        facts = {'proje': 'Cüzdan yedeği', 'tarih': '2026-12-10', 'kelimeler': numbered(PHRASE_12)}
        result, stored = self.create('kismi', 'Yedek.\n', metadata={'facts': facts})
        self.assertEqual(result['redacted'], 1)
        self.assertIn('Cüzdan yedeği', stored)
        self.assertIn('2026-12-10', stored)
        self.assertNotIn('sausage', stored)
        self.assertEqual(stored.count('[REDACTED]'), 12)

        head = 'Mart ayinda kagida yazip kasaya koydugum kelimeler: '
        facts = {'not': [head + ' '.join(PHRASE_12[:6])] + PHRASE_12[6:9]
                 + [' '.join(PHRASE_12[9:]) + '. Kasanin anahtari annemde.'], 'tarih': '2026-12-11'}
        result, stored = self.create('kasa', 'Yedek.\n', metadata={'facts': facts})
        self.assertEqual(result['redacted'], 1)
        self.assertIn('Mart ayinda kagida yazip kasaya', stored)
        self.assertIn('Kasanin anahtari annemde.', stored)
        self.assertIn('2026-12-11', stored)
        for word in PHRASE_12:
            self.assertNotIn(word, stored)

        for seed in range(20):
            for make in (card, table, sorted_lines):
                text = 'Yedek kart.\n' + make(phrase(24, seed)) + '\nSon satir.'
                result = redact(text, self.state)[0]
                at = 0
                for piece in result.split('[REDACTED]'):
                    found = text.find(piece, at)
                    self.assertGreaterEqual(found, 0, (seed, result))
                    at = found + len(piece)
                self.assertTrue(result.startswith('Yedek kart.'))
                self.assertTrue(result.endswith('Son satir.'))

    def test_ordinary_lists_and_prose_stay(self):
        save(self.vault, {'secret_filter': True})
        for text in ORDINARY_TEXT:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
        for n, facts in enumerate(ORDINARY_FACTS):
            with self.subTest(facts=facts):
                self.assertIsNone(self.field(facts))
                _safe(self.store, {'facts': facts})
                result, stored = self.create(f'liste-{n}', 'Not.\n', metadata={'facts': facts})
                self.assertEqual(result['redacted'], 0)
                self.assertNotIn('[REDACTED]', stored)
        # Short values under a secret-like key are not one long value when read together.
        facts = {'token': ['none', 'expired'], 'parola': ['güçlü', 'uzun'], 'secret': ['yok', 'var']}
        self.assertIsNone(self.field(facts))
        self.assertEqual(self.create('kisa', 'Not.\n', metadata={'facts': facts})[0]['redacted'], 0)

    def test_ordinary_tag_lists_are_masked_at_the_stated_rate(self):
        def masked(text):
            return redact(text, self.state)[1] > 0

        for size, stated in STATED_SHARE.items():
            with self.subTest(size=size):
                rng = random.Random(105 + size)
                lists = [rng.sample(TAG_VOCABULARY, size) for _ in range(300)]
                in_a_row = [masked(' '.join(tags)) for tags in lists]
                self.assertLess(abs(sum(in_a_row) / len(lists) - stated), 0.08)
                self.assertEqual([masked(', '.join(tags)) for tags in lists], in_a_row)
                self.assertEqual([self.field({'tags': tags}) is not None for tags in lists[:60]], in_a_row[:60])

    def test_what_stands_around_an_ordinary_list_does_not_mask_it_more_often(self):
        rng = random.Random(7105)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        lists = [rng.sample(vocabulary, 12) for _ in range(150)]
        plain = [redact(' '.join(words), self.state)[1] > 0 for words in lists]
        self.assertLess(sum(plain), len(lists) * 0.15)
        # Special keywords are no phrase label, and a mark glued to a word makes it another word.
        for label in ('Özel anahtar kelimeler: ', 'Gizli anahtar kelimeler: ',
                      'Anahtar kelimeler: ', 'API anahtarı ile aranan kelimeler: '):
            with self.subTest(label=label):
                self.assertEqual([redact(label + ' '.join(words), self.state)[1] > 0 for words in lists], plain)
        marked = sum(redact(' '.join(words[:5] + [words[5] + '¹'] + words[6:]), self.state)[1] > 0
                     for words in lists)
        self.assertLessEqual(marked, sum(plain))
        # Hidden characters, or a number before or after the list but not between its words.
        for name, make in (
            ('hidden', lambda words: {'tags': [w[:2] + '\u200b' + w[2:] for w in words]}),
            ('framed', lambda words: {'year': 2024, 'tags': words, 'count': 3}),
        ):
            with self.subTest(facts=name):
                self.assertEqual([self.field(make(words)) is not None for words in lists[:60]], plain[:60])

    def test_a_numbered_or_keyed_list_is_masked_whole(self):
        # The price of reading no numbers: an ordinary list in such a layout is masked as well.
        rng = random.Random(1051)
        vocabulary = [w for w in WORDS if len(w) <= 6]
        for size in (12, 24):
            for words in [rng.sample(vocabulary, size) for _ in range(20)]:
                with self.subTest(words=words):
                    for make in (card, sorted_lines, lines):
                        self.assertTrue(redact(make(words), self.state)[1])
                    self.assertIsNotNone(self.field({f'k{i}': w for i, w in enumerate(words)}))
                    # A number between two halves of the list is a list number.
                    self.assertIsNotNone(self.field({
                        'tags': words[:size // 2], 'count': 3, 'labels': words[size // 2:]}))

    def test_the_word_list_and_the_digit_class(self):
        self.assertEqual(len(WORDS), 2048)
        self.assertEqual(hashlib.sha256(('\n'.join(WORDS) + '\n').encode()).hexdigest(),
                         '2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda')
        digit = re.compile(_PHRASE_DIGIT)
        enclosed = set(range(0x2460, 0x249c)) | set(range(0x24ea, 0x2500)) | set(
            range(0x2776, 0x2794)) | set(range(0x3251, 0x3260)) | set(range(0x32b1, 0x32c0))
        self.assertEqual([hex(code) for code in range(0x110000)
                          if bool(digit.fullmatch(chr(code)))
                          != (chr(code).isdigit() or code in enclosed)], [])

    def test_a_deeply_nested_request_is_read_once(self):
        # Every level used to join and read all the strings below it again.
        nested = ['x' * 20000, 'y' * 20000]
        for _ in range(300):
            nested = [nested]
        self.assertIsNone(self.field({'k': nested}))
        self.assertEqual(self.engine._protect_metadata({'facts': {'k': nested}})[1], 0)

    def test_the_cli_refuses_outside_the_vault_and_masks_inside(self):
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        args = ['--vault', self.vault, '--state', self.state, '--json', 'note-create']

        def create(run, name, cwd, payload):
            done = run(ROOT / 'scripts/beyin_v3.py', args, cwd, env, dict(payload, source=f'notes/{name}.md'))
            path = self.vault / 'notes' / f'{name}.md'
            return done, path.read_text(encoding='utf-8') if path.exists() else None

        callout = next(text for text in KNOWN_PHRASES if text.startswith('> [!warning]'))
        payloads = [{'text': callout}]
        payloads += [{'text': 'Cüzdan yedeği.', 'metadata': {'facts': facts}} for facts in KNOWN_FACTS]
        split = {'text': 'Kurtarma: ' + ' '.join(PHRASE_12[:6]), 'metadata': {'title': ' '.join(PHRASE_12[6:])}}
        for n, payload in enumerate([*payloads, split]):
            with self.subTest(where='outside, filter off', payload=payload):
                done, stored = create(run_here if n else run_python, f'dis-{n}', outside, payload)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIsNone(stored)
        done, stored = create(run_here, 'etiket', outside, {
            'text': 'Etiketler.', 'metadata': {'facts': {'tags': TAGS}}})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('movie', stored)
        save(self.vault, {'secret_filter': True})
        for n, payload in enumerate(payloads):
            with self.subTest(where='inside, filter on', payload=payload):
                done, stored = create(run_here if n else run_python, f'ic-{n}', self.vault, payload)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('sausage', stored)
                self.assertNotIn(VALUE, stored)
                self.assertIn('[REDACTED]', stored)


def base_ranges(text):
    """Character ranges a rule without any check masks: every stretch of twelve list words or more in a
    candidate run, whole."""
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


def leaves_of(value, path=()):
    """(path, string) for every string value in document order."""
    if isinstance(value, str):
        if value.strip() and not value.strip().isdecimal():
            yield path, value
    elif isinstance(value, dict):
        for name, child in value.items():
            yield from leaves_of(child, (*path, name))
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from leaves_of(child, (*path, index))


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
PLACED = {
    'its own list': lambda p: {'kelimeler': p},
    'two halves': lambda p: {'first': p[:len(p) // 2], 'second': p[len(p) // 2:]},
    'one key per word': lambda p: {f'w{n}': w for n, w in enumerate(p, 1)},
    'a numbered map': lambda p: {'kelimeler': numbered(p)},
    'rows of four': lambda p: {f'row{n}': p[i:i + 4] for n, i in enumerate(range(0, len(p), 4), 1)},
    'one string': lambda p: {'not': ' '.join(p)},
}
TAG_WORDS = ['music', 'video', 'travel', 'home', 'open', 'health', 'small', 'task', 'team',
             'phone', 'family', 'work', 'food', 'sport', 'news', 'game']
ENUM_KEYS = ['status', 'area', 'size', 'type', 'owner', 'place', 'device', 'season', 'level',
             'mood', 'stage', 'tone']
ENUM_VALUES = ['open', 'health', 'small', 'task', 'team', 'office', 'phone', 'winter', 'high',
               'happy', 'review', 'calm']
SIBLINGS = (0, 1, 3, 4, 6, 8, 11, 12)  # none, parts as large as a row or a half, a whole phrase

NUMBER_BEFORE = ('{n}. ', '{n}) ', '({n}) ', '#{n} ', '{n}: ', '[{n}] ', '{n} - ', '{n}.')
NUMBER_AFTER = (' ({n})', ' {n}', ' [{n}]', ' #{n}', ' -{n}', ' {n}.', ' {n},')
COLUMN_GAPS = ('    ', '\t', ' | ', '  ')
KEY_PREFIXES = ('', 'word', 'kelime_', 'w', '#', 'no.')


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

    def laid_out(chosen, flag):
        cells = list(items(chosen, flag))
        if layout == 'one line':
            return [[part for cell in cells for part in cell + [' ']]]
        if layout == 'one per line':
            return cells
        half = (len(cells) + 1) // 2
        return [cells[i] + ([gap] + cells[i + half] if i + half < len(cells) else [])
                for i in range(half)]

    body = laid_out(words, True)
    extra = rng.randrange(13)
    if extra:
        group = laid_out([rng.choice(TAG_WORDS) for _ in range(extra)], False)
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
    """The facts of a request with a numbered or keyed phrase under 'words'."""
    prefix = rng.choice(KEY_PREFIXES)
    pad, as_strings = rng.random() < 0.5, rng.random() < 0.5
    shape = rng.choice(('value', 'record', 'records', 'numbered rows', 'rows',
                        'number field', 'number key above a row', 'numbers between'))
    # The number as an int or as a string, the row as one string or a list, the number field before
    # or after the row.
    as_int, row_string, number_first = (rng.random() < 0.5 for _ in range(3))

    def label(text):
        return int(text) if as_int else text

    def keyed(chosen):
        labels, order = numbers(len(chosen), pad, as_strings)
        half = (len(chosen) + 1) // 2
        pairs = [chosen[i:i + 1] + chosen[i + half:i + half + 1] for i in range(half)]
        if shape == 'numbers between':
            # A flat array, each word after its number, read row by row as on the card.
            return [part for i in range(half) for k in (i, i + half) if k < len(chosen)
                    for part in (label(labels[k]), chosen[k])]
        if shape in ('number field', 'number key above a row'):
            labels, order = numbers(half, pad, as_strings)
            cells = [' '.join(row) if row_string else row for row in pairs]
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
                return pairs
            labels, order = numbers(half, pad, as_strings)
            return {prefix + labels[i]: pairs[i] for i in order}
        return {prefix + labels[i]: chosen[i] for i in order}

    facts = {'words': keyed(words)}
    extra = rng.randrange(13)
    if extra:
        group = keyed([rng.choice(TAG_WORDS) for _ in range(extra)])
        facts = ({'tags': group, **facts} if rng.random() < 0.5 else {**facts, 'tags': group})
    return facts


class RecallFloorTest(PhraseCase):
    """Whatever a rule without any check masks of a real phrase is masked by the product too."""

    def uncovered(self, value, paths):
        """None when the check-free rule does not mask the phrase words at `paths`, else True when the
        product leaves one of them visible."""
        leaves = list(leaves_of(value))
        offsets, offset = {}, 0
        for path, text in leaves:
            offsets[path] = (offset, offset + len(text))
            offset += len(text) + 1
        old = list(base_ranges('\n'.join(text for _, text in leaves)))
        flagged = [path for path, _ in leaves if path in paths and covers(old, *offsets[path])]
        if not flagged:
            return None
        found = {}
        for run in recovery_phrase_spans(value):
            for path, low, high in run:
                found.setdefault(path, []).append((low, high))
        if len(leaves) == 1:  # a single string is read on its own
            found = {path: [match.span() for match in _RECOVERY_PHRASE.finditer(text)] for path, text in leaves}
        return not all(covers(found.get(path, []), 0, offsets[path][1] - offsets[path][0]) for path in flagged)

    def test_every_offset_in_a_longer_run_of_text(self):
        rng = random.Random(2105)
        totals = (*range(12, 27), 32, 36, 40)
        checked, missed = 0, []
        for total in totals:
            for name, words in phrases(rng):
                for offset in range(total - len(words) + 1):
                    before = [rng.choice(WORDS) for _ in range(offset)]
                    after = [rng.choice(WORDS) for _ in range(total - len(words) - offset)]
                    for layout, make in LAYOUTS.items():
                        text = make(before, words, after)
                        # Every word is one token: the phrase is tokens offset to offset + len(words).
                        tokens = list(_PHRASE_TOKEN.finditer(text))
                        self.assertEqual(len(tokens), total)
                        start, end = tokens[offset].start(), tokens[offset + len(words) - 1].end()
                        if not covers(list(base_ranges(text)), start, end):
                            continue
                        checked += 1
                        if not covers([match.span() for match in _RECOVERY_PHRASE.finditer(text)], start, end):
                            missed.append((name, layout, offset, total, text))
        expected = sum(max(0, total - size + 1) for total in totals for size in (12, 15, 18, 21, 24, 12, 13))
        self.assertEqual(checked, expected * len(LAYOUTS))
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')

    def test_every_number_of_values_around_it_in_a_request(self):
        rng = random.Random(2106)
        checked, missed = 0, []
        for tags in SIBLINGS:
            for enums in SIBLINGS:
                for name, words in phrases(rng):
                    for shape, place in PLACED.items():
                        value = {'tags': TAG_WORDS[:tags], **place(words),
                                 **dict(zip(ENUM_KEYS[:enums], ENUM_VALUES[:enums]))}
                        uncovered = self.uncovered(value, {path for path, _ in leaves_of(place(words))})
                        checked += uncovered is not None
                        if uncovered:
                            missed.append((name, shape, tags, enums))
                        elif checked % 9 == 0 and self.field(value) is None:
                            missed.append((name, shape, tags, enums, 'secret_field'))
        self.assertEqual(checked, len(SIBLINGS) ** 2 * 7 * len(PLACED))
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')

    def test_numbered_text(self):
        rng = random.Random(1055)
        checked, whole, missed = 0, 0, []
        for _ in range(250):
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
        self.assertGreater(whole, 750)
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')

    def test_a_numbered_or_keyed_request(self):
        rng = random.Random(1056)
        checked, missed = 0, []
        for _ in range(250):
            for name, words in phrases(rng):
                facts = request_case(rng, words)
                uncovered = self.uncovered(facts, {path for path, _ in leaves_of(facts) if path[0] == 'words'})
                checked += uncovered is not None
                if uncovered:
                    missed.append((name, facts))
                elif checked % 25 == 0 and self.field(facts) is None:
                    missed.append((name, facts, 'secret_field'))
        self.assertGreater(checked, 1500)
        self.assertEqual(missed[:3], [], f'{len(missed)} of {checked} missed')


if __name__ == '__main__':
    unittest.main()
