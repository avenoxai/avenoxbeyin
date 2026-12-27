"""How a question is read and how a note is cut: words, codes and names of a prompt, Markdown sections, search settings.

The search itself is beyin_v3_search.py.
"""
from __future__ import annotations

import bisect
import json
from pathlib import Path
import re
import time
import unicodedata

from beyin_v3 import (STOPWORDS, _allowed_statuses, _explicit_query_tokens, _fold, _name_candidates, _pattern, _query_compounds, _question_roots,
                      _status_allowed, _strict_terms, _tokens, asks_about_topic, blank_person_form, drop_name_endings,
                      empty_question, strip_query_fillers)

FLOOR = 0.20  # strict_floor of retrieval.json, where nobody set one: the scale people know, CERTAIN moves with it
COVERAGE_CAP = 4
BLOCK_TARGET = 900
BLOCK_OVERLAP = 200
# V3's default strict exclusions. receipts/ remains excluded even with strict_keep.
DEFAULT_EXCLUDE = ("daily/", "receipts/")
CONFIG_NAME = "retrieval.json"
MAX_EXCLUDES = 64
META_CHARS = 16384  # of the facts of a note that are searched
HEAD_TITLE_CHARS = 160  # characters kept of each heading title in a block's heading path


# A prompt that is only an acknowledgement or a continuation ("evet", "tamam, devam", "Yes, done") names no topic, yet
# almost any note shares one of those words. When every strict term left after the usual filtering is one of
# them, nothing is injected. A single other word (a topic, an identifier, "durum") keeps the prompt alive.
# Compared as stems; commands that name an object or a tool (kur, sil, commitle, pushla) are not in the list.
ACK_WORDS = _tokens("evet hayır tamam peki olur devam bitti onayla onaylıyorum hepsi hepsini yap "
                    "teşekkürler sağol ok okay yes done go continue merhaba selam günaydın iyi geceler akşamlar kolay gelsin "
                    "sağ ol eyvallah görüşürüz tamamdır anlaştık aynen süper harika başlıyoruz başlayalım başlat çalıştır "
                    "kaydet kopyala yapıştır kapat yenile güncelle onaylandı gönder durdur bitir hallet iptal sıfırla hoşça kal hello hi thanks "
                    "olmadı oldu çalışmıyor hallettim beğendim beğenmedim vazgeçtim mükemmel abi abla hocam kanka")


# Turkish particles and discourse fillers: in a chat prompt they name no topic, yet almost any note shares two of
# them with it. Like upstream's _STRICT_FILLER_SURFACES (#722) these are exact folded surfaces, removed from the
# strict query before stemming, so "yenisi" or "yeniden" stay terms and an explicit topic with the same stem is
# not erased; they are not global STOPWORDS and notes are indexed unchanged. hepsini and isleri are inflected
# forms of listed particles seen in real chat prompts.
_STRICT_PARTICLE_SURFACES = frozenset((
    "da", "de", "ta", "te", "daha", "si", "ya", "dan", "den", "ki", "sey", "gibi", "yeni", "cok", "tamam",
    "hepsi", "hepsini", "yap", "et", "degil", "isler", "isleri",
))


def _particle_stripped_tokens(query):
    """_tokens(query) without the particle surfaces (removed before stemming; punctuation is kept)."""
    query = re.sub(r"\b[Bb]i\b", " ", query)  # a dictated "bir"; BI is a topic
    return _tokens(re.sub(r"[a-z0-9]+", lambda m: " " if m.group() in _STRICT_PARTICLE_SURFACES else m.group(),
                          drop_name_endings(_fold(query))))


# Hyphenated identifiers (D-68, ADR-0007, CVE-2026-109619): the letters (one character is enough) and
# the short numbers are dropped by the strict term filter, so such a prompt reaches the index with no term
# at all. The lowercase hyphenated form and the catenated form (d-68, d68) are emitted on both sides, and a
# prompt's identifier is one term whose alternative is the catenated form. A Turkish apostrophe suffix
# (D-68'i) ends the match at the last digit. A one-digit number (utf-8, gpt-4) is an
# encoding or version designator, not an identifier: the two-term gate stays for it (#430). Plain letter+digit words (d68, s2) and hex ids already tokenize.
# A date or a project name may stand before it: 2026-12-01-GÖREV-42.md, proje-ADR-0007.md.
_IDENTIFIER = re.compile(r"(?<![a-z0-9])[a-z]{1,10}-[0-9]{2,10}(?:-[0-9]{1,10})*(?![a-z0-9])")
# 2026/481, or K.12/34 in an archive; E.2026/481 is read as the first.
# No file name holds a slash: there 2025/733 is 2025-733 or 2025_733. Not a span of years, a date or CVE-2026-1096.
_FILE_NUMBER = re.compile(r"(?<![a-z0-9/])(?:((?:19|20)[0-9]{2})(?: ?/ ?([1-9][0-9]{1,9})"
                          r"|(?<!-....)[-_](?!(?:19|20)[0-9]{2}\b)([1-9][0-9]{2,9})(?!-))"
                          r"|[a-z]{1,10}\.(?!(?:19|20)[0-9]{2}/)[0-9]{1,10}/[0-9]{1,10})(?![a-z0-9/])")


_CODE = re.compile(r"[a-z]{1,12}[0-9]{2,20}")  # the same without the hyphen: D68, kedi26
_SYMBOL = re.compile(r"(?<![a-z0-9])[a-z](?:\+\+|#)(?![a-z0-9])")  # C++, C#
_SOFT = {"ocag": "ocak", "aralig": "aralik"}
_MONTHS = "ocak subat mart nisan mayis haziran temmuz agustos eylul ekim kasim aralik".split()
# 7 Ağustos is not 17 Ağustos. A day may carry its case: 3 aralıkta, 3 Aralık'taki, 3 aralığın (folded aralig).
_DAY = re.compile(r"(?<![0-9.,:/])0?([1-9]|[12][0-9]|3[01]) (ocak|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|aralik|ocag(?=[ai])|aralig(?=[ai]))"
                  r"(?=(?:['’]?(?:[dt][ae](?:n|ki)?|y?[ae]|[iu]n))?\b)")
# The same day as a note or a file name writes it: 2026-12-03, 03.12.2026. Never without the year: 3.12 is a version.
_DATED = re.compile(r"(?<![0-9.-])(?:(?:19|20)[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])(?![0-9])"
                    r"|(0?[1-9]|[12][0-9]|3[01])\.(0?[1-9]|1[0-2])\.(?:19|20)[0-9]{2}(?![0-9]|\.[0-9]))")
_GROUPED = re.compile(r"(?<![\w.,])[1-9]\d{0,2}(?:\.\d{3})+(?!\w|\.\d)")  # 18.500


def _folded_identifiers(text):
    out = set(_SYMBOL.findall(text)).union(_GROUPED.findall(text))
    out.update(f"{day}.{_SOFT.get(month, month)}" for day, month in _DAY.findall(text))
    for month, day, dotted_day, dotted_month in _DATED.findall(text):
        out.add(f"{int(day or dotted_day)}.{_MONTHS[int(month or dotted_month) - 1]}")
    for match in _FILE_NUMBER.finditer(text):
        # Keep months (2026/12) and school years (2026/2027) as ordinary date words.
        number = match[2] or match[3]
        if not number or int(number) > 12 and int(number) != int(match[1]) + 1:
            out.add(f"{match[1]}/{number}" if number else match[0])
    # ADR-0007 and ADR0007 are one code.
    return out | {code.replace("-", "") for code in _IDENTIFIER.findall(text.replace("\u2010", "-"))}


_SECOND_LEVEL_TLDS = frozenset(("co", "com", "net", "org", "gov", "edu", "ac"))
_URL_USERINFO = _pattern(r"([a-z][a-z0-9+.-]{0,15}://)[^\s/@]+@", re.I)
_DOTTED_RUN = _pattern(r"[\w.-]+")


def _dotted_text(text):
    """The same Unicode spelling and word boundaries on both sides of a match."""
    return unicodedata.normalize("NFC", text).casefold().replace("i\u0307", "i")


def _query_dotted_names(query):
    """Dotted host/file identifiers from the raw query (before URL cleaning), bounded and deduped."""
    text = str(query or "")
    if "." not in text:
        return ()
    if "://" in text and "@" in text:
        text = _URL_USERINFO.sub(r"\1", text)
    out = []
    for match in _DOTTED_RUN.finditer(_dotted_text(text)):
        raw = match.group().strip(".")
        if "." not in raw or ".." in raw or len(raw) > 128 or not any(ch.isalpha() for ch in raw):
            continue
        if re.fullmatch(r"v[0-9]+(?:\.[0-9]+)+", raw):
            continue
        labels = raw.split(".")
        if labels[0] == "www" and len(labels) >= 3:
            labels, raw = labels[1:], ".".join(labels[1:])
        if all(any(ch.isalnum() for ch in lb) for lb in labels) and raw not in out:
            out.append(raw)
            if len(out) >= 8:
                break
    return tuple(out)


def _dotted_subparts(name):
    """Meaningful 2+ label dotted sub-names of `name` (skipping bare second-level TLDs like co.uk)."""
    labels = name.split(".")
    if len(labels) < 3:
        return ()
    cc_second = len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS
    slices = [labels[i:] for i in range(1, len(labels) - 1)
              if not (len(labels) - i == 2 and labels[i] in _SECOND_LEVEL_TLDS and len(labels[-1]) == 2)]
    slices += [labels[:i] for i in range(len(labels) - 1, 1, -1) if not (cc_second and i == len(labels) - 1)]
    return tuple(dict.fromkeys(".".join(s) for s in slices if any(ch.isalpha() for ch in "".join(s))))


def _compile_dotted_patterns(dotted_names):
    # (exact, partial). partial opens with the name, not with a lookbehind: only then does re jump to it.
    return [(re.compile(r"(?<![\w.-])(?:www\.)?" + re.escape(n) + r"(?![\w-]|\.[\w-])"),
             re.compile("(?:" + "|".join(rf"{p}(?<![\w-]{p})" for p in map(re.escape, (*_dotted_subparts(n), n))) + r")(?![\w-])"))
            for n in (dotted_names or ())[:8] if isinstance(n, str) and "." in n and len(n) <= 128]


def _dotted_hit(text, exact, partial):
    """2 for the whole name, 1 for a part of it. A whole name is a partial match too: most texts need one look."""
    return 0 if not partial.search(text) else 2 if exact.search(text) else 1


def _dotted_match_score(record, start, end, patterns):
    """What a passage that already matches gains: 2 for each whole name in it or in the note's own names, 1 for a part."""
    text = _dotted_text("\n".join((record["source"], *_name_candidates(record), record["text"][start:end])))
    return sum(_dotted_hit(text, *pair) for pair in patterns)


# watch?v=... and item?id=... name the page: a pasted link must still find the note that holds it.
_URL_PAGE_ID = _pattern(r"[?&](?:v|id)=([\w-]+)", re.IGNORECASE)


def _clean_query_urls(query):
    """Clean hosts and drop URL tails through the end of each whitespace-separated token.
    Bare hosts lose tails only when recognized and followed by a path. A page id stays."""
    pattern = re.compile(r"(?<![\w.@/-])(?:(?P<scheme>[a-z][a-z0-9+.-]{0,15}://)(?:[^\s/@?#]+@)?(?P<host>[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::\d+)?|(?P<bare>(?:[a-z0-9-]+\.)+[a-z]{2,6}))(?![\w-]|\.[a-z0-9])", re.IGNORECASE)

    def recognized(match):
        labels = (match.group("host") or match.group("bare")).lower().split(".")
        return (match.group("scheme") or labels[0] == "www"
                or labels[-1] in {"com", "net", "org", "io", "dev", "app", "ai", "info", "xyz"}
                or (len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS))

    def trim(match):
        token = match.group()
        if "?" not in token and "#" not in token:
            return token
        for host in pattern.finditer(token):
            if recognized(host) and (host.group("scheme") or token[host.end():host.end() + 1] == "/"):
                tail = re.search(r"[?#]", token[host.end():])
                if tail:
                    start = host.end() + tail.start()
                    page = "".join(" " + value for value in _URL_PAGE_ID.findall(token, start))
                    return token[:start] + page + token[len(token.rstrip(")]}>\"'.,;:!")):]
                break
        return token

    def clean(match):
        host = (match.group("host") or match.group("bare")).lower()
        labels = host.split(".")
        if not recognized(match):
            return match.group()
        if len(labels) == 4 and all(label.isdigit() for label in labels):
            return " "
        if len(labels) > 1:
            tld = labels.pop()
            if len(tld) == 2 and labels[-1] in _SECOND_LEVEL_TLDS:
                labels.pop()
        return " ".join(label for label in labels if label != "www") + " "

    return pattern.sub(clean, re.sub(r"\S+", trim, query))


def written_names(query):
    """The words with a capital inside, as terms: VaR is a name and not the everyday word."""
    return _tokens(" ".join(re.findall(r"\b\w{0,30}[a-zçğıöşü][A-ZÇĞİÖŞÜ]\w{0,30}", query)))


def _query_terms(query, ignored, loose=False):
    """(terms, compounds) of a question: _query_compounds plus the question's identifiers.

    loose: somebody asked for a search, so a single letter, a short number and a particle count as well."""
    query = _clean_query_urls(query)
    if not loose and empty_question(query) and not written_names(query):
        return set(), {}
    if loose:
        terms = _explicit_query_tokens(strip_query_fillers(query)) - ignored
        terms, compounds = _query_compounds(query, terms or _explicit_query_tokens(query) - ignored, prefer_topic=True)
    else:
        topic = _particle_stripped_tokens(strip_query_fillers(query) if asks_about_topic(query) else query)
        terms, compounds = _query_compounds(query, _strict_terms(topic - ignored))
    for code in _folded_identifiers(_fold(query)):
        # Of 2026/481 the year alone points to unrelated files, 18.500 is not 18 and 500, and C++ is not the letter.
        terms.difference_update(code[0] if code[-1] in "+#" else re.split("[/.]", code) if code[-1].isdigit() else ())
        terms.add(code)
    return terms, compounds


_MARKS = _pattern("[çğıöşü]")
_UNMARKED = str.maketrans("ıâîû", "iaiu")


# konusunu, kendisini, birisini, burasını: the plain root is a word any note writes, not the topic asked about.
# Such a root counts only with its possessive: "tezimin konusunu" finds "Tez konusu: ...", not "üç konu".
_EVERYDAY_ROOTS = frozenset(("konu", "kendi", "ayni", "geri", "biri", "baska", "bura", "sura"))
# To the end of the word: without its marks konuşuldu begins with konusu too. Of these roots only konu names a
# topic, so it also counts as ours, yours or in the plural (konumuz, konunuz, konuları); konum is a place.
_POSSESSIVE = r"s[iu](?:n[iuaed]\w*|yl[ae]\w*)?"
_TOPIC_POSSESSIVE = rf"(?:{_POSSESSIVE}|[mn]uz\w*|lari\w*)"
# A line that opens with the plain word as its label names the topic too: `**Konu:** ...`, `## Konu`, `| Konu |`.
_TOPIC_LABEL = r"|^(?:[^\w\n]|[\d_])*konu[ \t\r*_]*(?:[:|]|$)"


def second_stems(query, terms, ignored):
    """{term: (second stem, test)} of _case_roots, for the search and the opening's own counts.
    test(text): does it write the root as the question does?

    A stem alone also holds other words: kulüp beside kulübe, yaşa beside yasa. A suffix may follow the
    root. The marks of ç, ğ, ö, ş and ü count where both the question and the passage use such letters.
    """
    marked = _MARKS.search(_dotted_text(str(query)))

    def spelled(root):
        ending = ""
        if _fold(root) == "konu":
            ending = _TOPIC_POSSESSIVE + r"(?!\w)" + _TOPIC_LABEL
        elif _fold(root) in _EVERYDAY_ROOTS:
            ending = _POSSESSIVE + r"(?!\w)"

        def pattern(text):
            words = "[-\u2010]?".join(map(re.escape, re.split("[-\u2010]", text)))
            if text[-1:].isdigit():  # 18.500 and 18.500,00, not 118.500 or 18.500.000
                return re.compile(r"(?<![\w.,])" + words + r"(?!\d|\.\d|,\d{3})")
            return re.compile(r"(?<!\w)" + words + ending, re.M)

        exact, folded = pattern(root.translate(_UNMARKED)), pattern(_fold(root))

        def test(text):
            text = _dotted_text(text)
            if marked and _MARKS.search(text):
                return exact.search(text.translate(_UNMARKED)) is not None
            return folded.search(_fold(text)) is not None
        return test

    return {stem: (second, spelled(root)) for stem, (second, root) in _question_roots(query).items()
            if stem in terms and second not in terms and second not in ignored}


def topicless(query, project=None):
    """Can the strict passage gate already abstain before any source reads?"""
    terms, _ = _query_terms(query, STOPWORDS | _tokens(project or ""))
    return terms <= ACK_WORDS


# Long pasted text (a hand-off, a report, a brief) names every common word of the vault, so some note always shares a few of
# them. Above LONG_CHARS characters or LONG_TERMS words only its rarest words are asked, and a passage must hold several of
# them (LONG_WORDS and LONG_TOGETHER in beyin_v3_search).
LONG_CHARS = 1500
LONG_TERMS = 120
# Only the opening "#" run is a pattern; the title and its optional closing "#" sequence are
# trimmed in _heading. One pattern for both let a heading line with a long run of spaces or
# tabs backtrack quadratically (about 10 s for 40,000 spaces), inside a hook turn.
_HEADING = _pattern(r" {0,3}(#{1,6})(?=[ \t]|$)")
# A backtick fence has no backtick after its run: a ```code``` line is an inline span (#228).
# It may stand after the marker of a list item: "- ```sh".
_FENCE = _pattern(r"([ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(`{3,}(?=[^`\n]*$)|~{3,})")
_QUOTE = _pattern(r"(?:[ \t]*>)+ ?")
_SENTENCE = _pattern(r"[.!?…][\"')\]]*\s+")


def _heading(bare):
    """(level, title) of an ATX heading line, or None. Linear in the line length."""
    match = _HEADING.match(bare)
    if not match:
        return None
    title = bare[match.end():].strip(" \t")
    body = title.rstrip("#")
    if body != title and body[-1:] in (" ", "\t"):  # a closing sequence needs a space before it
        title = body.rstrip(" \t")
    return len(match.group(1)), title.strip()


def _path_key(value):
    return unicodedata.normalize("NFC", value.replace("\\", "/")).casefold()


def _matches_keep(path_key, prefixes):
    """Match a normalized source against whole configured path components."""
    for value in prefixes:
        prefix = _path_key(value).rstrip("/")
        if prefix and (path_key == prefix or path_key.startswith(prefix + "/")):
            return True
    return False


def _config(state_dir):
    """The settings file as a dict; an empty one for a missing or invalid file."""
    path = Path(state_dir) / CONFIG_NAME
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def settings(state_dir):
    """Optional runtime config; an invalid file means defaults, never a broken hook.

    strict_exclude adds prefixes to DEFAULT_EXCLUDE. strict_keep exempts matching strict
    sources from the path exclusion and Jev score gates. Other eligibility rules still apply.
    """
    result = {"floor": FLOOR, "exclude": DEFAULT_EXCLUDE}
    value = _config(state_dir)
    floor = value.get("strict_floor")
    if type(floor) in (int, float) and 0.0 <= floor <= 2.0:
        result["floor"] = float(floor)
    exclude = value.get("strict_exclude")
    if (isinstance(exclude, list) and len(exclude) <= MAX_EXCLUDES and
            all(isinstance(item, str) and 0 < len(item.strip()) and len(item) <= 256 for item in exclude)):
        result["exclude"] = DEFAULT_EXCLUDE + tuple(item.replace("\\", "/") for item in exclude)
    keep = value.get("strict_keep")
    if (isinstance(keep, list) and 0 < len(keep) <= MAX_EXCLUDES and
            all(isinstance(item, str) and 0 < len(item.strip()) and len(item) <= 256 for item in keep)):
        result["strict_keep"] = tuple(item.replace("\\", "/") for item in keep)
    return result


def _windows(text, start, end, target, overlap):
    """Cut an oversized span on sentence, then whitespace, boundaries; windows overlap."""
    if end - start <= target + overlap:
        return [(start, end)]
    out = []
    cursor = start
    while cursor < end:
        limit = min(end, cursor + target + overlap)
        if limit >= end:
            out.append((cursor, end))
            break
        window = text[cursor:limit]
        cut = None
        for match in _SENTENCE.finditer(window, target // 2):
            cut = cursor + match.end()
        if cut is None:
            space = max(window.rfind(" ", target // 2), window.rfind("\n", target // 2))
            cut = cursor + space + 1 if space > 0 else limit
        out.append((cursor, cut))
        # Carry the trailing sentences (or words) that fit in `overlap` into the next window.
        back = text[max(cursor + 1, cut - overlap):cut]
        match = _SENTENCE.search(back)
        if match and match.end() < len(back):
            nxt = cut - len(back) + match.end()
        else:
            space = back.find(" ")
            nxt = cut - len(back) + space + 1 if 0 <= space < len(back) - 1 else cut - len(back)
        cursor = max(nxt, cursor + 1)
    return out


def visible_lines(lines):
    """Each line with its comments as NULs, None for a line of a fenced block. `lines` have no line ends.

    A fence may stand in a list item or a callout and ends with it. A <!-- --> comment runs over blank
    lines only when it opens its line, and a %% comment over several lines only then: "50%%" in one sentence and
    "20%%" in the next are no pair, and below such a loose %% nobody knows which belong together, so there a
    %% comment ends on its own line. One that is never closed is text. Indented text is never hidden: a tab
    under a heading is how many people write a list.
    """
    marks = None  # lines with a fence run
    none = {}  # (closing mark, over blank lines) -> no such mark closes a comment before this line

    def step(fence, index):
        """(the fence open after the line, whether the line is code). A fence: (run, quote level, widest indent
        of its closing run, indent of its list item's text or 0)."""
        nonlocal marks
        line = lines[index]
        if not fence and "```" not in line and "~~~" not in line:
            return None, False
        quote = _QUOTE.match(line) if ">" in line else None
        level = quote[0].count(">") if quote else 0
        if fence:
            run, depth, widest, column = fence
            inner = line.split(">", depth)[-1].removeprefix(" ") if depth else line
            bare = inner.strip(" \t")
            indent = len(inner[:len(inner) - len(inner.lstrip(" \t"))].expandtabs(4))
            if level >= depth:
                if indent <= widest and bare.startswith(run) and not bare.strip(run[0]):
                    return None, True
                if not bare or indent >= column:
                    return fence, True
                # Left of its item: a body nobody indented when the next run closes it and the runs below pair up
                # after that, else the item is over.
                if marks is None:
                    marks = [i for i, text in enumerate(lines)
                             if ("```" in text or "~~~" in text) and _FENCE.match(text.lstrip(" \t>"))]
                at = bisect.bisect_left(marks, index)
                closer = lines[marks[at]].strip(" \t>") if at < len(marks) else ""
                if (len(marks) - at) % 2 and closer.startswith(run) and not closer.strip(run[0]):
                    return (run, depth, widest, 0), True
        opened = _FENCE.match(line, quote.end() if quote else 0)
        if not opened:
            return None, False
        indent = len(opened[1].expandtabs(4))
        nested = indent > 3 or opened[1].strip(" \t")
        return (opened[2], level, indent + 3 if nested else 3, indent if nested else 0), True

    def closing(mark, index, whole):
        """The line that closes a comment opened on line `index`, or None. A mark in a code block ("%% node",
        "A-->B" in a diagram) closes nothing unless it is the whole line: then the fence is in the comment. Nor
        does a line with a whole comment of its own: "%% yarın bak" left open is text, not the start of that one."""
        if index < none.get((mark, whole), 0):
            return None
        fence, at = None, index + 1
        while at < len(lines) and (whole or lines[at].strip()):
            fence, code = step(fence, at)
            line = lines[at]
            if mark in line and (not code or line.strip() == mark) and (
                    line.count(mark) % 2 if mark == "%%" else "<!--" not in line[:line.index(mark)]):
                return at
            at += 1
        none[mark, whole] = at
        return None

    fence = comment = None  # comment: (its last line, its closing mark)
    loose = False
    for index, line in enumerate(lines):
        start = 0
        if comment:
            if index < comment[0]:
                yield "\0" * len(line)
                continue
            start = line.index(comment[1]) + len(comment[1])
            comment = None
            line = "\0" * start + line[start:]
        else:
            fence, code = step(fence, index)
            if code:
                yield None
                continue
        if "%%" not in line and "<!--" not in line:
            yield line
            continue
        spans = iter(())
        if "`" in line:
            from beyin_v3_lint import _inline_code_candidates
            spans = _inline_code_candidates(line)
        span, parts, kept = next(spans, None), [], 0
        found = {"%%": -1, "<!--": -1}  # next place of each mark, looked for again only when passed
        while True:
            for mark in [mark for mark in found if found[mark] < start]:
                found[mark] = line.find(mark, start)
                if found[mark] < 0:
                    del found[mark]
            if not found:
                break
            mark = min(found, key=found.get)
            at = found[mark]
            while span and span[0] < start:
                span = next(spans, None)
            if span and span[0] < at:
                start = span[1]  # code: a mark in it opens nothing
                continue
            closer = "%%" if mark == "%%" else "-->"
            stop = line.find(closer, at + len(mark))
            if stop < 0:
                opens = not line[:at].strip(" \t>\0")
                end = closing(closer, index, opens) if mark != "%%" or opens and not loose else None
                loose = loose or mark == "%%" and not opens
                if end is None:
                    del found[mark]
                    continue
                comment, stop = (end, closer), len(line)
            else:
                stop += len(closer)
            parts += [line[kept:at], "\0" * (stop - at)]
            start = kept = stop
        yield "".join(parts) + line[kept:]


def split_blocks(text, target=BLOCK_TARGET, overlap=BLOCK_OVERLAP):
    """Heading-aware Markdown blocks as (heading path, start, end) spans of `text`.

    Spans index the text itself, so a delivered excerpt is a verbatim slice. Blank lines
    separate paragraphs; ATX headings outside fenced code and comments start a section and travel as a
    path of the two nearest headings. "#tag" lines and "# comments" inside code fences are
    not headings. CRLF text keeps its offsets.
    """
    units = []
    heads = []
    start = last = None
    offset = 0

    def close():
        nonlocal start, last
        if start is not None and last is not None and text[start:last].strip():
            units.append((" > ".join(title for _, title in heads[-2:]), start, last))
        start = last = None

    lines = text.splitlines(keepends=True)
    if lines:
        lines[0] = lines[0].removeprefix("\ufeff")  # Notepad's BOM is no part of the first heading
        offset = len(text) - sum(map(len, lines))
    bares = [line.rstrip("\r\n") for line in lines]
    for line, bare, shown in zip(lines, bares, visible_lines(bares)):
        line_start, offset = offset, offset + len(line)
        if shown is None:
            start = line_start if start is None else start
            last = line_start + len(bare)
            continue
        heading = _heading(bare) if _HEADING.match(shown) else None
        if heading:
            close()
            level = heading[0]
            while heads and heads[-1][0] >= level:
                heads.pop()
            heads.append((level, heading[1][:HEAD_TITLE_CHARS].rstrip()))
            continue
        if not bare.strip():
            close()
            continue
        start = line_start if start is None else start
        last = line_start + len(bare)
    close()
    spans = []
    for head, begin, end in units:
        for low, high in _windows(text, begin, end, target, overlap):
            piece = text[low:high]
            stripped = piece.strip()
            if stripped:
                low += len(piece) - len(piece.lstrip())
                spans.append((head, low, low + len(stripped)))
    return spans


def warm(store):
    """Finish the search index, without a hook's budget."""
    from beyin_v3_search import fill
    started, left = time.monotonic(), fill(store)
    return {"status": "complete" if left == 0 else "pending", "seconds": round(time.monotonic() - started, 2)}


def pool(store, eligible, statuses=None, exclude=DEFAULT_EXCLUDE, superseded=None, strict_keep=()):
    if superseded is None:
        superseded = store._superseded_ids()
    prefixes = tuple(_path_key(prefix) for prefix in exclude)
    allowed_statuses = _allowed_statuses(statuses)
    result = []
    for record in eligible:
        source = str(record.get("source", ""))
        key = _path_key(source)
        excluded = (source.startswith(store.STRICT_EXCLUDE) or key.startswith(prefixes)
                    or blank_person_form(record))
        if (record["id"] in superseded or not _status_allowed(record, allowed_statuses) or
                key.startswith("receipts/") or (excluded and not _matches_keep(key, strict_keep))):
            continue
        result.append(record)
    return result


# A request can contain several words but only one literal name. This is a
# closed set of *whole* surfaces for a second attempt after normal abstention.
# No new global stopwords, stemming or changes to the indexed vocabulary.
_NOTE_NAME = re.compile(r"(?:(?:bana|şu|lütfen|peki)\s+)*(\S.*?)(?:\.md)?\s+(?:not(?:u|um)(?:nu|u)?|dosyas[ıi](?:n[ıi])?)((?:\s+\w+)*)", re.I)
_REQUEST_WORDS = frozenset("""
    notu notum notunu notumu
    tamam peki ya olur evet lütfen teşekkürler şimdi sonra yine tekrar bir biraz daha
    de da şu bu için ile ne mi mı mu mü misin mısın neler var aynı şekilde
    aç açar açabilir bak bakar kontrol et göster gösterir anlat anlatır açıkla açıklar
    anlatabilir açıklayabilir kısaca özetle özetler bilgi ver verir detay detayı
    hakkında konusunda ilgili dosyası dosyasını güncelle düzelt
    geç geçelim devam edelim tarafında ilerle dener dene neydi nedir durumdayız
""".split())
_CASE_SUFFIX = frozenset('i ı u ü yi yı yu yü ni nı nu nü a e ya ye na ne da de ta te nda nde dan den tan ten ndan nden '
                         'ın in un ün nın nin nun nün la le yla yle'.split())


def note_name(query):
    """What stands before "notunu göster" or "dosyasını aç": the name of a note, whatever words it is made of."""
    found = _NOTE_NAME.fullmatch(unicodedata.normalize('NFC', query[:200]).strip().rstrip('.?!…'))
    return found[1] if found and set(found[2].lower().split()) <= _REQUEST_WORDS else None


def _requested_name(query):
    if len(query) > 160:
        return None
    words = unicodedata.normalize('NFC', query).strip().rstrip('.?!…').split()
    if not 2 <= len(words) <= 10:
        return None
    name = None
    for word in words:
        word = word.removesuffix(',')
        lower = word.replace('İ', 'i').lower()
        if lower in _REQUEST_WORDS and (word.islower() or word.istitle()):
            continue
        base, mark, suffix = word.replace('’', "'").partition("'")
        if name is not None or not 2 <= len(base) <= 64 or (mark and suffix not in _CASE_SUFFIX):
            return None
        # Acronyms, mixed-case names, letter/digit codes and inflected
        # proper nouns. A bare sentence-initial capital is insufficient.
        if base.isalnum() and any(c.isalpha() for c in base):
            if not (any(c.isupper() or c.isdigit() for c in base[1:]) or
                    (mark and base.istitle())):
                return None
        elif not re.fullmatch(r'\.[\w-]+|[\w.-]+\.(?:md|txt|py|js|ts|json|toml|yaml|yml|ini)', base):
            return None
        name = base
    return name


def _partial(record, passages):
    """Whether the passages leave part of the record's text out."""
    covered, text = 0, record["text"]
    for _record, _head, start, end, _tokens_ in sorted(passages, key=lambda p: p[2]):
        if text[covered:start].strip():
            return True
        covered = max(covered, end)
    return bool(text[covered:].strip())
