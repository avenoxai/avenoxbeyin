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
_TURKISH_NAME = r"(?:parola(?:sı)?|(?:şifre|sifre)m?)"
# A camelCase prefix needs no underscore: an upper-case letter marks the seam
# (authToken, dbPassword, stripeSecretKey). The check is case-sensitive, so
# tokenizer, maxTokens and passwordHash stay text, as do glued upper-case names
# such as MYSECRET.
_SECRET_NAME = (r"(?!(?:pad|eos|bos|unk|sep|cls|mask)_?token(?a:(?![a-z0-9_])))"
                r"(?:(?a:[a-z_][a-z0-9_]*_|_)|(?-i:[a-z][a-zA-Z0-9]*(?=[A-Z])))?"
                r"(?:api[_ -]?key|access[_ -]?token|token|secret(?:[_ -]?access)?[_ -]?key"
                r"|private[_ -]?key|(?:client|encryption|signing|master)[_ -]?(?:key|secret)"
                r"|(?:account|shared[_ -]?access)[_ -]?key"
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
# A quoted value is read as in 3.17.0, from its opening quote through the
# last quote of its token, except where its own closing quote is clear from
# the structure alone: compact JSON ({"password":"...","user":"..."}) then
# keeps the fields after it. No quoting language is modelled. A closing quote
# is one that no language reads as escaped: it does not follow a backslash, a
# backtick or another quote, it is not doubled (a run of 1 or 3
# quotes) and a separator follows it: a space, the end, a comma, a semicolon
# or a closing bracket. In the JSON form Jev scans, the closing quote carries
# the backslashes of the opening one, and an escaped line break or the end of
# the enclosing string also follows it. A value that is complete and shorter
# than eight characters there stays text, as it does in 3.17.0 when no other
# field follows; any other shape (a quote glued to more text, an escape this
# rule does not know, no closing quote) falls back to the 3.17.0 reading, so
# the mask never ends before the one 3.17.0 drew except at such a separator.
_BASE_QUOTED_VALUE = r"""\\{0,8}["\']\S{8,}\\{0,8}["\']"""
_FREE_QUOTE = r"""(?<![\\\x60"'])"""
_STRUCTURAL_END = r"""(?=[,;)\]}]|\s|\Z)"""


def _quoted_values():
    """The guard that keeps a short complete quoted value as text, and the rule.

    A value opened by one quote closes with a run of 1 or 3, one opened by
    a run of three (a Python or TOML string) only with a run of 3; any other
    opening run is read as in 3.17.0. An even run of backslashes may stand
    before the closing quote (escaped backslashes, in pairs of the depth's
    width in the JSON form): every language reads that quote as a closing one,
    whatever stands before the run. A short value is one that 3.17.0 would
    not mask had it ended there: fewer than eight characters between the
    outer quotes, the backslashes of the closing quote included. The short
    rule knows every closing quote of a one-quote value, so the first one
    after it is at least eight characters away.
    """
    values, short = [], []
    marks = [(quote, 0, _STRUCTURAL_END) for quote in '"\'']
    # The JSON form nests up to three levels (a command in a JSON string in a
    # card, 1, 3 or 7 backslashes before a quote); any other depth is read as
    # in 3.17.0. A line break of the text that holds the value carries one
    # backslash more than a quote one level up (\n beside \", \\n beside \\\"),
    # and a quote with fewer backslashes ends the enclosing string.
    marks += [(r"\\{%d}" % depth + '"', depth,
               r"(?=[,;)\]}]|\s|\Z|\\{%d}[nrt]|\\{0,%d}" % ((depth + 1) // 2, depth - 1) + '")')
              for depth in (1, 3, 7)]
    for mark, depth, end in marks:
        single, alone, pair = mark + "(?!" + mark + ")", "(?!" + mark + ")", r"\\{%d}" % (2 * depth + 2)

        def close(closing, pairs=None):
            run = ("(?:" + pair + ")*" if pairs is None else pair * pairs)
            before = (_FREE_QUOTE + closing + "|" + r"(?<!\\)(?:" + pair + ")+" + closing
                      if pairs is None else (r"(?<!\\)" if pairs else _FREE_QUOTE) + run + closing)
            return "(?:" + before + ")" + alone + end

        triple = mark * 3
        values.append(single + r"\S*?" + close(mark + "(?:" + mark * 2 + ")?"))
        values.append(triple + alone + r"\S{%d,}?" % (8 - depth) + close(triple))
        short.append(mark * 2 + alone + end)
        # A value made only of one quote mark (an empty Python, PowerShell or
        # shell string) holds nothing to hide where 3.17.0 could not read on
        # either: before a space, the end or, in the JSON form, a line break
        # or the end of the enclosing string. Before a comma it may open a
        # string ("""",...), so it is read as above.
        short.append("(?:" + mark + "){2,24}" + alone + (
            r"(?=\s|\Z)" if not depth else
            r"(?=\s|\Z|\\{%d}[nrt]|\\{0,%d}" % ((depth + 1) // 2, depth - 1) + '")'))
        for closing, extra in ((mark, 0), (triple, 2 * depth + 2)):
            for pairs in range(4):
                room = 7 - depth - extra - pairs * (2 * depth + 2)
                if room >= 0:
                    short.append(single + r"\S{0,%d}?" % room + close(closing, pairs))
    return "(?!(?:" + "|".join(short) + "))", "|".join(values) + "|" + _BASE_QUOTED_VALUE


_SHORT_QUOTED_GUARD, _QUOTED_ALTERNATIVES = _quoted_values()
_QUOTED_VALUE = _SHORT_QUOTED_GUARD + "(?:" + _QUOTED_ALTERNATIVES + ")"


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
# A short complete quoted value stays text in the JSON form too
# ("password":"kisa"), as it does in the note; the unquoted rule does not
# read it either.
_SECRET_VALUE = (_SHORT_QUOTED_GUARD + "(?:" + _QUOTED_ALTERNATIVES + "|" + _EMPTY_ASSIGNMENT
                 + _backtick_span() + "|" + _unquoted_value() + ")")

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
# The name, the separator and the value share a line. Any space that is not a
# line break may stand around the separator (a no-break space from macOS
# Option+Space or a web copy, the narrow space French puts before a colon).
# The value may move to the next line, or past blank lines, only when it
# has a digit, as a space-separated setx value does, and either that line is
# indented, as in YAML, or the value is the only word on it, as a password
# copied under its label is. A heading or label that ends its line ("## API
# key:", "Token:") keeps a next line of prose, and a setext underline and a
# definition list ("Password\n: ...") keep theirs. Jev scans the JSON form,
# where a line break is \n and a tab \t, so that form is read the same way and
# a value never starts with an escaped line break.
_SPACE = r"[^\S\r\n]"
_LINE_BREAK = r"(?:\r\n?|\n|(?:\\{1,8}r)?\\{1,8}n)"
_NEXT_WORD = r"(?:[^\s\\]|\\(?![nrt]))"
_VALUE_GAP = (_SPACE + "*(?:" + _LINE_BREAK + "(?:" + _SPACE + "*" + _LINE_BREAK + ")*"
              + r"(?=(?:" + _SPACE + r"|\\{1,8}t)*" + _NEXT_WORD + r"*\d)"
              + "(?:(?:" + _SPACE + r"|\\{1,8}t)+|(?=" + _NEXT_WORD + "+" + _SPACE + "*(?:"
              + _LINE_BREAK + r"|\Z))))?(?!\\{1,8}[nr])")
_ASSIGNMENT = re.compile(
    r"""(?i)""" + _NAME_START + r"""(?:\\{0,8}["\']?""" + _SECRET_NAME +
    r"""(?:\\{0,8}["\']\]|\\{0,8}["\']?))""" + _SPACE + r"""*(?::=|=>|[:=])""" + _VALUE_GAP
    + _SECRET_VALUE)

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


_PRIVATE_KEY_LABEL = r"[A-Z0-9 ]*(?:PRIVATE KEY(?: BLOCK)?|SECRET KEY BLOCK)"
# One character of a URL password that may hold @, #, ? or /: no space, no
# quote, no /@ path segment and no start of a following NAME= or scheme: field.
_URL_PASSWORD_RUN = r"(?:(?!/@|[;,][A-Za-z_][A-Za-z0-9_.+-]*[=:])[^\s\x22\x27])"


BUILTIN_PATTERNS = (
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
    # URL userinfo. A pasted connection string often holds a raw @, #, ? or /
    # in the password (P@ss#2024); those branches read on to an @ that a host
    # follows, and the host must end at a port, a path, a space or the end.
    # The first @ whose host looks like one (a dot, localhost or a port) ends
    # the password, so a later @ in the path or query (repo.git@v2, ?email=a@b)
    # stays text; otherwise the last @ in the word does. A port before a path
    # ("localhost:3000/@vite/client") and an IPv6 host stay text: the branch
    # needs a character other than a digit before the first /, ? or #. A path
    # segment that opens with @ (/@vite, /@user) is never part of a password,
    # whatever stands in the port (:PORT, :${PORT}). A user part that holds @
    # is an scp-style git address there (git@host:org/repo.git@v1), so these
    # branches take no @ before the colon. A port ends the host only before a
    # path, a separator or a quote, so P@ss:1234@host is one password. The run
    # stays inside its own string: it crosses no quote and no ,NAME= or ;NAME=
    # field, so a bare service host (@db/app) in compact JSON or an env line
    # never pulls the mask into the next field. An e-mail user name (SMTP,
    # IMAP) takes a #, ? password that holds no / or @. The first branch does
    # not stop at an @ that another @ follows before the path: a piece of the
    # password (P@ss.w0rd"x@host, Pa@ss:5432,x@host) is not the host, and the
    # later branches read on to the last @.
    re.compile(r"(?<=://)(?!\[)(?:"
               r"[^/\s?#:@]*:(?=[^/\s?#]*[^/\s?#0-9])" + _URL_PASSWORD_RUN + r"{1,256}?(?<!/)"
               r"(?!@[^\s/?#@]*@)"
               r"(?=@(?:(?i:localhost)(?![^\s@/?#:])|[^\s@/?#:]{0,254}\.|[^\s@/?#:]{1,255}:[0-9]))"
               r"(?=@[^\s@/?#:\x22\x27]{1,255}(?::[0-9]{1,5}(?=[/?#,;\x22\x27)>\]\\]|\s|\Z)"
               r"|(?=[/?#\x22\x27]|\s|\Z)))"
               r"|[^/\s?#:@]*:(?=[^/\s?#]*[^/\s?#0-9])" + _URL_PASSWORD_RUN + r"{1,256}(?<!/)"
               r"(?=@[^\s@/?#:]{1,255}(?:[:/?#]|\s|\Z))"
               r"|[^/\s?#:@]+@[^/\s?#:@]+:(?=[^\s/@?#\x22\x27]*[^\s/@?#0-9\x22\x27])"
               r"(?=[^\s/@\x22\x27]*[#?])[^\s/@\x22\x27]{1,256}"
               r"(?=@[^\s@/?#:]{1,255}(?:[:/?#]|\s|\Z))"
               r"|[^/\s?#:]*:[^/\s?#]*(?=@[^/\s?#@]+))"),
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
    # OpenPGP armor names a secret key PGP PRIVATE KEY BLOCK (older tools:
    # PGP SECRET KEY BLOCK); public keys, signatures and messages stay text.
    re.compile(r"-----BEGIN (?P<keytype>" + _PRIVATE_KEY_LABEL + r")-----"
               r"(?:(?!-----(?:BEGIN|END) )[\s\S])*"
               r"-----END (?P=keytype)-----"),
    # Match PEM body lines locally, independent of whether the trailer is present.
    # A second header or a prose line cannot pull the scan into the next block.
    # OpenPGP adds armor headers (Version:, Comment:) and a =CRC line.
    re.compile(r"-----BEGIN " + _PRIVATE_KEY_LABEL + r"-----"
               r"(?:[ \t]*\r?\n[ \t]*(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset"
               r"|MessageID):[^\r\n]*){0,8}"
               r"(?:[ \t]*\r?\n(?=[ \t]*\r?\n))?"
               r"(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/]{4,}={0,2}(?=[ \t]*(?:\r?\n|\Z)))*"
               r"(?:[ \t]*\r?\n[ \t]*=[A-Za-z0-9+/]{4}(?=[ \t]*(?:\r?\n|\Z)))?"
               r"(?:[ \t]*\r?\n[ \t]*-----END " + _PRIVATE_KEY_LABEL + r"-----)?"),
    # A PuTTY .ppk file holds its private key as the base64 lines after
    # Private-Lines: N; the public lines and the MAC line stay.
    _prefixed(r"Private-Lines:", r"[ \t]*[0-9]{1,4}"
              r"(?:[ \t]*\r?\n[ \t]*[A-Za-z0-9+/]{4,}={0,2}(?=[ \t]*(?:\r?\n|\Z)))+"),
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
    (`password: ...`, plain and JSON-quoted), and list elements keep that key.
    """
    if isinstance(value, str):
        candidates = [value] if key is None else [
            value, key + ': ' + value, key + ': ' + json.dumps(value, ensure_ascii=False)]
        return field if any(redact(text, state)[1] for text in candidates) else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number lands in front matter as `password: 123456789`.
        return field if key is not None and redact(key + ': ' + json.dumps(value), state)[1] else None
    if isinstance(value, dict):
        for name, item in value.items():
            if secret_field(name, state, 'key'):
                # A field name is shown to the caller: never spell out a secret used as one.
                return (field or 'the request') + ' (an object key)'
            found = secret_field(item, state, (field + '.' if field else '') + (str(name) or "''"),
                                 name if isinstance(name, str) else None)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = secret_field(item, state, f'{field}[{index}]', key)
            if found:
                return found
    return None
