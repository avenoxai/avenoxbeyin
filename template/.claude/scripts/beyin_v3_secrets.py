"""Mask both readings. Removing invisible characters can erase a boundary or join a split token."""

from pathlib import Path
import base64
import binascii
import bisect
import functools
import hashlib
import hmac
from itertools import accumulate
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


# Match credential suffixes including Turkish possessives. Leave API_KEY_COUNT alone.
_TURKISH_POSSESSIVE = r"[ıi](?:m[ıi]z|n[ıi]z|m|n)?"
_TURKISH_NAME = (r"(?:(?:parola|şifre|sifre)(?:s[ıi]|m[ıi]z|n[ıi]z|m|n)?"
                 r"|(?:api|erişim|erisim|gizli|özel|ozel)[ _-]?anahtar(?:" + _TURKISH_POSSESSIVE + ")?"
                 r"|token['\u2019]?" + _TURKISH_POSSESSIVE + ")")
# Bare PWD can name a directory. Require an ODBC separator for pwd and a prefix for pass.
_CREDENTIAL_SPELLING = (r"pass[_ -]?phrase|subscription[_ -]?key|pgpassword|mysql_pwd"
                        r"|(?<=_)pass|(?<=;)pwd|(?<=;[ \t])pwd")
# Only a case-sensitive seam starts a suffix: dbPassword, myDBPASSWORD, DbPassword and JWTSecret, but not DBPASSWORD.
_JOINED = r"(?-i:[a-z][a-zA-Z0-9]*(?=[A-Z])|[A-Z][a-zA-Z0-9]*(?:(?<=[a-z0-9])(?=[A-Z])|(?=[A-Z][a-z])))"
_SECRET_WORD = (r"(?:api[_ -]?key|access[_ -]?token|token|secret(?:[_ -]?access)?[_ -]?key(?:[_ -]?base)?"
                r"|private[_ -]?key|(?:client|encryption|signing|master)[_ -]?(?:key|secret)"
                r"|(?:account|shared[_ -]?access)[_ -]?key"
                r"|mnemonic(?:[_ -]?phrase)?|(?:seed|recovery)[_ -]?phrase"
                r"|secret|password|passwd|" + _CREDENTIAL_SPELLING + "|" + _TURKISH_NAME + ")")
# Exclude escaped line breaks.
_SECRET_NAME = (r"(?!(?<=\\)(?-i:[nrt](?=[A-Z_])|[nr](?=[a-z])(?!ecovery)))(?!(?:pad|eos|bos|unk|sep|cls|mask)_?token(?a:(?![a-z0-9_])))"
                r"(?:(?a:[a-z_][a-z0-9_]*_|_)|" + _JOINED + ")?" + _SECRET_WORD)
# ASCII boundaries matter here. Unicode IGNORECASE includes İ and ı in [a-z].
_NAME_START = r"(?:(?a:(?<![a-z0-9_]))|(?-i:(?<=\\[nrt])))"
_LINE_END = r"(?=[ \t]*(?:\r?\n|\Z))"
# Allow punctuation and a Turkish suffix after a closing backtick run.
_AFTER_VALUE = (r"""[.,;:!?)\]}'"*_~|\u2019\u201d\u00bb\u203a\u2026\u2014\u2013]{0,3}"""
                r"""(?:\s|\Z)""")
_TURKISH_SUFFIX = r"['\u2019](?-i:[a-zçğıöşü]){1,20}(?=" + _AFTER_VALUE + ")"
# In ambiguous JSON mask through the last quote so a credential tail cannot escape.
_BASE_QUOTED_VALUE = r"""\\{0,8}["\']\S{8,}\\{0,8}["\']"""
_FREE_QUOTE = r"""(?<![\\\x60"'])"""
_STRUCTURAL_END = r"""(?=[,;)\]}]|\s|\Z)"""


def _quoted_values():
    """Exclude complete quoted values shorter than eight characters."""
    values, short = [], []
    marks = [(quote, 0, _STRUCTURAL_END) for quote in '"\'']
    # Nested JSON quotes have 1, 3 or 7 backslashes. Fewer can close the outer string.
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
        # A quote-only token before a comma could open a longer string.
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
    # An inner backtick run must precede a value character, keeping the scan linear.
    # Only setx counts runs in the first eight characters and masks suffixes.
    character = r"[^\x60\s,;]"
    inner_run = (r"\x60+(?=" + character + r")(?!" + _AFTER_VALUE
                 + ("|" + _TURKISH_SUFFIX if suffix else "") + ")")
    step = "(?:" + character + "|" + inner_run + ")"
    head = step + "{7,}" if head_runs else character + "{7,}" + step + "*"
    return start + r"[^\"'\x60\s,;]" + head


def _backtick_value(opener, close, before_line_end, short_run=None):
    # Shorter runs belong to the value. Require a trailing tick for fences to spare language tags.
    character = r"(?!\\[nrt])[^\x60\s]"
    step = "(?:" + character + ("" if short_run is None
                                else "|" + short_run + r"(?=[^\x60\s])") + ")"
    ending = close + r"(?:(?=\x60*" + _AFTER_VALUE + r")|\S*)"
    ending += "|" + r"""(?<!["\]}])""" + before_line_end + _LINE_END
    return opener + character + step + "{7,}?(?:" + ending + ")"


# Keep documented variable names. Bound the opener to avoid quadratic scans.
def _backtick_span():
    return (r"""(?!(?-i:\x60+[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\x60))(?:"""
            + _backtick_value(r"\x60", r"\x60", r"\x60*") + "|"
            + _backtick_value(r"\x60\x60", r"\x60\x60", r"\x60*", r"\x60") + "|"
            + _backtick_value(r"(?P<fence>\x60{3,16})", r"(?P=fence)", r"\x60+",
                              r"(?!(?P=fence))\x60+") + ")")


# Keep empty assignments only at a token boundary, including inside JSON strings.
_EMPTY_END = (r"""(?:\\{0,8}["']|[.,;:!?)\]}*_~|\u2019\u201d\u00bb\u203a\u2026\u2014\u2013]){0,8}"""
              r"""(?:\s|\Z|\\{1,8}[nrt])""")
_EMPTY_ASSIGNMENT = (r"""(?!(?-i:\x60+[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+="""
                     r"""(?:\\{0,8}"\\{0,8}"|\\{0,8}'\\{0,8}')?\x60+)(?="""
                     + _EMPTY_END + r"|['\u2019](?-i:[a-zçğıöşü]){1,20}(?=" + _EMPTY_END + ")))")
# The guard stands before every alternative: the unquoted rule must not read a short complete quoted
# value of the JSON form either.
_SECRET_VALUE = (_SHORT_QUOTED_GUARD + "(?:" + _QUOTED_ALTERNATIVES + "|" + _EMPTY_ASSIGNMENT
                 + _backtick_span() + "|" + _unquoted_value() + ")")

# A digit-bearing setx value can contain short or unclosed spans. Mask to the token end.
_SETX_FALLBACK = (r"""(?=[^\s,;]*\d)[^"\'\s,;](?=[^\s,;]{7})\S*?(?="""
                  + _AFTER_VALUE + ")")
# Bound repeated lookahead in adjacent SetEnvironmentVariable calls.
_SETX_DIGIT_REACH = 1024


# After real or escaped breaks require a digit and either indentation or a line to itself.
# A quoted name may close a subscript: os.environ["NAME"] = "value". The quote is required so a Markdown
# reference link [token]: url stays text. := (Go) and => (Ruby, PHP, Perl) count as : and =.
_SPACE = r"[^\S\r\n]"
_LINE_BREAK = r"(?:\r\n?|\n|(?-i:(?:\\{1,8}r)?\\{1,8}n))"
_NEXT_WORD = r"(?:[^\s\\]|\\(?!(?-i:[nrt])))"
_VALUE_GAP = (_SPACE + "*(?:" + _LINE_BREAK + "(?:" + _SPACE + "*" + _LINE_BREAK + ")*"
              + r"(?=(?:" + _SPACE + r"|(?-i:\\{1,8}t))*" + _NEXT_WORD + r"*\d)"
              + "(?:(?:" + _SPACE + r"|(?-i:\\{1,8}t))+|(?=" + _NEXT_WORD + "+" + _SPACE + "*(?:"
              + _LINE_BREAK + r"|\Z))))?(?!(?-i:\\{1,8}n|\\{1,8}r\\{1,8}n))")
# The (?=\w) before the name rejects punctuation after a failed escaped quote, before all label
# alternatives are tried again.
_ASSIGNMENT_SOURCE = (
    r"""(?i)""" + _NAME_START + r"""(?:\\{0,8}["\']?(?=\w)(?P<name>""" + _SECRET_NAME +
    r""")(?:\\{0,8}["\']\]|\\{0,8}["\']?))""" + _SPACE + r"""*(?::=|=>|(?P<sep>[:=]))""" + _VALUE_GAP
    + r"""(?P<value>""" + _SECRET_VALUE + r""")""")
_ASSIGNMENT = _pattern(_ASSIGNMENT_SOURCE)
# Run npm _authToken last so it cannot swallow another command and expose its arguments.
_UNDERSCORE_SOURCE = _ASSIGNMENT_SOURCE.replace(_SECRET_NAME, "_" + _SECRET_NAME)
_UNDERSCORE_ASSIGNMENT = _pattern(_UNDERSCORE_SOURCE)
_LABEL = _pattern("(?i)" + _SECRET_NAME)
_OLD_MASK = _pattern(r"""(\\{0,8}["'\x60]|)\[REDACTED\]\1""")
_UNDERSCORE_HINT = _pattern(r"_" + _JOINED)
_ASSIGNMENTS = (_ASSIGNMENT, _UNDERSCORE_ASSIGNMENT)

# Keep Markdown label markup balanced by masking just the value.
_LABEL_MARKS = r"(?:[*_~\x60]{1,6}(?:==(?!=))?|==(?!=)[*_~\x60]{0,6})"
# After = a backtick can open code. Only emphasis closes a label there.
_EMPHASIS_MARKS = r"(?:[*_~]{1,3}(?:==(?!=))?|==(?!=)[*_~]{0,3})"
_MARKS_END = r"(?=\s|\x60|(?-i:\\{1,8}[nrt]))"
_SEPARATOR_MARKS = (r"(?:(?(tick):" + _LABEL_MARKS + "|:" + _EMPHASIS_MARKS + ")|=(?!=)" + _EMPHASIS_MARKS
                    + ")" + _MARKS_END)
# Qualifiers and Dataview fields need whitespace to distinguish them from code.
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
_LOGIN_LABEL = (_NAME_START + r"(?:kullan[ıi]c[ıi]|user[ _-]?name|user|login|e-?(?:posta|mail)|mail|hesap)"
                r"(?:[ ]ad(?:[ıi]|res[ıi]))?(?:" + _SPACE + "*[/&+,|\u2013-]" + _SPACE + "*|" + _SPACE
                + "+(?:ve|and|ile)" + _SPACE + "+)")
_LOGIN_GAP = ("(?:" + _SPACE + "*[,;|]" + _SPACE + "*|" + _SPACE + "+(?:(?:[/&\u2013\u2014-]|ve|and|ile)"
              + _SPACE + "+|/)?|[/:](?![/:])" + _SPACE + "*)")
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
    text, start = value.strip(_MASK_MARKS), match.start('name')
    if re.search(r'[/|,;]', text):  # `ahmet/V [REDACTED]`: the pair itself
        return False
    return ((_EMAIL.fullmatch(text) is not None or _CREDENTIAL_LOOK.search(text) is None)
            and _LOGIN_MASK.match(match.string, match.end()) is not None
            and _LOGIN_LABEL_END.search(match.string, max(0, start - 60), start) is not None)


# Search for four groups first, then confirm an app password label in _match_span.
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
_STATEMENT_PASSWORD = _pattern(
    r"""(?i)""" + _NAME_START + r"""(?:define[ \t]*\([ \t]*(?P<mark>["'])""" + _SECRET_NAME
    + r"""(?P=mark)[ \t]*,[ \t]*|(?:create(?:\s+or\s+replace)?|alter)\s+(?:user|role|login)\s[^;]{0,200}?"""
    r"""(?<=\s)(?:identified\s+(?:with\s+\S{1,64}\s+)?by|password)\s+)"""
    r"""(?P<quote>["'])(?P<redact>(?:\\\S|(?P=quote){2}|(?!(?P=quote))[^\\\s]){8,256})(?P=quote)""")
# A Markdown table row: a cell that is only a label, with its leading pipe, then a cell that is only a value
# (| **şifre** | `V` |).
_TABLE_ROW = _pattern(
    r"""(?i)(?<!\\)\|""" + _SPACE + r"""*[*_~\x60]{0,6}""" + _NAME_START + r"""(?=\w)""" + _SECRET_NAME
    + r"""[*_~\x60]{0,6}:?[*_~\x60]{0,6}""" + _SPACE + r"""*\|""" + _SPACE
    + r"""*(?P<redact>(?:\\{1,8}\||(?!\\{1,8}(?-i:[nrt]))[^|\s]){8,512})(?=""" + _SPACE
    + r"""*(?:\||\r|\n|\Z|(?-i:\\{1,8}[nr])))""")
# A label on its own line and its value alone below it: a list item after `Label:`, or anything under a heading
# that ends with the label. In serialized text the value stops at the escaped break or the closing quote.
# In a code block the value must be the only line: the closing fence follows it. A digit after the opening fence is
# part of a value, not of a language name.
_SAME_BREAK = r"(?(escaped)(?-i:(?:\\{1,8}r)?\\{1,8}n)|(?:\r\n?|\n))"
_BELOW_LABEL = _pattern(
    r"""(?im)(?:(?P<heading>(?:^[ \t>]{0,16}|(?<=["'])|(?<=\\n))#{1,6}[ \t]+[^\r\n\\]{0,80}?))?""" + _NAME_START
    + r"""(?=\w)""" + _SECRET_NAME + r"""[*_~\x60]{0,6}(?:""" + _QUALIFIER + r""")?[*_~\x60]{0,6}(?(heading):?|:)[*_~\x60]{0,6}"""
    + _SPACE + r"""*(?:(?P<escaped>(?-i:(?:\\{1,8}r)?\\{1,8}n))|\r\n?|\n)(?:[ \t>]{0,16}""" + _SAME_BREAK + r"""){0,3}[ \t>]{0,16}"""
    r"""(?:(?P<fence>\x60{3,16}|~{3,16})[a-z+.-]{0,20}""" + _SPACE + "*" + _SAME_BREAK + r"""[ \t>]{0,16})?"""
    r"""(?(fence)|(?(heading)(?:(?:[-*+]|[0-9]{1,3}[.)])[ \t]+)?|(?:[-*+]|[0-9]{1,3}[.)])[ \t]+))"""
    r"""(?P<redact>(?(escaped)(?:(?!\\{0,8}"|\\{1,8}(?-i:[nrt]))\S){8,512}|\S{8,512}))"""
    + _SPACE + r"""*(?(fence)""" + _SAME_BREAK + r"""[ \t>]{0,16}(?P=fence)|"""
    r"""(?:(?=\r|\n|\Z)|(?(escaped)(?=\\{0,8}"|(?-i:\\{1,8}[nr]))|(?!))))""")

_BARE_TOKEN_NAME = _pattern(r"(?i)\Atoken\Z")
# A Turkish token count has grouping dots. Plain digits may be a code.
_DOTTED_COUNT = _pattern(r"[0-9]{1,3}(?:\.[0-9]{3})+(?:['\u2019][a-zçğıöşü]{1,20})?")
_TURKISH_LETTER = _pattern("[çğıöşüÇĞİÖŞÜ]")
_PLACEHOLDER_VALUE = _pattern(r"\A\{[^{}]*\}")
_VALUE_MARKS = "\"'\x60"
_PROSE_WORD_LIMIT = 16


def _reads_as_prose(value):
    text = _composed(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in _VALUE_MARKS:
        text = text[1:-1].strip()
    text = text.rstrip(" \t.,;:!?")
    if not text or _PLACEHOLDER_VALUE.match(text):
        return True
    if not text.isalpha():
        return False
    # Long lowercase ASCII runs can be generated credentials.
    return _TURKISH_LETTER.search(text) is not None or (text == text.lower() and len(text) < _PROSE_WORD_LIMIT)


_MASK_MARKS = "\\.,;:!?()[]{}<>*_~|\u2026\u2018\u2019\u201c\u201d" + _VALUE_MARKS


def _own_line(value):
    """Jev also reads serialized strings. Stop at the first escaped break."""
    return _ESCAPED_BREAK.split(value, maxsplit=1)[0]


def _without_json_end(line):
    # Strip the outer JSON terminator unless the value itself opens with a quote.
    if line.lstrip('\\')[:1] in ('"', "'"):
        return line
    size = len(line.rstrip('}])"\\'))
    quote = line.find('"', size)
    return line if quote < 0 else line[:quote].rstrip('\\')


def _is_masked(value):
    # Anything glued to an old mask except punctuation could be a credential tail.
    line = _own_line(value)
    if '[REDACTED]' not in line or line.strip(_MASK_MARKS) != 'REDACTED':
        return False
    quote = re.match(r"""\\{0,8}["']""", value)
    if quote and line.count(quote[0][-1]) == 1:  # the quoted value goes on behind the break
        return all(part.strip(_MASK_MARKS) in ('', 'REDACTED') for part in _ESCAPED_BREAK.split(value))
    return True


def _dotted_count(value):
    return _DOTTED_COUNT.fullmatch(_own_line(value).strip(_MASK_MARKS)) is not None


# The variable that holds the credential. Beside another value (`${NAME:-value}`, `|| "value"`, `if x else "value"`) it
# stays masked, and so does a name that does not end like one of a credential: $UMMER2026 and $ECRET_2026 are passwords.
_ENV_NAME = r"[A-Za-z_]\w*(?<=(?i:.key|oken|cret|word|pass|.pwd|sswd|rola|ifre))"
_ENV_REFERENCE = _pattern(
    r"""\\{0,8}["']?(?:\$(?:env:""" + _ENV_NAME + r"""|(?=[A-Z0-9]+_[A-Z0-9_]+(?!\w))""" + _ENV_NAME + ")"
    r"""|\$\{(?:env[:.])?""" + _ENV_NAME + r"""\}|\$\(""" + _ENV_NAME + r"""\)"""
    r"""|(?:\w+\.)*(?i:env|environ|getenv)(?:\.get)?(?:\.""" + _ENV_NAME +
    r"""|[\[(]\\{0,8}["']""" + _ENV_NAME + r"""\\{0,8}["'][\])]))"""
    r"""[.,;:)\]}"'\\]*""")
_ENV_DEFAULT = _pattern(_SPACE + r"*(?:\|\||[?+]|(?:\|" + _SPACE + r"*default|or|if)\b)")


def _is_prose_token(match):
    value = match.group("value")
    if _ENV_REFERENCE.fullmatch(_own_line(value)) and not _ENV_DEFAULT.match(match.string, match.end()):
        return True
    if (_is_user_name(match, value) or match.re.pattern == _UNDERSCORE_SOURCE and
            (_is_masked(value) or _is_template(value.strip("\\" + _VALUE_MARKS).rstrip('.,;:!?)')))):
        return True
    if match.string[max(0, match.start() - 2):match.start()] in ('\\n', '\\r', '\\t'):
        line = _own_line(value).rstrip('"\'\\}])')
        if len(line) < 8 and len(line) < len(value):
            return True
    if match.group("sep") != ":":
        return False
    if len(_composed(value)) >= 8:
        if not _BARE_TOKEN_NAME.match(match['name'].strip()):
            return _PASSWORD_APP.fullmatch(value.strip(_MASK_MARKS)) is not None
        if _dotted_count(value):
            return True
    return _reads_as_prose(value)


_XML_SECRET_NAME = (
    r"(?:(?a:[a-z_][a-z0-9_.-]{0,64}):)?"
    r"(?!(?:pad|eos|bos|unk|sep|cls|mask)[_-]?token(?=[ \t>/]))"
    r"(?:(?a:[a-z_][a-z0-9_.-]{0,64}[_.-]|[_.-])|" + _JOINED.replace("*", "{0,64}") + ")?"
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

_ARG_GAP = r"(?>(?:[ \t]|\\\r?\n|(?-i:\\{3,6}(?:r\\{1,2})?n))+)"
# Allow a quoted executable path only after .exe. A quoted name can be a find argument.
_PATH_QUOTE = r"""(?:(?<=\.exe)\\{0,8}["'])?"""
_EXE = r"(?:\.exe)?" + _PATH_QUOTE
# A file search can put -print or -PathType after the name of a database client.
_OPTION_END = r"""(?=[\s;|&<>]|\\{1,8}(?-i:[nr])|["'\x60\\)}]+(?:[\s;|&<>,:\]]|\Z)|\Z)"""
_FIND_OPTION = _pattern(r"(?:ath|erm|rint[0f]?|rune|assthru)" + _OPTION_END)
_CMDLET_OPTION = _pattern(r"(?i:ath(?:type)?|arent|assthru|ercentcomplete|rofile|rogram|roperty|rotocol|ipelinevariable)"
                            + _OPTION_END)
_LOGIN_OPTION = _pattern(r"\s(?:-u(?!ser\b|id\b)|-h|--user|--host|-[SUE](?=\s))")
_NAMES_A_FILE = _pattern(r"""(?i:(?<![\w-])(?:find|gci|gi|ls|dir|gcm|saps
                          |(?:copy|get|join|move|new|remove|resolve|select|set|split|start|test|unblock|where)-[a-z]{2,32})
                          (?:\.exe)?(?=\s))(?:(?!&&|\|\||;)[^\r\n])*\Z""", re.X)
_CURL_USER_VALUE = (r"""(?:\\{0,8}"[^"\r\n:]*:[^"\r\n]+"|"""
                    r"""\\{0,8}'[^'\r\n:]*:[^'\r\n]+'|"""
                    r"""(?!-)[^ \t\r\n"':;,\x60]*:(?:(?!\\[nrt])[^ \t\r\n"';,\x60])+)""")


def _curl_credential(name, letter):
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
# 64 hex digits also match transaction hashes. Require an explicit private key label.
_EVM_PRIVATE_KEY = _pattern(
    r"""(?i)(?=[pöo])(?:(?a:(?<![a-z0-9]))|(?-i:(?<=[a-z])(?=P)))"""
    r"""(?:priv(?:ate)?[ _-]?key(?:[_-]?hex)?|[öo]zel[ _-]?anahtar(?:ı|ım|i|im)?)"""
    r"""(?:\\{0,8}["'])?[ \t]*(?:(?::=|=>|[:=])[ \t]*)?(?:\\{0,8}["'\x60])?"""
    r"""(?P<redact>(?:0x)?[0-9a-f]{64})(?![0-9a-z_])""")
# Stop at the next command, where -p can be a port. Bound argument scans to stay linear.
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
# Run SQL -P last so a match cannot hide another tool’s password in its arguments.
_SQL_PASSWORD_FLAG = _pattern(
    r"(?i)(?a:(?<![a-z0-9_-]))(?:(?:sqlcmd|osql)(?:\.exe)?"
    r"|bcp" + _EXE + _ARG_WORD + _ARG_GAP + "(?:in|out|queryout|format)" + _ARG_WORD + ")"
    + _own_options("-P", 2) + _ARG_GAP + "(?-i:-P(?!assword|arola))(?:" + _ARG_GAP + ")?"
    + _FLAG_VALUE)
# Keep the quotes. Require a digit or the end of the value to exclude prose.
_QUOTED_AUTHORIZATION = _pattern(
    r"""(?i)\bauthorization(?:\\{0,8}["'][ \t]*:[ \t]*(?:\\{0,8}["'])?|[ \t]*:[ \t]*\\{0,8}["'])"""
    r"""(?P<redact>(?:token|api-?key)[ \t]+(?:(?=[a-z._~+/=-]*[0-9])[a-z0-9._~+/=-]{8,}"""
    r"""(?:[^\s"'\x60\\]*[^\s"'\x60\\,;)\]}])?"""
    r"""|[a-z._~+/=-]{8,}(?=[ \t]*(?:\r?\n|\Z|\\{0,8}["'\x60]))))""")
# Do not split a longer custom literal after a key header.
_KEY_SECRET = (r"""(?::[^\s"'\x60\\]*[^\s"'\x60\\.,;:!?)\]}*_|<>]"""
               r"""(?=[.,;:!?)\]}*_|<>]|[ \t]*(?:\r?\n|\Z|\\{0,8}["'\x60])))?""")

# Words of which every match of a rule holds one, casefolded. A text without them is not searched by it, and its
# pattern is not even compiled. No i where the rule ignores case: ı and İ would count as one too.
_NEEDS = {}
_SECRET_WORDS = "pass pwd key token secret phrase mnemon parola fre anahtar"


def _needs(words, pattern):
    _NEEDS[pattern] = words.split()
    return pattern


def _prefixed(prefix, rest):
    # Put the boundary after the prefix so re can use its fast literal search.
    return _needs(prefix.replace("\\", "").casefold(), _pattern(prefix + r"(?<![A-Za-z0-9_]" + prefix + ")" + rest))


_MIXED = r"(?=[A-Za-z_-]*[0-9])(?=[a-z0-9_-]*[A-Z])"
_PRIVATE_KEY_LABEL = r"(?:[A-Z0-9]|" + _SPACE + r")*(?:PRIVATE" + _SPACE + r"KEY(?:" + _SPACE + r"BLOCK)?|SECRET" + _SPACE + r"KEY" + _SPACE + r"BLOCK)"
_URL_PASSWORD_RUN = r"(?:(?!/@|[;,][A-Za-z_][A-Za-z0-9_.+-]*[=:])[^\s\x22\x27])"


# Allow Markdown lists, callouts, tables and serialized arrays between wallet words.
# A wallet recovery phrase (BIP39) is 12 to 24 words from a fixed list of 2048, and whoever reads it holds the
# wallet.
_PHRASE_WORD = r"(?<![^\W_])(?:[a-z]{3,8}|[A-Z][a-z]{2,7}|[A-Z]{3,8})(?![^\W_])"
_PHRASE_FILL = r"""(?:[^\S\r\n]|[,;./|"'`()\[\]*+•–—·◦▪#-]){0,16}"""
_PHRASE_QUOTE = r"(?:[^\S\r\n]{0,16}>){0,8}"
# Include str.isdigit() glyphs and enclosed numbers through 50.
_PHRASE_DIGIT = (r"[\d\u00b2\u00b3\u00b9\u1369-\u1371\u19da\u2070\u2074-\u2079\u2080-\u2089"
                 r"\u2460-\u249b\u24ea-\u24ff\u2776-\u2793\u3251-\u325f\u32b1-\u32bf"
                 r"\U00010a40-\U00010a43\U00010e60-\U00010e68\U00011052-\U0001105a\U0001f100-\U0001f10a]")
_PHRASE_GAP = (r"(?>" + _PHRASE_FILL + r"(?:(?:\r\n?|\n)" + _PHRASE_QUOTE + _PHRASE_FILL
               + r"){0,2}(?:" + _PHRASE_DIGIT + r"{1,3}[\"']?:?" + _PHRASE_FILL + r")?)")
_PHRASE_RUN = _pattern(_PHRASE_WORD + "(?:" + _PHRASE_GAP + _PHRASE_WORD + "){11,}")
_PHRASE_TOKEN = _pattern(_PHRASE_WORD)
# Columns and list numbers can reorder words, invalidating a wallet checksum.
_PHRASE_LAYOUT = _pattern(_PHRASE_DIGIT + r"|\||(?<=\S)(?:[^\S\r\n]{2,}|\t)(?=\S)")
_PHRASE_NUMBER = _pattern(_PHRASE_DIGIT + "+")
_PHRASE_MIN_WORDS = 12
_PHRASE_LABEL = _pattern(
    r"(?i)(?<![^\W\d_])(?:mnemonic|seed|recovery|kurtarma|c[üu]zdan|wallet|metamask|trezor"
    r"|(?:secret|backup)[\s_-]*(?:phrase|words)|pass[\s_-]*phrase)")
_PHRASE_LABEL_REACH = 80
_PHRASE_BIP39_SIZES = (12, 15, 18, 21, 24)
_PHRASE_ELECTRUM_SIZES = (12, 13)
_PHRASE_ELECTRUM_PREFIXES = ('01', '100', '101', '102')
_PHRASE_WINDOW_MASK = (1 << 11 * 24) - 1
_ANY_TEXT = _pattern(r"(?s).+")


@functools.cache
def _bip39_index():
    return {word: index for index, word in enumerate(_BIP39_ENGLISH.split())}


def _bip39_valid(value, size):
    bits = size // 3
    entropy = (value >> bits).to_bytes(size * 4 // 3, 'big')
    return hashlib.sha256(entropy).digest()[0] >> (8 - bits) == value & ((1 << bits) - 1)


def _electrum_valid(words):
    digest = hmac.new(b'Seed version', ' '.join(words).encode(), hashlib.sha512).hexdigest()
    return digest.startswith(_PHRASE_ELECTRUM_PREFIXES)


def _seed_spans(words):
    """Check every wallet-sized window and coalesce overlapping or adjacent hits."""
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
    """Check each window backwards. A non-list word rules out all starts up to it."""
    listed = _bip39_index()
    start, total = 0, len(words)
    while start + _PHRASE_MIN_WORDS <= total:
        stop = start + _PHRASE_MIN_WORDS
        probe = stop - 1
        while probe >= start and words[probe] in listed:
            probe -= 1
        if probe >= start:
            start = probe + 1
            continue
        while stop < total and words[stop] in listed:
            stop += 1
        yield start, stop
        start = stop + 1


class _RecoveryPhrase:
    """Shaped like a compiled pattern (finditer), so the redaction loops scan it like every other rule."""

    def finditer(self, text, whole=None):
        """For ordinary prose mask only checked windows, for labels and cards the whole run."""
        for run in _PHRASE_RUN.finditer(text):
            words = [word.lower() for word in _PHRASE_TOKEN.findall(text, run.start(), run.end())]
            ranges = list(_phrase_ranges(words))
            if not ranges:
                continue
            tokens = list(_PHRASE_TOKEN.finditer(text, run.start(), run.end()))
            for start, stop in ranges:
                first, last = tokens[start].start(), tokens[stop - 1].end()
                # The label itself can consist of list words.
                if (_PHRASE_LABEL.search(text[max(0, first - _PHRASE_LABEL_REACH):first])
                        or _PHRASE_LABEL.match(text, first)
                        or _PHRASE_LAYOUT.search(text, first, last)
                        or (whole is not None and whole(first, last))):
                    yield _ANY_TEXT.match(text, first, last)
                    continue
                for low, high in _seed_spans(words[start:stop]):
                    yield _ANY_TEXT.match(text, tokens[start + low].start(), tokens[start + high - 1].end())


_RECOVERY_PHRASE = _RecoveryPhrase()


BUILTIN_PATTERNS = (
    # Phrases and private key blocks must precede labels that could consume their first word.
    _RECOVERY_PHRASE,
    # Stop at the next PEM boundary to avoid rescanning unterminated blocks.
    _needs("-----beg", _pattern(r"-----BEGIN" + _SPACE + r"(?P<keytype>" + _PRIVATE_KEY_LABEL + r")-----"
               r"(?:(?!-----(?:BEGIN|END)" + _SPACE + r"+)[\s\S])*"
               r"-----END" + _SPACE + r"(?P=keytype)-----")),
    # Also cover truncated blocks and OpenPGP headers.
    _needs("-----beg", _pattern(r"-----BEGIN" + _SPACE + _PRIVATE_KEY_LABEL + r"-----"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*(?:Proc-Type|DEK-Info|Version|Comment|Hash|Charset"
               r"|MessageID):[^\r\n]*){0,8}"
               r"(?:" + _SPACE + r"*\r?\n(?=" + _SPACE + r"*\r?\n))?"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*[A-Za-z0-9+/]{4,}={0,2}(?=" + _SPACE + r"*(?:\r?\n|\Z)))*"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*=[A-Za-z0-9+/]{4}(?=" + _SPACE + r"*(?:\r?\n|\Z)))?"
               r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*-----END" + _SPACE + _PRIVATE_KEY_LABEL + r"-----)?")),
    _needs(_SECRET_WORDS, _pattern(r"(?i)(?<=[?&])" + _SECRET_NAME + r"=[^&\s]{8,}")),
    _needs("g=", _pattern(r"""(?i)(?<=[?&])sig=[^&\s#<>"'\x60)]{16,}""")),
    _LOGIN_PAIR,
    _ASSIGNMENT,
    _XML_SECRET,
    _CURL_USER,
    _CURL_PROXY,
    # A second pass can now see the next option of the same command.
    _CURL_USER,
    _CURL_PROXY,
    _SHORT_PASSWORD_FLAG,
    # Unquoted command arguments need a digit to distinguish them from prose.
    _needs(_SECRET_WORDS, _pattern(r"""(?i)(?a:(?<![a-z0-9_-]))(?:(?:setx(?:""" + _SPACE + r"""+/m)?|set""" + _SPACE + r"""+-[a-z]{0,3}x[a-z]{0,3})"""
               r"""""" + _SPACE + r"""+["\']?""" + _SECRET_NAME + r"""["\']?""" + _SPACE + r"""+|setenvironmentvariable\(""" + _SPACE + r"""*["\']"""
               + _SECRET_NAME + r"""["\']""" + _SPACE + r"""*,""" + _SPACE + r"""*)"""
               + "(?:" + _QUOTED_VALUE + r"|(?=\S{0,%d}?\d)" % _SETX_DIGIT_REACH + _backtick_span() + "|"
               + _unquoted_value(start=r"(?=[^\s,;]*\d)", head_runs=True, suffix=False)
               + "|" + _SETX_FALLBACK + ")")),
    _needs(_SECRET_WORDS, _pattern(r"(?i)(?a:(?<![a-z0-9_-]))--(?!no-)(?a:(?:[a-z][a-z0-9]*-){0,3})" + _SECRET_NAME
               + r"(?a:(?![a-z0-9_-]))" + _SPACE + r"+(?!-)(?:" + _QUOTED_VALUE + r"|(?=\S*\d)" + _backtick_span()
               + "|" + _unquoted_value(start=r"(?=[^\s,;]*\d)") + ")")),
    # URL passwords can contain @, #, ? and /. Prefer the first convincing host, then the last @.
    _needs("://", _pattern(r"(?<=://)(?!\[)(?:"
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
               r"|[^/\s?#:]*:[^/\s?#]*(?=@[^/\s?#@]+))")),
    _needs("ghp_ gho_ ghu_ ghs_ ghr_", _pattern(r"\bgh(?:p|o|u|s|r)_[A-Za-z0-9]{20,255}\b")),
    _needs("github_pat_", _pattern(r"\bgithub_pat_[A-Za-z0-9_]{20,255}\b")),
    # GitHub App installation tokens since 2026 (also the GITHUB_TOKEN of Actions): ghs_APPID_JWT.
    _prefixed(r"ghs_", r"[A-Za-z0-9_-]{16,1000}(?:\.[A-Za-z0-9_-]{16,1000}){2}(?![A-Za-z0-9_-])"),
    _needs("hf_", _pattern(r"\bhf_[A-Za-z0-9]{34}(?![A-Za-z0-9])")),
    # The key alphabet includes - and _, so only a key character may not follow; a sentence-ending
    # period after the key still redacts.
    _needs("sk-", _pattern(r"\bsk-[A-Za-z0-9_-]{20,255}(?![A-Za-z0-9_-])")),
    _needs("akia asia", _pattern(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    # The private key of a PuTTY .ppk file: the base64 lines after Private-Lines: N.
    _prefixed(r"Private-Lines:", _SPACE + r"*[0-9]{1,4}"
              r"(?:" + _SPACE + r"*\r?\n" + _SPACE + r"*[A-Za-z0-9+/]{4,}={0,2}(?=" + _SPACE + r"*(?:\r?\n|\Z)))+"),
    _needs("author", _pattern(r"(?i)\bauthorization" + _SPACE + r"*:" + _SPACE + r"*(?:token" + _SPACE + r"+[A-Za-z0-9._~+/=-]{8,}" + _KEY_SECRET +
               r"|api-?key" + _SPACE + r"+[A-Za-z0-9._~+/=-]{8,}" + _KEY_SECRET +
               r"""(?=""" + _SPACE + r"""*(?:\r?\n|\Z|\\{0,8}["'\x60])))""")),
    _QUOTED_AUTHORIZATION,
    _needs("glpat-", _pattern(r"\bglpat-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    _needs("bearer", _pattern(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    # Stripe keys use underscores, so the dashed sk- pattern above never sees them.
    _needs("k_", _pattern(r"\b[sr]k_(?:live|test|prod)_[A-Za-z0-9]{16,255}\b")),
    _needs("xox", _pattern(r"\bxox[abeoprs]-[0-9]+-[A-Za-z0-9-]{8,255}\b")),
    _needs("xapp-", _pattern(r"\bxapp-[0-9]+-[A-Za-z0-9-]{8,255}\b")),
    _needs("aiza", _pattern(r"(?<![A-Za-z0-9_-])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])")),
    # Google AI Studio creates these instead of AIza keys since 2026.
    _prefixed(r"AQ\.Ab", r"[A-Za-z0-9_-]{40,}(?![A-Za-z0-9_-])"),
    _needs("npm_", _pattern(r"\bnpm_[A-Za-z0-9]{36}(?![A-Za-z0-9])")),
    _needs("sg.", _pattern(r"(?<![A-Za-z0-9_.-])SG\.[A-Za-z0-9_-]{22}\.[A-Za-z0-9_-]{43}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])")),
    # A JWT header is base64url JSON, so it opens with eyJ; three segments are required (five for an
    # encrypted JWE). Plain base64 has no dots.
    _needs("eyj", _pattern(r"(?<![A-Za-z0-9_.-])eyJ[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]{10,}){2}(?:\.[A-Za-z0-9_-]+){0,2}(?![A-Za-z0-9_-])")),
    # Discord bot token: base64 of a numeric user id (so M, N or O first), a timestamp and an HMAC.
    # Like SendGrid it must stand alone: a segment of a longer dotted name is not a token.
    _pattern(r"(?<![A-Za-z0-9_.-])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-]|\.[A-Za-z0-9_-])"),
    # Many formats below follow the gitleaks default rules; a shorter run or another alphabet stays text.
    _prefixed(r"hooks\.slack\.com/", r"(?:services|workflows|triggers)/[A-Za-z0-9+/]{43,120}(?![A-Za-z0-9+/])"),
    _prefixed(r"discord", r"(?:app)?\.com/api(?:/v[0-9]{1,2})?/webhooks/[0-9]{17,20}/[A-Za-z0-9_-]{60,80}(?![A-Za-z0-9_-])"),
    # Telegram URLs can join a token to bot and encode its colon.
    _needs(":a %3aa", _pattern(r"(?:(?<=bot)|(?<![A-Za-z0-9_:]))[0-9]{5,16}(?::|%3[Aa])A[A-Za-z0-9_-]{34}(?![A-Za-z0-9_-])")),
    _prefixed(r"shp", r"(?:at|ca|pa|ss)_[a-fA-F0-9]{32}(?![A-Za-z0-9_])"),
    _prefixed(r"do", r"[opr]_v1_[a-f0-9]{64}(?![A-Za-z0-9_])"),
    _prefixed(r"pypi-AgEIcHlwaS5vcmc", r"[A-Za-z0-9_-]{50,1000}(?![A-Za-z0-9_-])"),
    _prefixed(r"lin_api_", r"[A-Za-z0-9]{40}(?![A-Za-z0-9])"),
    _prefixed(r"dp\.", r"(?:pt|st(?:\.[a-z0-9_-]{2,35})?|sa|said|ct|scim|audit)\.[A-Za-z0-9]{40,44}(?![A-Za-z0-9])"),
    _prefixed(r"ntn_", r"[0-9]{11}[A-Za-z0-9]{35}(?![A-Za-z0-9])"),
    # Perplexity, HashiCorp Vault and Terraform Cloud, GitLab tokens other than glpat-, Grafana, age,
    # Sentry, PlanetScale, Postman, Pulumi, Heroku, Databricks, 1Password, Prefect, Infracost, ReadMe,
    # Artifactory, Dynatrace and Scalingo.
    _prefixed(r"pplx-", r"[A-Za-z0-9]{48}(?![A-Za-z0-9])"),
    _prefixed(r"hv", r"(?:s\.[A-Za-z0-9_-]{90,120}|b\.[A-Za-z0-9_-]{138,300})(?![A-Za-z0-9_-])"),
    _needs(".atlasv1.", _pattern(r"(?<![A-Za-z0-9])[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_=-]{60,70}(?![A-Za-z0-9_=-])")),
    _prefixed(r"gl", r"(?:(?:rt|dt|ft|soat|ffct|cbt|imt|agent)-[A-Za-z0-9_-]{20,}|ptt-[a-f0-9]{40}"
              r"|oas-[A-Za-z0-9_-]{64})(?![A-Za-z0-9_-])"),
    _prefixed(r"gl", r"(?:c_[A-Za-z0-9+/]{32,400}={0,3}|sa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8})(?![A-Za-z0-9+/=_])"),
    _prefixed(r"AGE-SECRET-KEY-1", r"[QPZRY9X8GF2TVDW0S3JN54KHCE6MUA7L]{58}(?![A-Za-z0-9])"),
    _prefixed(r"sntryu_", r"[a-f0-9]{64}(?![A-Za-z0-9_])"),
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
    # Azure shows the first three characters and digit as a hint. Mask from Q~.
    _needs("q~", _pattern(r"Q~(?<=(?<![A-Za-z0-9_~.-])[A-Za-z0-9_~.]{3}\dQ~)[A-Za-z0-9_~.-]{31,34}(?![A-Za-z0-9_~.-])")),

    _prefixed(r"GOCSPX-", r"[A-Za-z0-9_-]{28}(?![A-Za-z0-9_-])"),
    _prefixed(r"whsec_", r"[A-Za-z0-9+/]{24,100}={0,2}(?![A-Za-z0-9+/=])"),
    _prefixed(r"sb_secret_", r"[A-Za-z0-9_-]{20,100}(?![A-Za-z0-9_-])"),
    # Cloudflare, Vercel, Tavily, Figma, ElevenLabs, Resend, Pinecone, Cerebras, Neon, PostHog, LangSmith, Airtable,
    # Tailscale and Amazon Bedrock, shaped as in Cloudflare's documentation and the betterleaks rules. Where a key may
    # hold _ and - it needs a digit and a capital too: vcr_, phx_ and figd_ also open long names in code.
    _prefixed(r"cf", r"(?:ut|at|k|ast)_[A-Za-z0-9]{40}[a-f0-9]{8}(?![A-Za-z0-9])"),
    _prefixed(r"vc", r"[aikpr]_" + _MIXED + r"[A-Za-z0-9_-]{56}(?![A-Za-z0-9_-])"),
    _prefixed(r"tvly-", r"(?:[A-Za-z0-9]{3,6}-)?[A-Za-z0-9]{32,42}(?![A-Za-z0-9])"),
    _prefixed(r"figd_", _MIXED + r"[A-Za-z0-9_-]{38,42}(?![A-Za-z0-9_-])"),
    _prefixed(r"sk_", r"[a-f0-9]{48}(?![A-Za-z0-9_])"),
    _prefixed(r"re_", r"[1-9A-HJ-NP-Za-km-z]{8}_[1-9A-HJ-NP-Za-km-z]{24}(?![A-Za-z0-9_])"),
    _prefixed(r"pcsk_", r"[A-Za-z0-9]{5,6}_[A-Za-z0-9]{63}(?![A-Za-z0-9])"),
    _prefixed(r"csk-", r"[a-z0-9]{48}(?![A-Za-z0-9])"),
    _prefixed(r"napi_", r"[A-Za-z0-9]{64}(?![A-Za-z0-9])"),
    _prefixed(r"phx_", _MIXED + r"[A-Za-z0-9_-]{41,49}(?![A-Za-z0-9_-])"),
    _prefixed(r"lsv2_", r"(?:pt|sk)_[a-f0-9]{32}_[a-f0-9]{10}(?![A-Za-z0-9_])"),
    _prefixed(r"pat", r"[A-Za-z0-9]{14}\.[a-f0-9]{64}(?![A-Za-z0-9])"),
    _prefixed(r"tskey-", r"(?:[a-z]+-)?k[A-Za-z0-9]{4,16}CNTRL-[A-Za-z0-9]{20,40}(?![A-Za-z0-9])"),
    _prefixed(r"ABSK", r"[A-Za-z0-9+/]{109,269}={0,2}(?![A-Za-z0-9+/=])"),
    _EVM_PRIVATE_KEY,
    # Last: a value taken here must not hide the first word of a form above (Bearer ...).
    _MARKED_ASSIGNMENT,
    _APP_PASSWORD,
    _STATEMENT_PASSWORD,
    _TABLE_ROW,
    _BELOW_LABEL,
)
for _rule in (_LOGIN_PAIR, _ASSIGNMENT, _XML_SECRET, _MARKED_ASSIGNMENT, _APP_PASSWORD, _TABLE_ROW, _BELOW_LABEL):
    _needs(_SECRET_WORDS, _rule)  # an app password counts only behind its label
_needs(_SECRET_WORDS + " dent", _STATEMENT_PASSWORD)  # identified by
_needs("curl", _CURL_USER)
_needs("curl", _CURL_PROXY)
_needs("pass mysql adb docker podman -cl", _SHORT_PASSWORD_FLAG)
_needs("author", _QUOTED_AUTHORIZATION)
_needs("key anahtar", _EVM_PRIVATE_KEY)

_PROVIDER_TOKEN_PATTERNS = (
    # Groq, xAI, Replicate, NVIDIA, Docker Hub, Supabase and Google OAuth access tokens, shaped as in the
    # trufflehog detectors.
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


# Default-ignorable characters outside category Cf plus the blank Braille cell.
_INVISIBLE = _pattern(
    '[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2065\u2800\u3164\ufe00-\ufe0f'
    '\uffa0\ufff0-\ufff8\U000e0000-\U000e0fff]')
# Exclude &amp; to avoid decoding twice.
_NAMED_ENTITIES = {
    'nbsp': ' ', 'Tab': '\t', 'NewLine': ' ',
    'ZeroWidthSpace': '', 'zwnj': '', 'zwj': '', 'shy': '', 'lrm': '', 'rlm': '',
    'equals': '=', 'colon': ':', 'lowbar': '_', 'hyphen': '-', 'dash': '-', 'minus': '-',
    'sol': '/', 'bsol': '\\', 'plus': '+', 'commat': '@', 'num': '#', 'period': '.',
    'tilde': '~', 'lt': '<', 'gt': '>', 'quot': '"', 'apos': "'",
}
_NAMED_ENTITY = _pattern('&(?:' + '|'.join(_NAMED_ENTITIES) + ');')
# Unescape Markdown punctuation near tokens only, preserving backslashes in paths.
_ESCAPE_OR_ENTITY = _pattern(
    r"(?<=[A-Za-z0-9;_.*/+=:~-])\\{1,2}(?=[-_*./+~])"
    r"|\\{1,2}(?=[-_*./+~][A-Za-z0-9&_.*/+=:~\\-])"
    r"|\\{1,2}(?=[:=])"
    r"|&#(?:0{0,32}([0-9]{1,7})|[xX]0{0,32}([0-9A-Fa-f]{1,6}));"
    r"|&([A-Za-z]{2,16});"
    r"|\\{1,2}u([0-9A-Fa-f]{4})")


# Compose only Turkish letter pairs so each new character maps to a single known span.
_DECOMPOSED = _pattern('[cCsS]\u0327|[gG]\u0306|[oOuU]\u0308|[aAiIuU]\u0302|I\u0307')


def _composed_letter(match):
    return unicodedata.normalize('NFC', match[0])


def _composed(text):
    return _DECOMPOSED.sub(_composed_letter, text)


def _is_hidden(c):
    return unicodedata.category(c) == 'Cf' or _INVISIBLE.match(c) is not None


def _shown(code):
    c = chr(code)
    if _is_hidden(c):
        return ''
    # A line break reference becomes a space without creating a new line boundary.
    if c == '\t' or unicodedata.category(c) == 'Zs':
        return c
    if c.isspace():
        return ' '
    return c if c.isprintable() else None


def _entity_value(match, kept):
    if match.lastindex is None:
        return ''
    if match[3] is not None:
        return None if 'named' in kept else _NAMED_ENTITIES.get(match[3])
    if match[4] is not None and 'coded' in kept:
        return None
    code = int(match[1]) if match[1] is not None else int(match[2] or match[4], 16)
    return _shown(code) if code < 0x110000 else None


def _percent_or_hex_value(match):
    code = int(match[1], 16)
    return _shown(code) if code < 0x80 else None


def _span_bounds(index, start, stop):
    """Where a part of a reading stands in the original. A character made from several there holds (start, stop)."""
    first, last = index[start], index[stop - 1]
    return first[0] if type(first) is tuple else first, last[1] if type(last) is tuple else last + 1


def _rewrite(text, index, changes, original=None):
    """Apply ordered substitutions. Every inserted character maps to the span of its match.
    When a later scan already has the new text, update just the positions and original spans.
    """
    parts, mapped, end = [], [], 0
    for start, stop, value in changes:
        if value is None:
            continue
        if text is not None:
            parts.extend((text[end:start], value))
        orig_start, orig_stop = _span_bounds(index, start, stop)
        if original is not None:
            original.append((orig_start, orig_stop, value))
        mapped.extend(index[end:start])
        mapped.extend([(orig_start, orig_stop) if orig_stop > orig_start + 1 else orig_start] * len(value))
        end = stop
    if not end:
        return text, index
    mapped.extend(index[end:])
    if text is not None:
        parts.append(text[end:])
        text = ''.join(parts)
    return text, mapped


def _replaced(text, index, pattern, value_of):
    changes = ((m.start(), m.end(), value_of(m)) for m in pattern.finditer(text))
    return _rewrite(text, index, changes)


def _without_format(text, positions=None, kept=()):
    """Return visible text. Fill positions only if it changed, mapping each character to its origin.
    kept can preserve named entities ('named') and URL, hex and JSON escapes ('coded').
    """
    if text.isascii() and '\\' not in text and '&' not in text and '%' not in text:
        return text
    visible, index = text, range(len(text))
    if not text.isascii() and (_INVISIBLE.search(text) or any(unicodedata.category(c) == 'Cf' for c in set(text))):
        index = [i for i, c in enumerate(text) if c < '\x80' or not _is_hidden(c)]
        visible = ''.join(text[i] for i in index)
    if '\\' in visible or '&' in visible:
        visible, index = _replaced(visible, index, _ESCAPE_OR_ENTITY, functools.partial(_entity_value, kept=kept))
    if 'coded' not in kept and ('%' in visible or '\\x' in visible):
        visible, index = _replaced(visible, index, _PERCENT_OR_HEX_ESCAPE, _percent_or_hex_value)
    visible, index = _replaced(visible, index, _DECOMPOSED, _composed_letter)
    if len(visible) == len(text):
        return text
    if positions is not None:
        positions.extend(index)
    return visible


_CODED = _pattern(r"(?:%|\\x)[0-9A-Fa-f]{2}|\\u[0-9A-Fa-f]{4}")
_PERCENT_OR_HEX_ESCAPE = _pattern(r"(?:%|\\{1,2}x)([0-9A-Fa-f]{2})")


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
    return (lower in _PLACEHOLDER_WORDS or _PLACEHOLDER_TEMPLATE.fullmatch(value) is not None
            or lower[0] in '*\u2022x._-?' and len(set(lower)) == 1)


def _unquote_curl_cred(raw):
    value = raw.lstrip('\\')
    if not value.endswith(('"', "'")) or value[0] != value[-1]:
        return raw
    inner = value[1:-1]
    return inner.rstrip('\\') if raw.startswith('\\') else inner


_FLAG_TEMPLATE = _pattern(
    r"<[^<>]+>|\[[^\[\]]+\]|\{[^{}]+\}|\{\{[^{}]+\}\}|%s|%\([^()\s]+\)s|[A-Z]+(?:_[A-Z]+)+"
    r"|(?:[0-9.]+:)?[0-9]{1,5}(?:-[0-9]{1,5})?:[0-9]{1,5}(?:-[0-9]{1,5})?(?:/(?:tcp|udp))?")
_TURKISH_PLACEHOLDERS = frozenset({'parola', 'şifre', 'sifre'})
_FLAG_SUFFIX = _pattern(r"[\u2018\u2019][a-zçğıöşü]{1,20}")
_CREDENTIAL_LOOK = _pattern(r"[0-9@#$%^&*+=~!]|[a-z][A-Z]|\A[a-z]{16,}\Z")


def _is_flag_text(raw, attached):
    """True when what follows a short password flag is not a password."""
    # A separate unquoted word may be prose. Attached and quoted values are stricter.
    value = _unquote_curl_cred(raw)
    if raw.lstrip('\\')[:1] in ('"', "'"):
        if (value != value.strip() or not value or value[0] == '$' and raw[0] != "'"
                or value[0] in ',:;}])+.&' and value[-1] in ',:;{[(+.&'):
            return True
        if re.match(r"\$[A-Za-z_]", value):
            # Single quotes prevent shell expansion.
            return _SHELL_VARIABLE.fullmatch(value) is not None
        attached = True
    else:
        value = _own_line(value)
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


_SHELL_VARIABLE = _pattern(r"\$(?:[A-Z_][A-Z0-9_]*|[a-z_]+)")
_PASSWORD_APP = _pattern(r"(?i)1password(?:['\u2019][a-zçğıöşü]{1,12})?")  # where it is kept: 1Password'de
_WEB_ADDRESS = _pattern(r"(?i)<?[a-z][a-z0-9+.-]{1,20}://")
_ALGORITHM_NAME = r"(?i:argon2(?:id|i|d)|base(?:32|58|64)url|[a-z]{2,8}[0-9]{1,4}with[a-z]{2,8})"
_TABLE_WORD = _pattern(
    r"[A-Za-z]*[0-9]{0,4}|[0-9]+[A-Za-z]{0,3}|[0-9]{2}T[0-9]{2}|" + _ALGORITHM_NAME)


def _is_template(text):
    if text.startswith('$') and text[1:2] not in ('{', '('):
        return _SHELL_VARIABLE.fullmatch(text) is not None
    return _is_placeholder(text) or any(rule.fullmatch(text) for rule in (_FLAG_TEMPLATE, _PASSWORD_APP))


def _is_marked_text(value, qualified=False):
    """True when what follows a label with Markdown marks is not a credential."""
    if '[REDACTED]' in value:
        return _is_masked(value) or sum(map(str.isalnum, value.replace('[REDACTED]', ''))) < 8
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
    r"(?i)(?:(?:[0-9]{1,2}:[0-9]{2}|20[0-9]{2}-Q[1-4])(?=['\u2019]|\Z)|" + _DATE
    + r"(?:[-\u2013/]" + _DATE.replace(r"\1", r"\2") + r")?)(?:['\u2019t].{0,20})?")
# A reference to where the credential is kept.
_POINTER = _pattern(
    r"(?i)!?\[\[.+|\[[^\[\]]+\]\(.+|(?:~|\.{1,2}|[a-z]:|\$home|\$\{home\}|%[a-z]+%)[/\\].+|%[a-z]+%\..+|/[a-z]+/.+"
    r"|[\w./\\-]+\.(?:md|txt|json|ya?ml|toml|ini|conf|cfg|env|key|pem|crt|kdbx?|pdf|docx?|xlsx?|csv|html?|php|py|js|ts|sh)"
    r"|(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?:[:/][0-9]{1,5})?(?:/[\w./-]*)?"
    r"|(?:[a-z0-9-]+\.)+(?:com|net|org|io|ai|dev|app|co|tr|local|lan|home|internal|cloud)(?::[0-9]{1,5})?(?:/[\w./-]*)?")
_POINTER_WORD = _pattern(r"(?:[a-z\u00c0-\u024f]+|[A-Z\u00c0-\u024f][a-z\u00c0-\u024f]*|[A-Z]+)?[0-9]{0,8}")
# Qualified token and key labels can describe usage, model names and partial keys.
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
    return (_POINTER.fullmatch(text) is not None
            and (text.startswith(('[', '!', '~', '.', '$', '%'))
                 or all(map(_POINTER_WORD.fullmatch, re.split(r"[-_./:\\]", text)))))


def _is_described(name, value):
    """True when what follows a label with a qualifier is not a credential."""
    # Only token and key labels get the extra exemptions for counts and model names.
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
    """True when the second word behind the label of a login is not its password."""
    # A comma or conjunction may introduce a name, another field or more prose.
    value, gap = match['redact'], match['gap'].strip()
    text = _own_line(value).strip(_MASK_MARKS)
    if _is_marked_text(value) or _EMAIL.fullmatch(text) and '@' not in match['user']:
        return True
    if (match['user'].strip('.:(').lower() in ('bkz', 'bakınız', 'see')
            or _WEB_ADDRESS.match(match['user'] + gap + value) or match['user'].lower().startswith(('www.', 'localhost'))
            or gap == '/' and re.fullmatch(r'[a-z]+(?:/[a-z0-9._-]+)+', text)):  # secrets/prod/db1: where it is kept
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
    """True when a table cell beside a label, or the line below one, explains the field instead of holding its value."""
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


_BARE_NAME = _pattern("(?i)" + _SECRET_WORD)


def _is_component(match, value):
    """True for ResetPassword or CancellationToken before anything but a credential: screens and classes are called so."""
    name = match['name'].strip().removeprefix('_')
    return (name[0].isupper() and name.isalnum() and _BARE_NAME.fullmatch(name) is None
            and _is_table_text(_own_line(value).strip(_MASK_MARKS)))


def _match_span(pattern, text, match):
    if pattern in _ASSIGNMENTS:
        return None if _is_component(match, match['value']) or _is_prose_token(match) else match.span()
    if pattern is _APP_PASSWORD:
        # Two common words in the four groups suggest prose.
        words = re.split("[ \u00a0]", match[0])
        start = match.start()
        if (_APP_PASSWORD_LABEL.search(text, max(0, start - 160), start) is None
                or sum(word in _bip39_index() or word in _TURKISH_WORDS for word in words) > 1):
            return None
    if 'redact' not in match.re.groupindex:
        return match.span()
    group = 'cdata_redact' if pattern is _XML_SECRET and match['cdata_redact'] is not None else 'redact'
    value, (start, stop) = match[group], match.span(group)
    is_text = False
    if pattern is _LOGIN_PAIR:
        is_text = _is_login_text(match)
    elif pattern is _MARKED_ASSIGNMENT:
        name, qualified = match['name'], match['qualified'] is not None
        is_text = (_is_component(match, value) or _is_user_name(match, value) or _is_marked_text(value, qualified)
                   or _BARE_TOKEN_NAME.match(name.strip()) and _dotted_count(value)
                   or qualified and _is_described(name, value))
    elif pattern is _STATEMENT_PASSWORD:
        # Words joined by _ or - that hold a label name the value ('csrf_token', 'your_password_here').
        words = re.fullmatch(r"[a-zçğıöşü]+(?:[_-][a-zçğıöşü]+)+", value.lower()) and value in (value.lower(), value.upper())
        named = words and re.search(r"(?<![^_-])(?:pass(?:word)?|(?:parola|şifre|sifre)[a-zçğıöşü]*|token|secret|key|anahtar)(?![^_-])",
                                    value.lower())
        is_text = named or _is_template(value)
    elif pattern is _TABLE_ROW or pattern is _BELOW_LABEL:
        while stop - start > 2 and text[start] == text[stop - 1] and text[start] in '*_~\x60"\'':
            start, stop = start + 1, stop - 1
        is_text = _is_table_text(text[start:stop]) or pattern is _BELOW_LABEL and _is_pointer(text[start:stop])
    elif pattern is _XML_SECRET:
        is_text = _is_placeholder(value, min_len=8)
    elif pattern is _CURL_USER or pattern is _CURL_PROXY:
        password = _unquote_curl_cred(value).partition(':')[2]
        is_text = _is_placeholder(password)
    elif pattern is _SHORT_PASSWORD_FLAG or pattern is _SQL_PASSWORD_FLAG:
        option = _FIND_OPTION if pattern is _SHORT_PASSWORD_FLAG else _CMDLET_OPTION
        attached = text[start - 1] in 'pP'
        if attached and option.match(text, start):
            before = text[match.start():start]
            if ('.exe' in before.lower() and not _LOGIN_OPTION.search(before)
                    and _NAMES_A_FILE.search(text, max(0, match.start() - 512), match.start())):
                return None
        is_text = _is_flag_text(value, attached)
    elif pattern is _QUOTED_AUTHORIZATION:
        credential = value.split(None, 1)[1]
        is_text = _is_placeholder(credential) or _reads_as_prose(credential)
    return None if is_text else (start, stop)


_STATUS_WORD = _pattern(
    r"(?:(?:değiştiril|değiş|yenilen|sıfırlan|güncellen|doğrulan|belirlen|ertelen|unutul)"
    r"(?:[dt][ıiuü]|m[ae]d[ıi]|(?:m[ae]y)?[ae]c[ae]k|(?:m[ae])?m[ıiuü]ş(?:t[ıiuü]r)?)"
    r"|yok|unchanged)")


def _is_status_line(text, start, end):
    if text[end - 1] != '.' or (start and text[start - 1] != '\n'):
        return False
    if end < len(text) and not text.startswith(('\n', '\r\n'), end):
        return False
    label, _, word = _composed(text[start:end - 1]).partition(': ')
    return _STATUS_WORD.fullmatch(word) is not None and _STATUS_LABEL.fullmatch(label) is not None


# A value can end with the next label, whose secret would otherwise escape.
_VALUE_GROUPS = {_ASSIGNMENT: 'value', _UNDERSCORE_ASSIGNMENT: 'value', _MARKED_ASSIGNMENT: 'redact', _LOGIN_PAIR: 'redact'}
_ESCAPED_BREAK = _pattern(r"\\{1,8}[nrt]")
_NEXT_LABEL = _pattern(r"(?i)[^\w\s]{0,6}(?=\w)(?:" + _SECRET_NAME + "|" + _LOGIN_LABEL + _LOGIN_SECRET
                         + r")[^\w\s]{0,6}(?:" + _QUALIFIER + r")?[^\w\s]{0,6}" + _SPACE + r"*[:=][^\w\s]{0,6}")
_LABEL_SIGN = _pattern(r"[:=][^\w\s]{0,6}\Z")
# Mask longer chains whole to bound rescanning.
_REREAD_LIMIT = 8192


def _next_label_at(text, start, stop):
    edges = [line.span() for line in _ESCAPED_BREAK.finditer(text, start, stop)]
    # Glued to the value without a blank: `V1<br>**Parola:** V2`.
    if _LABEL_SIGN.search(text, max(start, stop - 8), stop):
        edges += [edge.span() for edge in re.compile(r'(?<![^\W_])(?=[^\W_])').finditer(
            text, max(start + 1, stop - 80), stop)]
    for cut, behind in edges:
        label = _NEXT_LABEL.match(text, behind)
        if label is not None and label.end() >= stop:
            return cut
    return None


_EDGE_MARK = r"(?:[^\w\s]|_){0,6}"
_BACKTICK_NEXT_LABEL_BODY = (
    _EDGE_MARK + r"(?=[^\W_])(?:" + _SECRET_NAME + "|" + _LOGIN_LABEL + _LOGIN_SECRET
    + r")" + _EDGE_MARK + r"(?:" + _QUALIFIER + r")?" + _EDGE_MARK + _SPACE + r"*[:=]" + _EDGE_MARK)
_BACKTICK_NEXT_LABEL = _pattern(r"(?i)" + _BACKTICK_NEXT_LABEL_BODY)
_BACKTICK_NEXT_LABEL_SEARCH = _pattern(
    r"(?i)(?:(?P<brk>\\{1,8}[nrt])|(?<![^\W_])(?=[^\W_])|(?<=[a-zçğıöşü0-9])(?=[A-ZÇĞİÖŞÜ]))"
    + _BACKTICK_NEXT_LABEL_BODY)
_WORD_EDGE = _pattern(r'(?<![^\W_])(?=[^\W_])|(?<=[a-zçğıöşü0-9])(?=[A-ZÇĞİÖŞÜ])')
_SIGN_AHEAD = _pattern(r'[:=]')
_ASCII_WORD_CHAR = frozenset('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_')


def _closing_backtick_end(text, start, stop):
    n = 0
    while start + n < stop and text[start + n] == '`':
        n += 1
    fence = '`' * n
    pos = start + n
    while pos < stop:
        idx = text.find(fence, pos, stop)
        if idx < 0:
            return None
        end = idx + n
        if (idx == start + n or text[idx - 1] != '`') and (end == stop or text[end] != '`'):
            return end
        pos = idx + 1
    return None


def _back_over_markup(text, floor, cut):
    while cut > floor and text[cut - 1] in '*_~':
        cut -= 1
    return cut


def _backtick_next_label_at(text, start, stop):
    if text[start] == '`':
        close = _closing_backtick_end(text, start, stop)
        if close is not None and close < stop:
            hit = _BACKTICK_NEXT_LABEL_SEARCH.search(text, close, min(len(text), stop + 40))
            if hit is not None and hit.start() < stop:
                return _back_over_markup(text, close, hit.start())
        if _LABEL_SIGN.search(text, max(start, stop - 8), stop):
            for hit in _BACKTICK_NEXT_LABEL_SEARCH.finditer(text, max(start + 1, stop - 80), stop):
                if hit.end() >= stop:
                    return _back_over_markup(text, start + 1, hit.start())
        return None
    edges = [line.span() for line in _ESCAPED_BREAK.finditer(text, start, stop)]
    if (_LABEL_SIGN.search(text, max(start, stop - 8), stop)
            or _SIGN_AHEAD.search(text, stop, min(len(text), stop + 40))):
        edges += [edge.span() for edge in _WORD_EDGE.finditer(text, max(start + 1, stop - 80), stop)]
    for cut, behind in edges:
        label = _BACKTICK_NEXT_LABEL.match(text, behind)
        if label is not None and label.end() >= stop:
            return _back_over_markup(text, start + 1 if cut > start else start, cut)
    return None


def _secret_spans(pattern, text, backtick_cut=False):
    """Rescan apparent prose and stop before nested labels so neither can hide another value."""
    group, position = _VALUE_GROUPS.get(pattern), 0
    if group is None:
        yield from filter(None, (_match_span(pattern, text, match) for match in pattern.finditer(text)))
        return
    if not backtick_cut:
        while (match := pattern.search(text, position)) is not None:
            span, position = _match_span(pattern, text, match), match.end()
            start, stop = match.span(group)
            if span is None:
                if stop - start <= _REREAD_LIMIT:
                    position = start
                elif pattern.search(text, start, stop):
                    span = match.span() if pattern in _ASSIGNMENTS else (start, stop)
            elif text[start] not in _VALUE_MARKS + '\\':
                cut = _next_label_at(text, start, stop)
                if cut is not None:
                    span, position = (span[0], cut), cut
            if span is not None:
                yield span
        return
    at_word_cut = False
    while True:
        base, target = 0, text
        if at_word_cut:
            at_word_cut = False
            limit = min(len(text), position + _REREAD_LIMIT)
            nl = text.find('\n', position, limit)
            nl2 = text.find('\n', nl + 1, limit) if nl != -1 else -1
            window = text[position:(nl2 if nl2 != -1 else limit)]
            match = pattern.match(window)
            if match is not None:
                base, target = position, window
            else:
                match = pattern.search(text, position)
        else:
            match = pattern.search(text, position)
        if match is None:
            return
        span, position = _match_span(pattern, target, match), base + match.end()
        start, stop = match.span(group)
        if span is None:
            if stop - start <= _REREAD_LIMIT:
                position = base + start
            elif pattern.search(target, start, stop):
                span = match.span() if pattern in _ASSIGNMENTS else (start, stop)
        elif stop - start <= _REREAD_LIMIT and target[start] not in "\"'\\":
            cut = _backtick_next_label_at(target, start, stop)
            if cut is not None:
                span, position = (span[0], cut), base + cut
                at_word_cut = (cut > 0 and cut < len(target)
                               and target[cut - 1] in _ASCII_WORD_CHAR and target[cut] in _ASCII_WORD_CHAR)
        if span is not None:
            yield (base + span[0], base + span[1])


@functools.lru_cache(maxsize=None)
def _found(pattern, text, backtick_cut=False):  # the readings of one text share the text as written; redact() forgets it all at the end
    return tuple(_secret_spans(pattern, text, backtick_cut))


def _merged(text, spans):
    merged = []
    for start, stop, value in sorted(spans):
        if _DECOMPOSED.match(text, stop - 1):
            stop += 1  # The mark of a masked last letter goes with it.
        if merged and start < merged[-1][1]:
            previous = merged[-1]
            merged[-1] = (previous[0], max(stop, previous[1]), previous[2])
        else:
            merged.append((start, stop, value))
    return merged


def _restore_original(text, spans, collect=None):
    merged = _merged(text, spans)
    if collect is not None and merged:
        collect(merged)
    return _render(text, merged)


def _render(text, merged):
    parts, end = [], 0
    for start, stop, value in merged:
        parts.extend((text[end:start], value))
        end = stop
    parts.append(text[end:])
    return ''.join(parts), len(merged)


def _relevant(patterns, text):
    # A mask put in on the way adds no such word: none holds a bracket or stands in "redacted".
    folded = text.casefold()
    return [pattern for pattern in patterns if any(word in folded for word in _NEEDS.get(pattern, ("",)))]


def _token_spans(text, positions, provider_patterns):
    spans = []
    for pattern in _relevant(provider_patterns, text):
        offset = 0
        while (match := pattern.search(text, offset)) is not None:
            start, stop = match.span()
            spans.append((*_span_bounds(positions, start, stop), '[REDACTED]'))
            # Another token of the same family can start inside this match.
            offset = start + 1
    return spans


def _prepare(text, kept):
    positions = []
    return _without_format(text, positions, kept), positions


def _readings(text, prepared):
    yield text, range(len(text))
    if len(prepared[0]) != len(text):
        yield prepared


def _redact(text, patterns, preserve_status=False, *, collect=None, prepared=None, provider_spans=(), kept=(),
            backtick_cut=False):
    prepared = prepared or _prepare(text, kept)
    if len(prepared[0]) == len(text) and not provider_spans:
        result, count = text, 0
        for pattern in _relevant(patterns, text):
            spans = [(start, stop, '[REDACTED]') for start, stop in _found(pattern, result, backtick_cut)
                     if not (preserve_status and pattern is _ASSIGNMENT and _is_status_line(result, start, stop))]
            if spans:
                result, matches = _restore_original(result, spans, collect)
                count += matches
        return result, count
    spans = list(provider_spans)
    for reading, positions in _readings(text, prepared):
        for pattern in _relevant(patterns, reading):
            changes = ((a, b, '[REDACTED]') for a, b in _found(pattern, reading, backtick_cut)
                       if not (preserve_status and pattern is _ASSIGNMENT
                               and _is_status_line(text, *_span_bounds(positions, a, b))))
            reading, positions = _rewrite(reading, positions, changes, spans)
    return _restore_original(text, spans, collect)


def _is_masked_field(match, value):
    # Reject long or numeric prefixes and open quotes. They can hide text next to a mask.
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
    spans = []
    for start, stop in _secret_spans(_ASSIGNMENT, text):
        match = _ASSIGNMENT.match(text, start)
        if match is None or not _is_masked_field(match, text[match.start('value'):stop]):
            return False
        spans.append((start, stop, '[REDACTED]'))
    return result == _render(text, spans)[0]


def redact(text, state, *, preserve_status=False, late=True):
    if not isinstance(text, (str, dict, list)):
        raise ValueError('secret filter input must be text')
    literals = _custom_literals(state)

    def read(value):
        try:
            return _redact_text(value, literals, preserve_status, late)
        finally:
            _found.cache_clear()
    return read(text) if isinstance(text, str) else _redact_answer(text, read)


# With these masked, an answer no longer leads to its note.
_KEPT_FIELD = _pattern('(?:^|_)(?:id|sha256|hash|source|path|file|folder|dir|vault|state|ref|yol|kaynak)(?:s|lar)?$')


@functools.lru_cache(maxsize=1024)
def _names_a_secret(name):
    return _redact_text(name + ': Zq7Xw9Kt2Lm4', (), False, True)[1]


def _redact_answer(value, read, name=''):
    """An answer about to be shown: every text in it, except the names, paths and hashes that lead to a note."""
    if isinstance(value, dict):
        found = {key: _redact_answer(item, read, str(key)) for key, item in value.items()}
        return {key: item for key, (item, _) in found.items()}, sum(count for _, count in found.values())
    if isinstance(value, (list, tuple)):
        found = [_redact_answer(item, read, name) for item in value]
        return [item for item, _ in found], sum(count for _, count in found)
    if value is None or isinstance(value, bool) or _KEPT_FIELD.search(name):
        return value, 0
    shown, count = read(value) if isinstance(value, str) else (value, 0)
    if not count and _names_a_secret(name) and read(f'{name}: {value}')[1]:  # `wifi_sifresi: ...` in the facts of a note
        return '[REDACTED]', 1
    return shown, count


def _redact_text(text, literals, preserve_status, late):
    # A label or a blank may be written as &nbsp;, \\u003d or %20, and a value may hold one of these: a decoded
    # one would cut it in two. Such a text is read as written and decoded; what any reading finds is hidden.
    readings = [()]
    for kind, pattern in (('named', _NAMED_ENTITY), ('coded', _CODED)):
        if pattern.search(text):
            readings += [kept + (kind,) for kept in readings]
    if len(readings) == 1:
        result, count = _redact_reading(text, literals, preserve_status, late)
    else:
        masks = []
        for kept in readings:
            _redact_reading(text, literals, preserve_status, late, kept, masks)
        result, count = _restore_original(text, masks)
    # Keep old field names only when masking again found nothing else in the entire text.
    if count and '[REDACTED]' in text and _holds_only_masks(text, result):
        return text, 0
    return result, count


def _redact_reading(text, literals, preserve_status, late, kept=(), masks=None):
    preserve_status = preserve_status and ': ' in text and '.' in text
    prepared = _prepare(text, kept)
    probe = prepared[0]
    early_curl = []
    # Find credentials before any substitution can consume an argument quote or a token prefix.
    if 'curl' in probe.lower():
        for pattern, hint in ((_CURL_USER, _CURL_USER_HINT), (_CURL_PROXY, _CURL_PROXY_HINT)):
            if hint.search(probe):  # one scan each: spans are collected in the original coordinates
                _redact(text, (pattern,), collect=early_curl.extend, prepared=prepared)
    provider_spans = []
    for reading, positions in _readings(text, prepared):
        provider_spans.extend(_token_spans(reading, positions, _PROVIDER_TOKEN_PATTERNS))
    has_backtick = '`' in text
    if masks is None and not early_curl and not provider_spans and not has_backtick:
        return _redact_secrets(text, literals, preserve_status, prepared=prepared, late=late, kept=kept)

    def scan(provider_spans=(), backtick_cut=False):
        spans = []
        positions = range(len(text))

        def collect(masks):
            nonlocal positions
            _, positions = _rewrite(None, positions, masks, spans)

        previous = _redact_secrets(text, literals, preserve_status, collect,
                                   prepared=prepared, provider_spans=provider_spans, late=late, kept=kept,
                                   backtick_cut=backtick_cut)
        return previous, _merged(text, spans)

    def covered(spans):
        return sum(stop - start for start, stop, _ in spans)

    # Provider, curl, and chained backtick passes can each expose spans another hides. Keep the full union.
    previous, baseline = scan()
    curl = _merged(text, baseline + early_curl) if early_curl else baseline
    if has_backtick and (baseline or early_curl or provider_spans):
        bt_spans = scan(backtick_cut=True)[1]
        if bt_spans:
            curl = _merged(text, curl + bt_spans)
    if masks is not None:
        masks.extend(curl)
        if provider_spans:
            masks.extend(scan(provider_spans)[1])
            if has_backtick:
                masks.extend(scan(provider_spans, backtick_cut=True)[1])
        return
    if provider_spans:
        provider_result, providers = scan(provider_spans)
        if has_backtick:
            providers = _merged(text, providers + scan(provider_spans, backtick_cut=True)[1])
        union = _merged(text, curl + providers)
        size = covered(union)
        if size == covered(providers) and not has_backtick:
            return provider_result
        if size != covered(curl):
            return _render(text, union)
    return previous if covered(curl) == covered(baseline) else _render(text, curl)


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
        spans.append((*_span_bounds(positions, start, stop), '[REDACTED]'))
    return spans


def _redact_secrets(text, literals, preserve_status, collect=None, *, prepared=None, provider_spans=(), late=True,
                    kept=(), backtick_cut=False):
    result, count = _redact(text, BUILTIN_PATTERNS, preserve_status, collect=collect,
                            prepared=prepared, provider_spans=provider_spans, backtick_cut=backtick_cut)
    basic = prepared if prepared and not count else _prepare(result, kept)
    basic_spans = []
    for reading, positions in _readings(result, basic):
        basic_spans.extend(_basic_auth_spans(reading, positions))
    if basic_spans:
        result, matches = _restore_original(result, basic_spans, collect)
        count += matches
    literal_probe = basic if not basic_spans else None
    for literal in literals:
        normalized = _without_format(literal, kept=kept)
        if (len(normalized) >= 4 and '[REDACTED]' not in normalized
                and normalized not in '[REDACTED]'):
            if literal_probe is None:
                literal_probe = _prepare(result, kept)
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
        result, matches = _redact(result, last, collect=collect, prepared=literal_probe, kept=kept,
                                  backtick_cut=backtick_cut)
        count += matches
    return result, count


def secret_field(value, state, field, key=None):
    """Return the first field with a secret, including keys and phrases split across fields."""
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
    # Callers test for truth. A hit spanning top-level fields has no field name.
    return None if found is None else found or 'the request'


def _secret_field(value, state, field, key=None):
    if isinstance(value, str):
        if redact(value, state, preserve_status=True)[1]:
            return field
        # The name may make it a secret. A match that any name gives comes from the quotes: `text: "Parola: değişti"`.
        for form in () if key is None else (value, json.dumps(value, ensure_ascii=False)):
            if redact(f'{key}: {form}', state)[1] and (redact(key + ': "Zq7Xw9Kt2Lm4"', state)[1]
                                                       or not redact('x: ' + form, state)[1]):
                return field
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return field if key is not None and redact(key + ': ' + json.dumps(value), state)[1] else None
    if isinstance(value, dict):
        for name, item in value.items():
            if _secret_field(name, state, 'key'):
                # Never echo a secret used as a key.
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
    return [[path for path, _, _ in run] for run in recovery_phrase_spans(value, sequences)]


def _numbered_key(name):
    return (isinstance(name, (int, float)) and not isinstance(name, bool)) or (
        isinstance(name, str) and _PHRASE_NUMBER.search(name) is not None)


def recovery_phrase_spans(value, sequences=(list, tuple), prose=False):
    """Return (path, start, end) per string. Mask reordered rows and labeled runs whole.
    In prose, allow incidental numbers outside wallet-sized fields unless over four positions occur.
    """
    leaves, numbers = [], []
    stack = [((), value, False, False, False, False)]

    def record_number(number):
        found = re.findall(r'\d+', unicodedata.normalize('NFKC', str(number))) if prose else ()
        # `bip39_7` names place 7; 0.7 names none.
        place = found and int(found[-1 if isinstance(number, str) else 0][-9:])
        numbers.append(place if place and place <= 24 else None)

    while stack:
        path, item, named, numbered, in_list, entry = stack.pop()
        if numbered:
            record_number(path[-1])
        if isinstance(item, str):
            # Read as the probe reads it: a reference (`&#49;`) or an invisible character turns
            # neither a list number nor an empty value into a word. A long value is read in the probe.
            bare = item.strip()
            if len(bare) <= 64:
                bare = _without_format(bare).strip()
            if bare and not _PHRASE_NUMBER.fullmatch(bare):
                is_entry = numbered or (entry and len(bare.split()) == 1)
                leaves.append((path, item, named, is_entry, len(numbers), numbered))
            elif bare:
                record_number(bare)
        elif isinstance(item, (int, float)) and not isinstance(item, bool):
            record_number(item)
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
    starts = list(accumulate((len(leaf[1]) + 1 for leaf in leaves), initial=0))
    joined = '\n'.join(leaf[1] for leaf in leaves)
    probe, positions = _prepare(joined, ())
    # Where each leaf starts in the probe (the map back to the original only grows).
    probe_starts = starts
    if positions:
        probe_starts = [bisect.bisect_left(positions, start, key=lambda at: at[0] if type(at) is tuple else at) for start in starts]
        probe_starts[-1] = len(probe) + 1

    def touched(start, end):
        """(leaf index, start, end in the leaf) for a span of the probe."""
        if positions:
            start, end = _span_bounds(positions, start, end)
        index = bisect.bisect_right(starts, start) - 1
        while index < len(leaves) and starts[index] < end:
            yield index, max(start - starts[index], 0), min(end - starts[index], len(leaves[index][1]))
            index += 1

    def whole(start, end):
        sizes = {}
        entries = numbered_words = 0
        inside = [index for index, _, _ in touched(start, end)]
        for index in inside:
            path, _, named, entry, _, numbered = leaves[index]
            if named:
                return True
            if not (entry or prose):
                continue
            count = len(_PHRASE_TOKEN.findall(probe, max(start, probe_starts[index]),
                                               min(end, probe_starts[index + 1] - 1)))
            if entry:
                entries += count
            if numbered:
                numbered_words += count
            if prose:
                for field in (None, path[:1]):
                    sizes[field] = sizes.get(field, 0) + count
        first, last = leaves[inside[0]][4], leaves[inside[-1]][4]
        if prose and set(sizes.values()).isdisjoint(_PHRASE_BIP39_SIZES):
            return numbered_words >= _PHRASE_MIN_WORDS or len(set(numbers[first:last]) - {None}) > 4
        return entries >= _PHRASE_MIN_WORDS or last > first

    return [[(leaves[index][0], low, high) for index, low, high in touched(*match.span())]
            for match in _RECOVERY_PHRASE.finditer(probe, whole)]


# BIP39 English word list, bitcoin/bips bip-0039/english.txt. Order determines each 11-bit index.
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
