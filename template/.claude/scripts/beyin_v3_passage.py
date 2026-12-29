"""Query terms, Markdown spans and exclusion settings for local search."""

import bisect
import json
from pathlib import Path
import re
import time
import unicodedata

from beyin_v3 import (STOPWORDS, _allowed_statuses, _explicit_query_tokens, _fold, _name_candidates, _pattern, _query_compounds, _question_roots,
                      _status_allowed, _stem, _strict_terms, _tokens, asks_about_topic, blank_person_form, drop_name_endings,
                      empty_question, strip_query_fillers)

FLOOR = 0.20  # strict_floor where nobody set one; CERTAIN moves with it
COVERAGE_CAP = 4
BLOCK_TARGET = 900
BLOCK_OVERLAP = 200
DEFAULT_EXCLUDE = ("daily/", "receipts/")  # receipts/ stays out even with strict_keep
CONFIG_NAME = "retrieval.json"
MAX_EXCLUDES = 64
META_CHARS = 16384  # of the facts of a note that are searched
HEAD_TITLE_CHARS = 160  # characters kept of each heading title in a block's heading path


# Stay silent if every remaining stem is an acknowledgement: almost any note shares one of them.
ACK_WORDS = _tokens("evet hayır tamam peki olur devam bitti onayla onaylıyorum hepsi hepsini yap "
                    "teşekkürler sağol ok okay yes done go continue merhaba selam günaydın iyi geceler akşamlar kolay gelsin "
                    "sağ ol eyvallah görüşürüz tamamdır anlaştık aynen süper harika başlıyoruz başlayalım başlat çalıştır "
                    "kaydet kopyala yapıştır kapat yenile güncelle onaylandı gönder durdur bitir hallet iptal sıfırla hoşça kal hello hi thanks "
                    "olmadı oldu çalışmıyor hallettim beğendim beğenmedim vazgeçtim mükemmel abi abla hocam kanka")


# Fillers of a chat prompt (#722). Filter exact forms before stemming so yeni drops out and yenisi stays.
_STRICT_PARTICLE_SURFACES = frozenset((
    "da", "de", "ta", "te", "daha", "si", "ya", "dan", "den", "ki", "sey", "gibi", "yeni", "cok", "tamam",
    "hepsi", "hepsini", "yap", "et", "degil", "isler", "isleri",
))


def _particle_stripped_tokens(query):
    query = re.sub(r"\b[Bb]i\b", " ", query)  # a dictated "bir"; BI is a topic
    return _tokens(re.sub(r"[a-z0-9]+", lambda m: " " if m.group() in _STRICT_PARTICLE_SURFACES else m.group(),
                          drop_name_endings(_fold(query))))


# D-68 and D68 share a key. A single digit (utf-8, gpt-4) still needs ordinary word matching (#430).
_IDENTIFIER = re.compile(r"(?<![a-z0-9])[a-z]{1,10}-[0-9]{2,10}(?:-[0-9]{1,10})*(?![a-z0-9])")
# File numbers can use a dash or underscore in place of a slash, unlike dates and year ranges.
_FILE_NUMBER = re.compile(r"(?<![a-z0-9/])(?:((?:19|20)[0-9]{2})(?: ?/ ?([1-9][0-9]{1,9})"
                          r"|(?<!-....)[-_](?!(?:19|20)[0-9]{2}\b)([1-9][0-9]{2,9})(?!-))"
                          r"|[a-z]{1,10}\.(?!(?:19|20)[0-9]{2}/)[0-9]{1,10}/[0-9]{1,10})(?![a-z0-9/])")


_CODE = re.compile(r"[a-z]{1,12}[0-9]{2,20}")  # the same without the hyphen: D68, kedi26
_SYMBOL = re.compile(r"(?<![a-z0-9])[a-z](?:\+\+|#)(?![a-z0-9])")  # C++, C#
_MONTHS = "oca sub mar nis may haz tem agu eyl eki kas ara".split()
# 7 Ağustos is not 17 Ağustos. The month may carry an ending: 3 aralıkta, 3 Aralık'taki, 3 aralığın.
_DAY = re.compile(r"(?<![0-9.,:/])0?([1-9]|[12][0-9]|3[01]) (oca[kg]|subat|mart|nisan|mayis|haziran|temmuz|agustos|eylul|ekim|kasim|arali[kg])"
                  r"(?=(?:['’]?(?:[dt][ae](?:n|ki)?|y?[ae]|[iu]n))?\b)")
# The same day in a note or a file name: 2026-12-03, 03.12.2026, plan-2026-12-03. Never without the year: 3.12 is a version.
_DATED = re.compile(r"(?<![0-9.])(?<![0-9]-)(?:(?:19|20)[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])(?![0-9])"
                    r"|(0?[1-9]|[12][0-9]|3[01])\.(0?[1-9]|1[0-2])\.(?:19|20)[0-9]{2}(?![0-9]|\.[0-9]))")
_GROUPED = re.compile(r"(?<![\w.,])[1-9]\d{0,2}(?:\.\d{3})+(?!\w|\.\d)")  # 18.500
# Lab 4 is not Lab 3, nor 4. hafta 3. hafta. But "4 hafta" is how long, 3.2 a version and 4/12 a date.
_NUMBERED = re.compile(r"(?<![a-z0-9])([a-z]{2,})[ _#-]{0,2}(?=0?([1-9][0-9]?)(?![a-z0-9]|[.,/:-][0-9]))|"
                       r"(?<![a-z0-9.,/:-])0?([1-9][0-9]?)\. ?([a-z]{2,})(?![a-z0-9])")


def _case_number(match):
    # Keep months (2026/12) and school years (2026/2027) as ordinary date words.
    number = match[2] or match[3]
    if number and int(number) > 12 and int(number) != int(match[1]) + 1:
        return f"{match[1]}/{number}"


def case_focus(text, query, width):
    """An exact span and the query to use if ordinary passage scoring still applies."""
    folded = _fold(query)
    wanted = {case for match in _FILE_NUMBER.finditer(folded) if (case := _case_number(match))}
    if len(wanted) != 1:
        return None, query
    about = _FILE_NUMBER.sub(lambda m: " " if _case_number(m) in wanted else m[0], folded)
    terms = _tokens(about) - STOPWORDS
    best, score, competing = None, -1, False
    radius = min(width, BLOCK_TARGET) // 2
    for match in re.finditer(_FILE_NUMBER.pattern, text, re.I):
        start, end = match.span()
        # Keep raw offsets, but reject adjoining letters and decomposed accents as the folded index does.
        if any(c.isalnum() or unicodedata.combining(c) for c in text[max(0, start - 1):start] + text[end:end + 1]):
            continue
        number = _case_number(match)
        if not number:
            continue
        if number not in wanted:
            competing = True
            continue
        if not terms:
            return match.span(), query
        center = (start + end) // 2
        nearby = _tokens(text[max(0, center - radius):center + radius])
        if (hits := len(terms & nearby)) > score:
            best, score = match.span(), hits
            if hits == len(terms):
                break
    # A number in a title can otherwise beat the answer in a note about just one case.
    if best and not competing and score < len(terms) and len(terms & _tokens(text)) > score:
        return None, about
    return best, query


def _folded_identifiers(text):
    out = {f"{day}.{month[:3]}" for day, month in _DAY.findall(text)}.union(_SYMBOL.findall(text), _GROUPED.findall(text))
    out.update(f"{int(day or first)}.{_MONTHS[int(month or second) - 1]}" for month, day, first, second in _DATED.findall(text))
    out.update(f"{_stem(word or after)}:{number or first}" for word, number, first, after in _NUMBERED.findall(text))
    for match in _FILE_NUMBER.finditer(text):
        if not match[1]:
            out.add(match[0])
        elif case := _case_number(match):
            out.add(case)
    # ADR-0007 and ADR0007 are one code.
    return out | {code.replace("-", "") for code in _IDENTIFIER.findall(text.replace("\u2010", "-"))}


_SECOND_LEVEL_TLDS = frozenset(("co", "com", "net", "org", "gov", "edu", "ac"))
_URL_USERINFO = _pattern(r"([a-z][a-z0-9+.-]{0,15}://)[^\s/@]+@", re.I)
_DOTTED_RUN = _pattern(r"[\w.-]+")


def _dotted_text(text):
    return unicodedata.normalize("NFC", text).casefold().replace("i\u0307", "i")


def _query_dotted_names(query):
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
    labels = name.split(".")
    # Drop the two-label suffix (and the corresponding prefix cut) for co.uk and its peers.
    cc_second = len(labels) > 1 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS
    stop = len(labels) - (2 if cc_second else 1)
    slices = [labels[i:] for i in range(1, stop)] + [labels[:i] for i in range(stop, 1, -1)]
    return tuple(dict.fromkeys(".".join(s) for s in slices if any(ch.isalpha() for ch in "".join(s))))


def _compile_dotted_patterns(dotted_names):
    # (exact, partial). partial opens with the name, not with a lookbehind: only then does re jump to it.
    return [(re.compile(r"(?<![\w.-])(?:www\.)?" + re.escape(n) + r"(?![\w-]|\.[\w-])"),
             re.compile("(?:" + "|".join(rf"{p}(?<![\w-]{p})" for p in map(re.escape, (*_dotted_subparts(n), n))) + r")(?![\w-])"))
            for n in (dotted_names or ())[:8] if isinstance(n, str) and "." in n and len(n) <= 128]


def _dotted_match_score(record, start, end, patterns):
    """A partial match earns one point, a whole name one more."""
    text = _dotted_text("\n".join((record["source"], *_name_candidates(record), record["text"][start:end])))
    return sum(1 + bool(exact.search(text)) for exact, partial in patterns if partial.search(text))


# watch?v=... and item?id=... name the page: a pasted link must still find the note that holds it.
_URL_PAGE_ID = _pattern(r"[?&](?:v|id)=([\w-]+)", re.IGNORECASE)


def _clean_query_urls(query):
    """Strip query strings and fragments from recognized URLs, keeping page identifiers."""
    pattern = re.compile(r"(?<![\w.@/-])(?:(?P<scheme>[a-z][a-z0-9+.-]{0,15}://)(?:[^\s/@?#]+@)?(?P<host>[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::\d+)?|(?P<bare>(?:[a-z0-9-]+\.)+[a-z]{2,6}))(?![\w-]|\.[a-z0-9])", re.IGNORECASE)

    def host_labels(match):
        labels = (match["host"] or match["bare"]).lower().split(".")
        if (match["scheme"] or labels[0] == "www"
                or labels[-1] in {"com", "net", "org", "io", "dev", "app", "ai", "info", "xyz"}
                or len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL_TLDS):
            return labels

    def trim(match):
        token = match.group()
        if "?" not in token and "#" not in token:
            return token
        for host in pattern.finditer(token):
            if host_labels(host) and (host["scheme"] or token.startswith("/", host.end())):
                tail = re.search(r"[?#]", token[host.end():])
                if tail:
                    start = host.end() + tail.start()
                    page = "".join(" " + value for value in _URL_PAGE_ID.findall(token, start))
                    return token[:start] + page + token[len(token.rstrip(")]}>\"'.,;:!")):]
                break
        return token

    def clean(match):
        labels = host_labels(match)
        if not labels:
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
    return _tokens(" ".join(re.findall(r"\b\w{0,30}[a-zçğıöşü][A-ZÇĞİÖŞÜ]\w{0,30}", query)))


def _query_terms(query, ignored, loose=False):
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
        if ":" in code:  # lab:4 is another spelling of lab, see _question
            continue
        # Of 2026/481 the year alone points to unrelated files, 18.500 is not 18 and 500, and C++ is not the letter.
        terms.difference_update(code[0] if code[-1] in "+#" else re.split("[/.]", code) if code[-1].isdigit() else ())
        terms.add(code)
    return terms, compounds


_MARKS = _pattern("[çğıöşü]")
_UNMARKED = str.maketrans("ıâîû", "iaiu")


# A common root like konu counts in its possessive form or as a label.
_EVERYDAY_ROOTS = frozenset(("konu", "kendi", "ayni", "geri", "biri", "baska", "bura", "sura"))
_POSSESSIVE = r"s[iu](?:n[iuaed]\w*|yl[ae]\w*)?"
# Of these roots only konu names a topic, so konumuz and konuları count too; konum is a place.
_TOPIC_POSSESSIVE = rf"(?:{_POSSESSIVE}|[mn]uz\w*|lari\w*)"
_TOPIC_LABEL = r"|^(?:[^\w\n]|[\d_])*konu[ \t\r*_]*(?:[:|]|$)"


def second_stems(query, terms, ignored):
    """Pair each alternate stem with a spelling test. Respect Turkish marks when both sides use them."""
    marked = _MARKS.search(_dotted_text(str(query)))

    def spelled(root):
        folded_root = _fold(root)
        ending = ""
        if folded_root == "konu":
            ending = _TOPIC_POSSESSIVE + r"(?!\w)" + _TOPIC_LABEL
        elif folded_root in _EVERYDAY_ROOTS:
            ending = _POSSESSIVE + r"(?!\w)"

        def pattern(text):
            words = "[-\u2010]?".join(map(re.escape, re.split("[-\u2010]", text)))
            if text[-1:].isdigit():  # 18.500 and 18.500,00, not 118.500 or 18.500.000
                return re.compile(r"(?<![\w.,])" + words + r"(?!\d|\.\d|,\d{3})")
            return re.compile(r"(?<!\w)" + words + ending, re.M)

        exact, folded = pattern(root.translate(_UNMARKED)), pattern(folded_root)

        def test(text):
            text = _dotted_text(text)
            if marked and _MARKS.search(text):
                return exact.search(text.translate(_UNMARKED)) is not None
            return folded.search(_fold(text)) is not None
        return test

    return {stem: (second, spelled(root)) for stem, (second, root) in _question_roots(query).items()
            if stem in terms and second not in terms and second not in ignored}


def topicless(query, project=None):
    terms, _ = _query_terms(query, STOPWORDS | _tokens(project or ""))
    return terms <= ACK_WORDS


# A long pasted text names every common word of the vault: above these only its rarest words are asked.
LONG_CHARS = 1500
LONG_TERMS = 120
# Strip closing hashes separately: one pattern for both took 10 s on 40,000 spaces inside a hook turn.
_HEADING = _pattern(r" {0,3}(#{1,6})(?=[ \t]|$)")
# A backtick fence has no backtick after its run: a ```code``` line is an inline span (#228).
_FENCE = _pattern(r"([ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)*)(`{3,}(?=[^`\n]*$)|~{3,})")
_QUOTE = _pattern(r"(?:[ \t]*>)+ ?")
_SENTENCE = _pattern(r"[.!?…][\"')\]]*\s+")


def _heading(bare, shown=None):
    match = _HEADING.match(bare if shown is None else shown)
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
    folded = (_path_key(value).rstrip("/") for value in prefixes)
    return any(prefix and (path_key == prefix or path_key.startswith(prefix + "/")) for prefix in folded)


def settings(state_dir):
    """Use defaults for missing or invalid settings. A keep rule cannot admit receipts."""
    result = {"floor": FLOOR, "exclude": DEFAULT_EXCLUDE}
    path = Path(state_dir) / CONFIG_NAME
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
            return result
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return result
    if not isinstance(value, dict):
        return result
    floor = value.get("strict_floor")
    if type(floor) in (int, float) and 0.0 <= floor <= 2.0:
        result["floor"] = float(floor)
    for key in ("strict_exclude", "strict_keep"):
        paths = value.get(key)
        if not isinstance(paths, list) or not 0 < len(paths) <= MAX_EXCLUDES:
            continue
        if all(isinstance(p, str) and p.strip() and len(p) <= 256 for p in paths):
            result[key] = tuple(p.replace("\\", "/") for p in paths)
    result["exclude"] += result.pop("strict_exclude", ())  # behind the two defaults, for a caller that asks which are the user's
    return result


def _windows(text, start, end, target, overlap):
    """Cut an oversized span on sentence, then whitespace, boundaries; windows overlap."""
    out = []
    cursor = start
    while cursor < end and end - cursor > target + overlap:
        limit = cursor + target + overlap
        window = text[cursor:limit]
        cut = max((cursor + m.end() for m in _SENTENCE.finditer(window, target // 2)), default=None)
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
    if cursor < end or not out:
        out.append((cursor, end))
    return out


def visible_lines(lines):
    """Yield None for fenced code and mask comments with NULs to preserve offsets.
    A comment must open its line to cross a blank line. After a loose %% (50%%),
    only paired marks on one line can start another percent comment.
    """
    marks = None  # lines with a fence run
    none = {}  # (closing mark, over blank lines) -> no such mark closes a comment before this line

    def step(fence, index):
        """Track the fence run, quote depth, maximum closing indent and list column."""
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
        """Skip marks inside fences and self-contained comments on later lines."""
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
        unclosed = set()
        for match in re.finditer("%%|<!--", line):
            at, mark = match.start(), match[0]
            if at < start or mark in unclosed:
                continue
            while span and span[0] < at:
                if span[0] >= start:
                    start = span[1]
                span = next(spans, None)
            if at < start:
                continue
            closer = "%%" if mark == "%%" else "-->"
            stop = line.find(closer, match.end())
            if stop < 0:
                opens = not line[:at].strip(" \t>\0")
                end = closing(closer, index, opens) if mark != "%%" or opens and not loose else None
                loose = loose or mark == "%%" and not opens
                if end is None:
                    unclosed.add(mark)
                    continue
                comment, stop = (end, closer), len(line)
            else:
                stop += len(closer)
            parts += [line[kept:at], "\0" * (stop - at)]
            start = kept = stop
        yield "".join(parts) + line[kept:]


def split_blocks(text, target=BLOCK_TARGET, overlap=BLOCK_OVERLAP):
    """Verbatim spans with the two nearest headings. Keep offsets into the original BOM and CRLF text."""
    heads, spans = [], []
    start = last = None

    def close():
        nonlocal start
        if start is None:
            return
        head = " > ".join(title for _, title in heads[-2:])
        for low, high in _windows(text, start, last, target, overlap):
            piece = text[low:high]
            stripped = piece.strip()
            if stripped:
                low += len(piece) - len(piece.lstrip())
                spans.append((head, low, low + len(stripped)))
        start = None

    offset = int(text.startswith("\ufeff"))
    lines = text[offset:].splitlines(keepends=True)
    bares = [line.rstrip("\r\n") for line in lines]
    for line, bare, shown in zip(lines, bares, visible_lines(bares)):
        heading = _heading(bare, shown) if shown is not None else None
        if heading or shown is not None and not bare.strip():
            close()
            if heading:
                level, title = heading
                while heads and heads[-1][0] >= level:
                    heads.pop()
                heads.append((level, title[:HEAD_TITLE_CHARS].rstrip()))
        else:
            if start is None:
                start = offset
            last = offset + len(bare)
        offset += len(line)
    close()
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


_NOTE_NAME = re.compile(r"(?:(?:bana|şu|lütfen|peki)\s+)*(\S.*?)(?:\.md)?\s+(?:not(?:u|um)(?:nu|u)?|dosyas[ıi](?:n[ıi])?)((?:\s+\w+)*)", re.I)
_REQUEST_WORDS = frozenset("""
    notu notum notunu notumu
    tamam peki ya olur evet lütfen teşekkürler şimdi sonra yine tekrar bir biraz daha
    de da şu bu için ile ne mi mı mu mü misin mısın musun müsün neler var aynı şekilde
    aç açar açabilir oku okur okuyabilir bul bulur bulabilir getir getirir getirebilir
    bak bakar kontrol et göster gösterir anlat anlatır açıkla açıklar
    anlatabilir açıklayabilir kısaca özetle özetler bilgi ver verir detay detayı
    hakkında konusunda ilgili dosyası dosyasını güncelle düzelt
    geç geçelim devam edelim tarafında ilerle dener dene neydi nedir durumdayız
""".split())
_CASE_SUFFIX = frozenset('i ı u ü yi yı yu yü ni nı nu nü a e ya ye na ne da de ta te nda nde dan den tan ten ndan nden '
                         'ın in un ün nın nin nun nün la le yla yle'.split())


def note_name(query):
    found = _NOTE_NAME.fullmatch(unicodedata.normalize('NFC', query[:200]).strip().rstrip('.?!…'))
    # GETİR and KISACA, GETIR and BIR: every i counts as the same letter.
    asked, known = (set(words.replace('İ', 'i').replace('ı', 'i').lower().split())
                    for words in (found[2] if found else '', ' '.join(_REQUEST_WORDS)))
    return found[1] if found and asked <= known else None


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
        # A sentence-initial capital alone is insufficient.
        if base.isalnum() and any(c.isalpha() for c in base):
            if not (any(c.isupper() or c.isdigit() for c in base[1:]) or
                    (mark and base.istitle())):
                return None
        elif not re.fullmatch(r'\.[\w-]+|[\w.-]+\.(?:md|txt|py|js|ts|json|toml|yaml|yml|ini)', base):
            return None
        name = base
    return name


def _partial(record, passages):
    covered, text = 0, record["text"]
    for _record, _head, start, end, _tokens_ in sorted(passages, key=lambda p: p[2]):
        if text[covered:start].strip():
            return True
        covered = max(covered, end)
    return bool(text[covered:].strip())
