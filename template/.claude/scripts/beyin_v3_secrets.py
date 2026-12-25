"""Opt-in local secret redaction for user-authored V3 write commands.

Known patterns and safe custom literals are scanned in raw and normalized text
(including code blocks), redacting the union of original spans. Normalization reads
the text as a reader sees it: format and other default-ignorable characters, the
blank Braille cell and Markdown escapes of token punctuation are dropped, and numeric
character references for printable characters and blanks are decoded. This is not
exhaustive for combined boundary/interior obfuscations: normalization can remove
a boundary while the raw pattern sees only part of an interrupted token.
Arbitrary base64 is not decoded: an invisible character must not hide a secret,
and normalization must not turn a short or placeholder literal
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

try:
    from beyin_v3_files import names_file
except ImportError:  # not beside this module: an interrupted update, or a load by path
    def names_file(_name):
        return lambda read: read
from beyin_v3_secret_health import OutsideSecretRefused, health, record, refusal
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile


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
# A Turkish key label names what the key is for: API anahtarı, erişim anahtarı,
# gizli anahtar, özel anahtar, with the possessive of the consonant-final stem
# (anahtarım, anahtarınız), and a token label takes the same possessive
# (token'ım, tokenim, erişim tokeni). A bare anahtar stays text: "Anahtar
# kelime" is a keyword, and genel or açık anahtar is a public key.
_TURKISH_POSSESSIVE = r"[ıi](?:m[ıi]z|n[ıi]z|m|n)?"
_TURKISH_NAME = (r"(?:(?:parola|şifre|sifre)(?:s[ıi]|m[ıi]z|n[ıi]z|m|n)?"
                 r"|(?:api|erişim|erisim|gizli|özel|ozel)[ _-]?anahtar(?:" + _TURKISH_POSSESSIVE + ")?"
                 r"|token['\u2019]?" + _TURKISH_POSSESSIVE + ")")
# Common spellings of a password outside the name list: the passphrase, an
# Azure API Management subscription key, the fixed PostgreSQL and MySQL client
# variables (PGPASSWORD, MYSQL_PWD), a *_PASS name after a prefix (SMTP_PASS,
# DB_PASS) and the ODBC Pwd= of a connection string. A bare pass and a bare
# pwd stay text: "pass" is a word, and PWD=/path is the working directory.
_CREDENTIAL_SPELLING = (r"pass[_ -]?phrase|subscription[_ -]?key|pgpassword|mysql_pwd"
                        r"|(?<=_)pass|(?<=;)pwd|(?<=;[ \t])pwd")
# Rails keeps its root secret in secret_key_base, so that suffix is part of the name.
# A camelCase prefix needs no underscore: an upper-case letter marks the seam
# (authToken, dbPassword, stripeSecretKey). The check is case-sensitive, so
# tokenizer, maxTokens and passwordHash stay text, as do glued upper-case names
# such as MYSECRET. The n of an escaped line break is no prefix: "\\nToken" is the bare name.
_SECRET_NAME = (r"(?!(?<=\\)(?-i:[nrt](?=[A-Z_])|[nr](?=[a-z])(?!ecovery)))(?!(?:pad|eos|bos|unk|sep|cls|mask)_?token(?a:(?![a-z0-9_])))"
                r"(?:(?a:[a-z_][a-z0-9_]*_|_)|(?-i:[a-z][a-zA-Z0-9]*(?=[A-Z])))?"
                r"(?:api[_ -]?key|access[_ -]?token|token|secret(?:[_ -]?access)?[_ -]?key(?:[_ -]?base)?"
                r"|private[_ -]?key|(?:client|encryption|signing|master)[_ -]?(?:key|secret)"
                r"|(?:account|shared[_ -]?access)[_ -]?key"
                r"|mnemonic(?:[_ -]?phrase)?|(?:seed|recovery)[_ -]?phrase"
                r"|secret|password|passwd|" + _CREDENTIAL_SPELLING + "|" + _TURKISH_NAME + ")")
# The name boundary is ASCII like the prefix. Unicode IGNORECASE lets [a-z] match
# the Turkish İ and ı, which hid the whole value of KİŞİSEL_API_KEY=... while
# MÜŞTERI_API_KEY=... was masked.
# An escaped line break before the name is a boundary as well: agents write "...\\nŞifre: V" inside
# a shell argument, and the n of the break is no part of the label.
_NAME_START = r"(?:(?a:(?<![a-z0-9_]))|(?-i:(?<=\\[nrt])))"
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
    opening run is read as in 3.17.0. No backslash may stand before the
    closing quote: an even run looks like escaped backslashes, but an outer
    string literal doubles a backslash too (a single quote JSON leaves as it
    is, a JSON text inside a JavaScript or Python single-quoted string), so
    the quote after it may be an escaped one, and the value is read as in
    3.17.0. A short value is one that 3.17.0 would not mask had it ended
    there: fewer than eight characters between the outer quotes, the
    backslashes of the closing quote included. The short rule knows every
    closing quote of a one-quote value, so the first one after it is at least
    eight characters away.
    """
    values, short = [], []
    marks = [(quote, 0, _STRUCTURAL_END) for quote in '"\'']
    # The JSON form nests up to three levels (a command in a JSON string in a
    # card, 1, 3 or 7 backslashes before a quote); any other depth is read as
    # in 3.17.0. A line break of the text that holds the value carries one
    # backslash more than a quote one level up (\n beside \", \\n beside \\\"),
    # and a quote with fewer backslashes ends the enclosing string.
    marks += [(r"\\{%d}" % depth + '"', depth,
               r"(?=[,;)\]}]|\s|\Z|\\{%d}(?-i:[nrt])|\\{0,%d}" % ((depth + 1) // 2, depth - 1) + '")')
              for depth in (1, 3, 7)]
    for mark, depth, end in marks:
        single, alone = mark + "(?!" + mark + ")", "(?!" + mark + ")"

        def close(closing):
            return _FREE_QUOTE + closing + alone + end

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
            r"(?=\s|\Z|\\{%d}(?-i:[nrt])|\\{0,%d}" % ((depth + 1) // 2, depth - 1) + '")'))
        for closing, extra in ((mark, 0), (triple, 2 * depth + 2)):
            room = 7 - depth - extra
            if room >= 0:
                short.append(single + r"\S{0,%d}?" % room + close(closing))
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
# How far a backtick setx value looks for its digit. SetEnvironmentVariable("NAME",value)
# needs no space before the value, so one run without a space can hold a match start at
# every repetition; an unbounded look to the end of the run made such a run quadratic.
# A value with no digit in its first 1024 characters is not a key.
_SETX_DIGIT_REACH = 1024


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
# a value never starts with an escaped line break (\n or \r\n). JSON writes
# these escapes in lower case, and a lone \r is a backslash and an r as
# written, so a value that opens with \r, \R or \N is the value itself.
_SPACE = r"[^\S\r\n]"
_LINE_BREAK = r"(?:\r\n?|\n|(?-i:(?:\\{1,8}r)?\\{1,8}n))"
_NEXT_WORD = r"(?:[^\s\\]|\\(?!(?-i:[nrt])))"
_VALUE_GAP = (_SPACE + "*(?:" + _LINE_BREAK + "(?:" + _SPACE + "*" + _LINE_BREAK + ")*"
              + r"(?=(?:" + _SPACE + r"|(?-i:\\{1,8}t))*" + _NEXT_WORD + r"*\d)"
              + "(?:(?:" + _SPACE + r"|(?-i:\\{1,8}t))+|(?=" + _NEXT_WORD + "+" + _SPACE + "*(?:"
              + _LINE_BREAK + r"|\Z))))?(?!(?-i:\\{1,8}n|\\{1,8}r\\{1,8}n))")
# Every label starts with a Unicode word character, including Turkish
# letters and an environment prefix's underscore. After a failed escaped
# quote, reject punctuation before trying all label alternatives again.
_ASSIGNMENT_SOURCE = (
    r"""(?i)""" + _NAME_START + r"""(?:\\{0,8}["\']?(?=\w)(?P<name>""" + _SECRET_NAME +
    r""")(?:\\{0,8}["\']\]|\\{0,8}["\']?))""" + _SPACE + r"""*(?::=|=>|(?P<sep>[:=]))""" + _VALUE_GAP
    + r"""(?P<value>""" + _SECRET_VALUE + r""")""")
_ASSIGNMENT = _pattern(_ASSIGNMENT_SOURCE)
# npm writes the name with a leading underscore: //registry.npmjs.org/:_authToken=X in .npmrc. A
# rule of its own that runs last (_redact_secrets): among the names above, its value could be the
# command or the label of another secret ("_authToken: redis-cli -a SECRET"), and one shared match
# would leave that secret visible. A variable or a template (${NPM_TOKEN}) in its place stays text.
_UNDERSCORE_SOURCE = _ASSIGNMENT_SOURCE.replace(_SECRET_NAME, "_" + _SECRET_NAME)
_UNDERSCORE_ASSIGNMENT = _pattern(_UNDERSCORE_SOURCE)
_LABEL = _pattern("(?i)" + _SECRET_NAME)
# A mask an earlier write left, in the quotes of its value. An open quote means more of the value follows.
_OLD_MASK = _pattern(r"""(\\{0,8}["'\x60]|)\[REDACTED\]\1""")
_UNDERSCORE_HINT = _pattern(r"_[a-z][A-Za-z0-9]*[A-Z]")
_ASSIGNMENTS = (_ASSIGNMENT, _UNDERSCORE_ASSIGNMENT)

# A label written with Markdown markup: **şifre:** V, **şifre**: V, __password:__ V,
# `token`: `V`, ***parola***: V, ==api_key:== V. The marks that close the label stand
# before or after the separator, where the rule above reads no value. The name, the gap
# and the value follow that rule; only the value is masked, so the opening marks keep
# their closing ones. Marks after the separator need a space or a line break behind them:
# marks glued to the value belong to it (`şifre:**V**`), and that form is read above.
# A mark run is capped, so a line of stars cannot make the scan quadratic. A single * or ~
# before = is an operator (token*=2), and == closes a highlight only when no third = stands
# beside it (password === confirm).
_LABEL_MARKS = r"(?:[*_~\x60]{1,6}(?:==(?!=))?|==(?!=)[*_~\x60]{0,6})"
# After = a backtick opens or closes code (API_KEY=`` value ``, "`API_KEY=` gerekli"), so
# only emphasis closes a label there; after : it closes one that a backtick opened.
_EMPHASIS_MARKS = r"(?:[*_~]{1,3}(?:==(?!=))?|==(?!=)[*_~]{0,3})"
_MARKS_END = r"(?=\s|(?-i:\\{1,8}[nrt]))"
_SEPARATOR_MARKS = (r"(?:(?(tick):" + _LABEL_MARKS + "|:" + _EMPHASIS_MARKS + ")|=(?!=)" + _EMPHASIS_MARKS
                    + ")" + _MARKS_END)
# A short qualifier may stand between the label and the separator ("Wi-Fi şifresi (misafir): V",
# "AWS Secret Access Key [None]: V", "Şifre 2: V"), and an Obsidian Dataview field has two colons
# ("şifre:: V"). name(args): and Token::Name are code, so a space stands before the qualifier and
# after the two colons. Such a label describes its field more often, see _is_described().
_QUALIFIER = _SPACE + r"+(?:\([^()\r\n]{1,40}\)|\[[^\[\]\r\n]{1,40}\]|#?[0-9]{1,2})"
_FIELD_COLONS = "::(?=" + _SPACE + ")"
_QUALIFIED_LABEL = ("(?P<qualified>(?:" + _LABEL_MARKS + ")?(?:" + _FIELD_COLONS + "|" + _QUALIFIER
                    + r"""(?:""" + _LABEL_MARKS + r"""|\\{0,8}["'])?""" + _SPACE + "*(?:" + _SEPARATOR_MARKS
                    + "|" + _FIELD_COLONS + "|:=|=>|[:=])))")
_MARKED_ASSIGNMENT = _pattern(
    r"""(?i)""" + _NAME_START + r"""(?P<tick>(?<=\x60))?(?=\w)(?P<name>""" + _SECRET_NAME
    + r""")(?:(?![*~]=)""" + _LABEL_MARKS + _SPACE + r"""*(?:""" + _SEPARATOR_MARKS + r"""|:=|=>|[:=])|"""
    + _SPACE + "*" + _SEPARATOR_MARKS + "|" + _QUALIFIED_LABEL + ")" + _VALUE_GAP
    + r"""(?P<redact>""" + _SECRET_VALUE + r""")""")
# One label for a user name and a password ("Kullanıcı adı / şifre: ahmet / V", "username and
# password: ahmet V"). The rules above take the first word behind it, the user name, or nothing
# when that is short, and leave the password. Only the password is masked: this rule runs before
# them, and _is_user_name() keeps the name beside the mask.
_LOGIN_LABEL = (_NAME_START + r"(?:kullan[ıi]c[ıi]|user[ _-]?name|user|login|e-?(?:posta|mail)|mail|hesap)"
                r"(?:[ ]ad(?:[ıi]|res[ıi]))?(?:" + _SPACE + "*[/&+,|\u2013-]" + _SPACE + "*|" + _SPACE
                + "+(?:ve|and|ile)" + _SPACE + "+)")
_LOGIN_GAP = ("(?:" + _SPACE + "*[,;|]" + _SPACE + "*|" + _SPACE + "+(?:(?:[/&\u2013\u2014-]|ve|and|ile)"
              + _SPACE + "+|/)?|/" + _SPACE + "+)")
_LOGIN_SECRET = r"(?:(?:şifre|sifre|parola)(?:s[ıi]|n[ıi]z|m|n)?|pass(?:word|wd)?|pwd)"
_LOGIN_PAIR = _pattern(
    r"""(?i)""" + _LOGIN_LABEL + _LOGIN_SECRET
    + r"""[*_~\x60"'\\]{0,6}(?:""" + _QUALIFIER + r""")?[*_~\x60"'\\]{0,6}""" + _SPACE + r"""*(?:::|:=|=>|:|=(?!=))"""
    r"""[*_~]{0,3}""" + _SPACE + r"""*(?:(?:\r\n?|\n)""" + _SPACE + r"""*)?"""
    r"""[*"'\x60\\]{0,4}(?P<user>[^\s"'\x60,;|]{1,80})"""
    r"""[*"'\x60\\]{0,4}(?P<gap>""" + _LOGIN_GAP + r""")(?P<redact>""" + _SECRET_VALUE + r""")""")
_LOGIN_LABEL_END = _pattern("(?i)" + _LOGIN_LABEL + r"\Z")
_LOGIN_MASK = _pattern(r"""(?i)[*"'\x60\\]{0,4}""" + _LOGIN_GAP + r"\[REDACTED\]")
_EMAIL = _pattern(r"[^\s@]+@[^\s@]+\.[A-Za-z]{2,}")


def _is_user_name(match, value):
    """True when a label match took the user name of a login whose password is already masked. An
    e-mail address or a plain word is a name; one that looks like a credential may be a password."""
    text, start = value.strip(_MASK_MARKS), match.start('name')
    if re.search(r'[/|,;]', text):  # `ahmet/V [REDACTED]`: the pair itself
        return False
    return ((_EMAIL.fullmatch(text) is not None or _CREDENTIAL_LOOK.search(text) is None)
            and _LOGIN_MASK.match(match.string, match.end()) is not None
            and _LOGIN_LABEL_END.search(match.string, max(0, start - 60), start) is not None)


# A Google app password as Google shows it, four groups of four lower-case letters ("Gmail uygulama
# şifresi: V", SMTP_PASSWORD=V). The rules above read one word, and a value with spaces is prose to
# them. So exactly this shape is read, and it has to end there: a sentence goes on ("password: must
# have more than eight characters"). The four groups are the rarer half, so they are searched first
# and _match_span() looks for the label right before them.
_APP_PASSWORD = _pattern(
    r"""(?<![^\W_])[a-z]{4}(?:[ \u00a0][a-z]{4}){3}(?=[\\"'\x60*_~.,;:!?)\]}|<\u2019\u201d]|"""
    + _SPACE + r"""*(?:[\r\n(#\u2013\u2014-]|\Z))""")
_TURKISH_WORDS = frozenset(
    'acik alta alti ayni bana bile bizi bize biri bunu bana buna daha dort eder edin eski etti evet evde evin gene gibi '
    'giris hala hane hani hatta hepsi icin ikna ilgi isim isin kart kasa kisa kism kiza kodu kolay mail nasil niye '
    'okul olan oldu olsa olur olup onda onun onlar once orta oysa peki rica rota sade sana sari sayi sene site size '
    'sizi soru sene sira sona sonu sunu tane tarz uzun yani yarı yazi yedi yeni yere yeri yine yeter yoksa zaten zor '
    'altı aynı'.split())
_APP_PASSWORD_LABEL = _pattern(
    r"""(?i)""" + _NAME_START + r"""(?=\w)""" + _SECRET_NAME + r"[*_~\x60]{0,6}(?:" + _QUALIFIER
    + r""")?[*_~\x60"'\\]{0,6}""" + _SPACE + r"""*(?:::|:=|=>|[:=])[*_~\x60]{0,6}""" + _SPACE
    + r"""*(?:(?:\r\n?|\n)""" + _SPACE + r"""*)?[*_~\x60"'\\]{0,6}\Z""")
# Two statements that give a password without = or a colon: PHP's define( 'DB_PASSWORD', 'V' ), the
# line of wp-config.php, and SQL's CREATE or ALTER USER, ROLE or LOGIN ... IDENTIFIED BY 'V' or
# PASSWORD 'V'. Only the text between the quotes is masked, and one with a space is prose, as in a
# quoted value elsewhere. Without CREATE or ALTER in the same statement the SQL words are prose too.
_STATEMENT_PASSWORD = _pattern(
    r"""(?i)""" + _NAME_START + r"""(?:define[ \t]*\([ \t]*(?P<mark>["'])""" + _SECRET_NAME
    + r"""(?P=mark)[ \t]*,[ \t]*|(?:create(?:\s+or\s+replace)?|alter)\s+(?:user|role|login)\s[^;]{0,200}?"""
    r"""(?<=\s)(?:identified\s+(?:with\s+\S{1,64}\s+)?by|password)\s+)"""
    r"""(?P<quote>["'])(?P<redact>(?:\\\S|(?P=quote){2}|(?!(?P=quote))[^\\\s]){8,256})(?P=quote)""")
# A Markdown table row: a cell that is only a label, then a cell that is only a value
# (| api_key | V |, | **şifre** | `V` |). The label needs its leading pipe. A table often
# explains its fields instead of filling them, so the value cell has to look like a
# credential, see _is_table_text(). A pipe inside the cell is escaped.
_TABLE_ROW = _pattern(
    r"""(?i)(?<!\\)\|""" + _SPACE + r"""*[*_~\x60]{0,6}""" + _NAME_START + r"""(?=\w)""" + _SECRET_NAME
    + r"""[*_~\x60]{0,6}:?[*_~\x60]{0,6}""" + _SPACE + r"""*\|""" + _SPACE
    + r"""*(?P<redact>(?:\\{1,8}\||(?!\\{1,8}(?-i:[nrt]))[^|\s]){8,512})(?=""" + _SPACE
    + r"""*(?:\||\r|\n|\Z|(?-i:\\{1,8}[nr])))""")

# A bare "token" name in prose. "dosya yaklaşık 5,2 bin token: özetlemeden
# sonra" and "is not a single token: {token_ids}" name a word and a
# placeholder, not a credential, so every note-edit of a note that holds them
# was refused (#1530). Only this name with a colon is read that way: an
# assignment (token=..., token:=...), a prefixed name (GITHUB_TOKEN), another
# secret name (access_token), the Turkish possessive (token'ı) and a value
# that looks like a credential keep the current masking.
_BARE_TOKEN_NAME = _pattern(r"(?i)\Atoken\Z")
# A count beside that name, grouped in thousands with dots as Turkish writes it ("Toplam token:
# 12.500.000", "12.500.000'e ulaştı"). A plain run of digits may be a code, so it keeps the masking.
_DOTTED_COUNT = _pattern(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:['\u2019][a-zçğıöşü]{1,20})?")
_TURKISH_LETTER = _pattern("[çğıöşüÇĞİÖŞÜ]")
_PLACEHOLDER_VALUE = _pattern(r"\A\{[^{}]*\}")
_VALUE_MARKS = "\"'\x60"
_PROSE_WORD_LIMIT = 16


def _reads_as_prose(value):
    """True when a value reads as a word or as a placeholder, not as a secret."""
    text = _composed(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in _VALUE_MARKS:
        text = text[1:-1].strip()
    text = text.rstrip(" \t.,;:!?")
    if not text:
        return True
    if _PLACEHOLDER_VALUE.match(text):
        return True
    if not text.isalpha():
        # A digit or a symbol in it: the value looks like a credential.
        return False
    # A word in one case, or a Turkish word, is prose. A mixed-case word may
    # be a credential, so it keeps the current masking. So does a run of 16
    # or more lowercase ASCII letters: a 16-letter app password or a hex
    # digest without a digit is generated, not a word.
    if _TURKISH_LETTER.search(text) is not None:
        return True
    return text == text.lower() and len(text) < _PROSE_WORD_LIMIT


_MASK_MARKS = "\\.,;:!?()[]{}<>*_~|\u2026\u2018\u2019\u201c\u201d" + _VALUE_MARKS


def _own_line(value):
    """The part of a value on the line of its label. The outside check and Jev read the JSON form
    of a text too, where the next line follows the value behind an escaped line break. What stands
    there is read again as text of its own, see _secret_spans()."""
    return _ESCAPED_BREAK.split(value, maxsplit=1)[0]


def _without_json_end(line):
    """A value without the end of the JSON string around it (`AES-256"}`), so that the last line of a
    text is read there as it is in the note. A value that opens with a quote keeps its own."""
    if line.lstrip('\\')[:1] in ('"', "'"):
        return line
    size = len(line.rstrip('}])"\\'))
    quote = line.find('"', size)
    return line if quote < 0 else line[:quote].rstrip('\\')


def _is_masked(value):
    """True for a value this filter, or a writer it refused, already masked: `[REDACTED]` alone or
    with quotes, brackets or closing marks around it ("Şifre: [REDACTED].", "(şifre: [REDACTED])").
    Any other character glued to it may be the rest of the secret."""
    line = _own_line(value)
    if '[REDACTED]' not in line or line.strip(_MASK_MARKS) != 'REDACTED':
        return False
    quote = re.match(r"""\\{0,8}["']""", value)
    if quote and line.count(quote[0][-1]) == 1:  # the quoted value goes on behind the break
        return all(part.strip(_MASK_MARKS) in ('', 'REDACTED') for part in _ESCAPED_BREAK.split(value))
    return True


def _is_token_count(name, value):
    """True when a bare token label counts tokens."""
    if not _BARE_TOKEN_NAME.match(name.strip()):
        return False
    return _DOTTED_COUNT.fullmatch(_own_line(value).strip(_MASK_MARKS)) is not None


def _is_prose_token(match):
    """True when an assignment match is a bare token label that names a word or a count, or a word
    after a colon that reaches eight characters only because its letters are decomposed (`değişti`)."""
    value = match.group("value")
    if (_is_user_name(match, value) or match.re.pattern == _UNDERSCORE_SOURCE and
            (_is_masked(value) or _is_template(value.strip("\\" + _VALUE_MARKS).rstrip('.,;:!?)')))):
        return True
    if match.string[max(0, match.start() - 2):match.start()] in ('\\n', '\\r', '\\t'):
        # Behind an escaped line break the value ends at the next one, or at the end of the JSON string: the
        # note line "şifre: gerekli" is as short there as it is in the note.
        line = _own_line(value).rstrip('"\'\\}])')
        if len(line) < 8 and len(line) < len(value):
            return True
    if match.group("sep") != ":":
        return False
    if len(_composed(match.group("value"))) < 8:
        return _reads_as_prose(match.group("value"))
    if not _BARE_TOKEN_NAME.match(match.group("name").strip()):
        return False
    return _is_token_count(match.group("name"), match.group("value")) or _reads_as_prose(match.group("value"))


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
    r"|secret|password|passwd|pass[_-]?phrase|subscription[_-]?key|pgpassword|mysql_pwd"
    r"|(?<=[_.-])pass|" + _TURKISH_NAME + ")"
)
# Any blanks on the line of the tag, then at most one line break with a few blanks: the time stays even.
_XML_BLANK = _SPACE + r"*(?:[\r\n]\s{0,64})?"
_XML_SECRET = _pattern(
    r"(?i)<(?P<xmltag>" + _XML_SECRET_NAME + r")(?:" + _SPACE + r"[^<>\r\n]{0,256})?(?<!/)>"
    + _XML_BLANK + r"(?:<!\[CDATA\[" + _XML_BLANK + r"(?P<cdata_redact>(?:(?!\]\]>)[^\s]){8,4096})" + _XML_BLANK + r"\]\]>"
    r"|(?P<redact>[^<>\s]{8,}))" + _XML_BLANK + r"</(?P=xmltag)" + _SPACE + r"*>"
)

# Blanks between two arguments of a command, also over a backslash at the end of a line.
_ARG_GAP = r"(?>(?:[ \t]|\\\r?\n|(?-i:\\{3,6}(?:r\\{1,2})?n))+)"
# The .exe of a Windows tool. A full path with spaces is quoted, so the closing quote of the
# path may follow it ("C:\Program Files\...\mysql.exe" -u root -p...). Without .exe a quoted
# name stays text: find -name "mysql" -print is a search.
_PATH_QUOTE = r"""(?:(?<=\.exe)\\{0,8}["'])?"""
_EXE = r"(?:\.exe)?" + _PATH_QUOTE
# A whole option of find or of a PowerShell cmdlet that starts with a password letter. The .exe before
# it is then what the command looks for or handles: find -name "mysql.exe" -print, Test-Path
# "...\sqlcmd.exe" -PathType Leaf. A quote or a backslash that goes on (-print'x9') is a password.
_OPTION_END = r"""(?=[\s;|&<>]|\\{1,8}(?-i:[nr])|["'\x60\\)}]+(?:[\s;|&<>,:\]]|\Z)|\Z)"""
# The same word is a password when no .exe stands before it, when a login option does (mysql -u root -perm)
# or when the tool itself is the command and no find or cmdlet names it: mysql.exe -perm -u root.
_FIND_OPTION = _pattern(r"(?:ath|erm|rint[0f]?|rune|assthru)" + _OPTION_END)
_CMDLET_OPTION = _pattern(r"(?i:ath(?:type)?|arent|assthru|ercentcomplete|rofile|rogram|roperty|rotocol|ipelinevariable)"
                            + _OPTION_END)
_LOGIN_OPTION = _pattern(r"\s(?:-u(?!ser\b|id\b)|-h|--user|--host|-[SUE](?=\s))")
_NAMES_A_FILE = _pattern(r"""(?i:(?<![\w-])(?:find|gci|gi|ls|dir|gcm|saps
                          |(?:copy|get|join|move|new|remove|resolve|select|set|split|start|test|unblock|where)-[a-z]{2,32})
                          (?:\.exe)?(?=\s))(?:(?!&&|\|\||;)[^\r\n])*\Z""", re.X)
# curl -u / --user and proxy credentials of one command (user:password, quoted
# or unquoted, with optional preceding flags). The short option may end a cluster
# of flags that take no value (-sSu) and may hold its value (-uNAME:PASS).
# Non-curl commands, passwordless values (admin, admin:) and placeholders ($PASS,
# pass, [REDACTED]) stay text.
_CURL_USER_VALUE = (r"""(?:\\{0,8}"[^"\r\n:]*:[^"\r\n]+"|"""
                    r"""\\{0,8}'[^'\r\n:]*:[^'\r\n]+'|"""
                    r"""(?!-)[^ \t\r\n"':;,\x60]*:(?:(?!\\[nrt])[^ \t\r\n"';,\x60])+)""")


def _curl_credential(name, letter):
    """One of curl's two credentials, and a cheap search for its option. A command may hold both."""
    option = (r"(?:--" + name + "(?:" + _ARG_GAP + r"|=)|(?-i:-[0-46aBfgGiIjJklLMnNOpqRsSvZ#]*" + letter + ")"
              r"(?:" + _ARG_GAP + r"""|(?=\\{0,8}["']|[^\s"':;,\x60]{0,256}:)))""")
    return _pattern(
        r"""(?i)(?a:(?<![a-z0-9_-]))curl""" + _EXE +
        r"""(?:""" + _ARG_GAP + r"""(?!""" + option + _CURL_USER_VALUE + r"""|&&|\|\||[;|&])"""
        r"""(?:"[^"\r\n]{0,512}"|'[^'\r\n]{0,512}'|"""
        r"""(?:(?!\\[rn])[^ \t\r\n;|&"'])(?:(?!\\[rn])[^ \t\r\n;|&]){0,255})){0,24}"""
        + _ARG_GAP + option + "(?P<redact>" + _CURL_USER_VALUE + ")"
    ), _pattern(r"(?i)(?:\s|\\n)" + option)


_CURL_USER, _CURL_USER_HINT = _curl_credential("user", "u")
_CURL_PROXY, _CURL_PROXY_HINT = _curl_credential("proxy-user", "U")
# An EVM private key (Ethereum and compatible chains) is 32 bytes: 64 hex digits,
# with or without 0x. A transaction hash, a block hash and a SHA-256 digest have
# the same shape, so the value alone stays text; a private-key label right before
# it marks it. NAME=value and "private key: 0x..." are masked by the assignment
# rule above; this reads the forms it does not: a space in place of the separator
# ("private key 0x..."), the short privkey/priv_key names, a _HEX suffix and the
# Turkish özel anahtar. pk stays text, since a table keyed by transaction hash
# writes pk=0x... too. Only the value is masked, as in an XML element, so a quote
# or backtick around it stays balanced. A 40-digit address or a 128-digit public
# key does not end where the lookahead needs. One optional separator between the
# blank runs keeps the scan linear; the leading class lets re skip to a candidate
# letter (about 20 ms instead of 50 ms on a 480 KB note).
_EVM_PRIVATE_KEY = _pattern(
    r"""(?i)(?=[pöo])(?:(?a:(?<![a-z0-9]))|(?-i:(?<=[a-z])(?=P)))"""
    r"""(?:priv(?:ate)?[ _-]?key(?:[_-]?hex)?|[öo]zel[ _-]?anahtar(?:ı|ım|i|im)?)"""
    r"""(?:\\{0,8}["'])?[ \t]*(?:(?::=|=>|[:=])[ \t]*)?(?:\\{0,8}["'\x60])?"""
    r"""(?P<redact>(?:0x)?[0-9a-f]{64})(?![0-9a-z_])""")
# A short password flag only names a password for its own tool: sshpass -p, the MySQL and MariaDB
# clients' attached -pSECRET (a bare -p prompts), docker login -p, redis-cli -a and the SQL Server
# tools' -P. Elsewhere -p is a port, a path or a profile, and a capital -P is the MySQL port. So
# only the tool's own arguments may stand between its name and the flag: options with their values
# and a database, server or command word. sshpass ends its options at the command it runs, so the
# -p of "sshpass -e ssh -p 2222" is a port; a prose sentence or another command ("mysql için mkdir
# -pv") does not reach the flag either.
# A line may go on after a backslash, in the JSON form too. Every argument is atomic and every count
# is bounded, so the scan stays linear. Only the value is masked, as for curl -u, and
# _is_flag_text() tells it from a placeholder, a port mapping and a word of prose.
_ARG = (r"""(?>(?:\\{0,8}"[^"\r\n]{0,512}"|'[^'\r\n]{0,512}'"""
        r"""|(?!\\\r?\n|\\{1,8}(?-i:[nr]))[^\s;|&"'\x60]){1,256})""")
_ARG_WORD = _ARG_GAP + "(?!-)" + _ARG


def _own_options(flag, words, most=24):
    """Options of the tool before its password flag, each with at most `words` plain words after it."""
    return (_PATH_QUOTE + "(?:" + _ARG_GAP + "(?=-)(?!(?-i:" + flag + "))" + _ARG
            + "(?:" + _ARG_WORD + "){0,%d}){0,%d}?" % (words, most))


# A quoted value ends where its shell word does; an unquoted one goes on over an escaped
# separator or space and a quoted piece, so no tail is left visible.
_FLAG_VALUE = (
    r"""(?P<redact>(?:\\{0,8}"[^"\r\n]{1,512}"|'[^'\r\n]{1,512}')(?=[\s;|&<>)\]},.:"'\x60\\]|\Z)"""
    r"""|(?![-<>()$]|/-)(?:\\[;|& ]|[^\s"'\x60;|&]"""
    r"""|(?P<quote>["'])(?![\s,;:)\]}+.])[^\s"']{1,256}(?P=quote))+)""")
_SHORT_PASSWORD_FLAG = _pattern(
    r"(?i)(?a:(?<![a-z0-9_-]))(?:"
    r"sshpass" + _EXE + "(?:" + _ARG_GAP + "(?-i:-v|-P(?:" + _ARG_GAP + ")?" + _ARG + ")){0,4}?"
    + _ARG_GAP + "(?-i:-p)(?:" + _ARG_GAP + ")?"
    r"|(?:mysql|mariadb)(?:-?(?:dump|admin|import|check|show|slap|pump|binlog|upgrade|sh)|_upgrade)?" + _EXE +
    # Several words (mysqldump db table -u root) need a client option after them.
    r"(?:(?:" + _ARG_WORD + "){2,6}(?=" + _ARG_GAP + "(?-i:-[uh]|--user|--host))|" + _ARG_WORD + ")?"
    + _own_options("-p", 2) + _ARG_GAP + "(?-i:-p(?!assword|ort))"
    r"|(?:docker|podman)(?:\.exe)?" + _own_options("-p", 1, 6) + _ARG_GAP + "login(?:" + _ARG_WORD + ")?"
    + _own_options("-p", 2) + _ARG_GAP + "(?-i:-p(?!assword|ort))(?:" + _ARG_GAP + ")?"
    r"|(?:redis|valkey)-cli(?:\.exe)?" + _own_options("-a", 1) + _ARG_GAP + "(?-i:-a)" + _ARG_GAP + ")" + _FLAG_VALUE)
# sqlcmd, osql and bcp (db.dbo.table out file); their lowercase -p prints statistics. A rule of its
# own that runs last (_redact_secrets): its arguments may hold another tool's password, as in "osql
# -E yerine mysql -pSECRET -P 3306", and one shared match would leave that password visible.
_SQL_PASSWORD_FLAG = _pattern(
    r"(?i)(?a:(?<![a-z0-9_-]))(?:(?:sqlcmd|osql)(?:\.exe)?"
    r"|bcp" + _EXE + _ARG_WORD + _ARG_GAP + "(?:in|out|queryout|format)" + _ARG_WORD + ")"
    + _own_options("-P", 2) + _ARG_GAP + "(?-i:-P(?!assword|arola))(?:" + _ARG_GAP + ")?"
    + _FLAG_VALUE)
# An Authorization header in a JSON object, a Python dict or YAML: a quote closes the name, opens
# the value or both, escaped in a JSON string. Only the scheme and its credential are masked, as
# the Bearer rule does, so the quotes stay balanced. A credential holds a digit or ends the value:
# "Token authentication is required." stays text. After a digit it goes on to its end (user:key),
# since a masked start would hide the visible rest from every later pattern.
_QUOTED_AUTHORIZATION = _pattern(
    r"""(?i)\bauthorization(?:\\{0,8}["'][ \t]*:[ \t]*(?:\\{0,8}["'])?|[ \t]*:[ \t]*\\{0,8}["'])"""
    r"""(?P<redact>(?:token|api-?key)[ \t]+(?:(?=[a-z._~+/=-]*[0-9])[a-z0-9._~+/=-]{8,}"""
    r"""(?:[^\s"'\x60\\]*[^\s"'\x60\\,;)\]}])?"""
    r"""|[a-z._~+/=-]{8,}(?=[ \t]*(?:\r?\n|\Z|\\{0,8}["'\x60]))))""")
# The secret after `key:` in a token header. Not when more words follow on the line: they can belong
# to a custom literal with spaces, which has to be seen whole.
_KEY_SECRET = (r"""(?::[^\s"'\x60\\]*[^\s"'\x60\\.,;:!?)\]}*_|<>]"""
               r"""(?=[.,;:!?)\]}*_|<>]|[ \t]*(?:\r?\n|\Z|\\{0,8}["'\x60])))?""")
_CUSTOM_PATTERNS = (_LOGIN_PAIR, _XML_SECRET, _CURL_USER, _EVM_PRIVATE_KEY, _SHORT_PASSWORD_FLAG,
                    _SQL_PASSWORD_FLAG, _QUOTED_AUTHORIZATION, _MARKED_ASSIGNMENT, _APP_PASSWORD,
                    _STATEMENT_PASSWORD, _TABLE_ROW)


def _prefixed(prefix, rest):
    """A token that starts with a fixed prefix and no word character before it.

    The boundary is checked behind the prefix rather than as a leading \\b, so
    the pattern starts with a literal and re finds candidates with a fast
    prefix search instead of trying every position: about 0.2 ms instead of
    12 ms per pattern on a 480 KB note.
    """
    return re.compile(prefix + r"(?<![A-Za-z0-9_]" + prefix + ")" + rest)


_PRIVATE_KEY_LABEL = r"(?:[A-Z0-9]|" + _SPACE + r")*(?:PRIVATE" + _SPACE + r"KEY(?:" + _SPACE + r"BLOCK)?|SECRET" + _SPACE + r"KEY" + _SPACE + r"BLOCK)"
# One character of a URL password that may hold @, #, ? or /: no space, no
# quote, no /@ path segment and no start of a following NAME= or scheme: field.
_URL_PASSWORD_RUN = r"(?:(?!/@|[;,][A-Za-z_][A-Za-z0-9_.+-]*[=:])[^\s\x22\x27])"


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
# A list number may be written in any digit glyph: every character str.isdigit() accepts (a
# decimal digit, \d, or a superscript, subscript, circled, parenthesized or full-stop digit:
# ¹, ₁, ①, ⑴, ⒈, ❶), and the enclosed numbers above nine that a card numbered that way goes
# on with (⑩ to ⑳, ⑽, ⒑, ⓫, ❿, ㉑ to ㊿).
_PHRASE_DIGIT = (r"[\d\u00b2\u00b3\u00b9\u1369-\u1371\u19da\u2070\u2074-\u2079\u2080-\u2089"
                 r"\u2460-\u249b\u24ea-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf"
                 r"\U00010a40-\U00010a43\U00010e60-\U00010e68\U00011052-\U0001105a\U0001f100-\U0001f10a]")
_PHRASE_GAP = (r"(?>" + _PHRASE_FILL + r"(?:(?:\r\n?|\n)" + _PHRASE_QUOTE + _PHRASE_FILL
               + r"){0,2}(?:" + _PHRASE_DIGIT + r"{1,3}[\"']?:?" + _PHRASE_FILL + r")?)")
_PHRASE_RUN = _pattern(_PHRASE_WORD + "(?:" + _PHRASE_GAP + _PHRASE_WORD + "){11,}")
_PHRASE_TOKEN = _pattern(_PHRASE_WORD)
# A numbered list or a card: a list number before or after a word (`13. `, `| 13 | `,
# `"13": "`, `shift (1)`), table cells, or a column gap (a tab, or two spaces or more)
# between two words of a line; indentation and trailing spaces are not a column. The wallet
# check needs the words in the order the wallet wrote them, and such a layout does not keep
# it (a card in two columns typed row by row, numbers sorted as strings: 1, 10, 11, 2, ...).
# A run laid out like this is masked whole, without the check and without reading the
# numbers.
_PHRASE_LAYOUT = _pattern(_PHRASE_DIGIT + r"|\||(?<=\S)(?:[^\S\r\n]{2,}|\t)(?=\S)")
_PHRASE_NUMBER = _pattern(_PHRASE_DIGIT + "+")
_PHRASE_MIN_WORDS = 12
_BIP39_WORDS = None
# A recovery-phrase label (English or Turkish) shortly before a run, or an object key on the
# way to its values, marks the whole run as a phrase without a check: a partial phrase or one
# from a wallet with another check is still masked when it is named. A passphrase is a
# secret name too (GPG_PASSPHRASE, passphrase:), and Algorand calls its 25-word recovery
# phrase one. A Turkish key label (gizli or özel anahtar) is not a phrase label: "özel
# anahtar kelimeler" are special keywords, and a private key is not a word list.
_PHRASE_LABEL = _pattern(
    r"(?i)(?<![^\W\d_])(?:mnemonic|seed|recovery|kurtarma|c[üu]zdan|wallet|metamask|trezor"
    r"|(?:secret|backup)[\s_-]*(?:phrase|words)|pass[\s_-]*phrase)")
_PHRASE_LABEL_REACH = 80
# Every window of a phrase length inside a run is checked, wherever it starts: BIP39 has 12,
# 15, 18, 21 or 24 words, an Electrum seed (same word list, its own check) 12, or 13 when an
# older Electrum made it. A window holds at most the last 24 words, 11 bits each.
_PHRASE_BIP39_SIZES = (12, 15, 18, 21, 24)
_PHRASE_ELECTRUM_SIZES = (12, 13)
_PHRASE_ELECTRUM_PREFIXES = ('01', '100', '101', '102')
_PHRASE_WINDOW_MASK = (1 << 11 * 24) - 1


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


def _bip39_valid(value, size):
    """True when size words, read as one integer of 11 bits per word (the word's place on
    the list), end in their BIP39 checksum: the last size/3 bits are the first bits of the
    SHA-256 of the bits before them. A random word list passes once in 2 ** (size/3)."""
    bits = size // 3
    entropy = (value >> bits).to_bytes(size * 4 // 3, 'big')
    return hashlib.sha256(entropy).digest()[0] >> (8 - bits) == value & ((1 << bits) - 1)


def _electrum_valid(words):
    """True when the words are an Electrum seed: the HMAC-SHA512 of the phrase, keyed
    "Seed version", starts in hex with a seed-type prefix (01 standard, 100 segwit, 101 and
    102 two-factor). Lower-case words joined by one space are Electrum's normal form of an
    English phrase. A random word list passes about once in 200."""
    digest = hmac.new(b'Seed version', ' '.join(words).encode(), hashlib.sha512).hexdigest()
    return digest.startswith(_PHRASE_ELECTRUM_PREFIXES)


def _seed_spans(words):
    """Index ranges, within one run of list words (lower case), that hold a checked phrase.

    Every window of a phrase length is checked at every offset of the run, so a phrase is
    found however many other list words stand before or after it, in a sentence, a list or
    next to sibling values. A window that fails every check is not a phrase. Each passing
    window is masked, nothing around it: windows that overlap or touch are merged. Linear:
    per word, one integer shift, five SHA-256 and two HMAC checks."""
    index = _bip39_index()
    windows, value = [], 0
    for stop, word in enumerate(words, 1):
        value = (value << 11 | index[word]) & _PHRASE_WINDOW_MASK
        for size in _PHRASE_BIP39_SIZES:
            if size > stop:
                break
            if _bip39_valid(value & ((1 << 11 * size) - 1), size):
                windows.append((stop - size, stop))
        for size in _PHRASE_ELECTRUM_SIZES:
            if size <= stop and _electrum_valid(words[stop - size:stop]):
                windows.append((stop - size, stop))
    spans = []
    for start, stop in sorted(windows):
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


class _RecoveryPhrase:
    """Shaped like a compiled pattern (finditer, subn), so the redaction loops scan it in
    raw and Cf-normalized text like every other rule."""

    def finditer(self, text, whole=None):
        """A run of twelve list words or more is masked whole, whatever its check, when a
        recovery-phrase label is close before it, when it is laid out as a numbered list or
        a card (see _PHRASE_LAYOUT), or when whole(start, end) says so (a label key or one
        word per entry in a request, see recovery_phrase_spans). Otherwise each window of it
        that passes a wallet check is a phrase (see _seed_spans)."""
        for run in _PHRASE_RUN.finditer(text):
            words = [word.lower() for word in _PHRASE_TOKEN.findall(text, run.start(), run.end())]
            ranges = list(_phrase_ranges(words))
            if not ranges:
                continue
            tokens = list(_PHRASE_TOKEN.finditer(text, run.start(), run.end()))
            for start, stop in ranges:
                first, last = tokens[start].start(), tokens[stop - 1].end()
                # A label made of list words (seed phrase, secret phrase, pass phrase) joins
                # the run when only a space or a line break follows it: it is then its head.
                if (_PHRASE_LABEL.search(text[max(0, first - _PHRASE_LABEL_REACH):first])
                        or _PHRASE_LABEL.match(text, first)
                        or _PHRASE_LAYOUT.search(text, first, last)
                        or (whole is not None and whole(first, last))):
                    yield _PhraseMatch(first, last)
                    continue
                for low, high in _seed_spans(words[start:stop]):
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
    # Private key armor runs before the label rules: a label rule would take the
    # -----BEGIN word alone as its value (private_key: -----BEGIN ..., SSH_PRIVATE_KEY=,
    # şifre:), and the armor rules would then find no header and leave the body.
    # Complete blocks may appear as escaped strings or with internal whitespace.
    # Stop at the next PEM boundary, so missing trailers cannot cause repeated rescans.
    # OpenPGP armor names a secret key PGP PRIVATE KEY BLOCK (older tools:
    # PGP SECRET KEY BLOCK); public keys, signatures and messages stay text.
    _pattern(r"-----BEGIN" + _SPACE + r"(?P<keytype>" + _PRIVATE_KEY_LABEL + r")-----"
               r"(?:(?!-----(?:BEGIN|END)" + _SPACE + r"+)[\s\S])*"
               r"-----END" + _SPACE + r"(?P=keytype)-----"),
    # Match PEM body lines locally, independent of whether the trailer is present.
    # A second header or a prose line cannot pull the scan into the next block.
    # OpenPGP adds armor headers (Version:, Comment:) and a =CRC line.
    _pattern(r"-----BEGIN" + _SPACE + _PRIVATE_KEY_LABEL + r"-----"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset"
               r"|MessageID):[^\r\n]*){0,8}"
               r"(?:" + _SPACE + r"*\r?\n(?=" + _SPACE + r"*\r?\n))?"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*[A-Za-z0-9+/]{4,}={0,2}(?=" + _SPACE + r"*(?:\r?\n|\Z)))*"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*=[A-Za-z0-9+/]{4}(?=" + _SPACE + r"*(?:\r?\n|\Z)))?"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*-----END" + _SPACE + _PRIVATE_KEY_LABEL + r"-----)?"),
    _pattern(r"(?i)(?<=[?&])" + _SECRET_NAME + r"=[^&\s]{8,}"),
    # An Azure SAS URL carries its HMAC as sig=; a signature is at least 16
    # characters, so a short query value such as sig=short stays text. Stop
    # at the end of the encoded signature, preserving URL fragments and markup.
    _pattern(r"""(?i)(?<=[?&])sig=[^&\s#<>"'\x60)]{16,}"""),
    _LOGIN_PAIR,
    _ASSIGNMENT,
    _XML_SECRET,
    _CURL_USER,
    _CURL_PROXY,
    # Again: one match per command, so a masked value lets the same option be found a second time.
    _CURL_USER,
    _CURL_PROXY,
    _SHORT_PASSWORD_FLAG,
    # Commands that separate the name from the value without = or a colon:
    # Windows setx and [Environment]::SetEnvironmentVariable, fish set -x. A
    # space also separates prose words, so an unquoted value needs a digit:
    # "setx TYPESAFE_API_KEY komutunu kullan" stays text.
    _pattern(r"""(?i)(?a:(?<![a-z0-9_-]))(?:(?:setx(?:""" + _SPACE + r"""+/m)?|set""" + _SPACE + r"""+-[a-z]{0,3}x[a-z]{0,3})"""
               r"""""" + _SPACE + r"""+["\']?""" + _SECRET_NAME + r"""["\']?""" + _SPACE + r"""+|setenvironmentvariable\(""" + _SPACE + r"""*["\']"""
               + _SECRET_NAME + r"""["\']""" + _SPACE + r"""*,""" + _SPACE + r"""*)"""
               + "(?:" + _QUOTED_VALUE + r"|(?=\S{0,%d}?\d)" % _SETX_DIGIT_REACH + _backtick_span() + "|"
               + _unquoted_value(start=r"(?=[^\s,;]*\d)", head_runs=True, suffix=False)
               + "|" + _SETX_FALLBACK + ")"),
    # A long command-line flag also separates the value with a space: mysql
    # --password X, gh auth login --with-token X, cli --client-secret X. The
    # flag name must end there, so --password-file, --password-stdin and
    # --max-tokens stay text, as do --no-password and a next flag in place of
    # a value. An unquoted value needs a digit, as after setx, so prose such as
    # "the --password flag" stays text.
    _pattern(r"(?i)(?a:(?<![a-z0-9_-]))--(?!no-)(?a:(?:[a-z][a-z0-9]*-){0,3})" + _SECRET_NAME
               + r"(?a:(?![a-z0-9_-]))" + _SPACE + r"+(?!-)(?:" + _QUOTED_VALUE + r"|(?=\S*\d)" + _backtick_span()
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
    _pattern(r"(?<=://)(?!\[)(?:"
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
    _pattern(r"\bgh(?:p|o|u|s|r)_[A-Za-z0-9]{20,255}\b"),
    _pattern(r"\bgithub_pat_[A-Za-z0-9_]{20,255}\b"),
    # Hugging Face access token: hf_ plus exactly 34 letters or digits. A fixed length
    # keeps identifiers such as hf_TransformersAutoModelLoader out.
    _pattern(r"\bhf_[A-Za-z0-9]{34}(?![A-Za-z0-9])"),
    # The key alphabet includes - and _, so only a key character may not follow; a period
    # or dash before the key, or a sentence-ending period after it, still redacts.
    _pattern(r"\bsk-[A-Za-z0-9_-]{20,255}(?![A-Za-z0-9_-])"),
    _pattern(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
    # A PuTTY .ppk file holds its private key as the base64 lines after
    # Private-Lines: N; the public lines and the MAC line stay.
    _prefixed(r"Private-Lines:", _SPACE + r"*[0-9]{1,4}"
              r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*[A-Za-z0-9+/]{4,}={0,2}(?=" + _SPACE + r"*(?:\r?\n|\Z)))+"),
    # A copied API-key header ends at the line or its shell/Markdown quote. The secret after a
    # colon (Frappe's token key:secret) goes with the key.
    _pattern(r"(?i)\bauthorization" + _SPACE + r"*:" + _SPACE + r"*(?:token" + _SPACE + r"+[A-Za-z0-9._~+/=-]{8,}" + _KEY_SECRET +
               r"|api-?key" + _SPACE + r"+[A-Za-z0-9._~+/=-]{8,}" + _KEY_SECRET +
               r"""(?=""" + _SPACE + r"""*(?:\r?\n|\Z|\\{0,8}["'\x60])))"""),
    _QUOTED_AUTHORIZATION,
    _pattern(r"\bglpat-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    _pattern(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    # Provider formats with a fixed, distinctive prefix. Stripe keys use underscores,
    # so the dashed sk- pattern above never sees them (#151).
    _pattern(r"\b[sr]k_(?:live|test|prod)_[A-Za-z0-9]{16,255}\b"),
    _pattern(r"\bxox[abeoprs]-[0-9]+-[A-Za-z0-9-]{8,255}\b"),
    _pattern(r"\bxapp-[0-9]+-[A-Za-z0-9-]{8,255}\b"),
    _pattern(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    _pattern(r"\bnpm_[A-Za-z0-9]{36}(?![A-Za-z0-9])"),
    _pattern(r"(?<![A-Za-z0-9_.-])SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"),
    # A JWT header is base64url JSON, so it always opens with eyJ; three dot-separated
    # base64url segments are required (five for an encrypted JWE). Plain base64
    # (images, blobs) has no dots.
    _pattern(r"(?<![A-Za-z0-9_.-])eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{10,}){2}(?:\.[A-Za-z0-9_-]+){0,2}(?![A-Za-z0-9_-])"),
    # Discord bot token: base64 of a numeric user id (so it starts with M, N or O),
    # a 6 character timestamp and an HMAC of at least 27 characters. Like SendGrid it
    # must stand alone: a segment of a longer dotted name is not a token.
    _pattern(r"(?<![A-Za-z0-9_.-])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"),
    # Formats below follow the gitleaks default rules. A webhook URL is its own
    # credential: anyone holding the path can post, so the path is masked whole.
    # canary. and ptb. Discord hosts end in a dot, so the prefix boundary holds.
    _prefixed(r"hooks\.slack\.com/", r"(?:services|workflows|triggers)/[A-Za-z0-9+/]{43,120}(?![A-Za-z0-9+/])"),
    _prefixed(r"discord", r"(?:app)?\.com/api(?:/v[0-9]{1,2})?/webhooks/[0-9]{17,20}/[A-Za-z0-9_-]{60,80}(?![A-Za-z0-9_-])"),
    # Telegram bot token: the bot id, a colon and 35 characters that start with A.
    # The Bot API writes the token right after bot in its URLs (api.telegram.org/bot<id>:...,
    # /file/bot<id>:...), as curl lines, client logs and HTTP errors show it; a browser may
    # copy the colon percent-encoded.
    _pattern(r"(?:(?<=bot)|(?<![A-Za-z0-9_:]))[0-9]{5,16}(?::|%3[Aa])A[A-Za-z0-9_-]{34}(?![A-Za-z0-9_-])"),
    _prefixed(r"shp", r"(?:at|ca|pa|ss)_[a-fA-F0-9]{32}(?![A-Za-z0-9_])"),
    _prefixed(r"do", r"[opr]_v1_[a-f0-9]{64}(?![A-Za-z0-9_])"),
    _prefixed(r"pypi-AgEIcHlwaS5vcmc", r"[A-Za-z0-9_-]{50,1000}(?![A-Za-z0-9_-])"),
    _prefixed(r"lin_api_", r"[A-Za-z0-9]{40}(?![A-Za-z0-9])"),
    # Doppler names the token type after dp.: personal, service, service account and its
    # short-lived identity, CLI, SCIM, audit. A service token also names its config
    # (dp.st.prd.<key>), and the documented key is 40 to 44 characters long.
    _prefixed(r"dp\.", r"(?:pt|st(?:\.[a-z0-9_-]{2,35})?|sa|said|ct|scim|audit)\.[A-Za-z0-9]{40,44}(?![A-Za-z0-9])"),
    _prefixed(r"ntn_", r"[0-9]{11}[A-Za-z0-9]{35}(?![A-Za-z0-9])"),
    # More gitleaks default rules with a fixed prefix: Perplexity, HashiCorp Vault and
    # Terraform Cloud, GitLab tokens other than glpat-, Grafana, age, Sentry, PlanetScale,
    # Postman, Pulumi, Heroku, Databricks, 1Password, Prefect, Infracost, ReadMe,
    # Artifactory, Dynatrace and Scalingo. A shorter run or another alphabet stays text.
    _prefixed(r"pplx-", r"[A-Za-z0-9]{48}(?![A-Za-z0-9])"),
    _prefixed(r"hv", r"(?:s\.[A-Za-z0-9_-]{90,120}|b\.[A-Za-z0-9_-]{138,300})(?![A-Za-z0-9_-])"),
    _pattern(r"(?<![A-Za-z0-9])[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_=-]{60,70}(?![A-Za-z0-9_=-])"),
    _prefixed(r"gl", r"(?:(?:rt|dt|ft|soat|ffct|cbt|imt|agent)-[A-Za-z0-9_-]{20,}|ptt-[a-f0-9]{40}"
              r"|oas-[A-Za-z0-9_-]{64})(?![A-Za-z0-9_-])"),
    _prefixed(r"gl", r"(?:c_[A-Za-z0-9+/]{32,400}={0,3}|sa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8})(?![A-Za-z0-9+/=_])"),
    _prefixed(r"AGE-SECRET-KEY-1", r"[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}(?![A-Za-z0-9])"),
    _prefixed(r"sntryu_", r"[a-f0-9]{64}(?![A-Za-z0-9_])"),
    # A Sentry organization token (the usual SENTRY_AUTH_TOKEN of a CI job) is sntrys_, a base64
    # JSON claim, which opens with eyJ, an underscore and the 43-character secret.
    _prefixed(r"sntrys_", r"eyJ[A-Za-z0-9+/]{40,400}={0,2}_[A-Za-z0-9+/]{43}(?![A-Za-z0-9+/=_])"),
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
    _pattern(r"Q~(?<=(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.]{3}\dQ~)[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~.-])"),

    # Signing and client secrets with a fixed prefix: a Google OAuth client secret is
    # GOCSPX- and 28 characters; a Stripe or Svix webhook signing secret is whsec_ and
    # base64 (Stripe 32 letters or digits, Svix up to 44 with + / =); a Supabase secret
    # key is sb_secret_. The prefix alone or a short run stays text.
    _prefixed(r"GOCSPX-", r"[A-Za-z0-9_-]{28}(?![A-Za-z0-9_-])"),
    _prefixed(r"whsec_", r"[A-Za-z0-9+/]{24,100}={0,2}(?![A-Za-z0-9+/=])"),
    _prefixed(r"sb_secret_", r"[A-Za-z0-9_-]{20,100}(?![A-Za-z0-9_-])"),
    _EVM_PRIVATE_KEY,
    # Last: a value taken here must not hide the first word of a form above (Bearer ...).
    _MARKED_ASSIGNMENT,
    _APP_PASSWORD,
    _STATEMENT_PASSWORD,
    _TABLE_ROW,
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


@names_file('secret-patterns.txt')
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


_BASIC_AUTH = _pattern(r"(?i)\bbasic[ \t]+([A-Za-z0-9+/]+={0,2})(?![A-Za-z0-9+/=])")


# Default_Ignorable_Code_Point characters outside category Cf (DerivedCoreProperties),
# plus the blank Braille cell: each renders as nothing or as a blank, so a token
# written with one inside still reads and copies as the whole token. The tag block
# U+E0000-E0FFF holds the supplementary variation selectors.
_INVISIBLE = _pattern(
    '[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u2800\u3164\ufe00-\ufe0f'
    '\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]')
# A Markdown backslash escape of token punctuation next to a token character, another
# escape or a character reference (ghp\_, sk\-proj, \-\-\-\-\-BEGIN, gh&#112;\_&#81;;
# doubled as a JSON string holds it, https:\/\/ as some JSON encoders write it; '~' as
# Markdown writers escape it inside 8Q~ and sha256~ tokens), an
# escaped ':' or '=' anywhere, and a numeric character reference (&#95;, &#x2d;, &#350;)
# render as the bare character. The neighbours are read before any reference is decoded,
# so ';' (a reference's end) and '&' (its start) count as token neighbours. A backslash
# elsewhere (C:\Users, \n, a lone \- before a list item) is left alone.
# Named HTML5 character references that render as token punctuation, horizontal/line
# blanks, or invisible format controls. Only exact semicolon-terminated forms are
# decoded; &amp; is left out to avoid double-unescaping.
_NAMED_ENTITIES = {
    'nbsp': ' ', 'Tab': '\t', 'NewLine': ' ',
    'ZeroWidthSpace': '', 'zwnj': '', 'zwj': '', 'shy': '', 'lrm': '', 'rlm': '',
    'equals': '=', 'colon': ':', 'lowbar': '_', 'hyphen': '-', 'dash': '-', 'minus': '-',
    'sol': '/', 'bsol': '\\', 'plus': '+', 'commat': '@', 'num': '#', 'period': '.',
    'tilde': '~', 'lt': '<', 'gt': '>', 'quot': '"', 'apos': "'",
}
_NAMED_ENTITY = _pattern('&(?:' + '|'.join(_NAMED_ENTITIES) + ');')
_ESCAPE_OR_ENTITY = _pattern(
    r"(?<=[A-Za-z0-9;_.*/+=:~-])\\{1,2}(?=[-_*./+~])"
    r"|\\{1,2}(?=[-_*./+~][A-Za-z0-9&_.*/+=:~\\-])"
    r"|\\{1,2}(?=[:=])"
    r"|&#(?:0{0,32}([0-9]{1,7})|[xX]0{0,32}([0-9A-Fa-f]{1,6}));"
    r"|&([A-Za-z]{2,16});"
    r"|\\{1,2}u([0-9A-Fa-f]{4})")


# A Turkish letter in decomposed form (NFD: the letter, then its mark), as macOS file names and
# some copied texts hold it. Each of these pairs composes to one letter, so the probe reads the
# label rules' spelling (şifre, özel) and a custom literal in either form.
_DECOMPOSED = _pattern('[cCsS]\u0327|[gG]\u0306|[oOuU]\u0308|[aAiIuU]\u0302|I\u0307')


def _composed(text):
    return _DECOMPOSED.sub(lambda match: unicodedata.normalize('NFC', match[0]), text)


def _is_hidden(c):
    return unicodedata.category(c) == 'Cf' or _INVISIBLE.match(c) is not None


def _entity_value(match):
    """The probe text for a character reference or a JSON escape, or None to keep it as written."""
    if match[3] is not None:
        return _NAMED_ENTITIES.get(match[3])
    code = int(match[1]) if match[1] is not None else int(match[2] or match[4], 16)
    if code >= 0x110000:
        return None
    c = chr(code)
    if _is_hidden(c):
        return ''
    # A blank renders as itself (a no-break space too). A line break reference renders as
    # a blank inside a paragraph; it is read as a space, so no line edge moves. Other
    # control references stay as written.
    if c == '\t' or unicodedata.category(c) == 'Zs':
        return c
    if c.isspace():
        return ' '
    return c if c.isprintable() else None


def _without_format(text, positions=None, kept=()):
    """The probe text: what a reader sees, with a map back to the original.

    Format (Cf) and other default-ignorable characters are dropped; then a Markdown
    escape of token punctuation is dropped and a numeric or supported named character
    reference for a printable character or a blank is read as that character (a line
    break reference as a space), and a decomposed Turkish letter is composed. positions
    receives the original index of every probe character (a decoded reference maps to
    its '&', a composed letter to its base letter) only when the probe differs from
    text. Linear in the text length.
    kept names what stays as written: 'named' (&lt;), 'coded' (\\u003d, %3D, \\x3d).
    """
    if text.isascii():
        if '\\' not in text and '&' not in text and '%' not in text:
            return text
        visible, index = text, range(len(text))
    elif _INVISIBLE.search(text) or any(unicodedata.category(c) == 'Cf' for c in text):
        index = [i for i, c in enumerate(text) if c < '\x80' or not _is_hidden(c)]
        visible = ''.join(text[i] for i in index)
    else:
        visible, index = text, range(len(text))
    if '\\' in visible or '&' in visible:
        parts, mapped, end = [], [], 0
        for match in _ESCAPE_OR_ENTITY.finditer(visible):
            value = '' if match.lastindex is None else _entity_value(match)
            if value is None or match[3] and 'named' in kept or match[4] and 'coded' in kept:
                continue
            start = match.start()
            parts.append(visible[end:start])
            mapped.extend(index[end:start])
            if value:
                parts.append(value)
                mapped.append(index[start])
            end = match.end()
        if parts:
            parts.append(visible[end:])
            mapped.extend(index[end:])
            visible, index = ''.join(parts), mapped
    if 'coded' not in kept:
        visible, index = _decode_percent_or_hex(visible, index)
    marks = [match.end() - 1 for match in _DECOMPOSED.finditer(visible)]
    if marks:
        mapped, end = [], 0
        for mark in marks:
            mapped.extend(index[end:mark])
            end = mark + 1
        mapped.extend(index[end:])
        visible, index = _composed(visible), mapped
    if len(visible) == len(text):
        return text
    if positions is not None:
        positions.extend(index)
    return visible


_BLANK_LINES = _pattern(r"\n(?:[^\S\n]*\n)+")
_CODED = _pattern(r"(?:%|\\x)[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4}")
_PERCENT_OR_HEX_ESCAPE = _pattern(r"(?:%|\\{1,2}x)([0-9A-Fa-f]{2})")


def _decode_percent_or_hex(visible, index):
    """Decode ASCII printable/whitespace URL %xx and \\xNN escapes for the redaction probe."""
    if '%' not in visible and '\\x' not in visible:
        return visible, index
    parts, mapped, end = [], [], 0
    for match in _PERCENT_OR_HEX_ESCAPE.finditer(visible):
        code = int(match[1], 16)
        if code >= 0x80:
            continue
        char = chr(code)
        if char == '\t':
            value = char
        elif char.isspace():
            value = ' '
        elif char.isprintable():
            value = char
        else:
            continue
        start = match.start()
        parts.append(visible[end:start])
        mapped.extend(index[end:start])
        parts.append(value)
        mapped.append(index[start])
        end = match.end()
    if not parts:
        return visible, index
    parts.append(visible[end:])
    mapped.extend(index[end:])
    return ''.join(parts), mapped


_STATUS_LABEL = _pattern(_TURKISH_NAME, re.IGNORECASE)
_PLACEHOLDER_WORDS = frozenset({
    'pass', 'passwd', 'password', 'secret', 'token', 'apikey', 'api_key',
    'api-key', 'passphrase', 'changeme', 'change_me', 'change-me', 'changeit',
    'placeholder', 'redacted', '[redacted]', 'your_password', 'your-password',
    'your_secret', 'your-secret', 'your_token', 'your-token', 'your_api_key',
    'your-api-key', 'your_passphrase', 'your-passphrase', 'none', 'null',
    'empty', 'undefined', 'password_here',
})
_PLACEHOLDER_TEMPLATE = _pattern(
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


# What stands in the value of a short password flag in documentation and code: a template
# (<parola>, [parola], {password}, {{ password }}, %s), a variable name and a port mapping
# (docker run --name mysql -p3306:3306).
_FLAG_TEMPLATE = _pattern(
    r"<[^<>]+>|\[[^\[\]]+\]|\{[^{}]+\}|\{\{[^{}]+\}\}|%s|%\([^()\s]+\)s|[A-Z]+(?:_[A-Z]+)+"
    r"|(?:[0-9.]+:)?[0-9]{1,5}(?:-[0-9]{1,5})?:[0-9]{1,5}(?:-[0-9]{1,5})?(?:/(?:tcp|udp))?")
_TURKISH_PLACEHOLDERS = frozenset({'parola', 'şifre', 'sifre'})
_FLAG_SUFFIX = _pattern(r"[\u2018\u2019][a-zçğıöşü]{1,20}")
_CREDENTIAL_LOOK = _pattern(r"[0-9@#$%^&*+=~!]|[a-z][A-Z]|\A[a-z]{16,}\Z")


def _is_flag_text(raw, attached):
    """True when what follows a short password flag is not a password.

    A quoted value or one attached to the flag (-pSECRET) is a password unless it is a
    placeholder, a variable, a mask or the text between two strings of code or JSON. A
    separate unquoted word may be prose ("sshpass -p kullanma"), so like the value of a long
    flag it has to look like a credential.
    """
    value = _unquote_curl_cred(raw)
    if raw.lstrip('\\')[:1] in ('"', "'"):
        if (value != value.strip() or not value or value[0] == '$' and raw[0] != "'"
                or value[0] in ',:;}])+.&' and value[-1] in ',:;{[(+.&'):
            return True
        if re.match(r"\$[A-Za-z_]", value):
            # The shell expands nothing in single quotes: '$PASS' names a variable, '$ecretVal9' does not.
            return re.fullmatch(r"\$(?:[A-Z_][A-Z0-9_]*|[a-z_]+)", value) is not None
        attached = True
    else:
        # In the JSON form the next line follows the value behind an escaped line break.
        value = re.split(r"\\{1,8}[nrt]", value, maxsplit=1)[0]
    word = value.strip(' .,;:!?()*_~=\\\u2026\u201c\u201d')
    if value.startswith('[REDACTED]') or not any(map(str.isalnum, word)):
        return True
    if any(_is_placeholder(text) or _FLAG_TEMPLATE.fullmatch(text) for text in (value, word)):
        return True
    if word.replace('İ', 'i').lower() in _TURKISH_PLACEHOLDERS:
        return True
    if attached:
        return _FLAG_SUFFIX.fullmatch(word) is not None
    return len(word) < 4 or _CREDENTIAL_LOOK.search(word) is None


# A variable or a template beside a Markdown label. The shell expands $PASS and $pass, while
# $ecretVal9 is a password that starts with a dollar sign.
_SHELL_VARIABLE = _pattern(r"\$(?:[A-Z_][A-Z0-9_]*|[a-z_]+)")
_WEB_ADDRESS = _pattern(r"(?i)<?[a-z][a-z0-9+.-]{1,20}://")
_ALGORITHM_NAME = r"(?i:argon2(?:id|i|d)|base(?:32|58|64)url|[a-z]{2,8}[0-9]{1,4}with[a-z]{2,8})"
# One piece of a table cell that explains a field: a word, a number, a word with a short
# number (SHA256) or a number with a unit (128k), and algorithm names of another shape.
_TABLE_WORD = _pattern(
    r"[A-Za-z]*[0-9]{0,4}|[0-9]+[A-Za-z]{0,3}|[0-9]{2}T[0-9]{2}|" + _ALGORITHM_NAME)


def _is_template(text):
    if text.startswith('$') and text[1:2] not in ('{', '('):
        return _SHELL_VARIABLE.fullmatch(text) is not None
    return _is_placeholder(text) or _FLAG_TEMPLATE.fullmatch(text) is not None


def _is_marked_text(value, qualified=False):
    """True when what follows a label with Markdown marks is not a credential.

    Notes describe a field in this form more often than they fill it ("**API key:** Settings
    sayfasından", "- `password`: zorunlu alan"), so a single word of letters stays text for
    every label here, in one case or with a capital first letter, as do a template and a web
    address. A mixed-case word, 16 or more lower-case letters and any value with a digit or a
    symbol are masked. A value that is already masked stays as it is, so a second pass
    changes nothing.
    """
    if '[REDACTED]' in value:
        return _is_masked(value) or sum(map(str.isalnum, value.replace('[REDACTED]', ''))) < 8
    # Jev scans the JSON form too: the next line follows a word behind an escaped line break,
    # and the end of the string adds a quote and closing brackets.
    line = _own_line(value)
    if qualified:  # a plain label keeps the stricter reading: `**şifre:** Kx7mQ2v"` may end in a quote
        line = _without_json_end(line)
    if len(line) < 8 and len(line) < len(value):
        return True
    text = line.strip(' .,;:!?()[]}*_~"\'\x60\\')
    if _reads_as_prose(text) or text.isalpha() and text[1:] == text[1:].lower() and len(text) < _PROSE_WORD_LIMIT:
        return True
    return (_WEB_ADDRESS.match(text) is not None or _is_template(text)
            or _is_template(line.strip('*_~"\'\x60\\')))


_DATE = r"[0-9]{1,4}([-./])[0-9]{1,2}\1[0-9]{1,4}"
_DIGIT_TEXT = _pattern(
    r"(?i)(?:1password|(?:[0-9]{1,2}:[0-9]{2}|20[0-9]{2}-Q[1-4])(?=['\u2019]|\Z)|" + _DATE
    + r"(?:[-\u2013/]" + _DATE.replace(r"\1", r"\2") + r")?)(?:['\u2019t].{0,20})?")
# Where a login or a key is kept, or the address it is for: a wikilink or a Markdown link, a path
# from a root, a file by its ending, an IP address, a host with a common ending.
_POINTER = _pattern(
    r"(?i)!?\[\[.+|\[[^\[\]]+\]\(.+|(?:~|\.{1,2}|[a-z]:|\$home|\$\{home\}|%[a-z]+%)[/\\].+|%[a-z]+%\..+|/[a-z]+/.+"
    r"|[\w./\\-]+\.(?:md|txt|json|ya?ml|toml|ini|conf|cfg|env|key|pem|crt|kdbx?|pdf|docx?|xlsx?|csv|html?|php|py|js|ts|sh)"
    r"|(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:[:/][0-9]{1,5})?(?:/[\w./-]*)?"
    r"|(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|dev|app|co|tr|local|lan|home|internal|cloud)(?::[0-9]{1,5})?(?:/[\w./-]*)?")
# The same words without a random part: "server1" and "id_ed25519", not "Kx7mQ2vLp9".
_POINTER_WORD = _pattern(r"(?:[a-z\u00c0-\u024f]+|[A-Z\u00c0-\u024f][a-z\u00c0-\u024f]*|[A-Z]+)?[0-9]{0,8}")
# What a key or token label with a qualifier describes: numbers of a usage note ("48.213/12.500",
# "200.000-1.000.000", "~12500000/ay", "128K-200K", "$15.00/milyon"), the name of a model, a type or an
# algorithm ("gpt-6.2-sol", "AES-256-GCM"), a variable, and a key that is already cut short ("sk-...9f3a").
_GROUPED = r"[0-9]{1,3}(?:[.,][0-9]{3})+(?![0-9])"
_SHORT_COUNT = r"[0-9]{1,4}(?:[.,][0-9]{1,2})?[KkMm]"
_COUNTS = _pattern(r"[~\u2248%]?(?:" + _GROUPED + r"|[0-9]+(?=/))(?:/[0-9]+(?![.,0-9])|[-\u2013/]" + _GROUPED
                     + r")*(?:/[a-zçğıöşü]{1,10})?(?:['\u2019][a-zçğıöşü]{1,20})?"
                     r"|" + _SHORT_COUNT + r"(?:[-\u2013/]" + _SHORT_COUNT + r")*(?:/[a-zçğıöşü]{1,10})?"
                     r"|[$\u20ac\u20ba][0-9]+(?:[.,][0-9]+)*(?:/[a-zçğıöşü0-9]{1,10})?")
_KEY_NAME_OR_PART = _pattern(r"[A-Z]+(?:_[A-Z]+[0-9]{0,2}|_[0-9]{1,2})+|[\w-]{0,8}(?:\.{3}|\u2026|\*{3,})[\w-]{0,6}")
_KEY_LABEL = _pattern(r"(?i)(?:token|key|anahtar)[^ _-]*\Z")
_ALGORITHM = r"(?:AES|RSA|ECDSA|SHA|HMAC|PKCS|HS|RS|ES|PS|GCM|CBC|CTR|PEM|DER|JWT|JWE|GPT|GLM|API|SSH|TLS)[0-9]{0,4}"
_MODEL_WORD = _pattern(r"[a-z]+[0-9]{0,2}|[A-Z]{1,2}[a-z]+[0-9]{0,2}|n8n|" + _ALGORITHM + "|[0-9]{1,4}[A-Za-z]{0,2}|20[0-9]{6}")


def _is_pointer(text):
    """True when a value names a place (a note, a file, an address) and not a credential."""
    return (_POINTER.fullmatch(text) is not None
            and (text.startswith(('[', '!', '~', '.', '$', '%'))
                 or all(map(_POINTER_WORD.fullmatch, re.split(r"[-_./:\\]", text)))))


def _is_described(name, value):
    """True when what follows a label with a qualifier is not a credential.

    Beside the test of _is_marked_text() the value needs a digit, or is a run of 16 or more
    lower-case letters: "Şifre (en az 8 karakter): kullanıcı/yönetici belirler" stays text. A
    date, the app 1Password and a place hold digits and stay text, and so do a count beside a bare
    token label and the name of a model beside a key or token label. A password may be made of
    words and a number too, so its label does not get the last two.
    """
    line = _without_json_end(_own_line(value))
    text = line.strip(_MASK_MARKS)
    if not any(map(str.isdigit, text)):
        return re.fullmatch("[a-z]{16,}", text) is None
    if _DIGIT_TEXT.fullmatch(text) or _is_pointer(line.strip('.,;:!?*_"\'\x60')) or _is_pointer(text):
        return True
    name = name.strip()
    if _BARE_TOKEN_NAME.match(name) and (text.isdigit() or _COUNTS.fullmatch(line.strip('.,;:!?()*_"\'\x60'))):
        return True
    pieces = re.split(r"[-_./:]", text)
    return _KEY_LABEL.search(name) is not None and (
        _KEY_NAME_OR_PART.fullmatch(text) is not None or _KEY_NAME_OR_PART.fullmatch(line) is not None
        or len(pieces) > 1 and any(piece.isalpha() or re.fullmatch(_ALGORITHM, piece) for piece in pieces)
        and all(map(_MODEL_WORD.fullmatch, pieces)))


_FIELD_FOLLOWS = _pattern(r"""\\{0,8}["']?""" + _SPACE + r"*[:=](?!=)")


def _is_login_text(match):
    """True when the second word behind the label of a login is not its password. The password may
    come first and the address second; then the label rule masks it. A slash splits the pair, so a
    password without a digit is one there when it looks generated. Behind a comma a mixed-case word is
    a name as often ("WhatsApp'tan sor", createdAt), so it takes a symbol there; behind a blank or "ve"
    the sentence may simply go on ("ikisi de Bitwarden içinde"). The label of the next field is no
    password ("admin, newPassword: V"): the rules behind this one read its value."""
    value, gap = match['redact'], match['gap'].strip()
    text = _own_line(value).strip(_MASK_MARKS)
    if _is_marked_text(value) or _EMAIL.fullmatch(text) and '@' not in match['user']:
        return True
    if match['user'].strip('.:(').lower() in ('bkz', 'bakınız', 'see'):
        return True
    label = _NEXT_LABEL.match(match.string, match.start('redact'))
    if label is not None and label.end() >= match.end('redact'):
        return True
    if gap == ',' and not any(map(str.isdigit, text)) and (_own_line(value).endswith(':')
                                             or _FIELD_FOLLOWS.match(match.string, match.end('redact'))):
        return True
    if not _is_described('', value):
        return False
    if gap == ',' and re.search(r"[@#$%^&*+=~!]", text) is None:
        return True
    return (not gap or gap.isalpha() or any(map(str.isdigit, text))
            or _CREDENTIAL_LOOK.search(text) is None)


def _is_table_text(value):
    """True when a table cell beside a label explains the field instead of holding its value.

    A value mixes letters with digits, or is a run of 16 or more lower-case ASCII letters.
    Words and numbers joined by separators name a type, a model, an algorithm or a date
    (varchar(255), claude-opus-5-6, sha256-hmac, 2026-12-23T10:00), and a web address or a
    path points somewhere, so those cells stay text.
    """
    text = value.strip(' .,;:!?')
    if len(text) < 8 or '[REDACTED]' in text or _is_template(text):
        return True
    if text.isalpha():
        return _reads_as_prose(text) or text != text.lower()
    if not (any(map(str.isdigit, text)) and any(map(str.isalpha, text))):
        return True
    if _WEB_ADDRESS.match(text) or text.startswith(('/', './', '../', '~/')):
        return True
    pieces = re.split(r"[-_./:+=()\[\],@]", text)
    if len(pieces) == 1:
        # Password2026 alone is a password: a word with a number explains only beside others.
        return re.fullmatch(_ALGORITHM_NAME, text) is not None
    return all(map(_TABLE_WORD.fullmatch, pieces))


def _match_span(pattern, text, match):
    if pattern in _ASSIGNMENTS:
        return None if _is_prose_token(match) else match.span()
    if pattern is _LOGIN_PAIR:
        return None if _is_login_text(match) else match.span('redact')
    if pattern is _MARKED_ASSIGNMENT:
        start, stop = match.span('redact')
        value = text[start:stop]
        if _is_user_name(match, value):
            return None
        if (_is_marked_text(value, match['qualified'] is not None) or _is_token_count(match['name'], value)
                or match['qualified'] is not None and _is_described(match['name'], value)):
            return None
        return start, stop
    if pattern is _APP_PASSWORD:
        # Two groups on the BIP39 list are words ("secret: this must stay safe"); random letters
        # hit that list about once in 170,000 passwords. The same goes for everyday Turkish words.
        words = re.split("[ \u00a0]", match[0])
        start = match.start()
        if (_APP_PASSWORD_LABEL.search(text, max(0, start - 160), start) is None
                or sum(word in _bip39_index() or word in _TURKISH_WORDS for word in words) > 1):
            return None
        return match.span()
    if pattern is _STATEMENT_PASSWORD:
        # Words joined by _ or - that hold a label name the value ('csrf_token', 'your_password_here').
        value = match['redact']
        words = re.fullmatch(r"[a-zçğıöşü]+(?:[_-][a-zçğıöşü]+)+", value.lower()) and value in (value.lower(), value.upper())
        named = words and re.search(r"(?<![^_-])(?:pass(?:word)?|(?:parola|şifre|sifre)[a-zçğıöşü]*|token|secret|key|anahtar)(?![^_-])",
                                    value.lower())
        return None if named or _is_template(value) else match.span('redact')
    if pattern is _TABLE_ROW:
        start, stop = match.span('redact')
        while stop - start > 2 and text[start] == text[stop - 1] and text[start] in '*_~\x60"\'':
            start, stop = start + 1, stop - 1
        return None if _is_table_text(text[start:stop]) else (start, stop)
    if pattern is _XML_SECRET:
        group = 'cdata_redact' if match.group('cdata_redact') is not None else 'redact'
        start, stop = match.start(group), match.end(group)
        return None if _is_placeholder(text[start:stop], min_len=8) else (start, stop)
    if pattern is _CURL_USER or pattern is _CURL_PROXY:
        start, stop = match.start('redact'), match.end('redact')
        return None if _is_curl_user_placeholder(text[start:stop]) else (start, stop)
    if pattern is _SHORT_PASSWORD_FLAG or pattern is _SQL_PASSWORD_FLAG:
        start, stop = match.span('redact')
        option = _FIND_OPTION if pattern is _SHORT_PASSWORD_FLAG else _CMDLET_OPTION
        if text[start - 1] in 'pP' and option.match(text, start):
            before = text[match.start():start]
            if ('.exe' in before.lower() and not _LOGIN_OPTION.search(before)
                    and _NAMES_A_FILE.search(text, max(0, match.start() - 512), match.start())):
                return None
        return None if _is_flag_text(text[start:stop], text[start - 1] in 'pP') else (start, stop)
    if pattern is _QUOTED_AUTHORIZATION:
        value = match['redact'].split(None, 1)[1]
        return None if _is_placeholder(value) or _reads_as_prose(value) else match.span('redact')
    if pattern is _EVM_PRIVATE_KEY:
        return match.span('redact')
    return match.start(), match.end()


# A status word is a known password-lifecycle verb in a finite form, or a
# fixed word. Any other lowercase word (zorbalikxq) may be the password itself.
_STATUS_WORD = _pattern(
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
    label, _, word = _composed(text[start:end - 1]).partition(': ')
    return _STATUS_WORD.fullmatch(word) is not None and _STATUS_LABEL.fullmatch(label) is not None


# The value group of the rules that read a label and the word behind it. That word ends at a blank,
# so behind an escaped line break, or behind an outer label ("Token (panel): **Şifre:** V"), it may
# hold the label of the next secret, whose value stands after the blank.
_VALUE_GROUPS = {_ASSIGNMENT: 'value', _UNDERSCORE_ASSIGNMENT: 'value', _MARKED_ASSIGNMENT: 'redact', _LOGIN_PAIR: 'redact'}
_ESCAPED_BREAK = _pattern(r"\\{1,8}[nrt]")
_NEXT_LABEL = _pattern(r"(?i)[^\w\s]{0,6}(?=\w)(?:" + _SECRET_NAME + "|" + _LOGIN_LABEL + _LOGIN_SECRET
                         + r")[^\w\s]{0,6}(?:" + _QUALIFIER + r")?[^\w\s]{0,6}" + _SPACE + r"*[:=][^\w\s]{0,6}")
_LABEL_SIGN = _pattern(r"[:=][^\w\s]{0,6}\Z")
# Every value given back to the scan is read once more for each label in it. Beyond this length it
# is masked whole instead, so a long run of labels without a blank stays linear.
_REREAD_LIMIT = 8192


def _secret_spans(pattern, text):
    """The spans of the secrets a pattern finds in a text, in order.

    A value that turns out to be text is read again from its start, and a masked value ends before
    an escaped line break that opens the next label: no label is lost inside the value of another.
    """
    group, position = _VALUE_GROUPS.get(pattern), 0
    if group is None:
        yield from filter(None, (_match_span(pattern, text, match) for match in pattern.finditer(text)))
        return
    while (match := pattern.search(text, position)) is not None:
        span, position = _match_span(pattern, text, match), match.end()
        start, stop = match.span(group)
        if span is None:
            if stop - start <= _REREAD_LIMIT:
                position = start
            elif pattern.search(text, start, stop):
                span = match.span() if pattern in _ASSIGNMENTS else (start, stop)
        elif text[start] not in _VALUE_MARKS + '\\':
            for line in _ESCAPED_BREAK.finditer(text, start, stop):
                label = _NEXT_LABEL.match(text, line.end())
                if label is not None and label.end() >= stop:
                    span, position = (span[0], line.start()), line.start()
                    break
            else:
                # The next label glued to the value without a blank: `V1<br>**Parola:** V2`.
                if _LABEL_SIGN.search(text, max(start, stop - 8), stop):
                    for edge in re.compile(r'(?<![^\W_])(?=[^\W_])').finditer(text, max(start + 1, stop - 80), stop):
                        label = _NEXT_LABEL.match(text, edge.start())
                        if label is not None and label.end() >= stop:
                            span, position = (span[0], edge.start()), edge.start()
                            break
        if span is not None:
            yield span


def _sub_normalized(pattern, text, positions, status_source=None):
    parts, mapped, spans = [], [], []
    end, count = 0, 0
    for mstart, mstop in _secret_spans(pattern, text):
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
        if _DECOMPOSED.match(text, stop - 1):
            stop += 1  # The mark of a masked last letter goes with it.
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


def _redact(text, patterns, preserve_status=False, *, collect=None, prepared=None, provider_spans=(), kept=()):
    if prepared is None:
        positions = []
        normalized = _without_format(text, positions, kept)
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
            elif pattern in _ASSIGNMENTS or pattern in _CUSTOM_PATTERNS or pattern is _CURL_PROXY:
                spans = [(start, stop, '[REDACTED]') for start, stop in _secret_spans(pattern, result)
                         if not (preserve_status and pattern is _ASSIGNMENT and _is_status_line(result, start, stop))]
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


def _is_masked_field(match, value):
    """True when an assignment match is a name and the mask an earlier write left there: `"parola": "[REDACTED]"`.

    What stands before the label has to read as the start of a name (`github_token`): glued to one, a
    secret is part of it (`DB=<secret>_password=[REDACTED]`). In a JSON or shell text the next line is glued
    to the mask (`[REDACTED]\\nParola: ...`): only a label or a plain word there is no secret."""
    name = match["name"].strip()
    if not (_OLD_MASK.fullmatch(value) or _is_masked(value)) or len(name) > 40:
        return False
    if value.lstrip('\\')[:1] in ('"', "'") and _own_line(value).count(value.lstrip('\\')[0]) == 1:
        return False  # an open quote: the rest of the value stands behind the mask
    for line in _ESCAPED_BREAK.split(value)[1:]:
        label, sign, rest = re.fullmatch(r'([^:=]*)([:=]?)(.*)', line, re.S).groups()
        word, rest = label.strip(_MASK_MARKS), rest.strip(_MASK_MARKS)
        if (_CREDENTIAL_LOOK.search(word) or not (sign or word == 'REDACTED' or _reads_as_prose(word))
                or rest != 'REDACTED' and (not _reads_as_prose(rest) or any(True for _ in _secret_spans(_ASSIGNMENT, line)))):
            return False
    prefix = name[:max(at for at in range(len(name)) if at == 0 or _LABEL.fullmatch(name, at))]
    return len(prefix) <= 12 and not any(letter.isdigit() for letter in prefix)


def _holds_only_masks(text, result):
    """True when all that masking a text again changed are the fields of its old masks."""
    parts, end = [], 0
    for start, stop in _secret_spans(_ASSIGNMENT, text):
        match = _ASSIGNMENT.match(text, start)
        if match is None or not _is_masked_field(match, text[match.start('value'):stop]):
            return False
        parts += text[end:start], '[REDACTED]'
        end = stop
    return result == ''.join(parts) + text[end:]


def redact(text, state, *, preserve_status=False, late=True):
    result, count = _redact_all(text, state, preserve_status=preserve_status, late=late)
    # A note that holds nothing but masks has no secret: masking those again would drop the names of its
    # fields, and refuse every edit of it. Only the whole result tells: beside one more masked character,
    # an old mask left alone can keep the neighbouring secret visible.
    if count and '[REDACTED]' in text and _holds_only_masks(text, result):
        return text, 0
    return result, count


def _redact_all(text, state, *, preserve_status=False, late=True):
    # late=False leaves out the two rules of 3.34.0 that run last on what the others left (_redact_secrets).
    if not isinstance(text, str):
        raise ValueError('secret filter input must be text')
    # A label or a blank may be written as &nbsp;, \\u003d or %20, and a value may hold one of these: a decoded
    # one would cut it in two. Such a text is read as written and decoded; what any reading finds is hidden.
    # Decoded only the paragraphs that hold one, so a long note with a single %20 costs no second reading.
    if not (_NAMED_ENTITY.search(text) or _CODED.search(text)):
        return _redact_reading(text, state, preserve_status, late)
    masks = []
    _redact_reading(text, state, preserve_status, late, ('named', 'coded'), masks)
    for start, stop in _paragraphs(text):
        part = text[start:stop]
        kinds = [kind for kind, pattern in (('named', _NAMED_ENTITY), ('coded', _CODED)) if pattern.search(part)]
        for kept in [()] * bool(kinds) + ([('named',), ('coded',)] if len(kinds) == 2 else []):
            found = []
            _redact_reading(part, state, preserve_status, late, kept, found)
            masks += [(start + left, start + right, value) for left, right, value in found]
    return _restore_original(text, masks)


def _paragraphs(text):
    """(start, stop) of the parts of a text between its blank lines."""
    start = 0
    for blank in _BLANK_LINES.finditer(text):
        yield start, blank.start()
        start = blank.end()
    yield start, len(text)


def _redact_reading(text, state, preserve_status, late, kept=(), masks=None):
    """One reading of the text; masks receives every hidden span of the original."""
    preserve_status = preserve_status and ': ' in text and '.' in text
    normalized_positions = []
    probe = _without_format(text, normalized_positions, kept)
    prepared = probe, normalized_positions
    early_curl = []
    # Find curl credentials before another mask can consume an argument's quote.
    # Both the command and a user option must survive format-character removal.
    if 'curl' in probe.lower():
        for pattern, hint in ((_CURL_USER, _CURL_USER_HINT), (_CURL_PROXY, _CURL_PROXY_HINT)):
            if hint.search(probe):  # one scan each: spans are collected in the original coordinates
                _redact(text, (pattern,), collect=early_curl.extend, prepared=prepared)
    # Find provider tokens before sequential substitutions can hide part of one.
    provider_spans = _token_spans(text, range(len(text)), provider_patterns=_PROVIDER_TOKEN_PATTERNS)
    if len(probe) != len(text):
        provider_spans.extend(_token_spans(probe, normalized_positions,
                                          provider_patterns=_PROVIDER_TOKEN_PATTERNS))
    literals = _custom_literals(state)
    if masks is None and not early_curl and not provider_spans:
        return _redact_secrets(text, literals, preserve_status, prepared=prepared, late=late, kept=kept)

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
                                   prepared=prepared, provider_spans=provider_spans, late=late, kept=kept)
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
    if masks is not None:
        masks.extend(curl_masks)
    if not provider_spans:
        return curl_result

    # Provider masks can hide part of a Basic credential or custom literal, or
    # expose a new match. Preserve both substitution sequences before restoring.
    provider_result, spans_with_providers = scan(provider_spans)
    provider_masks = []
    _restore_original(text, spans_with_providers, provider_masks.extend)
    combined_masks = []
    result = _restore_original(text, curl_masks + provider_masks, combined_masks.extend)
    if masks is not None:
        masks.extend(provider_masks)
    # An identical rendered string can leave different copies of repeated text
    # visible. Reuse a result only if it covers the full union of positions.
    combined_size = covered_size(combined_masks)
    if combined_size == covered_size(provider_masks):
        return provider_result
    if combined_size == covered_size(curl_masks):
        return curl_result
    return result


def _basic_auth_spans(text, positions):
    spans = []
    for match in _BASIC_AUTH.finditer(text):
        try:
            decoded = base64.b64decode(match[1], validate=True)
        except (ValueError, binascii.Error):
            continue
        if b':' not in decoded:
            continue
        start, stop = match.span()
        spans.append((positions[start], positions[stop - 1] + 1, '[REDACTED]'))
    return spans


def _redact_secrets(text, literals, preserve_status, collect=None, *, prepared=None, provider_spans=(), late=True,
                    kept=()):
    result, count = _redact(text, BUILTIN_PATTERNS, preserve_status, collect=collect,
                            prepared=prepared, provider_spans=provider_spans)
    basic_positions = []
    if count == 0 and prepared is not None:
        basic_probe, basic_positions = prepared
    else:
        basic_probe = _without_format(result, basic_positions, kept)
    basic_spans = _basic_auth_spans(result, range(len(result)))
    if len(basic_probe) != len(result):
        basic_spans.extend(_basic_auth_spans(basic_probe, basic_positions))
    if basic_spans:
        result, matches = _restore_original(result, basic_spans, collect)
        count += matches
    literal_probe = prepared if count == 0 else None
    for literal in literals:
        normalized = _without_format(literal, kept=kept)
        if (len(normalized) >= 4 and '[REDACTED]' not in normalized
                and normalized not in '[REDACTED]'):
            if literal_probe is None:
                positions = []
                literal_probe = _without_format(result, positions, kept), positions
            # The literal as written too: its last letter may stand before a mark in the text.
            pattern = re.compile(re.escape(normalized) + '|' + re.escape(literal))
            result, matches = _redact(result, (pattern,), collect=collect, prepared=literal_probe)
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
    if not late:
        return result, count
    probe = prepared[0] if prepared else text
    lower, last = probe.lower(), []
    if 'sqlcmd' in lower or 'osql' in lower or 'bcp' in lower:
        last.append(_SQL_PASSWORD_FLAG)
    if _UNDERSCORE_HINT.search(probe):
        last.append(_UNDERSCORE_ASSIGNMENT)
    if last:
        # On what is left, so they cannot hide a match of the rules and the literals above.
        result, matches = _redact(result, last, collect=collect, prepared=literal_probe, kept=kept)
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


def _numbered_key(name):
    """True for an object key that carries a number (`7`, `"7"`, `word7`, `kelime_07`), in
    any digit glyph (`¹`, `①`, `⑫`, see _PHRASE_DIGIT)."""
    return (isinstance(name, (int, float)) and not isinstance(name, bool)) or (
        isinstance(name, str) and _PHRASE_NUMBER.search(name) is not None)


def recovery_phrase_spans(value, sequences=(list, tuple), prose=False):
    """Recovery phrases split over the string values of a structured value.

    A phrase sent one word per list element, per numbered key or per object is in no
    single string. Here every string value of the request (object keys left out; an empty
    one, or one that is only a number, is a list number and is skipped) is read in document
    order, one per line, and the phrase detector runs once over that text, whatever the
    nesting depth: a phrase is found across values, lists and maps, next to any number of
    sibling tags or enum values. An object key on the path of the values counts as a label
    (`seed: [...]`).
    A list and a line keep the order their author gave them, so the wallet check can read
    them; a map or a set of records does not (its keys may come sorted in any way). A run is
    therefore masked whole when it holds twelve list words or more from
    entries: a value under a key that carries a number (`"7"`, `word7`, `kelime_07`, or a
    row under such a key), a one-word value of a map or of a record, or a one-word cell of a
    row (a list inside a list). It is also masked whole when a number stands between its
    first and last string in document order, as a digit between the words of a text run
    does (see _PHRASE_LAYOUT): a number value, a string that is only a number, or a key that
    carries one (a card row as `{"row": 7, "words": "..."}`, `{"7": {"words": [...]}}` or
    `["1", w1, "7", w7, ...]`). The numbers themselves are not read.
    prose: the value is the header of a note, where a map of one-word values is a word list to learn
    and a number can be a year or a level. Unless the run, or its part in one field of the header, is as
    long as a wallet makes it (12, 15, 18, 21 or 24 words), a number there counts once, as a place on a card (1 to 24), and more than four of them
    stand between the words of a phrase.
    Returns one list per phrase found, holding (path, start, end) for every string the
    phrase touches: the path is a tuple of keys and indexes, start:end the part of that
    string the phrase covers. Empty when there is none. Pure and linear."""
    # (path, item, named: under a label key, numbered: under a key with a number, in_list: an
    # element of a list, entry: a one-word string here is an entry of a map, record or row)
    # marks: numbers met so far in document order (number values, number-only strings, keys
    # with a number); each leaf keeps the count met up to it.
    leaves, stack, marks = [], [((), value, False, False, False, False)], 0
    numbers = []  # the place each number names, None when it names none

    def counts(number):
        found = re.findall(r'\d+', unicodedata.normalize('NFKC', str(number))) if prose else ()
        # `bip39_7` names place 7; 0.7 names none.
        place = found and int(found[-1 if isinstance(number, str) else 0][-9:])
        numbers.append(place if place and place <= 24 else None)
        return 1

    while stack:
        path, item, named, numbered, in_list, entry = stack.pop()
        marks += numbered and counts(path[-1])
        if isinstance(item, str):
            # Read as the probe reads it: an invisible character, a Markdown escape or a
            # character reference turns neither a list number (`&#49;`, `1​`) nor an
            # empty value into a word. Both are short; a long value is read in the probe.
            bare = item.strip()
            if len(bare) <= 64:
                bare = _without_format(bare).strip()
            if bare and not _PHRASE_NUMBER.fullmatch(bare):
                leaves.append((path, item, named, numbered or (entry and len(bare.split()) == 1), marks, numbered))
            elif bare:
                marks += counts(bare)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            marks += counts(item)
        elif isinstance(item, dict):
            stack.extend(((*path, name), child,
                          named or (isinstance(name, str)
                                    and bool(_PHRASE_LABEL.search(_without_format(name)))),
                          _numbered_key(name), False, True)
                         for name, child in reversed(item.items()))
        elif isinstance(item, sequences):
            # A list inside a list, or under a numbered key, is a row of a card.
            row = in_list or numbered
            stack.extend(((*path, index), child, named, False, True, row)
                         for index, child in reversed(list(enumerate(item))))
    if len(leaves) < 2:
        return []
    starts, offset = [], 0
    for leaf in leaves:
        starts.append(offset)
        offset += len(leaf[1]) + 1
    joined = '\n'.join(leaf[1] for leaf in leaves)
    positions = []
    probe = _without_format(joined, positions)
    # Where each leaf starts in the probe (the map back to the original only grows).
    probe_starts = [bisect.bisect_left(positions, start) for start in starts] if positions else list(starts)
    probe_starts.append(len(probe) + 1)

    def touched(start, end):
        """(leaf index, start, end in the leaf) for a span of the probe."""
        if positions:
            start, end = positions[start], positions[end - 1] + 1
        index = bisect.bisect_right(starts, start) - 1
        while index < len(leaves) and starts[index] < end:
            yield index, max(start - starts[index], 0), min(end - starts[index], len(leaves[index][1]))
            index += 1

    def whole(start, end):
        entries, first, last = 0, None, None
        sizes = {}  # words of the run, whole and in each field: `type: note` beside a card is a list word too
        for index, _, _ in touched(start, end) if prose else ():
            size = len(_PHRASE_TOKEN.findall(probe, max(start, probe_starts[index]),
                                             min(end, probe_starts[index + 1] - 1)))
            for field in (None, leaves[index][0][:1]):
                sizes[field] = sizes.get(field, 0) + size
        words = prose and not set(sizes.values()) & set(_PHRASE_BIP39_SIZES)
        for index, _, _ in touched(start, end):
            _, _, named, entry, _, numbered = leaves[index]
            if words:
                entry = numbered
            if named:
                return True
            if entry:
                # Count the words as the probe shows them (`sh&#105;ft` is one word).
                entries += len(_PHRASE_TOKEN.findall(
                    probe, max(start, probe_starts[index]), min(end, probe_starts[index + 1] - 1)))
            first = index if first is None else first
            last = index
        # A number between the first and the last string of the run.
        return entries >= _PHRASE_MIN_WORDS or (
            first is not None and (len(set(numbers[leaves[first][4]:leaves[last][4]]) - {None}) > 4 if words
                                  else leaves[last][4] > leaves[first][4]))

    return [[(leaves[index][0], low, high) for index, low, high in touched(*match.span())]
            for match in _RECOVERY_PHRASE.finditer(probe, whole)]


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
