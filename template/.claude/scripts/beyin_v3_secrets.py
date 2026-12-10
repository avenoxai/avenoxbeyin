"""Opt-in local secret redaction for user-authored V3 write commands.

Known patterns and safe custom literals are scanned in raw and Cf-normalized
text (including code blocks), redacting the union of original spans. This is not
exhaustive for combined boundary/interior obfuscations: normalization can remove
a boundary while the raw pattern sees only part of an interrupted token.
Arbitrary base64 is not decoded: a zero-width character must not hide a secret,
and stripping format characters must not turn a short or placeholder literal
into a pattern that redacts ordinary text. The existing Basic auth check stays.
"""
from __future__ import annotations

from pathlib import Path
import base64
import binascii
import bisect
import hashlib
import hmac
import json
import re
import unicodedata

from beyin_v3_secret_health import OutsideSecretRefused, health, record, refusal


# Match whole assignment names, including ASCII environment prefixes such as
# TYPESAFE_ or DB_. Keep the outer boundary and require the secret name at the
# end: API_KEY_COUNT and tokenizer settings are not credential assignments.
# Hugging Face special token attributes are model vocabulary, not credentials:
# tokenizer.pad_token = tokenizer.eos_token must not mask a note or block Jev.
# Only the exact attribute names are skipped; SPLUNK_TOKEN still masks.
# SECRET_KEY, AWS_SECRET_ACCESS_KEY and PRIVATE_KEY are among the most common
# .env credentials; PUBLIC_KEY and *_KEY_PATH names stay unmasked. clientSecret,
# ENCRYPTION_KEY and the Turkish parola/şifre follow the same value rules. Azure
# connection strings hold AccountKey= and SharedAccessKey=; SharedAccessKeyName,
# which names the policy, stays text.
# A Turkish label carries the possessive of the vowel-final stem: şifrem, şifren,
# şifresi, şifremiz, şifreniz and the same for parola, also written without the
# Turkish letters. A plural (şifreler:) introduces a list, not one value, and the
# act or the policy (şifreleme, parolasız) stays text.
_TURKISH_NAME = r"(?:parola|şifre|sifre)(?:s[ıi]|m[ıi]z|n[ıi]z|m|n)?"
# A camelCase prefix needs no underscore: an upper-case letter marks the seam
# (authToken, dbPassword, stripeSecretKey). The check is case-sensitive, so
# tokenizer, maxTokens and passwordHash stay text, as do glued upper-case names
# such as MYSECRET.
_SECRET_NAME = (r"(?!(?:pad|eos|bos|unk|sep|cls|mask)_?token(?a:(?![a-z0-9_])))"
                r"(?:(?a:[a-z_][a-z0-9_]*_|_)|(?-i:[a-z][a-zA-Z0-9]*(?=[A-Z])))?"
                r"(?:api[_ -]?key|access[_ -]?token|token|secret(?:[_ -]?access)?[_ -]?key"
                r"|private[_ -]?key|(?:client|encryption|signing|master)[_ -]?(?:key|secret)"
                r"|(?:account|shared[_ -]?access)[_ -]?key"
                r"|mnemonic(?:[_ -]?phrase)?|(?:seed|recovery)[_ -]?phrase"
                r"|secret|password|passwd|" + _TURKISH_NAME + ")")
# The name boundary is ASCII like the prefix. Unicode IGNORECASE lets [a-z] match
# the Turkish İ and ı, which hid the whole value of KİŞİSEL_API_KEY=... while
# MÜŞTERI_API_KEY=... was masked.
_NAME_START = r"(?a:(?<![a-z0-9_]))"
# A value is masked whole or not at all: a mask that reports success but leaves
# the tail of the value in the note is the worst outcome. _backtick_value builds
# one branch per opening run of backticks.
# A span holding only an upper-case snake_case name documents a variable
# ("API key: `OPENAI_API_KEY` okunur"), so it stays text; the check is
# case-sensitive under the pattern's (?i).
_LINE_END = r"(?=[ \t]*(?:\r?\n|\Z))"
# What may follow a closing backtick run and stay outside the mask: up to three
# punctuation marks before a space or the end ("`value`.", "`value`, sonra").
# Typographic marks count too: macOS replaces quotes and dots as the user types
# ("“`NAME=value`” dedi", "`NAME=value`… sonra").
_AFTER_VALUE = (r"""[.,;:!?)\]}'"*_~|\u2019\u201d\u00bb\u203a\u2026\u2014\u2013]{0,3}"""
                r"""(?:\s|\Z)""")
# A Turkish suffix after inline code ("`NAME=value`'yi ayarla", "`...`’nin",
# "`...`'lerindekilerden") also follows a closing run. It is lower case and
# bounded, so it cannot take with it a long piece of a value that holds a quote
# after a backtick, and the lookahead stays linear.
_TURKISH_SUFFIX = r"['\u2019](?-i:[a-zçğıöşü]){1,20}(?=" + _AFTER_VALUE + ")"
# A quoted value ends at its closing quote, as in 3.17.0.
_QUOTED_VALUE = r"""\\{0,8}["\']\S{8,}\\{0,8}["\']"""


def _unquoted_value(start="", head_runs=False, suffix=True):
    """A value that no quote or backtick opens, kept inside one non-space token.

    A comma or a semicolon ends it, as in 3.17.0: "token=Xy7kL9am,mode=fast"
    and "Password=Xy7kL9am;Database=foo" keep the next setting. A value that
    holds one of them has to be quoted. A backtick run that a value character
    follows belongs to the value ("Xy7#kL9a`mN2$pQ4!"); a run that a space, the
    end, up to three punctuation marks before them or a Turkish suffix follow
    closes the inline-code span around the assignment and stays outside
    ("- `NAME=value`", "`NAME=value`'yi ayarla"). The run is one step that
    needs a value character after it, so a long run cannot make the scan
    quadratic.

    An assignment value starts with eight characters that are not backticks,
    as in 3.17.0, so a JSON-escaped fence after a label ("Token:\\n```js")
    stays text. A setx value counted backticks among its first eight in 3.17.0
    (head_runs) and keeps doing so.
    Without suffix a Turkish suffix after a backtick run is part of the value,
    as 3.17.0 read a setx value: a suffix may be up to 20 letters of the value.
    """
    character = r"[^\x60\s,;]"
    inner_run = (r"\x60+(?=" + character + r")(?!" + _AFTER_VALUE
                 + ("|" + _TURKISH_SUFFIX if suffix else "") + ")")
    step = "(?:" + character + "|" + inner_run + ")"
    head = step + "{7,}" if head_runs else character + "{7,}" + step + "*"
    return start + r"[^\"'\x60\s,;]" + head


def _backtick_value(opener, close, before_line_end, short_run=None):
    """A value opened by a run of backticks, kept inside one non-space token.

    Markdown writes a value that holds backticks with a longer opening run
    (``Xy7`mN2``, ```Xy7``mN2```), so a run shorter than the opener is part of
    the value (short_run; a single backtick opener holds none). A run at least
    as long as the opener closes it; when only backticks and up to three
    punctuation marks follow before a space, they stay outside ("`value`."),
    otherwise the rest of the token goes with the value ("`Xy7kL9am`mN2" or
    "`value`'yi"), so no tail is left visible. A span that closes before eight
    characters is short inline code and stays text ("`kisa`mN2pQ4zR8"); the
    scan does not read on through its closing run.
    One or two backticks may also end at the line end, as an inline span may be
    unclosed or wrap; three or more open a fenced block whose info string ends
    the line ("API key:\\n```javascript"), so that run needs a closing run or
    at least a backtick at the line end, which an info string cannot hold.
    Jev scans the JSON form of a note too, where a line break is the two
    characters \\n. The value never holds \\n, \\r or \\t, so a short span
    before a line break ("token: `kisa`\\ndevam") or a fence opened on the
    label line stays text there as it does in the note. A value written with a
    literal \\n is left as written. An unclosed value does not end in a quote
    or a closing bracket, so the end of the JSON string ('`hunter2"}') does not
    lengthen a short span into a value.
    A span with a space inside stays prose (``value` rest``); nothing masks
    only its first word.
    """
    character = r"(?!\\[nrt])[^\x60\s]"
    step = "(?:" + character + ("" if short_run is None
                                else "|" + short_run + r"(?=[^\x60\s])") + ")"
    ending = close + r"(?:(?=\x60*" + _AFTER_VALUE + r")|\S*)"
    ending += "|" + r"""(?<!["\]}])""" + before_line_end + _LINE_END
    return opener + character + step + "{7,}?(?:" + ending + ")"


# The fence run is capped so a chain of ever shorter openers in one token
# cannot make the scan quadratic; a longer run is left as written.
def _backtick_span():
    return (r"""(?!(?-i:\x60+[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\x60))(?:"""
            + _backtick_value(r"\x60", r"\x60", r"\x60*") + "|"
            + _backtick_value(r"\x60\x60", r"\x60\x60", r"\x60*", r"\x60") + "|"
            + _backtick_value(r"(?P<fence>\x60{3,16})", r"(?P=fence)", r"\x60+",
                              r"(?!(?P=fence))\x60+") + ")")


# The same name with = and no value, or an empty quoted value, documents the
# variable too ("Token: `OPENAI_API_KEY=` gerekli"); 3.17.0 left it as written.
# It stays text only when its closing run ends the token (a space, the end,
# trailing marks, a Turkish suffix or a JSON escape follow), so a value glued
# after the run ("`NAME=`Xy7kL9amN2pQ") is still masked with the span.
# Jev scans the note as JSON, and a card statement is a JSON string inside
# JSON, so a line break there is \n or \\n, a quote is \" or \\\", and the end
# of the string adds a quote and closing brackets ("}, \",). The token end is
# read the same way in every form, or Jev refuses every query that finds a
# note redact() kept as written. Only marks, escaped quotes and brackets may
# stand before the break, so a value glued to them is still masked.
_EMPTY_END = (r"""(?:\\{0,8}["']|[.,;:!?)\]}*_~|\u2019\u201d\u00bb\u203a\u2026\u2014\u2013]){0,8}"""
              r"""(?:\s|\Z|\\{1,8}[nrt])""")
_EMPTY_ASSIGNMENT = (r"""(?!(?-i:\x60+[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+="""
                     r"""(?:\\{0,8}"\\{0,8}"|\\{0,8}'\\{0,8}')?\x60+)(?="""
                     + _EMPTY_END + r"|['\u2019](?-i:[a-zçğıöşü]){1,20}(?=" + _EMPTY_END + ")))")
_SECRET_VALUE = ("(?:" + _QUOTED_VALUE + "|" + _EMPTY_ASSIGNMENT + _backtick_span()
                 + "|" + _unquoted_value() + ")")

# The setx value of 3.17.0 may start with a backtick and counts backticks among
# its first eight characters. A setx value that the span and unquoted rules
# above do not read (an unclosed span before more text, "setx DB_PASSWORD
# `$Xy7kL9am2 /M"; a span that closes before eight characters,
# "`kisa`mN2pQ4zR8"; a run longer than the fence cap; a value split inside its
# first eight characters) was masked by 3.17.0, so it is masked here too, to
# the end of the token: a comma or a semicolon in it leaves no tail, and only
# up to three punctuation marks before the space stay outside, as after a
# span. Text without a backtick never reaches this rule, since the unquoted
# rule above reads such a value exactly as 3.17.0 did.
_SETX_FALLBACK = (r"""(?=[^\s,;]*\d)[^"\'\s,;](?=[^\s,;]{7})\S*?(?="""
                  + _AFTER_VALUE + ")")


# A quoted name may close a subscript: os.environ["NAME"] = "value". The
# quote is required so a Markdown reference link [token]: url stays text.
# Go short declarations (:=) and Ruby/PHP/Perl hash rockets (=>) follow the
# same key and value rules as : and =.
_ASSIGNMENT = re.compile(
    r"""(?i)""" + _NAME_START + r"""(?:\\{0,8}["\']?""" + _SECRET_NAME +
    r"""(?:\\{0,8}["\']\]|\\{0,8}["\']?))\s*(?::=|=>|[:=])\s*""" + _SECRET_VALUE)

# XML secret elements (<password>...</password>, <api_key>...</api_key>,
# <passphrase>...</passphrase>, with optional namespace/prefix and attributes,
# matched to a case-insensitive closing tag on the same line). Empty, short
# (<8 chars), placeholder, template and already-redacted values stay text.
_XML_SECRET_NAME = (
    r"(?:(?a:[a-z_][a-z0-9_.-]{0,64}):)?"
    r"(?!(?:pad|eos|bos|unk|sep|cls|mask)[_-]?token(?=[ \t>/]))"
    r"(?:(?a:[a-z_][a-z0-9_.-]{0,64}[_.-]|[_.-])|(?-i:[a-z][a-zA-Z0-9]{0,64}(?=[A-Z])))?"
    r"(?:api[_-]?key|access[_-]?token|token|secret(?:[_-]?access)?[_-]?key"
    r"|private[_-]?key|(?:client|encryption|signing|master)[_-]?(?:key|secret)"
    r"|(?:account|shared[_-]?access)[_-]?key"
    r"|secret|password|passwd|passphrase|" + _TURKISH_NAME + ")"
)
_XML_SECRET = re.compile(
    r"(?i)<(?P<xmltag>" + _XML_SECRET_NAME + r")(?:[ \t][^<>\r\n]{0,256})?(?<!/)>"
    r"[ \t]*(?P<redact>[^<>\s]{8,})[ \t]*</(?P=xmltag)[ \t]*>"
)

# curl -u / --user credentials on a single command line (user:password, quoted
# or unquoted, with optional preceding flags). Non-curl commands, passwordless
# values (admin, admin:) and placeholders ($PASS, pass, [REDACTED]) stay text.
_CURL_USER = re.compile(
    r"""(?i)(?a:(?<![a-z0-9_-]))curl(?:\.exe)?"""
    r"""(?:[ \t]+(?!(?:-u(?=[ \t])|--user(?=[ \t=])|&&|\|\||[;|&]))"""
    r"""(?:"[^"\r\n]{0,512}"|'[^'\r\n]{0,512}'|"""
    r"""(?:(?!\\[rn])[^ \t\r\n;|&"'])(?:(?!\\[rn])[^ \t\r\n;|&]){0,255})){0,24}"""
    r"""[ \t]+(?:-u[ \t]+|--user(?:[ \t]+|=))"""
    r"""(?P<redact>\\{0,8}"[^"\r\n:]*:[^"\r\n]+"|"""
    r"""\\{0,8}'[^'\r\n:]*:[^'\r\n]+'|"""
    r"""(?!-)[^ \t\r\n"':;,\x60]*:(?:(?!\\[nrt])[^ \t\r\n"';,\x60])+)"""
)
_CUSTOM_PATTERNS = (_XML_SECRET, _CURL_USER)


def _prefixed(prefix, rest):
    """A token that starts with a fixed prefix and no word character before it.

    The boundary is checked behind the prefix rather than as a leading \\b, so
    the pattern starts with a literal and re finds candidates with a fast
    prefix search instead of trying every position: about 0.2 ms instead of
    12 ms per pattern on a 480 KB note.
    """
    return re.compile(prefix + r"(?<![A-Za-z0-9_]" + prefix + ")" + rest)


# A wallet recovery phrase (BIP39) is 12 to 24 words from a fixed list of 2048, and
# whoever reads it holds the wallet. A run of at least twelve list words is a candidate.
# The list holds many everyday English words, so a tag or enum list can form a run too;
# a phrase is told apart by its own check (see _seed_spans) or by a label next to it.
# A word may be lower, upper or title case (a phone keyboard capitalizes the first word
# of every line). Between two words only list filler counts: spaces of any kind, the
# separators , ; . / | and quotes, brackets, bullets and dashes (- * + • – — · ◦ ▪), up
# to two line breaks, each followed by any quote marks (> of a blockquote or callout),
# and one list number (with a colon, as in a YAML map, quoted or not as in a JSON map), so
# a numbered list, a Markdown table, a callout, a JSON array or a numbered JSON map keeps
# the run. Code operators (= _ < >, a colon that is not after a number) break it. Prose breaks such a run quickly: a short word
# (a, to, is, the) or any Turkish word is not on the list.
# Only a candidate run reaches the word check, so ordinary text costs one regex scan.
_PHRASE_WORD = r"(?<![^\W_])(?:[a-z]{3,8}|[A-Z][a-z]{2,7}|[A-Z]{3,8})(?![^\W_])"
_PHRASE_FILL = r"""(?:[^\S\r\n]|[,;./|"'`()\[\]*+•–—·◦▪#-]){0,16}"""
_PHRASE_QUOTE = r"(?:[^\S\r\n]{0,16}>){0,8}"
_PHRASE_GAP = (r"(?>" + _PHRASE_FILL + r"(?:(?:\r\n?|\n)" + _PHRASE_QUOTE + _PHRASE_FILL
               + r"){0,2}(?:\d{1,3}[\"']?:?" + _PHRASE_FILL + r")?)")
_PHRASE_RUN = re.compile(_PHRASE_WORD + "(?:" + _PHRASE_GAP + _PHRASE_WORD + "){11,}")
_PHRASE_TOKEN = re.compile(_PHRASE_WORD)
_PHRASE_MIN_WORDS = 12
_BIP39_WORDS = None
# A recovery-phrase label (English or Turkish) shortly before a run, or an object key on the
# way to its values, marks the whole run as a phrase without a check: a partial phrase or one
# from a wallet with another check is still masked when it is named.
_PHRASE_LABEL = re.compile(
    r"(?i)(?<![^\W\d_])(?:mnemonic|seed|recovery|kurtarma|c[üu]zdan|wallet|metamask|trezor"
    r"|(?:secret|backup)[\s_-]*(?:phrase|words))")
_PHRASE_LABEL_REACH = 80
_PHRASE_SIZES = (12, 13, 15, 18, 21, 24)  # BIP39 lengths, and 13 for an older Electrum seed
# Other list words allowed before or between the phrases of a run, and after the last one
# (a sentence often goes on after a phrase; a label line before one usually ends in `:`).
_PHRASE_SLACK = 2
_PHRASE_TAIL = 4
# A phrase flush with one end of its run (the first or the last word of the run) may have up
# to this many other list words on the other side: a short sentence run into the phrase with
# no punctuation (`keep this safe <words>`, `<words> keep this paper copy safe`). English prose
# rarely strings more list words together: about one stretch in a thousand holds five, one in
# ten thousand six. Only the two flush places are tried per phrase length, so a longer run
# does not get one more chance per word; a run of 13 to 20 words gets the most.
_PHRASE_FLUSH = 5
# Inside a run a phrase may also start or end exactly at a seam: where a sentence ends, a
# line, a comma-separated item or a table cell of another length begins (see _seams), right
# after a label word that is itself on the list (`private key phrase <words>`), or where a
# structured value's lists, maps or numbered keys of another size meet the phrase's own. A
# seam adds one exact place, not a margin of extra tries.
_PHRASE_LEAD = frozenset(('seed', 'phrase', 'key', 'word', 'secret', 'private'))
_PHRASE_HOLDERS = 64
_PHRASE_SENTENCE = re.compile(r"""[)\]"'`*]*\.[)\]"'`*]*\s""")
_PHRASE_ITEM = re.compile(r"[,;|]")
_PHRASE_NUMBERED = re.compile(r"\d+")


class _PhraseMatch:
    __slots__ = ('_span',)

    def __init__(self, start, end):
        self._span = (start, end)

    def start(self):
        return self._span[0]

    def end(self):
        return self._span[1]

    def span(self):
        return self._span


def _bip39_index():
    """The list, word -> position (the 11 bits a word stands for)."""
    global _BIP39_WORDS
    if _BIP39_WORDS is None:
        _BIP39_WORDS = {word: index for index, word in enumerate(_BIP39_ENGLISH.split())}
    return _BIP39_WORDS


def _is_seed(codes, words):
    """True when the words carry a wallet's own check.

    BIP39: 12, 15, 18, 21 or 24 words, whose last len/3 bits are the first bits of the
    SHA-256 of the rest. Electrum (same word list): 12 or 13 words whose HMAC-SHA512 under
    "Seed version" starts with a seed-type prefix. A random word list passes the first once
    in 16 to 256 tries, the second about once in 200."""
    count = len(codes)
    if count % 3 == 0:
        value = 0
        for code in codes:
            value = value << 11 | code
        bits = count // 3
        entropy = (value >> bits).to_bytes((count * 11 - bits) // 8, 'big')
        if hashlib.sha256(entropy).digest()[0] >> (8 - bits) == value & ((1 << bits) - 1):
            return True
    if count <= 13:
        version = hmac.new(b'Seed version', ' '.join(words).encode(), hashlib.sha512).hexdigest()
        return version.startswith(('01', '100', '101', '102'))
    return False


def _seed_spans(words, seams=(), holders=None):
    """Index ranges, within one run of list words, that hold checked phrases.

    A chain of checked phrases back to back, with at most _PHRASE_SLACK other list words
    between them, must start at most _PHRASE_SLACK words after the start of the run or
    exactly at a seam, and end at most _PHRASE_TAIL words before the end of the run (a
    sentence going on after a phrase: `... Keep it safe`) or exactly at a seam. A single
    phrase that starts with the run may also end up to _PHRASE_FLUSH words before its end,
    and one that ends with the run may start up to _PHRASE_FLUSH words in, when no seam lies
    inside it (a label word on the list inside it does not count). A long run of everyday
    words therefore needs several checks to pass at once, instead of offering one more
    chance per word. holders, from a structured value, gives per word the lists and maps of
    twelve words or more that hold it: a phrase never cuts one of them in two (it holds the
    whole list, or lies inside it). Returns the phrases' ranges, merged."""
    index = _bip39_index()
    codes = [index[word] for word in words]
    total, checked = len(codes), {}

    def whole(start, stop):
        if holders is None:
            return True
        first, last = holders[start], holders[stop - 1]
        return not ((start and (first - last) & holders[start - 1])
                    or (stop < total and (last - first) & holders[stop]))

    def crosses(start, stop):
        """True when a seam lies inside start:stop."""
        return bisect.bisect_right(cuts, start) < bisect.bisect_left(cuts, stop)

    def chains(starts, ends, flush=False):
        """The phrases on chains that begin at one of starts and end where ends(end) holds
        (flush: one phrase with no seam inside it)."""
        # End of a chain of phrases -> (start, previous end) of its last phrase; a start is
        # the empty beginning of a chain.
        reached = {start: [] for start in starts}
        for end in range(total + 1):
            if end not in reached or (flush and reached[end]):
                continue
            slack = _PHRASE_SLACK if reached[end] else 0
            for start in range(end, min(end + slack, total) + 1):
                for size in _PHRASE_SIZES:
                    stop = start + size
                    if stop > total:
                        break
                    if (start, stop) not in checked:
                        checked[start, stop] = (_is_seed(codes[start:stop], words[start:stop])
                                                and whole(start, stop))
                    if checked[start, stop] and not (flush and crosses(start, stop)):
                        reached.setdefault(stop, []).append((start, end))
        found, seen = [], set()
        todo = [end for end, last in reached.items() if last and ends(end)]
        while todo:
            end = todo.pop()
            if end in seen:
                continue
            seen.add(end)
            for start, previous in reached[end]:
                found.append((start, end))
                todo.append(previous)
        return found

    seams = {seam for seam in seams if 0 < seam < total}
    cuts = sorted(seam for seam in seams if words[seam - 1] not in _PHRASE_LEAD)
    edge = range(min(_PHRASE_SLACK, total) + 1)
    keep = chains({*edge, *seams}, lambda end: end >= total - _PHRASE_TAIL or end in seams)
    # One phrase flush with one end of the run, a few more list words on the other side (a
    # phrase never runs over a seam this way: there it would start or end at the seam).
    keep += chains({0}, lambda end: end >= total - _PHRASE_FLUSH, flush=True)
    keep += chains(range(min(_PHRASE_FLUSH, total) + 1), lambda end: end == total, flush=True)
    spans = []
    for start, stop in sorted(keep):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], stop)
        else:
            spans.append([start, stop])
    return spans


def _phrase_ranges(words):
    """Index ranges of twelve or more consecutive list words.

    The last word of a twelve-word window is checked first: a word that is not on the
    list rules out every window holding it, so prose costs about one lookup per twelve
    words."""
    listed = _bip39_index()
    start, total = 0, len(words)
    while start + _PHRASE_MIN_WORDS <= total:
        probe = start + _PHRASE_MIN_WORDS - 1
        if words[probe].lower() not in listed:
            start = probe + 1
            continue
        back = probe - 1
        while back >= start and words[back].lower() in listed:
            back -= 1
        if back >= start:
            start = back + 1
            continue
        stop = probe + 1
        while stop < total and words[stop].lower() in listed:
            stop += 1
        yield start, stop
        start = stop + 1


def _seams(text, tokens, words, holders=None, groups=None):
    """Places inside a run of list words (token indexes) where a phrase may start or end.

    A run is cut into pieces at line breaks, sentence ends, commas, semicolons and table
    cells (`|`), and pieces of the same length in a row form a block (a phrase in one line,
    in lines of four, or as a comma list). Where two blocks meet and one of them holds
    twelve words or more, the cut is a seam (`music video travel` on the line before a
    twelve-word line, a sentence after the phrase, `paper copy, keep safe, <w1>, <w2>, ...`,
    the phrase in a table cell before cells of one word). A list written one word per line,
    in lines or items of the same length, or in short lines and sentences of mixed length
    has no seam, so it keeps the run rule. The place right after a label word on the list
    is a seam.

    groups, for a structured value, gives per word its group: the plain values of one list,
    or of one map (its numbered keys, `w1` ... `w12`, `1` ... `12`, apart from its other
    keys), with no list or map between them. There a piece ends where the group changes, a
    sentence ends or an item ends inside a value, not at the line break between two values
    of one group: the phrase as its own list, as two lists of six or as numbered keys gets a
    seam next to tags and enum values, while a list of records stays one block. The edge of
    a list or map of twelve words or more (holders, see _seed_spans) is a seam too, and in
    a block of twelve words or more a phrase never cuts a piece in two, as it never cuts
    such a list: it starts and ends where the values' groups do.

    Returns the seams and, for a structured value, the holders with those blocks added."""
    pieces, cuts, seams = [1], [], set()
    for index in range(1, len(tokens)):
        if words[index - 1] in _PHRASE_LEAD:
            seams.add(index)
        if holders is not None and holders[index - 1] != holders[index]:
            seams.add(index)
        start, end = tokens[index - 1].end(), tokens[index].start()
        gap = text[start:end]
        if (_PHRASE_SENTENCE.match(gap) or _PHRASE_ITEM.search(gap)
                or (groups[index - 1] != groups[index] if groups is not None
                    else '\n' in gap or '\r' in gap)):
            cuts.append(index)
            pieces.append(1)
        else:
            pieces[-1] += 1
    blocks = []  # [length of its pieces, words, the cut it starts at]
    for n, size in enumerate(pieces):
        if blocks and blocks[-1][0] == size:
            blocks[-1][1] += size
        else:
            blocks.append([size, size, cuts[n - 1] if n else 0])
    seams.update(after[2] for before, after in zip(blocks, blocks[1:])
                 if max(before[1], after[1]) >= _PHRASE_MIN_WORDS)
    # Two pieces of twelve words or more in a row (two lines, two lists) are read apart.
    seams.update(cut for cut, before, after in zip(cuts, pieces, pieces[1:])
                 if min(before, after) >= _PHRASE_MIN_WORDS)
    if groups is None:
        return seams, holders
    held = list(holders)
    for length, size, first in blocks:
        if size >= _PHRASE_MIN_WORDS:
            for index in range(first, first + size):
                held[index] = held[index] | {('piece', first + (index - first) // length)}
    return seams, held


class _RecoveryPhrase:
    """Shaped like a compiled pattern (finditer, subn), so the redaction loops scan it in
    raw and Cf-normalized text like every other rule."""

    def finditer(self, text, labelled=None, holding=None):
        """A run of list words is a phrase when a window of it passes a wallet check, or
        whole when a label is close before it (or labelled(start, end) says so).
        holding(start, end) gives, for a word of a structured value, the set of its lists
        and maps of twelve words or more and the piece of the value it is in (see _seams)."""
        for run in _PHRASE_RUN.finditer(text):
            words = [word.lower() for word in _PHRASE_TOKEN.findall(text, run.start(), run.end())]
            ranges = list(_phrase_ranges(words))
            if ranges:
                tokens = list(_PHRASE_TOKEN.finditer(text, run.start(), run.end()))
                for start, stop in ranges:
                    first, last = tokens[start].start(), tokens[stop - 1].end()
                    if (_PHRASE_LABEL.search(text[max(0, first - _PHRASE_LABEL_REACH):first])
                            or (labelled is not None and labelled(first, last))):
                        yield _PhraseMatch(first, last)
                        continue
                    holders = groups = None
                    if holding is not None:
                        holders, groups = zip(*(holding(token.start(), token.end())
                                                for token in tokens[start:stop]))
                    seams, holders = _seams(text, tokens[start:stop], words[start:stop],
                                            holders, groups)
                    for low, high in _seed_spans(words[start:stop], seams, holders):
                        yield _PhraseMatch(tokens[start + low].start(), tokens[start + high - 1].end())

    def subn(self, repl, text):
        parts, end, count = [], 0, 0
        for match in self.finditer(text):
            parts.extend((text[end:match.start()], repl))
            end, count = match.end(), count + 1
        parts.append(text[end:])
        return ''.join(parts), count


_RECOVERY_PHRASE = _RecoveryPhrase()


BUILTIN_PATTERNS = (
    # First: a label rule would otherwise take the first long word of a phrase alone
    # ("mnemonic: abstract absurd ...") and leave the rest of it below the run length.
    _RECOVERY_PHRASE,
    re.compile(r"(?i)(?<=[?&])" + _SECRET_NAME + r"=[^&\s]{8,}"),
    # An Azure SAS URL carries its HMAC as sig=; a signature is at least 16
    # characters, so a short query value such as sig=short stays text. Stop
    # at the end of the encoded signature, preserving URL fragments and markup.
    re.compile(r"""(?i)(?<=[?&])sig=[^&\s#<>"'\x60)]{16,}"""),
    _ASSIGNMENT,
    _XML_SECRET,
    _CURL_USER,
    # Commands that separate the name from the value without = or a colon:
    # Windows setx and [Environment]::SetEnvironmentVariable, fish set -x. A
    # space also separates prose words, so an unquoted value needs a digit:
    # "setx TYPESAFE_API_KEY komutunu kullan" stays text.
    re.compile(r"""(?i)(?a:(?<![a-z0-9_-]))(?:(?:setx(?:[ \t]+/m)?|set[ \t]+-[a-z]{0,3}x[a-z]{0,3})"""
               r"""[ \t]+["\']?""" + _SECRET_NAME + r"""["\']?[ \t]+|setenvironmentvariable\([ \t]*["\']"""
               + _SECRET_NAME + r"""["\'][ \t]*,[ \t]*)"""
               + "(?:" + _QUOTED_VALUE + r"|(?=\S*\d)" + _backtick_span() + "|"
               + _unquoted_value(start=r"(?=[^\s,;]*\d)", head_runs=True, suffix=False)
               + "|" + _SETX_FALLBACK + ")"),
    # A long command-line flag also separates the value with a space: mysql
    # --password X, gh auth login --with-token X, cli --client-secret X. The
    # flag name must end there, so --password-file, --password-stdin and
    # --max-tokens stay text, as do --no-password and a next flag in place of
    # a value. An unquoted value needs a digit, as after setx, so prose such as
    # "the --password flag" stays text.
    re.compile(r"(?i)(?a:(?<![a-z0-9_-]))--(?!no-)(?a:(?:[a-z][a-z0-9]*-){0,3})" + _SECRET_NAME
               + r"(?a:(?![a-z0-9_-]))[ \t]+(?!-)(?:" + _QUOTED_VALUE + r"|(?=\S*\d)" + _backtick_span()
               + "|" + _unquoted_value(start=r"(?=[^\s,;]*\d)") + ")"),
    re.compile(r"(?<=://)[^/\s?#:]*:[^/\s?#]*(?=@[^/\s?#@]+)"),
    re.compile(r"\bgh(?:p|o|u|s|r)_[A-Za-z0-9]{20,255}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,255}\b"),
    # Hugging Face access token: hf_ plus exactly 34 letters or digits. A fixed length
    # keeps identifiers such as hf_TransformersAutoModelLoader out.
    re.compile(r"\bhf_[A-Za-z0-9]{34}(?![A-Za-z0-9])"),
    # The key alphabet includes - and _, so only a key character may not follow; a period
    # or dash before the key, or a sentence-ending period after it, still redacts.
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,255}(?![A-Za-z0-9_-])"),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    # Complete blocks may appear as escaped strings or with internal whitespace.
    # Stop at the next PEM boundary, so missing trailers cannot cause repeated rescans.
    re.compile(r"-----BEGIN (?P<keytype>[A-Z0-9 ]*PRIVATE KEY)-----"
               r"(?:(?!-----(?:BEGIN|END) )[\s\S])*"
               r"-----END (?P=keytype)-----"),
    # Match PEM body lines locally, independent of whether the trailer is present.
    # A second header or a prose line cannot pull the scan into the next block.
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
               r"(?:[ \t]*\r?\n[ \t]*(?:Proc-Type:|DEK-Info:)[^\r\n]*){0,2}"
               r"(?:[ \t]*\r?\n(?=[ \t]*\r?\n))?"
               r"(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/]{4,}={0,2}(?=[ \t]*(?:\r?\n|\Z)))*"
               r"(?:[ \t]*\r?\n[ \t]*-----END [A-Z0-9 ]*PRIVATE KEY-----)?"),
    # A copied API-key header ends at the line or its shell/Markdown quote.
    re.compile(r"(?i)\bauthorization[ \t]*:[ \t]*(?:token[ \t]+[A-Za-z0-9._~+/=-]{8,}"
               r"|api-?key[ \t]+[A-Za-z0-9._~+/=-]{8,}"
               r"""(?=[ \t]*(?:\r?\n|\Z|["'\x60])))"""),
    re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    # Provider formats with a fixed, distinctive prefix. Stripe keys use underscores,
    # so the dashed sk- pattern above never sees them (#151).
    re.compile(r"\b[sr]k_(?:live|test|prod)_[A-Za-z0-9]{16,255}\b"),
    re.compile(r"\bxox[abeoprs]-[0-9]+-[A-Za-z0-9-]{8,255}\b"),
    re.compile(r"\bxapp-[0-9]+-[A-Za-z0-9-]{8,255}\b"),
    re.compile(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    re.compile(r"\bnpm_[A-Za-z0-9]{36}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9_.-])SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"),
    # A JWT header is base64url JSON, so it always opens with eyJ; three dot-separated
    # base64url segments are required (five for an encrypted JWE). Plain base64
    # (images, blobs) has no dots.
    re.compile(r"(?<![A-Za-z0-9_.-])eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{10,}){2}(?:\.[A-Za-z0-9_-]+){0,2}(?![A-Za-z0-9_-])"),
    # Discord bot token: base64 of a numeric user id (so it starts with M, N or O),
    # a 6 character timestamp and an HMAC of at least 27 characters. Like SendGrid it
    # must stand alone: a segment of a longer dotted name is not a token.
    re.compile(r"(?<![A-Za-z0-9_.-])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"),
    # Formats below follow the gitleaks default rules. A webhook URL is its own
    # credential: anyone holding the path can post, so the path is masked whole.
    # canary. and ptb. Discord hosts end in a dot, so the prefix boundary holds.
    _prefixed(r"hooks\.slack\.com/", r"(?:services|workflows|triggers)/[A-Za-z0-9+/]{43,120}(?![A-Za-z0-9+/])"),
    _prefixed(r"discord", r"(?:app)?\.com/api(?:/v[0-9]{1,2})?/webhooks/[0-9]{17,20}/[A-Za-z0-9_-]{60,80}(?![A-Za-z0-9_-])"),
    # Telegram bot token: the bot id, a colon and 35 characters that start with A.
    re.compile(r"(?<![A-Za-z0-9_:])[0-9]{5,16}:A[A-Za-z0-9_-]{34}(?![A-Za-z0-9_-])"),
    _prefixed(r"shp", r"(?:at|ca|pa|ss)_[a-fA-F0-9]{32}(?![A-Za-z0-9_])"),
    _prefixed(r"do", r"[opr]_v1_[a-f0-9]{64}(?![A-Za-z0-9_])"),
    _prefixed(r"pypi-AgEIcHlwaS5vcmc", r"[A-Za-z0-9_-]{50,1000}(?![A-Za-z0-9_-])"),
    _prefixed(r"lin_api_", r"[A-Za-z0-9]{40}(?![A-Za-z0-9])"),
    _prefixed(r"dp\.pt\.", r"[A-Za-z0-9]{43}(?![A-Za-z0-9])"),
    _prefixed(r"ntn_", r"[0-9]{11}[A-Za-z0-9]{35}(?![A-Za-z0-9])"),
    # More gitleaks default rules with a fixed prefix: Perplexity, HashiCorp Vault and
    # Terraform Cloud, GitLab tokens other than glpat-, Grafana, age, Sentry, PlanetScale,
    # Postman, Pulumi, Heroku, Databricks, 1Password, Prefect, Infracost, ReadMe,
    # Artifactory, Dynatrace and Scalingo. A shorter run or another alphabet stays text.
    _prefixed(r"pplx-", r"[A-Za-z0-9]{48}(?![A-Za-z0-9])"),
    _prefixed(r"hv", r"(?:s\.[A-Za-z0-9_-]{90,120}|b\.[A-Za-z0-9_-]{138,300})(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_=-]{60,70}(?![A-Za-z0-9_=-])"),
    _prefixed(r"gl", r"(?:(?:rt|dt|ft|soat|ffct|cbt|imt|agent)-[A-Za-z0-9_-]{20,}|ptt-[a-f0-9]{40}"
              r"|oas-[A-Za-z0-9_-]{64})(?![A-Za-z0-9_-])"),
    _prefixed(r"gl", r"(?:c_[A-Za-z0-9+/]{32,400}={0,3}|sa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8})(?![A-Za-z0-9+/=_])"),
    _prefixed(r"AGE-SECRET-KEY-1", r"[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}(?![A-Za-z0-9])"),
    _prefixed(r"sntryu_", r"[a-f0-9]{64}(?![A-Za-z0-9_])"),
    _prefixed(r"pscale_", r"(?:tkn|pw|oauth)_[A-Za-z0-9_=.-]{31,63}[A-Za-z0-9_=-](?![A-Za-z0-9_=-]|\.+[A-Za-z0-9_=-])"),
    _prefixed(r"PMAK-", r"[a-fA-F0-9]{24}-[a-fA-F0-9]{34}(?![A-Za-z0-9])"),
    _prefixed(r"pul-", r"[a-f0-9]{40}(?![A-Za-z0-9])"),
    _prefixed(r"HRKU-AA", r"[A-Za-z0-9_-]{58}(?![A-Za-z0-9_-])"),
    _prefixed(r"dapi", r"[a-f0-9]{32}(?:-[0-9])?(?![A-Za-z0-9])"),
    _prefixed(r"ops_eyJ", r"[A-Za-z0-9+/]{250,}={0,3}"),
    _prefixed(r"pnu_", r"[A-Za-z0-9]{36}(?![A-Za-z0-9])"),
    _prefixed(r"ico-", r"[A-Za-z0-9]{32}(?![A-Za-z0-9])"),
    _prefixed(r"rdme_", r"[a-z0-9]{70}(?![A-Za-z0-9])"),
    _prefixed(r"AKCp", r"[A-Za-z0-9]{69}(?![A-Za-z0-9])"),
    _prefixed(r"dt0c01\.", r"[A-Za-z0-9]{24}\.[A-Za-z0-9]{64}(?![A-Za-z0-9])"),
    _prefixed(r"tk-us-", r"[A-Za-z0-9_-]{48}(?![A-Za-z0-9_-])"),
    # Cloud and commerce formats from the gitleaks default rules: Twilio, Atlassian, Brevo,
    # RubyGems, Alibaba, Fly.io, Clojars, Hugging Face org, OpenShift, EasyPost, Duffel,
    # Shippo, Frame.io, Square and Adobe. A shorter run or another alphabet stays text.
    _prefixed(r"SK", r"[0-9a-fA-F]{32}(?![A-Za-z0-9_])"),
    _prefixed(r"ATATT3", r"[A-Za-z0-9_=-]{186}(?![A-Za-z0-9_=-])"),
    _prefixed(r"xkeysib-", r"[a-f0-9]{64}-[A-Za-z0-9]{16}(?![A-Za-z0-9])"),
    _prefixed(r"rubygems_", r"[a-f0-9]{48}(?![A-Za-z0-9_])"),
    _prefixed(r"LTAI", r"[A-Za-z0-9]{20}(?![A-Za-z0-9])"),
    _prefixed(r"f", r"(?:o1_[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])|m(?:1[ar]|2)_[A-Za-z0-9+/]{100,}={0,3}(?![A-Za-z0-9+/=]))"),
    _prefixed(r"CLOJARS_", r"[A-Za-z0-9]{60}(?![A-Za-z0-9])"),
    _prefixed(r"api_org_", r"[A-Za-z]{34}(?![A-Za-z0-9])"),
    _prefixed(r"sha256~", r"[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-])"),
    _prefixed(r"EZAK", r"[A-Za-z0-9]{54}(?![A-Za-z0-9])"),
    _prefixed(r"duffel_", r"(?:test|live)_[A-Za-z0-9_=-]{43}(?![A-Za-z0-9_=-])"),
    _prefixed(r"shippo_", r"(?:live|test)_[a-fA-F0-9]{40}(?![A-Za-z0-9_])"),
    _prefixed(r"fio-u-", r"[A-Za-z0-9_=-]{64}(?![A-Za-z0-9_=-])"),
    _prefixed(r"EAAA", r"[A-Za-z0-9_-]{22,60}(?![A-Za-z0-9_-])"),
    _prefixed(r"sq0atp-", r"[A-Za-z0-9_-]{22,60}(?![A-Za-z0-9_-])"),
    _prefixed(r"p8e-", r"[A-Za-z0-9]{32}(?![A-Za-z0-9])"),
    # Azure AD client secret: three characters, a digit, Q~ and 31 to 34 more. The match
    # starts at Q~ so re can search for that literal; the four characters before it stay,
    # and the first three are the hint the Azure portal itself shows for every secret.
    re.compile(r"Q~(?<=(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.]{3}\dQ~)[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~.-])"),

    # Signing and client secrets with a fixed prefix: a Google OAuth client secret is
    # GOCSPX- and 28 characters; a Stripe or Svix webhook signing secret is whsec_ and
    # base64 (Stripe 32 letters or digits, Svix up to 44 with + / =); a Supabase secret
    # key is sb_secret_. The prefix alone or a short run stays text.
    _prefixed(r"GOCSPX-", r"[A-Za-z0-9_-]{28}(?![A-Za-z0-9_-])"),
    _prefixed(r"whsec_", r"[A-Za-z0-9+/]{24,100}={0,2}(?![A-Za-z0-9+/=])"),
    _prefixed(r"sb_secret_", r"[A-Za-z0-9_-]{20,100}(?![A-Za-z0-9_-])"),
)

_PROVIDER_TOKEN_PATTERNS = (
    # AI provider, registry and OAuth tokens, shaped as in the trufflehog detectors: Groq
    # gsk_, xAI xai-, Replicate r8_, NVIDIA nvapi-, Docker Hub dckr_pat_, Supabase sbp_
    # and Google OAuth access tokens ya29. (variable length, at least 10). The fixed
    # length keeps model and package names such as xai-grok-4 or xai-sdk out; the prefix
    # alone or a short run stays text.
    _prefixed(r"gsk_", r"[A-Za-z0-9]{52}(?![A-Za-z0-9_])"),
    _prefixed(r"xai-", r"[A-Za-z0-9_]{80}(?![A-Za-z0-9_-])"),
    _prefixed(r"r8_", r"[A-Za-z0-9_-]{37}(?![A-Za-z0-9_-])"),
    _prefixed(r"nvapi-", r"[A-Za-z0-9_-]{64}(?![A-Za-z0-9_-])"),
    _prefixed(r"dckr_pat_", r"[A-Za-z0-9_-]{27}(?![A-Za-z0-9_-])"),
    _prefixed(r"sbp_", r"[a-z0-9]{40}(?![A-Za-z0-9_])"),
    _prefixed(r"ya29\.", r"[A-Za-z0-9_-]{10,}(?![A-Za-z0-9_-])"),
)


def _custom_literals(state):
    """Load bounded literal values, not executable regular expressions."""
    path = Path(state) / 'secret-patterns.txt'
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError('secret-patterns.txt must be a regular file no larger than 64 KiB')
    values = []
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        value = raw.strip()
        if not value or value.startswith('#'):
            continue
        if len(value) < 4 or len(value) > 1000 or value == '[REDACTED]':
            raise ValueError(f'invalid secret literal at line {number}')
        values.append(value)
        if len(values) > 100:
            raise ValueError('secret-patterns.txt supports at most 100 literals')
    return values


_BASIC_AUTH = re.compile(r"(?i)\bbasic[ \t]+([A-Za-z0-9+/]+={0,2})(?![A-Za-z0-9+/=])")


def _without_format(text, positions=None):
    # ASCII cannot contain Cf characters; preserve the original substitution path.
    if text.isascii() or not any(unicodedata.category(c) == 'Cf' for c in text):
        return text
    kept = [index for index, c in enumerate(text) if unicodedata.category(c) != 'Cf']
    if positions is not None:
        positions.extend(kept)
    return ''.join(text[index] for index in kept)


_STATUS_LABEL = re.compile(_TURKISH_NAME, re.IGNORECASE)
_PLACEHOLDER_WORDS = frozenset({
    'pass', 'passwd', 'password', 'secret', 'token', 'apikey', 'api_key',
    'api-key', 'passphrase', 'changeme', 'change_me', 'change-me', 'changeit',
    'placeholder', 'redacted', '[redacted]', 'your_password', 'your-password',
    'your_secret', 'your-secret', 'your_token', 'your-token', 'your_api_key',
    'your-api-key', 'your_passphrase', 'your-passphrase', 'none', 'null',
    'empty', 'undefined',
})
_PLACEHOLDER_TEMPLATE = re.compile(
    r"(?:\$(?:[A-Za-z_][A-Za-z0-9_]*|\{[^{}\s]+\}|\([^()\s]+\))"
    r"|#\{[^{}\s]+\}|\{\{[^{}\s]+\}\}|%[A-Za-z_][A-Za-z0-9_]*%"
    r"|@[A-Za-z0-9_.-]+@|<[^<>\s]+>)"
)


def _is_placeholder(value, *, min_len=1):
    if len(value) < min_len:
        return True
    lower = value.lower()
    if lower in _PLACEHOLDER_WORDS:
        return True
    if len(set(lower)) == 1 and lower[0] in '*\u2022x._-?':
        return True
    return _PLACEHOLDER_TEMPLATE.fullmatch(value) is not None


def _unquote_curl_cred(raw):
    if raw.endswith(('"', "'")):
        quote = raw[-1]
        prefix = raw.lstrip('\\')
        if prefix.startswith(quote):
            inner = prefix[1:-1]
            if raw.startswith('\\'):
                inner = inner.rstrip('\\')
            return inner
    return raw


def _is_curl_user_placeholder(raw):
    cred = _unquote_curl_cred(raw)
    _, sep, password = cred.partition(':')
    return not sep or _is_placeholder(password, min_len=1)


def _match_span(pattern, text, match):
    if pattern is _XML_SECRET:
        start, stop = match.start('redact'), match.end('redact')
        return None if _is_placeholder(text[start:stop], min_len=8) else (start, stop)
    if pattern is _CURL_USER:
        start, stop = match.start('redact'), match.end('redact')
        return None if _is_curl_user_placeholder(text[start:stop]) else (start, stop)
    return match.start(), match.end()


# A status word is a known password-lifecycle verb in a finite form, or a
# fixed word. Any other lowercase word (zorbalikxq) may be the password itself.
_STATUS_WORD = re.compile(
    r"(?:(?:değiştiril|değiş|yenilen|sıfırlan|güncellen|doğrulan|belirlen|ertelen|unutul)"
    r"(?:[dt][ıiuü]|m[ae]d[ıi]|(?:m[ae]y)?[ae]c[ae]k|(?:m[ae])?m[ıiuü]ş(?:t[ıiuü]r)?)"
    r"|yok|unchanged)")


def _is_status_line(text, start, end):
    # Keep a single lowercase word with a sentence-ending period only when the
    # entire line looks like a prose label. Quoting or = signals an assignment.
    if text[end - 1] != '.':
        return False
    if start and text[start - 1] != '\n':
        return False
    if end < len(text) and not text.startswith(('\n', '\r\n'), end):
        return False
    label, _, word = text[start:end - 1].partition(': ')
    return _STATUS_WORD.fullmatch(word) is not None and _STATUS_LABEL.fullmatch(label) is not None


def _sub_normalized(pattern, text, positions, status_source=None):
    parts, mapped, spans = [], [], []
    end, count = 0, 0
    for match in pattern.finditer(text):
        span = _match_span(pattern, text, match)
        if span is None:
            continue
        mstart, mstop = span
        start, stop = positions[mstart], positions[mstop - 1] + 1
        if status_source is not None and pattern is _ASSIGNMENT and _is_status_line(status_source, start, stop):
            continue
        value = '[REDACTED]'
        parts.append(text[end:mstart])
        mapped.extend(positions[end:mstart])
        parts.append(value)
        mapped.extend([positions[mstart]] * len(value))
        spans.append((start, stop, value))
        end = mstop
        count += 1
    if not spans:
        return text, positions, spans, count
    parts.append(text[end:])
    mapped.extend(positions[end:])
    return ''.join(parts), mapped, spans, count


def _restore_original(text, spans, collect=None):
    merged = []
    for start, stop, value in sorted(spans):
        if merged and start < merged[-1][1]:
            previous = merged[-1]
            merged[-1] = (previous[0], max(stop, previous[1]), previous[2])
        else:
            merged.append((start, stop, value))
    if collect is not None and merged:
        collect(merged)
    parts, end = [], 0
    for start, stop, value in merged:
        parts.extend((text[end:start], value))
        end = stop
    parts.append(text[end:])
    return ''.join(parts), len(merged)


def _token_spans(text, positions, provider_patterns):
    spans = []
    for pattern in provider_patterns:
        offset = 0
        while (match := pattern.search(text, offset)) is not None:
            start, stop = match.span()
            spans.append((positions[start], positions[stop - 1] + 1, '[REDACTED]'))
            # Another token of the same family can start inside this match.
            offset = start + 1
    return spans


def _redact(text, patterns, preserve_status=False, *, collect=None, prepared=None, provider_spans=()):
    if prepared is None:
        positions = []
        normalized = _without_format(text, positions)
    else:
        normalized, positions = prepared
    has_format = len(normalized) != len(text)
    if not has_format and not provider_spans:
        result, count = text, 0
        for pattern in patterns:
            if collect is not None:
                result, _, spans, matches = _sub_normalized(
                    pattern, result, range(len(result)), result if preserve_status else None)
                if spans:
                    collect(spans)
            elif preserve_status and pattern is _ASSIGNMENT:
                spans = [(m.start(), m.end(), '[REDACTED]') for m in pattern.finditer(result)
                         if not _is_status_line(result, m.start(), m.end())]
                result, matches = _restore_original(result, spans)
            elif pattern in _CUSTOM_PATTERNS:
                spans = []
                for match in pattern.finditer(result):
                    span = _match_span(pattern, result, match)
                    if span is not None:
                        spans.append((span[0], span[1], '[REDACTED]'))
                result, matches = _restore_original(result, spans)
            else:
                result, matches = pattern.subn('[REDACTED]', result)
            count += matches
        return result, count
    status_source = text if preserve_status else None
    spans = list(provider_spans)
    if has_format:
        for pattern in patterns:
            normalized, positions, found, _ = _sub_normalized(
                pattern, normalized, positions, status_source)
            spans.extend(found)
    # Normalization can remove an existing regex boundary (x + Cf + sk-...).
    # Preserve raw matches too; union their original spans before replacing so a
    # raw partial match cannot prevent normalization from masking the whole key.
    raw, raw_positions = text, range(len(text))
    for pattern in patterns:
        raw, raw_positions, found, _ = _sub_normalized(
            pattern, raw, raw_positions, status_source)
        spans.extend(found)
    return _restore_original(text, spans, collect)


def redact(text, state, *, preserve_status=False):
    if not isinstance(text, str):
        raise ValueError('secret filter input must be text')
    preserve_status = preserve_status and ': ' in text and '.' in text
    normalized_positions = []
    probe = _without_format(text, normalized_positions)
    prepared = probe, normalized_positions
    early_curl = []
    # Find curl credentials before another mask can consume an argument's quote.
    # Both the command and a user option must survive format-character removal.
    if 'curl' in probe.lower() and re.search(r'(?i)[ \t]-(?:u[ \t]|-user[ \t=])', probe):
        _redact(text, (_CURL_USER,), collect=early_curl.extend, prepared=prepared)
    # Find provider tokens before sequential substitutions can hide part of one.
    provider_spans = _token_spans(text, range(len(text)), provider_patterns=_PROVIDER_TOKEN_PATTERNS)
    if len(probe) != len(text):
        provider_spans.extend(_token_spans(probe, normalized_positions,
                                          provider_patterns=_PROVIDER_TOKEN_PATTERNS))
    literals = _custom_literals(state)
    if not early_curl and not provider_spans:
        return _redact_secrets(text, literals, preserve_status, prepared=prepared)

    # Run the existing sequence as well: earlier masks can shorten arguments or
    # cover more of a credential than the curl pattern. Merge in original coordinates.
    def scan(provider_spans=()):
        spans = []
        positions = range(len(text))

        def collect(masks):
            nonlocal positions
            mapped, end = [], 0
            for start, stop, value in masks:
                spans.append((positions[start], positions[stop - 1] + 1, value))
                mapped.extend(positions[end:start])
                mapped.extend([positions[start]] * len(value))
                end = stop
            mapped.extend(positions[end:])
            positions = mapped

        previous = _redact_secrets(text, literals, preserve_status, collect,
                                   prepared=prepared, provider_spans=provider_spans)
        return previous, spans

    def covered_size(masks):
        return sum(stop - start for start, stop, _ in masks)

    previous, spans = scan()
    baseline_masks = []
    _restore_original(text, spans, baseline_masks.extend)
    curl_masks = []
    curl_result = _restore_original(text, baseline_masks + early_curl, curl_masks.extend)
    if covered_size(curl_masks) == covered_size(baseline_masks):
        curl_result = previous
    if not provider_spans:
        return curl_result

    # Provider masks can hide part of a Basic credential or custom literal, or
    # expose a new match. Preserve both substitution sequences before restoring.
    provider_result, spans_with_providers = scan(provider_spans)
    provider_masks = []
    _restore_original(text, spans_with_providers, provider_masks.extend)
    combined_masks = []
    result = _restore_original(text, curl_masks + provider_masks, combined_masks.extend)
    # An identical rendered string can leave different copies of repeated text
    # visible. Reuse a result only if it covers the full union of positions.
    combined_size = covered_size(combined_masks)
    if combined_size == covered_size(provider_masks):
        return provider_result
    if combined_size == covered_size(curl_masks):
        return curl_result
    return result


def _redact_secrets(text, literals, preserve_status, collect=None, *, prepared=None, provider_spans=()):
    result, count = _redact(text, BUILTIN_PATTERNS, preserve_status, collect=collect,
                            prepared=prepared, provider_spans=provider_spans)
    basic_spans = []
    def redact_basic(match):
        nonlocal count
        try:
            decoded = base64.b64decode(match[1], validate=True)
        except (ValueError, binascii.Error):
            return match[0]
        if b':' not in decoded:
            return match[0]
        if collect is not None:
            basic_spans.append((*match.span(), '[REDACTED]'))
        count += 1
        return '[REDACTED]'

    result = _BASIC_AUTH.sub(redact_basic, result)
    if basic_spans:
        collect(basic_spans)
    literal_probe = prepared if count == 0 else None
    for literal in literals:
        normalized = _without_format(literal)
        if (len(normalized) >= 4 and '[REDACTED]' not in normalized
                and normalized not in '[REDACTED]'):
            if literal_probe is None:
                positions = []
                literal_probe = _without_format(result, positions), positions
            result, matches = _redact(result, (re.compile(re.escape(normalized)),), collect=collect,
                                      prepared=literal_probe)
        else:
            # Unsafe normalized values must retain only their original exact match.
            matches = result.count(literal)
            if matches:
                if collect is not None:
                    collect([(m.start(), m.end(), '[REDACTED]')
                             for m in re.finditer(re.escape(literal), result)])
                result = result.replace(literal, '[REDACTED]')
        if matches:
            literal_probe = None
        count += matches
    return result, count


def secret_field(value, state, field, key=None):
    """Name the first string in a request (keys included) that holds a recognized secret.

    Pure: the same detectors as redact(), nothing is recorded or written. Returns None when
    the request is clean; the secret itself is never part of the answer. Like the metadata
    filter's facts walk, a string is also read with the nearest object key in front of it
    (`password: ...`, plain and JSON-quoted), and list elements keep that key. A recovery
    phrase split over several strings (a list, a numbered map, one key per word) is found
    by reading all the values together once, see recovery_phrase_paths().
    """
    found = _secret_field(value, state, field, key)
    if found is None and not isinstance(value, str):
        runs = recovery_phrase_paths(value)
        if not runs:
            return None
        # Name the innermost field that holds the whole phrase (the list, the map).
        shared = runs[0][0]
        for path in runs[0][1:]:
            while path[:len(shared)] != shared:
                shared = shared[:-1]
        node, found = value, field
        for part in shared:
            found = (f'{found}[{part}]' if isinstance(node, (list, tuple))
                     else (found + '.' if found else '') + (str(part) or "''"))
            node = node[part]
    # A hit is never an empty name: a caller tests the answer for truth, and a phrase split
    # over two top-level fields of a request has no field of its own.
    return None if found is None else found or 'the request'


def _secret_field(value, state, field, key=None):
    if isinstance(value, str):
        candidates = [value] if key is None else [
            value, key + ': ' + value, key + ': ' + json.dumps(value, ensure_ascii=False)]
        return field if any(redact(text, state)[1] for text in candidates) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number lands in front matter as `password: 123456789`.
        return field if key is not None and redact(key + ': ' + json.dumps(value), state)[1] else None
    if isinstance(value, dict):
        for name, item in value.items():
            if _secret_field(name, state, 'key'):
                # A field name is shown to the caller: never spell out a secret used as one.
                return (field or 'the request') + ' (an object key)'
            found = _secret_field(item, state, (field + '.' if field else '') + (str(name) or "''"),
                                  name if isinstance(name, str) else None)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = _secret_field(item, state, f'{field}[{index}]', key)
            if found:
                return found
    return None


def recovery_phrase_paths(value, sequences=(list, tuple)):
    """Recovery phrases split over the string values of a structured value, as paths.

    Returns one list per phrase found, holding the path (a tuple of keys and indexes) of
    every string the phrase touches; empty when there is none. See recovery_phrase_spans()."""
    return [[path for path, _, _ in run] for run in recovery_phrase_spans(value, sequences)]


def _numbered(name):
    """A numbered key (`w1`, `kelime_2`, `3`) with its number left out, else None."""
    name = str(name)
    return _PHRASE_NUMBERED.sub('#', name) if _PHRASE_NUMBERED.search(name) else None


def recovery_phrase_spans(value, sequences=(list, tuple)):
    """Recovery phrases split over the string values of a structured value.

    A phrase sent one word per list element, per numbered key or per object is in no
    single string. Here every string value (object keys left out; an empty one, or one
    that is only a number, is a list number and is skipped) is read in order, one per
    line, and the phrase detector runs once over that text, whatever the nesting depth.
    An object key on the path of the values counts as a label (`seed: [...]`), and the
    edges of a list or map that holds twelve words or more are seams: a phrase sent as its
    own list is found next to sibling tags or enum values.
    Returns one list per phrase found, holding (path, start, end) for every string the
    phrase touches: the path is a tuple of keys and indexes, start:end the part of that
    string the phrase covers. Empty when there is none. Pure and linear."""
    leaves, sizes, stack, holders, groups = [], [0], [((), value, False, None)], [], []
    boxes = 0
    while stack:
        path, item, named, group = stack.pop()
        if path is None:  # the end of a container: item is the index of its first leaf
            holders.append((item, len(leaves)))
        elif isinstance(item, str):
            bare = item.strip()
            if bare and not bare.isdecimal():
                leaves.append((path, item, named))
                groups.append(group)
                sizes.append(sizes[-1] + len(_PHRASE_TOKEN.findall(item)))
        elif isinstance(item, dict):
            # The plain values of a map form one group, its numbered keys (`w1`, `2`) another.
            boxes += 1
            stack.append((None, len(leaves), False, None))
            stack.extend(((*path, name), child,
                          named or (isinstance(name, str) and bool(_PHRASE_LABEL.search(name))),
                          (boxes, _numbered(name)))
                         for name, child in reversed(item.items()))
        elif isinstance(item, sequences):
            boxes += 1
            stack.append((None, len(leaves), False, None))
            stack.extend(((*path, index), child, named, (boxes, None))
                         for index, child in reversed(list(enumerate(item))))
    if len(leaves) < 2:
        return []
    # The lists and maps of twelve words or more, as leaf ranges (a few at most in real
    # facts; past _PHRASE_HOLDERS a value is read as one run, as before).
    holders = sorted({(first, end) for first, end in holders
                      if sizes[end] - sizes[first] >= _PHRASE_MIN_WORDS})
    if len(holders) > _PHRASE_HOLDERS:
        holders = []
    held = [frozenset(n for n, (first, stop) in enumerate(holders) if first <= leaf < stop)
            for leaf in range(len(leaves))] if holders else None
    starts, offset = [], 0
    for _, text, _ in leaves:
        starts.append(offset)
        offset += len(text) + 1
    joined = '\n'.join(text for _, text, _ in leaves)
    positions = []
    probe = _without_format(joined, positions)

    def touched(start, end):
        """(leaf index, start, end in the leaf) for a span of the probe."""
        if positions:
            start, end = positions[start], positions[end - 1] + 1
        index = bisect.bisect_right(starts, start) - 1
        while index < len(leaves) and starts[index] < end:
            yield index, max(start - starts[index], 0), min(end - starts[index], len(leaves[index][1]))
            index += 1

    def labelled(start, end):
        return any(leaves[index][2] for index, _, _ in touched(start, end))

    def holding(start, end):
        """The lists and maps (indexes into holders) that hold the word start:end of the
        probe, and the group of its value."""
        leaf = bisect.bisect_right(starts, positions[start] if positions else start) - 1
        return (frozenset() if held is None else held[leaf]), groups[leaf]

    return [[(leaves[index][0], low, high) for index, low, high in touched(*match.span())]
            for match in _RECOVERY_PHRASE.finditer(probe, labelled, holding)]


# The BIP39 English wordlist (2048 words, bitcoin/bips bip-0039/english.txt). Its
# newline-joined form hashes to SHA-256 2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda;
# a test checks it.
_BIP39_ENGLISH = """
abandon ability able about above absent absorb abstract absurd abuse access accident account
accuse achieve acid acoustic acquire across act action actor actress actual adapt add addict
address adjust admit adult advance advice aerobic affair afford afraid again age agent agree
ahead aim air airport aisle alarm album alcohol alert alien all alley allow almost alone alpha
already also alter always amateur amazing among amount amused analyst anchor ancient anger angle
angry animal ankle announce annual another answer antenna antique anxiety any apart apology
appear apple approve april arch arctic area arena argue arm armed armor army around arrange
arrest arrive arrow art artefact artist artwork ask aspect assault asset assist assume asthma
athlete atom attack attend attitude attract auction audit august aunt author auto autumn average
avocado avoid awake aware away awesome awful awkward axis baby bachelor bacon badge bag balance
balcony ball bamboo banana banner bar barely bargain barrel base basic basket battle beach bean
beauty because become beef before begin behave behind believe below belt bench benefit best
betray better between beyond bicycle bid bike bind biology bird birth bitter black blade blame
blanket blast bleak bless blind blood blossom blouse blue blur blush board boat body boil bomb
bone bonus book boost border boring borrow boss bottom bounce box boy bracket brain brand brass
brave bread breeze brick bridge brief bright bring brisk broccoli broken bronze broom brother
brown brush bubble buddy budget buffalo build bulb bulk bullet bundle bunker burden burger burst
bus business busy butter buyer buzz cabbage cabin cable cactus cage cake call calm camera camp
can canal cancel candy cannon canoe canvas canyon capable capital captain car carbon card cargo
carpet carry cart case cash casino castle casual cat catalog catch category cattle caught cause
caution cave ceiling celery cement census century cereal certain chair chalk champion change
chaos chapter charge chase chat cheap check cheese chef cherry chest chicken chief child chimney
choice choose chronic chuckle chunk churn cigar cinnamon circle citizen city civil claim clap
clarify claw clay clean clerk clever click client cliff climb clinic clip clock clog close cloth
cloud clown club clump cluster clutch coach coast coconut code coffee coil coin collect color
column combine come comfort comic common company concert conduct confirm congress connect
consider control convince cook cool copper copy coral core corn correct cost cotton couch
country couple course cousin cover coyote crack cradle craft cram crane crash crater crawl crazy
cream credit creek crew cricket crime crisp critic crop cross crouch crowd crucial cruel cruise
crumble crunch crush cry crystal cube culture cup cupboard curious current curtain curve cushion
custom cute cycle dad damage damp dance danger daring dash daughter dawn day deal debate debris
decade december decide decline decorate decrease deer defense define defy degree delay deliver
demand demise denial dentist deny depart depend deposit depth deputy derive describe desert
design desk despair destroy detail detect develop device devote diagram dial diamond diary dice
diesel diet differ digital dignity dilemma dinner dinosaur direct dirt disagree discover disease
dish dismiss disorder display distance divert divide divorce dizzy doctor document dog doll
dolphin domain donate donkey donor door dose double dove draft dragon drama drastic draw dream
dress drift drill drink drip drive drop drum dry duck dumb dune during dust dutch duty dwarf
dynamic eager eagle early earn earth easily east easy echo ecology economy edge edit educate
effort egg eight either elbow elder electric elegant element elephant elevator elite else embark
embody embrace emerge emotion employ empower empty enable enact end endless endorse enemy energy
enforce engage engine enhance enjoy enlist enough enrich enroll ensure enter entire entry
envelope episode equal equip era erase erode erosion error erupt escape essay essence estate
eternal ethics evidence evil evoke evolve exact example excess exchange excite exclude excuse
execute exercise exhaust exhibit exile exist exit exotic expand expect expire explain expose
express extend extra eye eyebrow fabric face faculty fade faint faith fall false fame family
famous fan fancy fantasy farm fashion fat fatal father fatigue fault favorite feature february
federal fee feed feel female fence festival fetch fever few fiber fiction field figure file film
filter final find fine finger finish fire firm first fiscal fish fit fitness fix flag flame
flash flat flavor flee flight flip float flock floor flower fluid flush fly foam focus fog foil
fold follow food foot force forest forget fork fortune forum forward fossil foster found fox
fragile frame frequent fresh friend fringe frog front frost frown frozen fruit fuel fun funny
furnace fury future gadget gain galaxy gallery game gap garage garbage garden garlic garment gas
gasp gate gather gauge gaze general genius genre gentle genuine gesture ghost giant gift giggle
ginger giraffe girl give glad glance glare glass glide glimpse globe gloom glory glove glow glue
goat goddess gold good goose gorilla gospel gossip govern gown grab grace grain grant grape
grass gravity great green grid grief grit grocery group grow grunt guard guess guide guilt
guitar gun gym habit hair half hammer hamster hand happy harbor hard harsh harvest hat have hawk
hazard head health heart heavy hedgehog height hello helmet help hen hero hidden high hill hint
hip hire history hobby hockey hold hole holiday hollow home honey hood hope horn horror horse
hospital host hotel hour hover hub huge human humble humor hundred hungry hunt hurdle hurry hurt
husband hybrid ice icon idea identify idle ignore ill illegal illness image imitate immense
immune impact impose improve impulse inch include income increase index indicate indoor industry
infant inflict inform inhale inherit initial inject injury inmate inner innocent input inquiry
insane insect inside inspire install intact interest into invest invite involve iron island
isolate issue item ivory jacket jaguar jar jazz jealous jeans jelly jewel job join joke journey
joy judge juice jump jungle junior junk just kangaroo keen keep ketchup key kick kid kidney kind
kingdom kiss kit kitchen kite kitten kiwi knee knife knock know lab label labor ladder lady lake
lamp language laptop large later latin laugh laundry lava law lawn lawsuit layer lazy leader
leaf learn leave lecture left leg legal legend leisure lemon lend length lens leopard lesson
letter level liar liberty library license life lift light like limb limit link lion liquid list
little live lizard load loan lobster local lock logic lonely long loop lottery loud lounge love
loyal lucky luggage lumber lunar lunch luxury lyrics machine mad magic magnet maid mail main
major make mammal man manage mandate mango mansion manual maple marble march margin marine
market marriage mask mass master match material math matrix matter maximum maze meadow mean
measure meat mechanic medal media melody melt member memory mention menu mercy merge merit merry
mesh message metal method middle midnight milk million mimic mind minimum minor minute miracle
mirror misery miss mistake mix mixed mixture mobile model modify mom moment monitor monkey
monster month moon moral more morning mosquito mother motion motor mountain mouse move movie
much muffin mule multiply muscle museum mushroom music must mutual myself mystery myth naive
name napkin narrow nasty nation nature near neck need negative neglect neither nephew nerve nest
net network neutral never news next nice night noble noise nominee noodle normal north nose
notable note nothing notice novel now nuclear number nurse nut oak obey object oblige obscure
observe obtain obvious occur ocean october odor off offer office often oil okay old olive
olympic omit once one onion online only open opera opinion oppose option orange orbit orchard
order ordinary organ orient original orphan ostrich other outdoor outer output outside oval oven
over own owner oxygen oyster ozone pact paddle page pair palace palm panda panel panic panther
paper parade parent park parrot party pass patch path patient patrol pattern pause pave payment
peace peanut pear peasant pelican pen penalty pencil people pepper perfect permit person pet
phone photo phrase physical piano picnic picture piece pig pigeon pill pilot pink pioneer pipe
pistol pitch pizza place planet plastic plate play please pledge pluck plug plunge poem poet
point polar pole police pond pony pool popular portion position possible post potato pottery
poverty powder power practice praise predict prefer prepare present pretty prevent price pride
primary print priority prison private prize problem process produce profit program project
promote proof property prosper protect proud provide public pudding pull pulp pulse pumpkin
punch pupil puppy purchase purity purpose purse push put puzzle pyramid quality quantum quarter
question quick quit quiz quote rabbit raccoon race rack radar radio rail rain raise rally ramp
ranch random range rapid rare rate rather raven raw razor ready real reason rebel rebuild recall
receive recipe record recycle reduce reflect reform refuse region regret regular reject relax
release relief rely remain remember remind remove render renew rent reopen repair repeat replace
report require rescue resemble resist resource response result retire retreat return reunion
reveal review reward rhythm rib ribbon rice rich ride ridge rifle right rigid ring riot ripple
risk ritual rival river road roast robot robust rocket romance roof rookie room rose rotate
rough round route royal rubber rude rug rule run runway rural sad saddle sadness safe sail salad
salmon salon salt salute same sample sand satisfy satoshi sauce sausage save say scale scan
scare scatter scene scheme school science scissors scorpion scout scrap screen script scrub sea
search season seat second secret section security seed seek segment select sell seminar senior
sense sentence series service session settle setup seven shadow shaft shallow share shed shell
sheriff shield shift shine ship shiver shock shoe shoot shop short shoulder shove shrimp shrug
shuffle shy sibling sick side siege sight sign silent silk silly silver similar simple since
sing siren sister situate six size skate sketch ski skill skin skirt skull slab slam sleep
slender slice slide slight slim slogan slot slow slush small smart smile smoke smooth snack
snake snap sniff snow soap soccer social sock soda soft solar soldier solid solution solve
someone song soon sorry sort soul sound soup source south space spare spatial spawn speak
special speed spell spend sphere spice spider spike spin spirit split spoil sponsor spoon sport
spot spray spread spring spy square squeeze squirrel stable stadium staff stage stairs stamp
stand start state stay steak steel stem step stereo stick still sting stock stomach stone stool
story stove strategy street strike strong struggle student stuff stumble style subject submit
subway success such sudden suffer sugar suggest suit summer sun sunny sunset super supply
supreme sure surface surge surprise surround survey suspect sustain swallow swamp swap swarm
swear sweet swift swim swing switch sword symbol symptom syrup system table tackle tag tail
talent talk tank tape target task taste tattoo taxi teach team tell ten tenant tennis tent term
test text thank that theme then theory there they thing this thought three thrive throw thumb
thunder ticket tide tiger tilt timber time tiny tip tired tissue title toast tobacco today
toddler toe together toilet token tomato tomorrow tone tongue tonight tool tooth top topic
topple torch tornado tortoise toss total tourist toward tower town toy track trade traffic
tragic train transfer trap trash travel tray treat tree trend trial tribe trick trigger trim
trip trophy trouble truck true truly trumpet trust truth try tube tuition tumble tuna tunnel
turkey turn turtle twelve twenty twice twin twist two type typical ugly umbrella unable unaware
uncle uncover under undo unfair unfold unhappy uniform unique unit universe unknown unlock until
unusual unveil update upgrade uphold upon upper upset urban urge usage use used useful useless
usual utility vacant vacuum vague valid valley valve van vanish vapor various vast vault vehicle
velvet vendor venture venue verb verify version very vessel veteran viable vibrant vicious
victory video view village vintage violin virtual virus visa visit visual vital vivid vocal
voice void volcano volume vote voyage wage wagon wait walk wall walnut want warfare warm warrior
wash wasp waste water wave way wealth weapon wear weasel weather web wedding weekend weird
welcome west wet whale what wheat wheel when where whip whisper wide width wife wild will win
window wine wing wink winner winter wire wisdom wise wish witness wolf woman wonder wood wool
word work world worry worth wrap wreck wrestle wrist write wrong yard year yellow you young
youth zebra zero zone zoo
"""
