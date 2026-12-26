"""Passage-level retrieval for the per-turn strict path (#83). No model, no new dependency.

Note-level strict scoring collapses a whole note into one token set. The log(10 + vocabulary)
divisor then pushes rich, legitimate notes under STRICT_MIN_WEIGHT even when they contain
every query word, a long note that shares everything can still win, and a winning long
note is delivered as its opening characters rather than the part that matched.

Here the unit of competition is a Markdown block. A block cannot match everything, and the
delivered text is the matching block itself: a verbatim slice of the source plus its
heading path. Admission uses block-frequency idf (the scale FLOOR was calibrated on);
ranking among admitted sources uses source-level frequency, so a term's weight does not
depend on how many blocks its note happens to be split into. Coverage (shared / query
terms) rewards answering most of the question, but its denominator is capped so that a
long, chatty prompt is not ruled out merely for being long.

The index is derived data in the runtime state directory, never in the vault
(beyin_v3_passage_store.py), and a record is re-tokenised only when it changes. A prompt reads
the postings of its own words, which select the passages worth scoring; search() is the only
judge of relevance. A cold index is built in bounded steps: a turn that runs out of
BUILD_SECONDS keeps its progress and falls back to the note-level path, so a large vault can
never time the hook out.
"""
from __future__ import annotations

import bisect
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import time
import unicodedata

from beyin_v3 import (
    HARNESSES, MIN_CONTEXT_TEXT, STOPWORDS, _allowed_statuses, _fold, _json,
    _name_candidates, _name_match_score, _query_compounds, _query_roots, _short_root, _status_allowed,
    _explicit_query_tokens, _pattern, _strict_terms, _tokens, pack_context, pack_widened,
)
import beyin_v3_passage_store as index_store

try:
    from beyin_v3 import _check_deadline, _context_deadline
except ImportError:  # Older cores have no hook deadline.
    _context_deadline = None

    def _check_deadline():
        pass

try:
    from beyin_v3 import _detail_terms, _link_topic, _link_weight, _specific_names
except ImportError:  # Interrupted update with a 3.25.2 core. Only ranking refinements are optional.
    def _detail_terms(terms):
        return frozenset()

    def _specific_names(names, matches, wanted):
        return names

    def _link_topic(query, terms):
        return query, frozenset()

    def _link_weight(shared, link_terms):
        return 1.0

try:
    from beyin_v3 import asks_about_topic, empty_question, strip_query_fillers
except ImportError:  # The same for a core that reads every question word as a topic.
    def asks_about_topic(query):
        return False

    empty_question = asks_about_topic

try:
    from beyin_v3 import _question_roots as _case_roots
except ImportError:  # The same for a core without the second stems of sitesini and adresi.
    def _case_roots(query):
        return {}

try:
    from beyin_v3 import _folded_counts
except ImportError:  # The same for a core that only counts words it folded itself.
    _folded_counts = _tokens

try:
    from beyin_v3 import blank_person_form
except ImportError:  # The same for a core that searches the blank form.
    def blank_person_form(record):
        return False

try:
    from beyin_v3 import drop_name_endings
except ImportError:  # The same for a core that reads the ending of Mustafa'nın as a word.
    def drop_name_endings(folded):
        return folded


# #83 chose 0.15 on one 263-note Turkish vault without a coverage cap. With the cap, on a
# second 1,285-note vault 0.20 is the lowest floor that keeps everyday and agent-command
# noise at or below the note-level path (0.15 exceeds it on both); docs/v3/PREFERENCES.md
# has the numbers. Measure yours with scripts/evaluate_v3_passages.py and set
# strict_floor in the runtime retrieval.json.
FLOOR = 0.20
MIN_SHARED = 2  # Multiword queries; one-word queries require one match at the same floor.
COVERAGE_CAP = 4
BLOCK_TARGET = 900
BLOCK_OVERLAP = 200
# V3's default strict exclusions. receipts/ remains excluded even with strict_keep.
DEFAULT_EXCLUDE = ("daily/", "receipts/")
CONFIG_NAME = "retrieval.json"
# The JSON cache of 3.34.0 and earlier. The index is built from the notes: this file is only deleted.
CACHE_NAME = "passages.json"
# 2: each passage also stores its head-only tokens; 3: a ```code``` line opens no fence; 4: a comment holds
# no heading and a fence may stand in a list item or a callout
CACHE_VERSION = 4
MAX_EXCLUDES = 64
# Tokenising budget per call for records the cache does not know yet, counted from when
# those records are known. At least one record is always processed, so progress is guaranteed on any machine.
BUILD_SECONDS = 1.0
SEARCH_SECONDS = 1.0  # of a hook's time that saving the index leaves to the search
# Tokenising per saved step of warm() (beyin.py sync --passages), which has no hook budget: a
# stopped warm-up keeps all but its last step, and a large cache is not rewritten every second.
WARM_STEP_SECONDS = 5.0
WARM_SPARE_STEPS = 5  # of warm(): steps that may bring nothing
# The deadline is checked between records, so one record's work is bounded on its own: its
# metadata and heading-path tokens are copied into every passage, and a note with a huge title,
# facts or headings, tens of thousands of tiny paragraphs or megabytes of text must neither hold
# a turn past the hook budget nor yield an entry too large for the cache (then every turn would
# rebuild it). Ordinary prose, logs and FAQs stay below every limit and are indexed as before.
META_CHARS = 16384  # title and facts text tokenised for a record's metadata
META_TOKENS = 256  # metadata tokens per record; source and title come first
META_TOKEN_CHARS = 2048  # total characters of those tokens; a longer token is left out
HEAD_TITLE_CHARS = 160  # characters kept of each heading title in a block's heading path
PASSAGE_TEXT_CHARS = 1_000_000  # leading text of a record that is split into passages
MAX_PASSAGES = 1024  # passages per record; above it adjacent short blocks are merged
# Bytes that the heading path, the heading and metadata tokens and the list itself add to every
# passage of one record in the cache, summed over its passages: at most COPY_BYTES plus COPY_FACTOR
# times the UTF-8 size of the indexed text. Above it adjacent short blocks are merged too. The
# allowance grows with the note rather than being a flat amount per note, so many small notes
# cannot fill the cache with copies of their titles and headings. Copies are measured as stored
# (JSON-escaped, UTF-8): a control character in a heading is six
# bytes there and an emoji four.
COPY_BYTES = 2048
COPY_FACTOR = 8
PASSAGE_OVERHEAD = 32  # list brackets, quotes and offsets of one passage in the cache


# A prompt that is only an acknowledgement or a continuation ("evet", "tamam, devam", "Yes, done") names no topic, yet
# almost any note shares one of those words. When every strict term left after the usual filtering is one of
# them, nothing is injected. A single other word (a topic, an identifier, "durum") keeps the prompt alive.
# Compared as stems; commands that name an object or a tool (kur, sil, commitle, pushla) are not in the list.
ACK_WORDS = _tokens("evet hayır tamam peki olur devam bitti onayla onaylıyorum hepsi hepsini yap "
                    "teşekkürler sağol ok okay yes done go continue")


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
_FILE_NUMBER = re.compile(r"(?<![a-z0-9/])(?:((?:19|20)[0-9]{2})/([1-9][0-9]{1,9})"
                          r"|[a-z]{1,10}\.(?!(?:19|20)[0-9]{2}/)[0-9]{1,10}/[0-9]{1,10})(?![a-z0-9/])")


_SYMBOL = re.compile(r"(?<![a-z0-9])[a-z](?:\+\+|#)(?![a-z0-9])")  # C++, C#


def _identifier_tokens(text):
    """File numbers and hyphenated identifiers, the latter also in their catenated spelling.

    Folded like the words: unfolded, ÇÖZÜM-10 and SÜRÜM-10 are both cut to m-10 and APİ-42 is no identifier.
    """
    return _folded_identifiers(_fold(text))


def _folded_identifiers(text):
    out = set(_SYMBOL.findall(text))
    if "/" in text:
        for match in _FILE_NUMBER.finditer(text):
            # Keep months (2026/12) and school years (2026/2027) as ordinary date words.
            if not match[2] or int(match[2]) > 12 and int(match[2]) != int(match[1]) + 1:
                out.add(match[0])
    for match in _IDENTIFIER.finditer(text.replace("\u2010", "-")):
        out.add(match.group())
        out.add(match.group().replace("-", ""))
    return out


def _passage_tokens(text):
    """_tokens(text) | _identifier_tokens(text) from one fold, the slowest step of a first build."""
    text = _fold(text)
    return _folded_identifiers(text).union(_folded_counts(text))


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


def _dotted_match_score(passage, patterns, meta_cache):
    """Ranking bonus (+2.0 exact, +1.0 sub-part) on already-admitted passages only."""
    record, head, start, end, _ = passage
    meta = meta_cache.get(record["id"])
    if meta is None:
        aliases = record.get("aliases")
        aka = " ".join(a[:160] for a in aliases[:32] if isinstance(a, str)) if isinstance(aliases, list) else ""
        source = str(record.get("source", ""))[:META_CHARS]
        title = str(record.get("title", ""))[:META_CHARS]
        # Bound metadata work to one scan per source even when many passages qualify.
        fields = _dotted_text(f"{source}\n{title}\n{aka}")
        meta = meta_cache[record["id"]] = tuple(_dotted_hit(fields, *pair) for pair in patterns)
    hay = _dotted_text(f"{head}\n{record['text'][start:end]}")
    return sum(max(score, _dotted_hit(hay, *pair)) for score, pair in zip(meta, patterns))


def dotted_record_scores(query, ranked):
    """The same signal for admitted explicit matches, with bounded text work per source."""
    patterns = _compile_dotted_patterns(_query_dotted_names(query))
    if not patterns:
        return {}
    return {record["id"]: _dotted_match_score((record, "", 0, META_CHARS, ""), patterns, {})
            for _, record in ranked}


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


def _query_terms(query, ignored, loose=False):
    """(terms, compounds) of a question: _query_compounds plus the question's identifiers.

    loose: somebody asked for a search, so a single letter, a short number and a particle count as well."""
    query = _clean_query_urls(query)
    if empty_question(query):
        return set(), {}
    if loose:
        terms = _explicit_query_tokens(strip_query_fillers(query)) - ignored
        terms, compounds = _query_compounds(query, terms or _explicit_query_tokens(query) - ignored, prefer_topic=True)
    else:
        topic = _particle_stripped_tokens(strip_query_fillers(query) if asks_about_topic(query) else query)
        terms, compounds = _query_compounds(query, _strict_terms(topic - ignored))
    owner = {value: key for key, value in compounds.items()}
    for identifier in sorted(_identifier_tokens(query)):
        if "/" in identifier:
            terms.difference_update(identifier.split("/"))  # the year alone points to unrelated files
            terms.add(identifier)
            continue
        if "-" not in identifier:
            continue
        terms.add(identifier)
        joined = identifier.replace("-", "")
        if joined in terms:
            continue
        # _query_compounds already attaches joined (e.g. adr0007) to a component part (adr, 100);
        # rebind it to the identifier so search() matches it even when the part also appears alone.
        previous = owner.get(joined)
        if previous is not None and not _IDENTIFIER.fullmatch(previous):
            del compounds[previous]
            owner.pop(joined, None)
        if joined not in owner:
            compounds[identifier] = joined
            owner[joined] = identifier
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

    return {stem: (second, spelled(root)) for stem, (second, root) in _case_roots(query).items()
            if stem in terms and second not in terms and second not in ignored}


def _query_cases(query, terms, ignored):
    """second_stems with a test of a passage and the fields its words come from."""
    def reads(test):
        def passage_test(passage):
            record, head, start, end, _tokens_ = passage
            aliases, facts = record.get("aliases"), record.get("facts")
            return test("\n".join((
                str(record.get("source", ""))[:META_CHARS], str(record.get("title", ""))[:META_CHARS],
                _json(aliases)[:META_CHARS] if aliases else "", _json(facts)[:META_CHARS] if facts else "",
                head, record["text"][start:end])))
        return passage_test
    return {stem: (second, reads(test)) for stem, (second, test) in second_stems(query, terms, ignored).items()}


def topicless(query, project=None):
    """Can the strict passage gate already abstain before any source reads?"""
    terms, _ = _query_terms(query, STOPWORDS | _tokens(project or ""))
    return terms <= ACK_WORDS


# Long pasted text (a hand-off, a report, a brief) names every common word of the vault, so some passage always shares MIN_SHARED
# terms with it and a whole prompt's worth of unrelated notes is injected. A prompt above LONG_CHARS characters or LONG_TERMS strict
# terms is reduced before matching: terms that more than LONG_SHARE of the sources contain are dropped (they say nothing), only the
# LONG_KEEP terms with the highest idf are kept (terms no note contains cannot match and are dropped too), and a passage must share
# LONG_MIN_SHARED of them. Typed prompts stay far below both limits and are unchanged.
LONG_CHARS = 1500
LONG_TERMS = 120
LONG_SHARE = 0.25
LONG_KEEP = 12
LONG_MIN_SHARED = 4


def _long_prompt_terms(index, terms, compounds):
    """(terms, compounds) of a long prompt reduced to its rarest terms that still occur in the vault."""
    total = max(1, index.sources)
    max_sources = max(1, int(LONG_SHARE * total))
    frequency = {}
    for term in terms:
        count = index.source_df.get(term, 0)
        # The joined spelling may be indexed even when the hyphenated spelling is absent.
        if not count and term in compounds and _IDENTIFIER.fullmatch(term):
            count = index.source_df.get(compounds[term], 0)
        if 0 < count <= max_sources:
            frequency[term] = count
    usable = sorted(frequency, key=lambda term: (frequency[term], -len(term), term))
    kept = set(usable[:LONG_KEEP])
    # A rare exact spelling can have a joined spelling that is too common for a long paste.
    return kept, {
        term: joined for term, joined in compounds.items()
        if term in kept and (not _IDENTIFIER.fullmatch(term) or index.source_df.get(joined, 0) <= max_sources)
    }


class IndexPending(RuntimeError):
    """The index is still being built; the caller falls back to the note-level path."""

    def __init__(self, message, cached=0, saved=True):
        super().__init__(message)
        self.cached = cached  # records whose passages this build found in the cache
        self.saved = saved  # what index_store.save answered for this step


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
        extra = tuple(item.replace("\\", "/") for item in exclude)
        result["exclude"] = DEFAULT_EXCLUDE + tuple(item for item in extra if item not in DEFAULT_EXCLUDE)
    keep = value.get("strict_keep")
    if (isinstance(keep, list) and 0 < len(keep) <= MAX_EXCLUDES and
            all(isinstance(item, str) and 0 < len(item.strip()) and len(item) <= 256 for item in keep)):
        result["strict_keep"] = tuple(item.replace("\\", "/") for item in keep)
    return result


def unscoped_settings(state_dir):
    """Opt-in rules of unscoped explicit `context` lookups (MemoryStore._unscoped_rules).

    unscoped_min_shared is 1 or 2 and unscoped_dominant_weight is 0 < w <= 1; the defaults
    1 and 1.0 leave that path unchanged, and so does an invalid file or value. Same file as
    settings(); versions that do not know these keys ignore them.
    """
    result = {"min_shared": 1, "dominant_weight": 1.0}
    value = _config(state_dir)
    shared = value.get("unscoped_min_shared")
    if type(shared) is int and shared in (1, 2):
        result["min_shared"] = shared
    weight = value.get("unscoped_dominant_weight")
    if type(weight) in (int, float) and 0.0 < weight <= 1.0:
        result["dominant_weight"] = float(weight)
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


def _meta(record):
    aliases = record.get("aliases", [])
    aliases = aliases if isinstance(aliases, list) else []
    alias_text = " ".join(a[:160] for a in aliases[:32] if isinstance(a, str))
    facts = record.get("facts") or {}
    name = record["source"] + " " + str(record.get("title", ""))[:META_CHARS]
    facts_text = _json(facts)[:META_CHARS] if facts else ""
    tokens = _passage_tokens(name + " " + alias_text + (" " + facts_text if facts else ""))
    if len(tokens) <= META_TOKENS and sum(map(len, tokens)) + len(tokens) <= META_TOKEN_CHARS:
        return tokens
    # Over a cap: the source and title part first, then aliases, then facts. Within a part the
    # order is alphabetical, not the order of the words in the text.
    kept, size = set(), 0
    for part in (name, alias_text, facts_text):
        for token in sorted(_passage_tokens(part) & tokens):
            if len(kept) >= META_TOKENS:
                return kept
            if token not in kept and size + len(token) + 1 <= META_TOKEN_CHARS:
                kept.add(token)
                size += len(token) + 1
    return kept


def _merge(spans, limit):
    """Adjacent spans joined, in note order, while a joined span stays within `limit` characters.

    Merging is by length, not by count: short blocks are grouped and a long paragraph stays its
    own passage, so the paragraph that matches is still the one delivered.
    """
    merged = []
    for head, start, end in spans:
        if merged and max(end, merged[-1][2]) - merged[-1][1] <= limit:
            merged[-1] = (merged[-1][0], merged[-1][1], max(end, merged[-1][2]))
        else:
            merged.append((head, start, end))
    return merged


def _key(record):
    digest = hashlib.sha256()
    digest.update(_json({k: record.get(k) for k in ("id", "revision", "source", "source_sha256",
                                                     "title", "aliases", "facts")}).encode())
    digest.update(record["text"].encode("utf-8", "surrogatepass"))
    return digest.hexdigest()


def _stored(value):
    """Bytes of a string as the cache stores it: JSON-escaped, then UTF-8."""
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8", "surrogatepass"))


def _passages(record):
    """[head, start, end, tokens, head-only tokens] per passage.

    The head-only tokens come from the title, heading and tags but not from the passage body,
    so search can tell a body match from a match every passage of the note shares.
    """
    meta = _meta(record)
    text = record["text"][:PASSAGE_TEXT_CHARS]
    spans = split_blocks(text)
    # Too many passages: merge short neighbours with a limit that starts at one block's size and
    # doubles. Merging is by length, so a long paragraph stays its own passage.
    limit = BLOCK_TARGET + BLOCK_OVERLAP
    while len(spans) > MAX_PASSAGES:
        spans, limit = _merge(spans, limit), 2 * limit
    # Every passage carries its heading path and the tokens of that heading and of the metadata,
    # once in its tokens and at most once more in its head-only tokens. Each distinct heading is
    # tokenised once (at most MAX_PASSAGES of them, each path at most two capped titles) and its
    # copy is measured, not estimated. When the copies exceed the allowance for the note's size,
    # short neighbours are merged, starting small, so a note is merged only as far as it must be.
    heads = {}
    for head, _start, _end in spans:
        if head not in heads:
            heads[head] = _passage_tokens(head) | meta
    copy = {head: PASSAGE_OVERHEAD + _stored(head) + 2 * _stored(" ".join(tokens))
            for head, tokens in heads.items()}
    budget = COPY_BYTES + COPY_FACTOR * len(text.encode("utf-8", "surrogatepass"))
    limit = 64
    while len(spans) > 1 and sum(copy[head] for head, _s, _e in spans) > budget:
        spans, limit = _merge(spans, limit), 2 * limit
    out = []
    for head, start, end in spans:
        body = _passage_tokens(text[start:end])
        heading = heads[head]
        out.append([head, start, end, " ".join(sorted(heading | body)),
                    " ".join(sorted(heading - body))])
    meta = " ".join(sorted(meta))
    return out or [["", 0, 0, meta, meta]]  # a title/facts-only record stays findable


# Derived tokens depend on the stemmer, not only on the record: a release that changes
# _tokens must rebuild the cache instead of mixing old and new stems. The probe needs a
# word every new rule changes; the #430 verb and vowel-loss rules left the 3.11 probe alone,
# and the later active verb, devir and hyphenated name rules left the 3.12 probe alone.
# No earlier probe word has the Azerbaijani ə, so its folding needs məktəb. An identifier with a
# Turkish letter needs GÖREV-42, one after a date 2026-12-01-ADR-42.
# The rules for -ki and what follows it need kutudakini. Capitals that are no letters need 𝐏𝐋𝐀𝐍.
# The future after a vowel needs başlayacak, the aorist of -etmek kaydeder, an archive number K.12/34.
_PROBE = ("Kütüphanesindeki notlarımızı güncellediler, kutudakini; running tests quickly İstanbul ŞEHİR 2026 kurulmalı metni claude"
          " çalışıyor devri claude-mem məktəb GÖREV-42 2026-12-01-ADR-42 𝐏𝐋𝐀𝐍 2026/89 başlayacak kaydeder K.12/34")
_PARAMS = [BLOCK_TARGET, BLOCK_OVERLAP, hashlib.sha256(" ".join(sorted(_passage_tokens(_PROBE + " D-68"))).encode()).hexdigest()[:16]]


def cache_current(state_dir):
    """Whether prompts have an index in this version's format. Whether it still covers every note is
    build's question."""
    return index_store.current(state_dir, _FORMAT)


def _lock_wait(deadline):
    """Seconds to wait for a lock on the index: no longer than the hook has left."""
    return index_store.WAIT if deadline is None else max(0.0, min(index_store.WAIT, deadline - time.monotonic()))


def indexed_characters(state_dir, deadline=None):
    """How much the indexed notes hold (Snapshot.characters); 0 without an index."""
    snapshot, _status = index_store.read(state_dir, _FORMAT, read_only=True, wait=_lock_wait(deadline))
    return snapshot.characters() if snapshot else 0


def _forget_old_cache(state_dir):
    """It holds words of notes, deleted ones among them, and nothing would ever clean it again."""
    path = Path(state_dir) / CACHE_NAME
    try:
        if path.is_file() and not path.is_symlink():
            path.unlink()
    except OSError:
        pass  # open in another process on Windows: the next turn tries again


# Python's Unicode tables decide where a word ends too: a newer Python splits some words in another way.
# Case-marked -ma/-me verbal nouns before the negative jussive rule need sözleşmesini in the format key.
_VERBAL_NOUN_PROBE = hashlib.sha256(" ".join(sorted(_passage_tokens("sözleşmesini"))).encode()).hexdigest()[:16]
_FORMAT = json.dumps([index_store.VERSION, sys.byteorder, CACHE_VERSION, _PARAMS, unicodedata.unidata_version,
                      _VERBAL_NOUN_PROBE], separators=(",", ":"))


class Index:
    """The pool's passages: those of stored records behind their postings, the others in memory.

    A passage is (record, head, start, end, " token token ... "): tokens stay one padded string,
    so matching a query is a few substring probes instead of a set per passage. A stored passage
    carries only the words this index was built for, padded with spaces to its real token count.
    """

    def __init__(self, records, entries, words=None, snapshot=None, stored=None):
        self.records = records  # the pool; its order breaks ties
        self.sources = len(records)
        self.words = words  # None: every word of the passages in memory
        self.passages, self.head_only, self._places = [], [], []  # in memory, in pool order
        self.block_df, self.source_df = {}, {}  # of `words`
        self._snapshot, self._stored = snapshot, stored or {}  # stored: {document: position in the pool}
        self._postings, self._tokens, self._sizes, self._spans, self._made = {}, {}, {}, {}, {}
        for position, entry in entries.items():
            _check_deadline()
            seen = set()
            for block, (head, start, end, tokens, head_only) in enumerate(entry):
                self.passages.append((records[position], head, start, end, " " + tokens + " "))
                self.head_only.append(" " + head_only + " ")
                self._places.append((position, block))
                split = tokens.split()
                found = split if words is None else words.intersection(split)
                seen.update(found)
                for word in found:
                    self.block_df[word] = self.block_df.get(word, 0) + 1
            for word in seen:
                self.source_df[word] = self.source_df.get(word, 0) + 1
        self.total = len(self.passages)
        if self._stored:
            self._count_stored()

    def _count_stored(self):
        self.total += sum(map(self._snapshot.passage_count, self._stored))
        whole = len(self._stored) == len(self._snapshot.docs)
        for word in self.words or ():
            entry = self._snapshot.postings.get(word)
            if entry is None:
                continue
            _check_deadline()
            body, head, sources = entry
            if not whole:  # another audience's or project's records, or notes that just changed
                body, head = ([n for n in part if n >> index_store.BLOCK_BITS in self._stored] for part in (body, head))
                sources = len({n >> index_store.BLOCK_BITS for part in (body, head) for n in part})
                if not sources:
                    continue
            self._postings[word] = body, head
            self.block_df[word] = self.block_df.get(word, 0) + len(body) + len(head)
            self.source_df[word] = self.source_df.get(word, 0) + sources

    def _tokens_of(self, numbers):
        """{number: padded tokens} of stored passages, from the words this index was read for."""
        fresh = numbers - self._tokens.keys()
        held = {number: [] for number in fresh}
        for word, parts in self._postings.items() if fresh else ():
            for part in parts:
                for number in fresh.intersection(part):
                    held[number].append(word)
        for number, words in held.items():
            doc = number >> index_store.BLOCK_BITS
            sizes = self._sizes.get(doc)
            if sizes is None:
                sizes = self._sizes[doc] = self._snapshot.sizes(doc)
            self._tokens[number] = (" " + " ".join(words)
                                    + " " * (sizes[number & index_store.BLOCK_MASK] - len(words) + 1))
        return {number: self._tokens[number] for number in numbers}

    def _ordered(self, stored, memory):
        """Pairs of stored and in-memory passages in pool order. stored: {number: tokens}."""
        if not stored:
            return [(~at, self.passages[at][4]) for at in memory]
        bits, mask = index_store.BLOCK_BITS, index_store.BLOCK_MASK
        rows = [(self._stored[number >> bits], number & mask, number, tokens) for number, tokens in stored.items()]
        rows += [(*self._places[at], ~at, self.passages[at][4]) for at in memory]
        rows.sort()
        return [row[2:] for row in rows]

    def candidates(self, words, minimum, exempt):
        """(reference, tokens) of every passage that can share `minimum` of `words`, or one of
        `exempt`, in pool order.

        A superset for search() to judge: it repeats the exact test on each passage. A word
        listed twice counts twice.
        """
        if not set(words) <= (self.words if self.words is not None else set() if self._stored else set(words)):
            raise LookupError("the passage index was not read for these words")
        counts = Counter()
        for word in words:
            for part in self._postings.get(word, ()):
                counts.update(part)
        numbers = {number for number, count in counts.items() if count >= minimum}
        for word in exempt:
            for part in self._postings.get(word, ()):
                numbers.update(part)
        return self._ordered(self._tokens_of(numbers), range(len(self.passages)))

    def bodies(self, idf):
        """Record ids by BM25 of the words in `idf` over whole notes, without title and headings. Blocks are counted, not words."""
        from beyin_v3 import MemoryStore
        k1, b = MemoryStore.BM25_K1, MemoryStore.BM25_B
        scores, average = Counter(), sum(len(record["text"]) for record in self.records) / self.sources
        for word, weight in idf.items():
            _check_deadline()
            held = Counter(self._stored[number >> index_store.BLOCK_BITS] for number in self._postings.get(word, ((),))[0])
            held.update(place[0] for place, passage, head_only in zip(self._places, self.passages, self.head_only)
                        if f" {word} " in passage[4] and f" {word} " not in head_only)
            for position, count in held.items():
                scores[position] += weight * count / (count + k1 * (1 - b + b * len(self.records[position]["text"]) / average))
        return [self.records[position]["id"] for position, _score in scores.most_common()]

    def passage(self, reference):
        """The passage behind a reference; the same object on every call."""
        if reference < 0:
            return self.passages[~reference]
        made = self._made.get(reference)
        if made is None:
            doc = reference >> index_store.BLOCK_BITS
            spans = self._spans.get(doc)
            if spans is None:
                spans = self._spans[doc] = self._snapshot.spans(doc)
            made = self._made[reference] = (self.records[self._stored[doc]], *spans[reference & index_store.BLOCK_MASK],
                                            self._tokens[reference])
        return made

    def siblings(self, ids):
        """(passage, head-only tokens) of the records in ids; stored ones only where a word of the prompt is."""
        docs = {doc for doc, position in self._stored.items() if self.records[position]["id"] in ids}
        bits = index_store.BLOCK_BITS
        stored = {}
        for word, (body, head) in self._postings.items():
            for number in body:
                if number >> bits in docs:
                    stored.setdefault(number, [])
            for number in head:
                if number >> bits in docs:
                    stored.setdefault(number, []).append(word)
        memory = [at for at, passage in enumerate(self.passages) if passage[0]["id"] in ids]
        return [(self.passage(reference), self.head_only[~reference] if reference < 0 else
                 " " + " ".join(stored[reference]) + " ")
                for reference, _tokens_ in self._ordered(self._tokens_of(set(stored)), memory)]


def _lookups(terms, compounds=None):
    """Every word search() may look up for these query terms: itself, its short root, its joined name."""
    words = set(terms)
    words.update(root for root in map(_short_root, terms) if root)
    words.update((compounds or {}).values())
    return words


def _query_lookups(query, terms, compounds, ignored, project=None):
    """_lookups of a prompt: for its own search, the second attempt with the one name in it
    (_named_request) and the project's own notes (_project_request)."""
    words = _lookups(terms, compounds)
    words.update(second for second, _root in _case_roots(query).values())  # _query_cases
    for other in ((_requested_name(query) or "").removesuffix(".md"), _without_case_endings(query) if project else ""):
        if other:
            words |= _lookups(*_query_terms(other, ignored))
    return words


def build(state_dir, pool, write=True, seconds=None, words=None, payloads=None, whole=False, records=None,
          store=None):
    """Index for `pool`; raises IndexPending when tokenising new records takes more than `seconds`.

    words: what the index will be asked for (_lookups); None builds for warming only, and checks every row.
    payloads: {id(record): digest of its database row}, which recognises an unchanged record
    without hashing its text again. whole: `pool` is every record a prompt may see, so all other documents
    are dropped at once. Otherwise only those that none of `records`, every record of the vault, stands
    behind any more: of a deleted, hidden or changed note. Without `records` nothing is known about them.
    store: where the records were read. A document whose note was deleted or edited there since is not stored:
    the process that took the old one out would not come back for it.
    """
    if write:
        _forget_old_cache(state_dir)
    limit = _context_deadline.get() if _context_deadline is not None else None
    seen = index_store.mark(state_dir)
    snapshot, status = index_store.read(state_dir, _FORMAT, words or (), read_only=not write, wait=_lock_wait(limit),
                                        every=words is None)
    by_key, by_payload = (snapshot.by_key, snapshot.by_payload) if snapshot else ({}, {})
    payloads = payloads or {}
    stored, renewed, missing = {}, {}, []
    for position, record in enumerate(pool):
        _check_deadline()
        payload = payloads.get(id(record), b"")
        doc = by_payload.get(payload) if payload else None
        if doc is None:
            key = bytes.fromhex(_key(record))
            doc = by_key.get(key)
            if doc is None:
                missing.append((position, key, payload))
                continue
            if payload:
                renewed[doc] = key, payload
        stored[doc] = position
    added = {}
    # Counted from here: reading must not use up the time that promises progress.
    deadline = None if seconds is None else time.monotonic() + seconds
    for position, *_rest in missing:
        _check_deadline()
        if added and deadline is not None and time.monotonic() > deadline:
            break
        added[position] = _passages(pool[position])
    complete = len(added) == len(missing)
    saved = None if status == "busy" else True
    gone = {}
    if snapshot:
        others = {doc: row for doc, row in snapshot.docs.items() if doc not in stored}
        if whole:
            gone = {doc: key for doc, (key, _payload, _spans) in others.items()}
        elif records is not None and others:
            # A prompt of one project or audience leaves the notes of the others in the index: thrown out, the next
            # ordinary prompt would have to tokenise the vault again. It takes out what no record stands for. A row
            # that is written anew has another digest, and a document can lack one: then the key decides.
            rows = {payloads.get(id(record)) for record in records}
            unsure = {doc: key for doc, (key, payload, _spans) in others.items() if not payload or payload not in rows}
            if unsure:
                held = {bytes.fromhex(_key(record)): payloads.get(id(record), b"") for record in records
                        if payloads.get(id(record), b"") not in by_payload}
                gone = {doc: key for doc, key in unsure.items() if key not in held}
                renewed.update({doc: (key, held[key]) for doc, key in unsure.items() if held.get(key)})
    wrote = bool(write and (added or gone or renewed or status in ("damaged", "foreign")))
    if wrote:
        _check_deadline()
        new = [(key, payload, added[position]) for position, key, payload in missing if position in added]
        ids = {key: pool[position]["id"] for position, key, _payload in missing if position in added}
        saved = index_store.save(state_dir, _FORMAT, status, new, renewed, gone,
                                 None if limit is None else limit - SEARCH_SECONDS, seen,
                                 store and (lambda rows: _standing(store, rows, ids)))
    if not complete:
        raise IndexPending(f"passage index pending: {len(stored) + len(added)}/{len(pool)} records",
                           saved=saved, cached=len(stored))
    index = Index(pool, added, words, snapshot, stored)
    index.saved, index.wrote, index.cached, index.seen = saved, wrote, len(stored), seen
    return index


def _standing(store, rows, ids):
    """Those of `rows`, [(key, payload, passages)], whose record is in the database as it was read. ids: {key: its id}."""
    kept = []
    with store._connect() as db:
        for key, payload, entry in rows:
            row = db.execute("SELECT payload FROM records WHERE id=?", (ids[key],)).fetchone()
            if row and (hashlib.sha256(row[0].encode("utf-8")).digest() == payload if payload
                        else bytes.fromhex(_key(json.loads(row[0]))) == key):
                kept.append((key, payload, entry))
    return kept


def warm(store):
    """Finish the search index, without a hook's budget."""
    from beyin_v3_search import fill
    started, left = time.monotonic(), fill(store)
    return {"status": "complete" if left == 0 else "pending", "seconds": round(time.monotonic() - started, 2)}


def old_warm(store):
    """Bring the passage index up to date for the per-turn pool, without a hook budget.

    For the hook's background worker, whose prompts cannot finish a large pool within their own
    budget, and for a vault whose client hooks are replaced: nobody runs the lifecycle hook there
    and the standalone prompt job only reads the index. The pool is the one a turn without a
    project ranks (internal audience, default statuses). Each step saves the passages it tokenised,
    as a stopped hook build does. "complete" is said about an index that was read in full, holds this pool and
    nothing else, and that no other process was changing: a save that began before a note was deleted may
    still be on its way. A step that brings no more of the pool into the index than an earlier one (other
    processes write, or a Python with another format) is repeated a few times with a new look at the notes;
    an index that cannot be written ends the run. "pending" is then the honest answer.
    """
    started = time.monotonic()
    config = settings(store.state_dir)
    records, best, spare, complete = None, -1, WARM_SPARE_STEPS, False
    while spare and not complete:
        if records is None:
            # Nothing is delivered here, so an unread file is enough: its saved signature vouches for it, as in a
            # prompt's first pass. Reading every note was a third of the daily run in a vault of 8,000.
            records, unchanged = store._signed_records()
            eligible, _stale = store._eligible("internal", None, records=records, unchanged=unchanged)
            candidates = pool(store, eligible, None, config["exclude"], superseded=store._superseded_ids(records),
                              strict_keep=config.get("strict_keep", ()))
        try:
            index = build(store.state_dir, candidates, seconds=WARM_STEP_SECONDS,
                          payloads=getattr(unchanged, "payloads", None), whole=True, store=store)
            saved, cached = index.saved, index.cached
            complete = bool(saved and not index.wrote and index_store.settled(store.state_dir, index.seen))
        except IndexPending as pending:
            saved, cached = pending.saved, pending.cached
        if saved is False:
            break
        if cached <= best:
            spare, records = spare - 1, None
        best = max(best, cached)
    return {"status": "complete" if complete else "pending", "records": len(candidates),
            "seconds": round(time.monotonic() - started, 2)}


def _weight(shared, idf, total, size):
    return sum(idf[token] for token in shared) / (math.log((total + 1) / 2) + 1) / math.log(10 + size)


def search(index, terms, limit=5, floor=FLOOR, min_shared=MIN_SHARED, ignored=STOPWORDS,
           rank_adjustments=None, with_runner_up=False, compounds=None, dotted_names=(), due_ids=frozenset(),
           link_terms=frozenset(), passage_filter=None, cases=None):
    """Best admitted passage per source, ranked. Returns [(rank weight, passage), ...].

    ignored: stems a query root may not become (the caller's stopwords and project words).
    with_runner_up: [(rank weight, passage, second passage or None), ...] instead.
    compounds: {term: joined stem} from _query_compounds, used like a root.
    cases: {term: (second stem, test)} from _query_cases; the test runs only where it can admit a passage.
    dotted_names: normalized dotted host/file identifiers from the raw query, ranking-only.
    due_ids: overdue tasks break relevance ties before recency, never change the score.
    passage_filter: narrow the search without changing corpus frequencies or the floor.
    """
    terms = _strict_terms(terms)
    if not terms:
        return []
    needs_long_minimum = min_shared >= LONG_MIN_SHARED
    # For a one-word query two shared terms are impossible; keep the calibrated weight floor.
    min_shared = min(min_shared, len(terms))
    passages_total = max(1, index.total)
    sources_total = max(1, index.sources)
    wanted = min(len(terms), COVERAGE_CAP)
    probes = [(term, " " + term + " ") for term in sorted(terms)]
    # Not m.344/1: another note may spell the article its own way.
    file_numbers = {term for term in terms if "/" in term and term[0].isdigit()}
    exact = {term for term in terms if "/" in term or _IDENTIFIER.fullmatch(term)}
    named = exact | {term.replace("-", "") for term in exact}
    # In a long paste a joined spelling counts toward the minimum like any other rare term.
    minimum_exempt = exact if needs_long_minimum else named
    # A term may also match a shorter root; shared then holds the root, so its own idf weighs it.
    root_of = _query_roots(terms, lambda token: index.source_df.get(token, 0), ignored)
    roots = [(" " + term + " ", root, " " + root + " ") for term, root in sorted(root_of.items())]
    # A hyphenated name's joined stem stands in for its part like a root, never beside one.
    joined = [(" " + term + " ", " " + root_of.get(term, term) + " ", stem, " " + stem + " ")
              for term, stem in sorted((compounds or {}).items()) if term in terms]
    # The second stem of sitesini, for a passage that has neither the word nor another spelling of it.
    cased = [([" " + other + " " for other in (term, root_of.get(term), (compounds or {}).get(term)) if other],
              second, " " + second + " ", test) for term, (second, test) in sorted((cases or {}).items())
             if term in terms and (term != second + "n"  # a genitive (_GENITIVE_ON_FOUR)
                                   or index.source_df.get(second, 0) > index.source_df.get(term, 0))]
    dotted_patterns = _compile_dotted_patterns(dotted_names) if dotted_names else ()
    name_terms = terms - link_terms if link_terms else terms
    details = _detail_terms(name_terms)
    # Use the actual matched spelling for idf, but give coverage credit
    # to its original query term exactly once (#430).
    owner = {root: term for term, root in root_of.items()}
    owner.update({stem: term for term, stem in (compounds or {}).items() if term in terms and stem not in terms})
    owner.update({second: term for term, (second, _test) in (cases or {}).items() if term in terms})
    best, matches, dotted_meta = {}, {}, {}
    looked_up = [row[0] for row in probes] + [row[1] for row in roots + cased] + [row[2] for row in joined]
    block_idf, source_idf = ({word: math.log((total + 1) / (frequency.get(word, 0) + 1)) + 1 for word in looked_up}
                             for frequency, total in ((index.block_df, passages_total), (index.source_df, sources_total)))
    for reference, tokens in index.candidates(looked_up, min_shared, minimum_exempt):
        _check_deadline()
        if passage_filter is not None and not passage_filter(index.passage(reference)):
            continue
        shared = sorted(terms.intersection(tokens.split()))
        if file_numbers and file_numbers.isdisjoint(shared):
            continue  # A different file can match the rest of the question verbatim.
        shared += [root for term_probe, root, probe in roots if term_probe not in tokens and probe in tokens]
        if joined:
            shared += [stem for term_probe, root_probe, stem, probe in joined
                       if term_probe not in tokens and root_probe not in tokens and probe in tokens]
        if cased:
            late = [(second, test) for others, second, probe, test in cased
                    if probe in tokens and not any(other in tokens for other in others)]
            if late and len(shared) + len(late) >= min_shared:
                shared += [second for second, test in late if test(index.passage(reference))]
        if len(shared) < min_shared and not minimum_exempt.intersection(shared):
            continue
        size = tokens.count(" ") - 1
        coverage = min(1.0, len(shared) / wanted)
        if named.intersection(shared):
            coverage = 1.0  # the identifier names the thing; the other words of the prompt do not dilute it
        # A weight is never negative, so a floor at or below zero admits without computing it.
        if floor > 0 and not named.intersection(shared) and _weight(shared, block_idf, passages_total, size) * coverage < floor:
            continue
        rank = _weight(shared, source_idf, sources_total, size) * coverage
        if link_terms:
            rank *= _link_weight(shared, link_terms)
        passage = index.passage(reference)
        if dotted_patterns:
            rank += _dotted_match_score(passage, dotted_patterns, dotted_meta)
        record = passage[0]
        if rank_adjustments:
            rank += rank_adjustments.get(record["id"], 0.0)
        current = best.get(record["id"])
        if current is None or rank > current[0]:
            best[record["id"]] = (rank, passage)
            if len(details) >= 3 and rank >= 0:
                covered = {owner.get(word, word) for word in shared} if owner else shared
                matches[record["id"]] = len(details.intersection(covered))
    # Name priority is constant across the passages of one source. Apply it
    # once, after the admission floor and the best passage have been chosen.
    names = {key: _name_match_score(passage[0], name_terms) for key, (_, passage) in best.items()}
    names = _specific_names(names, matches, len(details))
    ranked = [(rank + 10.0 * names.get(key, 0), passage) for key, (rank, passage) in best.items()]
    ranked.sort(key=lambda item: (item[0], item[1][0]["id"] in due_ids,
                                  item[1][0].get("updated_at", ""), item[1][0]["id"]), reverse=True)
    if (ranked and len(details) > COVERAGE_CAP and min_shared == MIN_SHARED and max(matches.values(), default=0) < COVERAGE_CAP - 1
            and not (named or dotted_names or any(names.values()))):
        # Two stray words of a longer request: one of the best passages must stand in a note that speaks of it as a whole.
        # Three shared words stay an answer: a long note may hold it in one section only.
        bodies = index.bodies(source_idf)
        if len(bodies) >= 3 and not {passage[0]["id"] for _rank, passage in ranked[:3]}.intersection(bodies[:3]):
            return []
    ranked = ranked[:limit]
    if not with_runner_up:
        return ranked
    joined += [(others[0], others[-1], second, probe) for others, second, probe, _test in cased]
    chosen = {passage[0]["id"]: passage for _rank, passage in ranked}
    siblings = {}
    for passage, head_only in index.siblings(chosen):
        if passage_filter is not None and not passage_filter(passage):
            continue
        if passage[0]["id"] in chosen and passage is not chosen[passage[0]["id"]]:
            siblings.setdefault(passage[0]["id"], []).append((passage, head_only))
    return [(rank, passage, _runner_up(siblings.get(passage[0]["id"], ()), probes, block_idf, roots, joined))
            for rank, passage in ranked]


def _runner_up(siblings, probes, idf, roots=(), joined=()):
    """The other passage of a delivered source whose own text matches the query best, or None.

    Every passage of a note carries the note's title, heading and tags, so a question that names
    the note matches all of them alike: the size factor then admits and ranks the short sections,
    and a long section holding the answer never passes the floor. Words found only in a passage's
    title, heading or tags (its head_only tokens) do not count here, so the body decides.
    """
    best, best_score = None, (0, 0.0)
    for passage, head_only in siblings:
        tokens = passage[4]
        body = [term for term, probe in probes if probe in tokens and probe not in head_only]
        # Use the same query-only root expansion as admission, while still requiring
        # the matched root in the body rather than title/heading metadata.
        body += [root for term_probe, root, probe in roots
                 if term_probe not in tokens and probe in tokens and probe not in head_only]
        body += [stem for term_probe, root_probe, stem, probe in joined
                 if term_probe not in tokens and root_probe not in tokens and probe in tokens and probe not in head_only]
        if not body:
            continue
        score = (len(body), sum(idf[token] for token in body))
        if score > best_score:
            best, best_score = passage, score
    return best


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
_NOTE_WORDS = frozenset(("notu", "notum", "notunu", "notumu"))
_REQUEST_WORDS = _NOTE_WORDS | frozenset("""
    tamam peki ya olur evet lütfen teşekkürler şimdi sonra yine tekrar bir biraz daha
    de da şu bu için ile ne mi mı mu mü misin mısın neler var aynı şekilde
    aç açar açabilir bak bakar kontrol et göster gösterir anlat anlatır açıkla açıklar
    anlatabilir açıklayabilir kısaca özetle özetler bilgi ver verir detay detayı
    hakkında konusunda ilgili dosyası dosyasını güncelle düzelt
    geç geçelim devam edelim tarafında ilerle dener dene neydi nedir durumdayız
""".split())
_CASE_SUFFIX = frozenset('i ı u ü yi yı yu yü ni nı nu nü a e ya ye na ne da de ta te nda nde dan den tan ten ndan nden '
                         'ın in un ün nın nin nun nün la le yla yle'.split())


def _requested_name(query):
    if len(query) > 160:
        return None
    words = unicodedata.normalize('NFC', query).strip().rstrip('.?!…').split()
    if not 2 <= len(words) <= 10:
        return None
    name = None
    for word, following in zip(words, (*words[1:], '')):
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
                if following.lower() not in _NOTE_WORDS:
                    return None
                base += '.md'  # "internet notunu göster" asks for the file of that name
        elif not re.fullmatch(r'\.[\w-]+|[\w.-]+\.(?:md|txt|py|js|ts|json|toml|yaml|yml|ini)', base):
            return None
        name = base
    return name


def _named_request(index, candidates, query, terms, ignored, floor, adjustments):
    name = _requested_name(query)
    if not name:
        return []
    reduced, compounds = _query_terms(name.removesuffix('.md'), ignored)
    if not reduced < terms or reduced <= ACK_WORDS:
        return []
    wanted = _dotted_text(name).removesuffix('.md')  # "KVKK notunu göster" names the file without its ending
    owners = [r['id'] for r in candidates if _dotted_text(r['source'].rsplit('/', 1)[-1]).removesuffix('.md') == wanted]
    if len(owners) == 1 and owners[0] not in adjustments:
        return search(index, reduced, 1, 0.0, min_shared=1, ignored=ignored, compounds=compounds, with_runner_up=True,
                      passage_filter=lambda row: row[0]['id'] == owners[0])
    # Match an entire literal, including in decomposed Markdown. Use
    # separators, not \b: a dot, a path separator or a combining mark
    # must not turn one part of a different identifier into this name.
    def spelling(char):
        nfd = unicodedata.normalize('NFD', char)
        if nfd == char:
            return re.escape(char)
        return '(?:' + re.escape(char) + '|' + re.escape(nfd) + ')'

    # A single word may mix precomposed and decomposed characters. Match
    # on the original text so all offsets still address the actual source.
    literal = ''.join(map(spelling, name))
    suffix = '|'.join(sorted(_CASE_SUFFIX))
    left = r"""(?<![^\s(“"'‘\[`])"""
    right = r"""[.,:;!?…]{0,4}(?:$|[\s)\]”"`])"""
    pattern = re.compile(left + literal + r"(?=(?:['’](?:" + suffix + r")?)?" + right + ")")
    owner = None
    for record in candidates:
        title = record.get('title')
        if not isinstance(title, str):
            continue
        if len(title) > META_CHARS:
            return []  # Cannot establish uniqueness within the metadata budget.
        title = unicodedata.normalize('NFC', title)
        if name in title and pattern.search(title):
            if owner is not None:
                return []
            owner = record['id']
    if owner is None or owner in adjustments:
        return []
    # Use the same single-subject gate as a bare lookup, with its usual
    # frequency floor. No second vault or file read. The literal must be
    # in that very passage, not only the title or a sibling section.
    def occurrence(passage):
        record, _head, start, end, _tokens = passage
        if record['id'] != owner:
            return None
        stop = min(end, start + 4096)
        found = pattern.search(record['text'], start, stop + 12)  # include suffix and punctuation lookahead
        return found if found and found.end() <= stop else None

    for rank, match in search(index, reduced, 1, floor, ignored=ignored, compounds=compounds,
                              passage_filter=occurrence):
        record, head, start, end, tokens = match
        found = occurrence(match)
        text = record['text']
        # A later envelope re-pack may cut to the minimum excerpt. Keep
        # the name inside that prefix, preserving real source offsets.
        if found.end() - start + (len(head) + 2 if head else 0) > MIN_CONTEXT_TEXT:
            if found.end() - start > MIN_CONTEXT_TEXT:
                space = text.find(' ', found.end() - MIN_CONTEXT_TEXT, found.start())
                if space == -1:
                    return []
                start = space + 1
            match = (record, '', start, end, tokens)
        return [(rank, match, None)]
    return []


def _without_case_endings(query):
    """The case ending after an apostrophe (Bahçe'nin) is no word of its own."""
    return re.sub(r"(?<=\w)['’]\w{1,6}\b", " ", unicodedata.normalize("NFC", query))


def _project_request(store, index, query, project, ignored, limit, adjustments, due_ids):
    """The selected project's own notes whose name holds every other word of a short query (#1549)."""
    if not project or not limit or len(query) > 160:
        return []
    query = _without_case_endings(query)
    written, parts = _tokens(query), _tokens(re.sub("[-\u2010]", " ", project))
    terms, _ = _query_terms(query, ignored)
    if terms <= ACK_WORDS or not parts or not (parts <= written or (_tokens(project) - parts) & written):
        return []
    from beyin_v3 import read_project_scopes, record_scope
    scopes, own = read_project_scopes(store.vault_root), set()
    for record in index.records:
        if record["id"] in adjustments or project != (record_scope(record, scopes) if scopes else record.get("project")):
            continue
        _check_deadline()
        if terms <= _passage_tokens(" ".join(_name_candidates(record))):
            own.add(record["id"])
    if not 0 < len(own) <= 5:
        return []  # a word many notes carry in their name ("Toplantı 12") asks for none of them
    return search(index, terms, limit, 0.0, min_shared=1, ignored=ignored, with_runner_up=True,
                  due_ids=due_ids, passage_filter=lambda row: row[0]["id"] in own)


def context_for(store, harness, query, project=None, audience="internal", statuses=None, limit=5,
                budget_chars=8000, strict=True, today=None, fallback_pending=False, *, write=True):
    """Strict per-turn context from passages. Same result shape as MemoryStore.retrieve."""
    if harness not in HARNESSES:
        raise ValueError("unsupported harness")
    if strict is not True:
        raise ValueError("passage retrieval is the strict path only")
    if audience not in ("public", "internal", "private"):
        raise ValueError("invalid audience")
    if not isinstance(query, str) or type(limit) is not int or limit < 0 or type(budget_chars) is not int or budget_chars < 0:
        raise ValueError("invalid query or budget")
    if isinstance(statuses, str):
        statuses = [statuses]
    records, unchanged = store._signed_records()
    args = (store, query, project, audience, statuses, limit, budget_chars, today, fallback_pending, write)
    payloads = getattr(unchanged, "payloads", None)  # {id(record): digest of the row it was read from}
    for trusted in (unchanged, None):
        result = _context_from(*args, records, trusted, payloads)
        # Read what is about to be delivered: a signature misses a rewrite that kept size and
        # times, and a note can change or turn private while the passages are ranked.
        delivered = {r["id"] for r in result["records"]}
        current, _stale = store._eligible(audience, project, records=[r for r in records if r["id"] in delivered])
        if {r["id"] for r in current} == delivered:
            return result
    # Notes changed during both searches: deliver nothing rather than an unverified note.
    return pack_context([], limit, budget_chars, result["stale_count"])


def _context_from(store, query, project, audience, statuses, limit, budget_chars, today, fallback_pending,
                  write, records, unchanged, payloads=None):
    config = settings(store.state_dir)
    ignored = STOPWORDS | _tokens(project or "")
    terms, compounds = _query_terms(query, ignored)
    eligible, stale_count = store._eligible(audience, project, records=records, unchanged=unchanged)
    superseded = store._superseded_ids(records)
    candidates = pool(store, eligible, statuses, config["exclude"], superseded=superseded,
                      strict_keep=config.get("strict_keep", ()))
    store._passage_index = None  # an earlier pass's index must not outlive a failed build
    # The index is derived data, checked on every read and ignored when stale or unwritable. A read-only
    # store (the hook while a sync is pending or deferred) protects the database, not this file: without
    # its progress every such turn would rebuild the index from nothing and fall back to whole notes.
    try:
        index = build(store.state_dir, candidates, write=write, seconds=BUILD_SECONDS,
                      words=_query_lookups(query, terms, compounds, ignored, project), payloads=payloads,
                      whole=audience == "internal" and project is None and statuses is None, records=records, store=store)
    except IndexPending:
        if not fallback_pending:
            raise
        index = None
    # Leave the handler first: its traceback holds the entire decoded cache during note ranking.
    if index is None:
        # Reuse this call's verified snapshot only. Note ranking still applies
        # its own strict exclusions and status filters to the full eligible set.
        return store._retrieve(query, project, audience, statuses, limit, budget_chars,
                               strict=True, today=today, _verified=(eligible, stale_count, superseded))
    if candidates and not index.total:
        raise RuntimeError("passage index is empty")  # a failure, not an answer: caller falls back
    from beyin_v3 import is_due_task, _is_closed_task
    due_ids = {r["id"] for r in candidates if is_due_task(r, today)}
    adjustments = {r["id"]: -store.CLOSED_TASK_PENALTY for r in candidates
                   if statuses is None and _is_closed_task(r)}
    # The advisor's loose pool (loose_ranking) reuses this index within the same process.
    store._passage_index = ((audience, project, statuses), index, adjustments, due_ids)
    if terms <= ACK_WORDS:
        return pack_context([], limit, budget_chars, stale_count)
    min_shared = MIN_SHARED
    if len(query) > LONG_CHARS or len(terms) > LONG_TERMS:
        terms, compounds = _long_prompt_terms(index, terms, compounds)
        min_shared = LONG_MIN_SHARED
        if not terms:
            return pack_context([], limit, budget_chars, stale_count)
    from beyin_v3_evidence import reference, strict_extensions
    records, wider, seconds, evidence, extensions = [], {}, {}, {}, {}
    topic, link_terms = _link_topic(query, terms)
    ranked = search(index, terms, limit, config["floor"], min_shared=min_shared, ignored=ignored,
                    rank_adjustments=adjustments, with_runner_up=True, cases=_query_cases(query, terms, ignored),
                    compounds=compounds, dotted_names=_query_dotted_names(topic),
                    due_ids=due_ids, link_terms=link_terms)
    if not ranked and limit and len(terms) > 1:
        ranked = _named_request(index, candidates, query, terms, ignored, config['floor'], adjustments)
    own = _project_request(store, index, query, project, ignored, limit, adjustments, due_ids)
    if own:
        first_ids = {first[0]["id"] for _rank, first, _second in own}
        ranked = (own + [row for row in ranked if row[1][0]["id"] not in first_ids])[:limit]
    for _rank, first, second in ranked:
        record = first[0]
        # Only text and text_truncated change, so advisor signatures still match the index.
        records.append(dict(record, text=_excerpt(record, [first]), text_truncated=_partial(record, [first])))
        evidence[record['id']] = reference(record, [(first[1], first[2], first[3])], 'strict')
        if second is not None:
            # A second passage may answer what the first one only names; it only takes room the
            # first passages of every source left over (pack_widened), at each later pack too.
            wider[record["id"]] = dict(record, text=_excerpt(record, [first, second]),
                                       text_truncated=_partial(record, [first, second]))
            seconds[record["id"]] = dict(record, text=_excerpt(record, [second]),
                                         text_truncated=_partial(record, [second]))
            for spans in ([second], [first, second]):  # the pair stays last: it is the advisor's card
                evidence[record['id']]['variants'] += reference(record, [(p[1], p[2], p[3]) for p in spans], 'strict')['variants']
        selected = [first] + ([second] if second is not None else [])
        choices, variants = strict_extensions(record, [(p[1], p[2], p[3]) for p in selected], budget_chars)
        if choices:
            extensions[record['id']] = choices
            # The last variant remains the original advisor card selection.
            evidence[record['id']]['variants'][0:0] = variants
    packed = pack_widened(records, wider, limit, budget_chars, stale_count, extensions=extensions)
    packed.evidence = {r['id']: evidence[r['id']] for r in packed['records']}
    packed.seconds = seconds
    return packed


def loose_ranking(store, query, project=None, limit=32):
    """Record ids ranked by their best passage for a loose pool: one shared word, no floor (#533).

    Whole-note BM25 ranks a long note low when the answer sits in one of its sections, so the
    advisor's few loose slots went to short notes that merely repeat a common query word. This
    is the strict scorer without its admission gates. It ranks; it never admits: the caller
    applies its own gates to every id. Only the index that this store's strict pass built in
    this process for the same scope is used, so nothing is built or read here; without one the
    result is empty and the caller keeps its own order.
    """
    memo = getattr(store, "_passage_index", None)
    if not memo or memo[0] != ("internal", project, None):
        return []
    _scope, index, adjustments, due_ids = memo
    ignored = STOPWORDS | _tokens(project or "")
    # The strict pass's query terms (#430): a hyphenated name's joined stem only stands in for
    # a missing part, so one hyphenated word never weighs as two terms in this order either.
    terms, compounds = _query_terms(query, ignored)
    topic, link_terms = _link_topic(query, terms)
    return [passage[0]["id"] for _rank, passage in
            search(index, terms, limit, floor=0.0, min_shared=1, ignored=ignored, rank_adjustments=adjustments,
                   compounds=compounds, cases=_query_cases(query, terms, ignored), dotted_names=_query_dotted_names(topic),
                   due_ids=due_ids, link_terms=link_terms)]


def _excerpt(record, passages):
    """The passages of one record in note order, each under its heading, a gap marked between."""
    from beyin_v3_evidence import render_spans
    return render_spans(record, [(p[1], p[2], p[3]) for p in passages])[0]


def _partial(record, passages):
    """Whether the passages leave part of the record's text out."""
    covered, text = 0, record["text"]
    for _record, _head, start, end, _tokens_ in sorted(passages, key=lambda p: p[2]):
        if text[covered:start].strip():
            return True
        covered = max(covered, end)
    return bool(text[covered:].strip())
