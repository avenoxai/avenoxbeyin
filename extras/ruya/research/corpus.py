"""Local source inventory, evidence and incremental lexical index for Rüya."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from copy import copy
from dataclasses import dataclass, replace
import errno
import hashlib
import hmac
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import time
import unicodedata
from functools import lru_cache
from itertools import dropwhile
from urllib.parse import unquote, urlsplit

from delivery import _ruya3_loose


SCHEMA = 1
INDEX_POLICY = 13
NOTE_SUFFIXES = {".md", ".markdown", ".txt", ".canvas"}
FILE_SUFFIX = re.compile(r"\.(?:[a-z][a-z0-9]{1,3}|markdown|canvas)")  # ".pdf", but not the ".12 toplantısı" of a date
LINK_RE = re.compile(r"!?\[\[([^\]\n]+)\]\]|\[[^\]\n]*\]\(([^)\n]+)\)")
HEADING = re.compile(r"^ {0,3}#{1,6}\s+(.*?)(?:\s+#+)?\s*$")
OPT_OUT = re.compile(r"(?i)\[(?:nosave|kaydetme|private|local.only)\]|"
                     r"<!--\s*(?:private\b|beyin:|untrusted\b|local.only\b)")
PERSONAL = re.compile(
    r"(?im)(?:\b(?:adresim|telefonum|doğum tarihim|kimlik numarası|açık adres|"
    r"ikametg[âa]h|emergency contact|home address|date of birth|passport number|iban)"
    r"\s*[:=]|\bTR[ \t]*\d{2}(?:[ \t]*\d){22}\b|"
    r"(?:(?:\+|\b00)90|\b0)(?:[ \t\u00a0().-]*\d){10}\b|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|"
    r"(?<!\w)@[\w][\w.-]{2,}\b|\b(?:https?://|ftp://|www\.)\S+|"
    r"(?<!\w)(?:[A-Za-z]:[/\\](?=\S)|\\\\[\w.-]+\\|"
    r"/(?:Users|home|tmp|etc|var|mnt|opt|srv|private|data|root)/|file:(?://)?))"
)
PERSONAL_TOPIC = re.compile(
    r"(?i)\b(?:banka hesabı|hesap numarası|maaş bordrosu|kredi kartı|"
    r"pasaport no|kimlik bilgileri|tc kimlik|t\.c\. kimlik|doğum belgesi|aile dosyası|"
    r"aile bilgileri|ev adresi|kan tahlili|doktor raporu|sağlık kayıtları|"
    r"muayene sonucu|ameliyat randevusu|tıbbi öykü|medical history|"
    r"account number|tax return|medical records|credit card number)\b"
)
ACCESS_RISK = re.compile(
    r"(?i)\b(?:maaş|maas|bakiye|hesabım|kartım|kazanc|kazanç|gelirim|giderim|vergi|"
    r"banka|borcum|kredi|hesap no|iban|swift|cvc|cvv|api[_ -]?key|anahtar|"
    r"parola|şifre|sifre|giriş kod|erişim kod|doğrulama kod|pin kod|otp|password|"
    r"passphrase|recovery code|session cookie|access[_ -]?token|access[_ -]?key|secret|bearer|authorization|salary|balance|bank account)\w*"
    r"|(?<!\w)(?:TRY|USD|EUR|TL|[₺$€])\s*\d|\d\s*(?:TRY|USD|EUR|TL|lira|[₺$€])"
)
TAG_KEYS = {"tag", "tags", "etiket", "etiketler"}
# What the owner of a note keeps private. The note itself and any copy of its sentences stay local.
PRIVATE_TAGS = {"private", "local-only", "local_only", "nosave", "personal", "sensitive", "hassas",
                "gizli", "kisisel", "remote_disabled", "blocked", "yayinlama"}
PRIVATE_KEYS = {"sensitive", "private", "kisisel", "personal", "embargo",
                "workspace", "workspace_id", "workspace_readers", "remote_disabled"}
PRIVATE_TYPES = {"person", "identification", "personal", "transcript",
                 "mail", "email", "account", "private", "chat_trace"}
PRIVATE_MARK = re.compile(r"(?i)\[(?:nosave|kaydetme|private|local.only)\]|<!--\s*(?:private|local.only)\b[^>]*>?")
# Reasons of trust, scope or age. The note is not sent, but a sentence it shares is nobody's secret.
REMOTE_BLOCK_KEYS = {"scope", "valid_from", "valid_until", "review_only"}
REMOTE_BLOCK_TYPES = {"receipt", "capture"}
LOCAL_AREAS = {"receipt", "runtime", "hidden"}
# Out of the narrow scope because of whose they are. A copy of their sentences is no less personal.
PERSONAL_AREAS = {"body", "mind", "private_vault"}
PERSONAL_COMPANION = re.compile(r"(?i)^(?:soul|journal)(?:[ ._-]|$)")
PRIVATE_COMPANION = re.compile(r"(?i)^(?:core|soul|journal|last-session|threads|kurallar)(?:[ ._-]|$)")
DEPENDENCY_KEYS = ("sources", "source_notes", "source_note", "evidence_refs", "homepage_dependencies")
# These say where the text came from. The rest name what a note is about or has touched.
ORIGIN_KEYS = (*DEPENDENCY_KEYS, "derived_from")
LINKED_KEYS = (*ORIGIN_KEYS, "dependencies", "refs")
# These say where a note belongs. What they name is private only if the named thing is.
GROUP_KEYS = {"project", "proje", "area", "alan", "category", "kategori", "tag", "tags", "etiket", "etiketler", "up",
              "parent", "related", "ilgili"}
NAME_KEYS = ("title", "baslik", "aliases", "alias")
MAX_BLOCK = 1050
PAGE_CHARS = 4200


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    path: str
    title: str
    section: str
    start: int
    end: int
    text: str
    source_hash: str
    kind: str
    date: str
    links: tuple[str, ...]
    tags: tuple[str, ...]
    evidence: dict


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def list_strings(value):
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, str))
    return ()


def is_alias(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def area_for(rel):
    top = rel.split("/", 1)[0].casefold()
    if top in ("receipts", "daily", "tasks"):
        return {"receipts": "receipt", "daily": "daily", "tasks": "task"}[top]
    if top == "knowledge":
        return "connections" if rel.startswith("knowledge/connections/") else "knowledge"
    if top.startswith("."):
        return "runtime" if top in (".agents", ".local-tools") else "hidden"
    for prefix, name in (("100-", "command"), ("200-", "goals"), ("300-", "project"),
                         ("400-", "private_vault"), ("500-", "human_knowledge"),
                         ("600-", "arsenal"), ("700-", "body"), ("800-", "mind"),
                         ("850-", "companion"), ("900-", "archive"), ("000-", "inbox")):
        if prefix in top:
            return name
    return "template" if "templates" in top else "other"


def physical_lines(raw):
    return raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def public_evidence(evidence):
    fields = ("doc_id", "version", "derived", "event", "start", "end", "offset", "stop")
    return {field: evidence[field] for field in fields if field in evidence}


def first_body_line(lines):
    if lines and lines[0].strip() == "---":
        return next((i + 1 for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), 0)
    return 0


# ```code``` on one line opens nothing: a backtick fence has no backtick after its marks.
FENCE = re.compile(r"(`{3,}(?=[^`]*$)|~{3,})")


def block_ranges(lines, body_start):
    """Paragraphs are grouped inside one heading. Long lines retain character coordinates."""
    section, fence = "", ""
    start, size = None, 0
    for number in range(body_start, len(lines)):
        line = lines[number]
        heading = HEADING.match(line) if not fence else None
        if heading:
            if start is not None:
                yield section, start, number, 0, None
            section, start, size = heading[1], number, len(line)
            continue
        stripped = line.lstrip()
        if not fence:
            opened = FENCE.match(stripped)
            fence = opened[1] if opened else ""
        elif stripped.startswith(fence) and not stripped.strip().strip(fence[0]):
            fence = ""  # closed by at least as many of its own marks and nothing after them
        if not stripped:
            if start is not None:
                yield section, start, number, 0, None
                start, size = None, 0
            continue
        if len(line) > MAX_BLOCK:
            if start is not None:
                yield section, start, number, 0, None
                start, size = None, 0
            for offset in range(0, len(line), MAX_BLOCK):
                yield section, number, number + 1, offset, offset + MAX_BLOCK
            continue
        if start is not None and size + len(line) > MAX_BLOCK:
            yield section, start, number, 0, None
            start, size = None, 0
        if start is None:
            start = number
        size += 1 + len(line)
    if start is not None:
        yield section, start, len(lines), 0, None


def fragment(lines, start, end, offset, stop):
    return "\n".join(lines[start:end])[offset:stop]


def path_link(target):
    try:
        url = urlsplit(target.split("|", 1)[0].strip().strip("<>"))
        return "" if url.scheme or url.netloc else unquote(url.path)
    except ValueError:
        return ""


def note_links(text):
    return tuple(dict.fromkeys(value for match in LINK_RE.finditer(text)
                               if (value := match[1] or match[2])))


def unlinked(line):
    """The line as a prompt shows it: a link becomes its label."""
    for match in reversed(list(LINK_RE.finditer(line))):
        if match[1]:
            label = match[1].split("|", 1)[-1] if "|" in match[1] else ""
        else:
            label = match[0].split("]", 1)[0].removeprefix("[").removeprefix("![")
        line = line[:match.start()] + (label or "[linked note]") + line[match.end():]
    return line


# What stands in a line without being read as its text: comments, footnotes, fields, block IDs, tags, task dates.
MARKS = re.compile(r"<!--.*?-->|</?[A-Za-z][^<>]*>|\[\^[^\]\s]+\]|\[\w+::[^\]]*\]|\s\^[\w-]+\s*$|(?<!\S)#[^\s#]+|"
                   r"[📅⏳🛫➕✅❌🔺⏫🔼🔽⏬]\ufe0f?(?:\s*\d{4}-\d{2}-\d{2})?")
LIST_ITEM = re.compile(r"[ \t]*(?:[-+*]|\d{1,9}[.)])[ \t]+(?:\[[^\]]\][ \t]+)?")
LEAD = re.compile(r"^[\s>]*(?:[-*+]\s+|\d+[.)]\s+)?(?:\[[^\]]\]\s+|\[![\w-]+\][+-]?\s*)?(?:\d{1,2}[:.]\d{2}\s+)?")


def visible(line):
    """The line as somebody copies it from the page: link labels, no list mark, block ID, tag or task date."""
    line = LINK_RE.sub(lambda m: m[1].split("|")[-1] if m[1] else m[0].split("](", 1)[0].lstrip("!["), line)
    return LEAD.sub("", MARKS.sub(" ", line))


def open_v3(state):
    return sqlite3.connect((state / "memory.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=5)


def read_state(db):
    records = [(record_id, json.loads(payload))
               for record_id, payload in db.execute("SELECT id, payload FROM records")]
    receipts = [(record_id, json.loads(payload))
                for record_id, payload in db.execute("SELECT id, payload FROM receipts")]
    return records, receipts


def lookup_rows(state):
    with closing(open_v3(state)) as db:
        with db:
            db.execute("BEGIN")
            return read_state(db)



CENTER_NAME = re.compile(r"(?i)(?:^|[^\w])860-ruya(?:[/\\]|$|\b)|ruya:center:|type:\s*ruya-center\b")
CENTER_TITLES = ("Rüya Merkezi", "Bekleyen Öneriler", "Kabul Edilenler", "Reddedilenler",
                 "Haftalık İncelemeler", "Stratejik Rüyalar", "Performans")
CORE_NAME = re.compile(r"(?i)(?:^|[ ._()\-])core(?:[ ._()\-]|$)")


def canonical(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("\u0307", "").split())


def fold(name):
    """One spelling for a path or title: a file from an old Mac disk or archive may hold "ş" as two characters."""
    return unicodedata.normalize("NFC", name).casefold()


def source_name(text):
    name = path_link(text.strip().removeprefix("[[").removesuffix("]]")).replace("\\", "/")
    return canonical(name).removesuffix(".md").lstrip("/")


def words(text):
    return re.findall(r"[^\W_]+", canonical(text))


def plain_words(text):
    """For comparison with private text only: capitals or missing Turkish letters must not hide a copy."""
    plain = re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFKD", canonical(text))).replace("ı", "i")
    return re.findall(r"[^\W_]+", plain)


@lru_cache(maxsize=None)
def _bare(name):
    """A name in words, also without its number or date: "12 Name", "2026-12-10 Name"."""
    found = tuple(plain_words(name))
    return {found, tuple(dropwhile(str.isdigit, found))}


STATEMENT, NAME, GROUP = range(3)
SENTENCE = re.compile(r"[.!?;…]\s+")
PIECE = re.compile(r":\s+|[|·\"“”()—]|\s–\s")


def private_phrases(text, *names, whole=True):
    """What a private note holds, or only its marked paragraphs, and how it stands there.

    A line or sentence is a STATEMENT. A heading, property, cell, label, quote or bare link can also be
    the NAME of something everybody may know, and a GROUP is what the note belongs to.
    """
    found = {}

    def add(value, how):
        phrase = tuple(plain_words(value))
        if len(" ".join(phrase)) >= 18 and any(c.isalpha() for word in phrase for c in word):
            found[phrase] = min(how, found.get(phrase, how))

    if not whole:
        text = "\n\n".join(PRIVATE_MARK.sub(" ", part) for part in re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
                           if PRIVATE_MARK.search(part))
    for name in names:
        add(name, NAME)
    lines, group = text.splitlines(), False
    start = first_body_line(lines)
    for number, line in enumerate(lines):
        how = STATEMENT
        if number < start:
            key, colon, _ = line.partition(":")
            if colon and re.match(r"\w", key):
                group = " ".join(plain_words(key)) in GROUP_KEYS
            elif re.match(r"[^\s-]", line):  # neither indented nor a list item: the value has ended
                group = False
            how, line = GROUP if group else NAME, line.split(":", 1)[-1]
        elif HEADING.match(line) or not re.search(r"\w", LINK_RE.sub("", line)):
            how = NAME
        for view in {visible(line)} if line.lstrip().startswith("<!--") else {line, visible(line)}:
            for sentence in {view, *SENTENCE.split(view)}:
                add(sentence, how)
                if len(pieces := PIECE.split(sentence)) > 1:
                    for piece in pieces:
                        add(piece, max(how, NAME))
    return tuple(found.items())


# Status and outcome counters are shared vocabulary, not identifying evidence.
# Ignore their legacy fingerprints in-place, preserving actual historical topics.
CENTER_LABELS = {
    "tamamlandı", "sürüyor", "engellendi", "başarısız", "durduruldu", "bilinmiyor",
    "faydalı", "gereksiz", "yanlış", "belirsiz", "uygulandı", "değişti", "karşı örnek",
    "ayrıntı gizli", "gerekçe kaydı yok", "ertelendi", "düzenleme talebi", "ölçülmedi",
    "ölçülemedi", "kayıt yok", "plan yok",
}
CENTER_LABEL_DIGESTS = {sha(t.encode()) for t in CENTER_LABELS}
CITATION = re.compile(r"(?i)(?:^\s*[-*]?\s*(?:kaynak(?:lar)?|sources?|derived from|alıntı|"
                      r"dayanak|özet)\s*[:=]|\b(?:aktarıldı|türetildi|derlendi|kopyalandı)\b)")


def remember_center(vault, trial):
    """Record protected phrase digests before a center update replaces the current view."""
    if not (Path(vault) / "🌙 860-Ruya").exists():
        return
    source = object.__new__(Corpus)
    source.vault = Path(vault).resolve()
    source.history = Path(trial)
    Exclusions(source, save=True, center_only=True)


class Exclusions:
    """Local-only fingerprints and reverse provenance. Never persist restricted text."""
    def __init__(self, corpus, *, save=False, center_only=False, core_only=False):
        core_only = core_only or corpus.chosen
        self.center = set()
        self.core = set()
        self.private = set()
        self.private_anchors = defaultdict(list)
        self.restricted_names = {"core"}
        self.titles = {canonical(name) for name in CENTER_TITLES}
        self.anchors = defaultdict(list)
        self.reverse = defaultdict(set)
        self.names = defaultdict(set)
        self.omitted = set()
        self.historic = defaultdict(set)
        # These sources are read solely for comparison, never via the search index.
        for folder in corpus.vault.iterdir():
            center = bool(CENTER_NAME.search(canonical(folder.name)))
            if core_only if center else (center_only or area_for(folder.name) != "companion"):
                continue
            if is_alias(folder.lstat()) or not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.suffix.casefold() not in NOTE_SUFFIXES:
                    continue
                if not center and canonical(path.stem) != "core":
                    continue
                lines = physical_lines(corpus.file_bytes(path.relative_to(corpus.vault).as_posix()))
                target = self.center if center else self.core
                if center:
                    self.titles.add(canonical(path.stem))
                body_start = first_body_line(lines)
                for i,line in enumerate(lines):
                    if line.lstrip().startswith("<!--"):
                        continue
                    if center and (i < body_start or line.lstrip().startswith(("#","|"))):
                        continue
                    if not center and ":" in line and i < body_start:
                        self.remember(line.split(":",1)[1],target,minimum=12)
                    if not center and "|" in line:
                        for cell in line.split("|"):
                            self.remember(cell,target,minimum=10)
                    fields = line.split("·")
                    if center and len(fields) > 1:
                        # A row contains a date, card ID or report link, then topic and
                        # decision/reason. Do not quarantine generic counters or dates.
                        if not re.match(r"^\s*-\s+", line):
                            continue
                        if any(part.strip().casefold().startswith(("jev istekleri ", "puanlanan "))
                               for part in fields) or canonical(path.stem) in {
                                   "haftalık incelemeler", "stratejik rüyalar", "rüya merkezi"
                               } and re.search(r"file:|REPORT\.md|Rapor erişilemiyor", line):
                            continue
                        fields = fields[1:]
                    for field in fields:
                        if center and ("[[" in field or field.strip().startswith("[") or
                                       re.match(r"(?i)^(?:puanlanan |astra tokenları |jev tokenları |"
                                                r"jev istekleri |kapsama |işaretleme |yakalama |"
                                                r"uygun |denenen |başarısız |kaçan |yakalanan |istek |"
                                                r"ölçülemeyen |astra dayanağı |kart |\d+ (?:öneri|hedef))",
                                                field.strip())):
                            continue
                        self.remember(field,target,minimum=6 if "·" in line else 12)
                        if not center:
                            for sentence in re.split(r"[.!?;]\s+", field):
                                self.remember(sentence,target,minimum=18)

        if not core_only:
            self.history(corpus,save)

    def history(self, corpus, save):
        """Private archive of fingerprints, shared by daily and review indices."""
        location = corpus.history / "center-fingerprints.sqlite3"
        if not location.exists() and not (save and self.center):
            return
        if (location.resolve() != location or location.is_relative_to(corpus.vault)
                or corpus.vault.is_relative_to(location.parent)):
            raise ValueError("unsafe history location")
        if save:
            location.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        for suffix in ("", "-wal", "-shm", "-journal"):
            path = Path(str(location)+suffix)
            if os.path.lexists(path):
                info = path.lstat()
                if is_alias(info) or info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
                    raise ValueError("unsafe history file")
        current = {(sha(t.split()[0].encode()),len(t.split()),sha(t.encode())) for t in self.center}
        uri = location.as_uri() + ("?mode=rwc" if save else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
            if save:
                db.execute("CREATE TABLE IF NOT EXISTS phrases (prefix TEXT, size INTEGER, digest TEXT PRIMARY KEY)")
                db.executemany("INSERT OR IGNORE INTO phrases VALUES(?,?,?)",current)
            for prefix,size,digest in db.execute("SELECT prefix,size,digest FROM phrases"):
                if digest not in CENTER_LABEL_DIGESTS and (prefix,size,digest) not in current:
                    self.historic[prefix].add((size,digest))

    def remember(self,text,target,minimum):
        tokens = words(text)
        plain = " ".join(tokens)
        if target is self.center and plain in CENTER_LABELS:
            return
        if len(plain) >= minimum and plain not in target and any(c.isalpha() for c in plain):
            target.add(plain)
            # Token boundaries avoid matching a similar but distinct title.
            self.anchors[max(tokens,key=len)].append(plain)

    def hide(self, phrases, folders=()):
        """Hides the statements private_phrases found and returns the rest. Nobody states the name of a folder."""
        for phrase in (phrase for phrase, how in phrases if how == STATEMENT and phrase not in folders):
            if phrase not in self.private:
                self.private.add(phrase)
                anchor = max(phrase,key=len)
                self.private_anchors[anchor].append((phrase.index(anchor),phrase))
        return [row for row in phrases if row[1] != STATEMENT]

    def copied(self, lines):
        """Which lines repeat private text, also where the copy is wrapped or joined differently."""
        found = set()
        if not self.private:
            return found
        raw, seen = [], []
        for number,line in enumerate((*lines,"")):
            if line.strip():
                raw.extend((word,number) for word in plain_words(line))
                seen.extend((word,number) for word in plain_words(visible(line)))
                continue
            for view in (raw,) if raw == seen else (raw,seen):
                tokens = [word for word,_ in view]
                for i,token in enumerate(tokens):
                    for offset,phrase in self.private_anchors.get(token,()):
                        first = i-offset
                        if first >= 0 and tuple(tokens[first:first+len(phrase)]) == phrase:
                            found.update(owner for _,owner in view[first:first+len(phrase)])
            raw, seen = [], []
        return found

    def private_lines(self, lines, restricted_link):
        """Copies of private text, and what stands next to a link to a private note."""
        blocked = self.copied(lines)
        for i,line in enumerate(lines):
            if not restricted_link(line):
                continue
            blocked.add(i)
            item = LIST_ITEM.match(line)
            said = canonical(LINK_RE.sub("", line[item.end():] if item else line)).strip(" \t-*[]:")
            if item and said in ("", "source", "kaynak"):
                own, listed = self._entry(lines, i)
                blocked |= own
                if listed and not said:  # "Kaynak:" speaks for the whole list, a bare link for its own entry.
                    continue
            # A standalone source link also scopes the immediately preceding paragraph.
            if said in ("", "source", "kaynak"):
                j = i-1
                while j >= 0 and not lines[j].strip():
                    j -= 1
                while j >= 0 and lines[j].strip():
                    blocked.add(j)
                    j -= 1
                j = i+1
                while j < len(lines) and not lines[j].strip():
                    j += 1
                while j < len(lines) and lines[j].strip() and not lines[j].startswith("#"):
                    blocked.add(j)
                    j += 1
        return blocked

    @staticmethod
    def _entry(lines, i):
        """The lines a list entry speaks for, and whether it has a list around it.

        Its own lines, and the entries or the paragraph the list hangs from. Not the entries beside it.
        """
        def width(j):
            line = lines[j].expandtabs(4)
            return len(line) - len(line.lstrip())
        depth, own, rest, listed = width(i), set(), set(), False
        for j in range(i+1, len(lines)):
            if not lines[j].strip():
                continue
            if width(j) <= depth and (LIST_ITEM.match(lines[j]) or HEADING.match(lines[j])):
                listed = bool(LIST_ITEM.match(lines[j]))
                break
            # Without a blank line before it, a line belongs to the entry whatever its indentation.
            if width(j) < max(depth, 1) and not lines[j-1].strip():
                break
            own.add(j)
        j = i-1
        while j >= 0 and not lines[j].strip():
            j -= 1
        while j >= 0 and lines[j].strip():
            rest.add(j)
            if LIST_ITEM.match(lines[j]):
                listed = True
                if width(j) < depth:
                    own |= rest
                if width(j) <= depth:
                    rest, depth = set(), width(j)
            j -= 1
        return own | rest, listed

    def echoes(self, text, restricted):
        historic = restricted is self.center and self.historic
        if not restricted and not historic:
            return False
        for line in text.splitlines():
            tokens = words(line)
            if historic:
                for i,token in enumerate(tokens):
                    for size,digest in self.historic.get(sha(token.encode()),()):
                        if i+size <= len(tokens) and sha(" ".join(tokens[i:i+size]).encode()) == digest:
                            return True
            value = " ".join(tokens)
            if value in restricted:
                return True
            for token in set(tokens):
                for pattern in self.anchors.get(token, ()):
                    if (len(pattern) <= len(value) and pattern in restricted
                            and " "+pattern+" " in " "+value+" "):
                        return True
        return False

    def protected(self, text):
        return (CENTER_NAME.search(unquote(text)) or canonical(text) in self.titles or
                self.echoes(text, self.center) or self.echoes(text, self.core) or
                bool(self.copied(text.splitlines())))

    def restricted_link(self, line):
        return any(source_name(link) in self.restricted_names for link in note_links(line))

    def track(self, corpus, locator, rel, raw, rec):
        text = raw.decode("utf-8-sig", "replace")
        fields = [rec or {}]
        if text.startswith("---"):
            try:
                fields.append(corpus.parse(text)[0])
            except (ValueError, RecursionError):
                pass
        # A catalog or an ordinary backlink is navigation, not proof of derivation.
        # Propagate only declared provenance, generated receipt references and
        # explicit source citations. Direct links into the center remain excluded.
        links = []
        raw_links = note_links(text)
        for link in raw_links:
            target = source_name(link)
            if CENTER_NAME.search(target) or target in self.titles:
                self.omitted.add(locator)
            if area_for(rel) in {"daily", "receipt"} and target.startswith("receipts/"):
                links.append(link)
        if raw_links:
            previous = ""
            for line in text.splitlines():
                if not line.strip():
                    continue
                if CITATION.search(line) or (CITATION.search(previous) and not LINK_RE.sub("",line).strip()):
                    links.extend(note_links(line))
                previous = line
        names = self.names[locator]
        if rel:
            names.update((source_name(rel), source_name(Path(rel).stem)))
        for data in fields:
            if data.get("event_id"):
                # Join every representation of the same event in both directions.
                key = "event:" + str(data["event_id"])
                names.add(key)
                self.reverse[key].add(locator)
            if isinstance(data.get("title"), str):
                names.add(canonical(data["title"]))
            for field in (*DEPENDENCY_KEYS, "refs", "derived_from", "dependencies"):
                links.extend(corpus._dependency_values(data.get(field)))
        if (CENTER_NAME.search(rel) or "ruya:center:" in text.casefold()
                or re.search(r"(?i)\b860-ruya[/\\]",unquote(text)) or
                any(data.get("type") == "ruya-center" for data in fields) or
                (area_for(rel) in {"daily", "receipt", "connections"} and CENTER_NAME.search(unquote(text))) or
                self.echoes(text, self.center)):
            self.omitted.add(locator)
        for link in links:
            target = source_name(link)
            if not target:
                continue
            if CENTER_NAME.search(target) or target in self.titles:
                self.omitted.add(locator)
            self.reverse[target].add(locator)
            if rel and "/" in target:
                normalized = os.path.normpath(Path(rel).parent / target).replace("\\", "/")
                self.reverse[canonical(normalized)].add(locator)

    def resolve(self):
        queue = list(self.omitted)
        while queue:
            for name in self.names[queue.pop()]:
                for derivative in self.reverse.get(name, ()):
                    if derivative not in self.omitted:
                        self.omitted.add(derivative)
                        queue.append(derivative)
        return self.omitted


@dataclass(frozen=True)
class Note:
    """What one file on disk says about itself. Its text is read again where it is needed."""
    stamp: tuple
    settled: bool     # Two writes within one clock tick look the same, so a fresh file is never remembered.
    digest: str
    meta: dict
    readable: bool    # Frontmatter nobody can read may hold any mark: such a note stays private.
    marked: bool
    single: bool
    title: str


# One process reads an unchanged file once. The decision itself is taken anew every time.
_NOTES = {}
_PHRASES = {}
_sensitive_name = lru_cache(maxsize=None)(lambda policy, name: policy.sensitive_excluded(name))


def _origin(rel):
    """Where a note of the trash was. Obsidian keeps the folder only when the folder itself was deleted."""
    return rel[7:] if rel.casefold().startswith(".trash/") else rel


def _below(vault, name):
    try:
        return Path(name).relative_to(vault).as_posix()
    except (TypeError, ValueError):
        return "?"


class Survey:
    """The one privacy decision, over every note as it is on disk now.

    Prompts, copies, Jev packets, the E5 worker, notices, cards and pages all ask this object. A stored
    row can only tighten its answer. A note is private by its own mark, folder or policy, or because it
    names a private note as its origin. A note V3 does not know, or whose origin cannot be found, is not
    shareable. Take a new survey for every decision.
    """

    def __init__(self, source, gate, records, exclusions, *, expanded=False):
        self.source, self.gate, self.records = source, gate, records
        self.exclusions, self.expanded = exclusions, expanded
        self.notes, self.private, self._answers, self._blocked = {}, set(), {}, {}
        self.unread = ""  # The place that closed this survey.
        self._paths, self._files, self._titles = defaultdict(set), defaultdict(set), defaultdict(set)
        if gate is None:
            return  # Without a readable policy nothing may leave, so there is nothing to compare either.
        try:
            # V3 also knows notes below a nested checkout.
            for rel in dict.fromkeys(source.scan(Counter(), privacy=True)) | records:
                if not CENTER_NAME.search(rel) and (note := source.note(rel)):
                    self.notes[rel] = note
            self._compare()
        except OSError as err:
            # What cannot be read may hold the original of any sentence. Nothing leaves until it can be read.
            self.gate, self.unread = None, _below(source.vault, err.filename)

    def _compare(self):
        records = self.records
        for rel, note in self.notes.items():
            self._paths[canonical(rel)].add(rel)
            if _origin(rel) != rel:
                continue  # An explicit path still resolves, but a live link never picks a discarded name.
            if rel.casefold().endswith(".md"):
                self._files[canonical(Path(rel).stem)].add(rel)
            for name in (note.title, *(record.get("title") for record in records.get(rel, ()))):
                if name and isinstance(name, str):
                    self._titles[canonical(name)].add(rel)
        self.private = {rel for rel, note in self.notes.items() if self._kept(rel, note)}
        self._spread()
        self._hide_private_text()

    def _hide_private_text(self):
        """Statements are private wherever they are repeated, a name only while private notes alone bear it.

        An ordinary note lends its folders, its file name, title: and aliases. Its first heading does not
        count, and a note that repeats private statements lends nothing: both may be copies of a private note.
        """
        def folders(rel):
            return {words for part in Path(rel).parts[:-1] for words in _bare(part)}
        hide, names = self.exclusions.hide, []
        lenders = [rel for rel, note in self.notes.items() if rel not in self.private and not note.marked
                   and not rel.startswith(".") and area_for(rel) not in LOCAL_AREAS]
        ordinary = set().union(*map(folders, lenders))
        for rel, note in self.notes.items():
            if note.marked or rel in self.private:
                names += hide(self.source.phrases(rel, note, whole=rel in self.private), ordinary)
        for rel, rows in self.records.items():
            for record in rows:
                names += hide(self._record_phrases(rel, record), ordinary)
        private = set().union(*map(folders, self.private))
        names = {phrase for phrase, how in names if how == NAME or phrase in private}
        for rel in lenders:
            own = folders(rel) | {words for name in (Path(rel).stem, *(
                name for key in NAME_KEYS for name in self.source._dependency_values(self.notes[rel].meta.get(key))))
                for words in _bare(name)}
            if not names.isdisjoint(own) and not self.exclusions.copied(self.source.file_text(rel).splitlines()):
                names -= own
        hide([(phrase, STATEMENT) for phrase in names])

    def _kept(self, rel, note):
        records, rel = self.records.get(rel, ()), _origin(rel)  # An ordinary note stays ordinary in the trash.
        policy, area = self.source.policy, area_for(rel)
        personal = area in PERSONAL_AREAS or area == "companion" and PERSONAL_COMPANION.search(Path(rel).stem)
        if (not note.readable and not rel.startswith(".") or personal and not self.expanded
                or any(_sensitive_name(policy, part) for part in (*Path(rel).parts[:-1], Path(rel).stem))):
            return True
        return any(self._withheld(rel, facts) for facts in (note.meta, *records, *self.records.get(rel, ())))

    def _withheld(self, rel, facts):
        try:
            return self.source.withheld(dict(facts, source=rel), self.gate)
        except (AttributeError, LookupError, TypeError, ValueError, RecursionError):
            return True

    def _record_phrases(self, rel, record):
        """Private text V3 still holds for a note that was edited, moved or deleted since."""
        text, note = record.get("text"), self.notes.get(rel)
        if CENTER_NAME.search(rel) or note and (rel not in self.private or record.get("source_sha256") == note.digest):
            return ()
        if not note and not self._withheld(rel, record):
            return ()
        if not note:
            self.exclusions.restricted_names.update((source_name(rel), source_name(Path(rel).stem)))
        return private_phrases(text, str(record.get("title") or "")) if isinstance(text, str) and text else ()

    def _spread(self):
        derived = defaultdict(set)
        for rel in self.notes:
            if rel not in self.private and area_for(rel) not in LOCAL_AREAS:
                for entry in self._entries(rel, ORIGIN_KEYS):
                    for origin in self.targets(rel, entry):
                        derived[origin].add(rel)
        queue = list(self.private)
        while queue:
            for rel in derived.get(queue.pop(), ()):
                if rel not in self.private:
                    self.private.add(rel)
                    queue.append(rel)

    def _entries(self, rel, keys):
        return [entry for facts in (self.notes[rel].meta, *self.records.get(rel, ()))
                for key in keys for entry in self.source._dependency_values(facts.get(key))]

    def targets(self, rel, link):
        """The notes a link can mean: a path, else a file name, else a title."""
        link = path_link(link.strip().removeprefix("[[").removesuffix("]]"))
        near = os.path.normpath(Path(rel).parent / link).replace("\\", "/") if link else "/"
        if near.startswith(("../", "/")) or ":" in near:
            return set()
        paths = {canonical(near), canonical(link).lstrip("/")}
        if Path(link).suffix.casefold() not in NOTE_SUFFIXES:
            paths |= {path + ".md" for path in paths}
        found = set().union(*(self._paths[path] for path in paths if path in self._paths))
        if found or "/" in link or "\\" in link:
            return found
        names = {canonical(Path(link).name).removesuffix(".md"), canonical(Path(link).stem)}
        return set().union(*(self._files.get(name, ()) for name in names)) or set().union(
            *(self._titles.get(name, ()) for name in names))

    def _known(self, rel, entry):
        found = self.targets(rel, entry)
        return len(found) == 1 and self.shareable(*found)

    def private_link(self, rel, line):
        return any(not self.private.isdisjoint(self.targets(rel, link)) for link in note_links(line))

    def shareable(self, rel):
        """May this note, as it is now, still lend its words to a prompt, a notice or a page?"""
        if self.gate is None or not isinstance(rel, str):
            return False
        if rel not in self._answers:
            self._answers[rel] = False  # Also the answer for notes that name each other as origin.
            note = self.notes.get(rel)
            try:
                self._answers[rel] = bool(
                    note and note.single and not note.marked and rel not in self.private and not rel.startswith(".")
                    and self.records.get(rel) and all(self._known(rel, entry) for entry in self._entries(rel, LINKED_KEYS)))
            except RecursionError:
                pass
        return self._answers[rel]

    def _lines(self, rel):
        """The nonblank lines of a note, and which of them a prompt would leave out now."""
        if rel not in self._blocked:
            lines = physical_lines(self.source.file_bytes(rel))
            blocked = self.exclusions.private_lines(
                lines, lambda line: self.exclusions.restricted_link(line) or self.private_link(rel, line))
            blocked |= {i for i, line in enumerate(lines) if not all(self._known(rel, link) for link in note_links(line))}
            self._blocked[rel] = lines, blocked
        return self._blocked[rel]

    def _evidence(self, ref, text):
        """Were the lines that were read for a stored sentence still sendable today?"""
        lines, blocked = self._lines(ref["path"])
        span = [i for i in range(ref["start"] - 1, min(ref["end"], len(lines))) if lines[i].strip()]
        if isinstance(ref.get("sent"), list):
            span = [i for number, i in enumerate(span) if number in ref["sent"]]
        elif isinstance(text, str):
            # A withheld line is missing from the text that was read. Names were replaced in it, so half is enough.
            read = set(plain_words(text))
            span = [i for i in span if (said := set(plain_words(unlinked(lines[i])))) and 2 * len(said & read) >= len(said)]
        return blocked.isdisjoint(span)

    def allows(self, refs, *texts, outward=False):
        """May stored words be shown? refs are the places they came from, None when nobody knows.

        A ref with a line range is checked line by line while its note is unchanged. An applied
        suggestion changes its note, so afterwards the note as a whole decides. The words themselves
        may never repeat private text, whoever wrote them. Outward they may not repeat Core either.
        """
        try:
            if self.gate is None or refs is None or not all(self.clean(text) for text in texts):
                return False
            if outward and any(self.exclusions.echoes(text, self.exclusions.core) for text in texts):
                return False
            for ref in refs:
                ref = ref if isinstance(ref, dict) else dict(path=ref)
                if not self.shareable(ref.get("path")):
                    return False
                if "text" in ref and not self.clean(ref["text"]):
                    return False
                if (ref.get("start") and ref.get("source_hash") == self.notes[ref["path"]].digest
                        and not self._evidence(ref, ref.get("text"))):
                    return False
            return True
        except (OSError, LookupError, TypeError, ValueError, RecursionError):
            return False

    def turned_private(self, refs):
        """Is one of these notes private now, also under a new name? A note that is gone says nothing."""
        private = {rel for rel, note in self.notes.items() if rel in self.private or note.marked}
        same = {self.notes[rel].digest for rel in private}
        return self.gate is None or any(ref["path"] in private or ref.get("source_hash") in same for ref in refs)

    def clean(self, text):
        return isinstance(text, str) and not (
            self.exclusions.copied(text.splitlines()) or self.source.redact(text, self.source.state)[1])


_REPARSE_ATTR = 0x400  # Windows FILE_ATTRIBUTE_REPARSE_POINT


def _is_reparse(info):
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_reparse_tag", 0))
            or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_ATTR))


def _has_link_in_chain(root, target):
    """Return True if any path component strictly below root up to target is a symlink/junction."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in rel.parts:
        current = current / part
        try:
            if _is_reparse(current.lstat()):
                return True
        except OSError:
            return True
    return False


def _is_safe_runtime_file(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not _is_reparse(info) and info.st_nlink == 1


def _same_module_file(module, expected):
    mod_file = getattr(module, "__file__", None)
    if not mod_file:
        return False
    return os.path.normcase(os.path.realpath(mod_file)) == os.path.normcase(os.path.realpath(expected))


class Permissions:
    """The vault, its V3 state and the live policy. survey() takes the privacy decision."""

    expanded = False
    # True only while an existing packet is checked. Its evidence passed the center check when it was
    # chosen and its bytes are pinned, so a page that shows its own topics since does not make it a copy.
    chosen = False

    def __init__(self, vault, state, *, engine_root=None):
        self.vault = Path(vault).resolve()
        self.state = Path(state).resolve()
        if engine_root is None:
            vault_abs = Path(vault).absolute()
            scripts_abs = vault_abs / ".claude" / "scripts"
            if _has_link_in_chain(vault_abs, scripts_abs):
                raise ValueError("Unsafe Beyin runtime path")
            runtime = scripts_abs.resolve()
        else:
            engine_abs = Path(engine_root).absolute()
            try:
                engine_info = engine_abs.lstat()
            except OSError as exc:
                raise ValueError("A current Beyin runtime is required") from exc
            if not stat.S_ISDIR(engine_info.st_mode) or _is_reparse(engine_info):
                raise ValueError("Unsafe Beyin runtime path")
            runtime = engine_abs.resolve()
        required = ("beyin_v3", "beyin_v3_index", "beyin_v3_jev", "beyin_v3_sync")
        for name in required:
            if not _is_safe_runtime_file(runtime / f"{name}.py"):
                raise ValueError("A current Beyin runtime is required")
        for name in required:
            existing = sys.modules.get(name)
            if existing is not None and not _same_module_file(existing, runtime / f"{name}.py"):
                raise ValueError("Conflicting Beyin runtime already loaded")

        guard_path = runtime / "beyin_v3_import_guard.py"
        guarded = False
        prev_bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        added = False
        try:
            if os.path.lexists(guard_path):
                if not _is_safe_runtime_file(guard_path):
                    raise ValueError("Unsafe Beyin import guard path")
                spec = importlib.util.spec_from_file_location("beyin_v3_import_guard", guard_path)
                if spec is not None and spec.loader is not None:
                    guard_mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(guard_mod)
                    protect = getattr(guard_mod, "protect", None)
                    if callable(protect):
                        protect(str(runtime))
                        guarded = True
            runtime_str = str(runtime)
            if runtime_str not in sys.path:
                sys.path.append(runtime_str)
                added = True
            import beyin_v3 as policy
            import beyin_v3_index as index
            import beyin_v3_jev as jev
            import beyin_v3_sync as sync
            for name, mod in (("beyin_v3", policy), ("beyin_v3_index", index),
                              ("beyin_v3_jev", jev), ("beyin_v3_sync", sync)):
                if not _same_module_file(mod, runtime / f"{name}.py"):
                    raise ValueError("Conflicting Beyin runtime already loaded")
            remote_gate = jev.remote_gate
            _parse_frontmatter = sync._parse_frontmatter
            redact_secrets = sync.redact_secrets
        except Exception:
            if added and str(runtime) in sys.path:
                sys.path.remove(str(runtime))
            raise
        else:
            if added and not guarded and str(runtime) in sys.path:
                sys.path.remove(str(runtime))
        finally:
            sys.dont_write_bytecode = prev_bytecode
        self.policy = policy
        self.index = index
        self.remote_gate = remote_gate
        self.parse = _parse_frontmatter
        self.redact = redact_secrets
        self.vault_root = self.vault

    def excluded_folders(self):
        """V3's own folder exclusions as they are now, not as the last sync applied them."""
        keys, report = self.index.exclusions(self.state, self.vault)
        return keys, self.index.root_keys(report)

    def policy_context(self):
        try:
            gate, folders = self.remote_gate(self), self.excluded_folders()
            def allowed(facts):
                # A hand-written homepage list holds plain names. V3 expects its own rows there.
                linked = [dict(source=name) for name in self._dependency_values(facts.get("homepage_dependencies"))]
                return (gate(dict(facts, homepage_dependencies=linked))
                        and not self.index.path_excluded(facts.get("source") or "", *folders))
            return allowed, self.policy.read_project_scopes(self.vault), None
        except (OSError, ValueError):
            return None, None, "invalid_remote_or_scope_policy"

    def tags(self, facts):
        """Every tag, under any spelling of the key: a list, one string, commas, spaces, # and a/b."""
        found, queue = set(), [value for key, value in facts.items() if self.policy.sensitive_fold(key).strip() in TAG_KEYS]
        while queue:
            value = queue.pop()
            if isinstance(value, (list, tuple, set, dict)):
                queue.extend(value)
            elif isinstance(value, str):
                found.update(self.policy.sensitive_fold(tag.lstrip("#").split("/", 1)[0])
                             for tag in re.split(r"[\s,;]+", value) if tag)
        return found

    def withheld(self, facts, gate):
        """Whether the owner, the remote policy or a folder exclusion keeps this note to itself."""
        keys = {self.policy.sensitive_fold(key).strip(): value for key, value in facts.items()}
        kinds = {self.policy._fold_privacy_token(str(keys.get(key, ""))) for key in ("kind", "type")}
        return bool(not gate(facts) or kinds & PRIVATE_TYPES or keys.keys() & PRIVATE_KEYS
                    or keys.get("remote_allowed", True) is not True
                    or keys.get("sensitivity", "normal") not in ("public", "internal", "normal")
                    or self.tags(facts) & PRIVATE_TAGS)

    def note(self, rel):
        path = self.vault / rel
        if self.vault not in path.parents or ".." in path.parts:
            return None
        try:
            info = path.lstat()
            if is_alias(info) or not stat.S_ISREG(info.st_mode):
                return None
            stamp = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            held = _NOTES.get(str(path))
            if held and held.stamp == stamp and held.settled:
                return held
            started = time.time_ns()
            raw = path.read_bytes()
        except OSError as err:
            if err.errno not in (errno.ENOENT, errno.ENOTDIR, errno.EINVAL, errno.ENAMETOOLONG):
                raise
            return None  # V3 can still list a path that is gone, or that this system cannot hold.
        try:
            text, readable = raw.decode("utf-8-sig"), True
        except UnicodeDecodeError:
            text, readable = _ruya3_loose(raw), False
        try:
            meta, _, _, conflict = self.parse(text)
            readable = readable and not conflict
        except (ValueError, RecursionError):
            meta, readable = {}, False
        lines = text.splitlines()
        title = meta.get("title") or meta.get("baslik") or next(
            (match[1] for line in lines[first_body_line(lines):] if (match := HEADING.match(line))), Path(rel).stem)
        found = Note(stamp, len(raw) == info.st_size and max(info.st_mtime_ns, info.st_ctime_ns) < started - 2 * 10**9,
                     sha(raw), meta, readable, bool(PRIVATE_MARK.search(text)), info.st_nlink == 1, str(title))
        _NOTES[str(path)] = found
        return found

    def file_text(self, rel):
        text = _ruya3_loose((self.vault / rel).read_bytes())
        # A canvas keeps the lines of a card in one JSON string.
        return text.replace("\\n", "\n") if rel.casefold().endswith(".canvas") else text

    def phrases(self, rel, note, *, whole=True):
        key = str(self.vault / rel), whole
        held = _PHRASES.get(key)
        if held and note.settled and held[0] == note.stamp:
            return held[1]
        names = (note.title, Path(rel).stem) if whole else ()
        found = private_phrases(self.file_text(rel), *names, whole=whole)
        if not note.readable:
            # A stray byte read as a letter hides the private words it touches; read it as no letter too.
            plain = (self.vault / rel).read_bytes().decode("utf-8", "replace")
            merged = dict(found)
            for phrase, how in private_phrases(plain, *names, whole=whole):
                merged[phrase] = min(how, merged.get(phrase, how))
            found = tuple(merged.items())
        _PHRASES[key] = note.stamp, found
        return found

    def survey(self, *, expanded=None):
        """For words that are already stored. A prompt takes its survey in Corpus.remote_session."""
        records = defaultdict(list)
        with closing(open_v3(self.state)) as db:
            for payload, in db.execute("SELECT payload FROM records"):
                record = json.loads(payload)
                if record.get("source"):
                    records[record["source"]].append(record)
        return Survey(self, self.policy_context()[0], records, Exclusions(self, core_only=True),
                      expanded=self.expanded if expanded is None else expanded)

    def scan(self, omissions, *, privacy=False):
        def unreadable(err):
            if privacy:
                raise err
            omissions["directory_error"] += 1

        for root, dirs, names in os.walk(self.vault, onerror=unreadable):
            path = Path(root)
            rel = path.relative_to(self.vault).as_posix()
            for name in dirs[:]:
                child = path / name
                child_rel = child.relative_to(self.vault).as_posix()
                parts = child_rel.split("/")
                reason = None
                try:
                    if rel == "." and CENTER_NAME.search(canonical(name)):
                        reason = "ruya_center"
                    elif is_alias(child.lstat()):
                        reason = "linked_directory"
                    elif name == ".git" and rel == ".":
                        reason = "vault_git_history"
                    elif name in (".git", "node_modules", "__pycache__"):
                        reason = "repository_or_dependency"
                    elif (child / ".git").exists():
                        reason = "nested_checkout"
                    elif privacy and parts[0].casefold() == ".trash":
                        pass  # Comparison only, never part of the search index.
                    elif parts[0].startswith(".") and not child_rel.startswith(
                            (".agents/skills", ".local-tools", ".claude/skills")) and child_rel not in (
                            ".agents", ".claude"):
                        reason = "runtime_cache_backup_or_client_state"
                except OSError:
                    if privacy and (parts[0].casefold() == ".trash" or not parts[0].startswith(".")):
                        raise
                    reason = "directory_error"
                if reason:
                    dirs.remove(name)
                    omissions[reason] += 1
            for name in sorted(names):
                subpath = path / name
                if subpath.suffix.casefold() in NOTE_SUFFIXES:
                    yield subpath.relative_to(self.vault).as_posix()

    def _dependency_values(self, value):
        if isinstance(value, str):
            return [value]
        if isinstance(value, dict):
            location = next((value.get(key) for key in ("source", "path", "ref", "note")
                             if isinstance(value.get(key), str)), None)
            return [location] if location else [""] if value else []
        if isinstance(value, list):
            try:
                return [entry for item in value for entry in self._dependency_values(item)]
            except RecursionError:
                pass  # Nested deeper than anybody can follow: an unknown origin.
        return [""] if value else []

    def identities(self, folder):
        config = folder / "remote-identities.json"
        hard, aliases = [Path.home().name, os.environ.get("USERNAME", "")], []
        if config.exists():
            info = config.lstat()
            if is_alias(info) or info.st_size > 16384 or not stat.S_ISREG(info.st_mode):
                raise ValueError("invalid_identity_policy")
            contents = json.loads(config.read_text(encoding="utf-8-sig"))
            if not isinstance(contents, dict) or set(contents) - {"hard", "aliases"}:
                raise ValueError("invalid_identity_policy")
            for field, values in (("hard", hard), ("aliases", aliases)):
                if field in contents and not isinstance(contents[field], list):
                    raise ValueError("invalid_identity_policy")
                values.extend(list_strings(contents.get(field)))

        def pattern(values):
            words = "|".join(re.escape(value) for value in sorted(set(values), key=lambda value: (-len(value), value))
                             if 2 < len(value) < 120)
            return re.compile(r"(?i)(?<!\w)(?:" + words + r")(?!\w)") if words else None

        return pattern(hard), pattern(aliases)

    def file_bytes(self, rel):
        path = self.vault / rel
        if path == self.vault or self.vault not in path.parents or ".." in Path(rel).parts:
            raise ValueError("outside_vault")
        for parent in (path, *path.parents):
            if parent == self.vault:
                break
            if is_alias(parent.lstat()):
                raise ValueError("alias")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("noncanonical_file")
        with path.open("rb") as stream:
            start_info = os.fstat(stream.fileno())
            raw = stream.read()
            end_info = os.fstat(stream.fileno())
        current = path.lstat()
        # Windows handle.stat and path.lstat expose different change/creation times.
        if (not all(os.path.samestat(info, item) for item in (start_info, end_info, current))
                or len({(item.st_size, item.st_mtime_ns)
                        for item in (info, start_info, end_info, current)}) != 1
                or info.st_ctime_ns != current.st_ctime_ns
                or start_info.st_ctime_ns != end_info.st_ctime_ns):
            raise ValueError("source_changed_during_read")
        return raw


class Corpus(Permissions):
    @property
    def expanded(self):
        # Daily readers share candidate generation with Jev and never expand.
        return False

    def __init__(self, vault, state, index_path, *, engine_root=None, history=None):
        super().__init__(vault, state, engine_root=engine_root)
        self.index_path = Path(index_path).resolve()
        self.history = Path(history) if history is not None else self.index_path.parent
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.index_path, timeout=30)
        self.db.row_factory = sqlite3.Row
        self._add_fold(self.db)
        self.db.execute("PRAGMA foreign_keys=ON")
        try:
            values = dict(self.db.execute("SELECT name,value FROM settings WHERE name IN ('key','schema')"))
        except sqlite3.OperationalError as err:
            if "no such table" not in str(err):
                raise
            values = {}
        if not values:
            self._initialize()
            values = dict(self.db.execute("SELECT name,value FROM settings WHERE name IN ('key','schema')"))
        if values.get("schema") != str(SCHEMA):
            raise ValueError("Unsupported corpus index schema")
        self.key = bytes.fromhex(values["key"])
        self.exclusions = Exclusions(self)
        marker = self.db.execute("SELECT value FROM settings WHERE name='policy'").fetchone()
        self.ready = bool(marker and marker[0] == self._policy_key())

    def _policy_key(self):
        return encoded((INDEX_POLICY, self.expanded, self.__class__.__name__))

    def _initialize(self):
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS docs (
                id TEXT PRIMARY KEY, locator TEXT UNIQUE, path TEXT, area TEXT, kind TEXT,
                sha TEXT, policy_sha TEXT, reason TEXT, title TEXT, date TEXT, tags TEXT, links TEXT,
                event TEXT, derived INTEGER, body_start INTEGER, lines INTEGER, source_key TEXT,
                record_id TEXT, record_signature TEXT
            );
            CREATE TABLE IF NOT EXISTS fragments (
                id TEXT PRIMARY KEY, doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
                section TEXT, start INTEGER, end INTEGER, offset INTEGER, stop INTEGER
            );
            CREATE INDEX IF NOT EXISTS by_document ON fragments (doc_id, start, offset);
            CREATE INDEX IF NOT EXISTS by_area ON docs (area);
            CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(id UNINDEXED, title, body);
            CREATE VIRTUAL TABLE IF NOT EXISTS remote_terms USING fts5(id UNINDEXED, title, body);
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('key', ?)", (secrets.token_hex(32),))
            self.db.execute("INSERT OR IGNORE INTO settings VALUES ('schema', ?)", (str(SCHEMA),))

    def close(self):
        self.db.close()

    @contextmanager
    def read_only(self):
        """Use a fresh thread-owned connection for a final pre-dispatch validation."""
        instance = copy(self)
        instance.db = sqlite3.connect(self.index_path.as_uri() + "?mode=ro", uri=True, timeout=10)
        instance.db.row_factory = sqlite3.Row
        self._add_fold(instance.db)
        try:
            instance.db.execute("BEGIN")
            yield instance
        finally:
            instance.db.close()

    @staticmethod
    def _add_fold(db):
        # SQLite lower() and LIKE fold ASCII only; "Ş" in a file name would never meet its link.
        db.create_function("fold", 1, fold, deterministic=True)

    @staticmethod
    def signature(record):
        return sha(encoded(record).encode())

    def opaque(self, purpose, value):
        return purpose + hmac.new(self.key, (purpose + "\0" + value).encode("utf-8"),
                                  "sha256").hexdigest()[:32]

    def _identities(self):
        return self.identities(self.index_path.parent)

    def remote_reason(self, rel, area, metadata, raw_text, raw_hash, record, policy_context, *, links=()):
        gate, scopes, error = policy_context
        if error:
            return error
        if area in LOCAL_AREAS or (not self.expanded and area in {"body", "mind", "private_vault"}):
            return "personal_or_structured_area"
        if not self.expanded and area == "companion" and PRIVATE_COMPANION.search(Path(rel).stem):
            return "companion_identity_or_session_state"
        mixed_log = self.expanded and area == "companion"
        if (CORE_NAME.search(canonical(Path(rel).stem))
                or self.exclusions.echoes(raw_text, self.exclusions.core)
                or not mixed_log and (CENTER_NAME.search(unquote(raw_text))
                    or self.exclusions.echoes(raw_text, self.exclusions.center)
                    or any(CORE_NAME.search(Path(source_name(link)).stem) for link in note_links(raw_text)))):
            return "identity_or_center_copy"
        if rel.split("/")[0].startswith(".") or self.policy.sensitive_excluded(Path(rel).stem):
            return "sensitive_path"
        if self.policy.sensitive_source(rel):
            return "sensitive_path"
        if not record or record.get("source_sha256") != raw_hash:
            return "missing_or_stale_v3_evidence"
        combined = {**record, **metadata, "source": rel}
        # The live metadata may tighten the index record, never relax it.
        for facts in (metadata, record, combined):
            normal_keys = {self.policy.sensitive_fold(key): val for key, val in facts.items()}
            if (self.policy._untrusted(facts) or self.withheld(dict(facts, source=rel), gate)
                    or (not self.expanded and scopes and self.policy.record_scope(dict(facts, source=rel), scopes) is not None)
                    or (not self.expanded and not scopes and bool(facts.get("project")))
                    or self.policy._fold_privacy_token(str(facts.get("kind", ""))) in REMOTE_BLOCK_TYPES
                    or self.policy._fold_privacy_token(str(facts.get("type", ""))) in REMOTE_BLOCK_TYPES
                    or str(facts.get("tur", "")).lower().startswith("yakala")
                    or set(normal_keys).intersection(REMOTE_BLOCK_KEYS)
                    or ("kaynak_guveni" in normal_keys and normal_keys["kaynak_guveni"] not in
                        ("guvenilir", "güvenilir", "trusted", "public", "internal"))
                    or "untrusted" in self.tags(facts)):
                return "metadata_scope_or_remote_policy"
        if not metadata and raw_text.startswith("---"):
            return "ambiguous_metadata"
        topic = " ".join((rel, str(metadata.get("title", "")), str(metadata.get("tags", ""))))
        if OPT_OUT.search(raw_text) or PERSONAL.search(rel) or PERSONAL_TOPIC.search(topic):
            return "inline_opt_out_or_personal_path"
        return ""

    def _withheld_lines(self, lines, hard, rel="", survey=None):
        whole = "\n".join(lines)
        result, count = self.redact(whole, self.state)
        blocked = {i for i, line in enumerate(lines)
                   if PERSONAL.search(line) or PERSONAL_TOPIC.search(line) or ACCESS_RISK.search(line) or (hard and hard.search(line))}
        if count:
            redacted = result.split("\n")
            if len(redacted) != len(lines):
                return set(range(len(lines)))
            blocked.update(i for i, (raw, masked) in enumerate(zip(lines, redacted)) if raw != masked)
        return blocked | self.exclusions.private_lines(
            lines, lambda line: self.exclusions.restricted_link(line) or bool(survey and survey.private_link(rel, line)))

    def label(self, doc_id, value, session):
        hard, _ = session[4]
        if (self.exclusions.protected(value) or PERSONAL.search(value)
                or PERSONAL_TOPIC.search(value) or ACCESS_RISK.search(value) or (hard and hard.search(value))
                or self.redact(value, self.state)[1]):
            return ""
        return (self.safe_line(doc_id, value, session) or "")[:180]

    def _analyze(self, locator, rel, raw, raw_hash, record_id, record, policy_context, synthetic, identities):
        area = "receipt" if synthetic == "receipts" else area_for(rel) if not synthetic else "v3_record"
        lines = physical_lines(raw)
        text = "\n".join(lines)
        body_start = first_body_line(lines)
        invalid = False
        try:
            meta, _, _, invalid = self.parse(text)
        except (ValueError, RecursionError):
            meta, invalid = {}, True
        if synthetic:
            meta = record
        combined = dict(record or {}, **meta)
        links = note_links(text)
        reason = ("local_record" if synthetic else "unusable_frontmatter" if invalid else
                  self.remote_reason(rel, area, meta, text, raw_hash, record, policy_context, links=links))
        if area in {"runtime", "receipt", "daily", "connections"} or rel.startswith("."):
            derived = True
        else:
            derived = bool(combined.get("generated") or combined.get("chat_trace")
                           or "ruya" in self.policy.sensitive_fold(Path(rel).stem) and
                           area == "project" or synthetic)
        title = str(combined.get("title") or combined.get("baslik") or
                    next((match[1] for line in lines[body_start:] if (match := HEADING.match(line))),
                         Path(rel).stem))
        kind = str(combined.get("kind") or combined.get("type") or area)
        stamp = next((str(combined[key]) for key in ("modified", "updated_at", "created", "created_at", "date")
                      if combined.get(key)), "")
        if not stamp and not synthetic:
            match = re.search(r"\d{4}-\d{2}-\d{2}", rel)
            stamp = match[0] if match else ""
        event = combined.get("event_id")
        row = dict(id=self.opaque("d_", locator), locator=locator, path=rel, kind=kind, area=area,
                   sha=raw_hash, reason=reason, title=title, date=stamp,
                   tags=encoded(list_strings(combined.get("tags"))),
                   links=encoded(links),
                   event=self.opaque("e_", str(event)) if event else "",
                   derived=int(derived), body_start=body_start, lines=len(lines), source_key=synthetic,
                   record_id=record_id, record_signature=self.signature(record))
        if identities is None and not reason:
            row["reason"] = reason = "invalid_identity_policy"
        blocked = set() if reason else self._withheld_lines(lines, identities[0])
        if not reason and not any(line.strip() for i, line in enumerate(lines[body_start:], body_start)
                                  if i not in blocked):
            row["reason"] = "no_clean_body"
        return row, lines, blocked

    def _remove_doc(self, doc_id):
        # Avoid a pair of full-text scans for every newly indexed document.
        if not self.db.execute("SELECT 1 FROM docs WHERE id=?", (doc_id,)).fetchone():
            return
        for table in ("terms", "remote_terms"):
            self.db.execute(f"DELETE FROM {table} WHERE id IN (SELECT id FROM fragments WHERE doc_id=?)",
                            (doc_id,))
        self.db.execute("DELETE FROM docs WHERE id=?", (doc_id,))

    def _store(self, row, lines, blocked, identities):
        doc_id = row["id"]
        self._remove_doc(doc_id)
        columns = ", ".join(row)
        inputs = ", ".join("?" for _ in row)
        self.db.execute(f"INSERT INTO docs ({columns}) VALUES ({inputs})", tuple(row.values()))
        duplicates = Counter()
        for section, start, end, offset, stop in block_ranges(lines, row["body_start"]):
            text = fragment(lines, start, end, offset, stop)
            signature = sha((section + "\0" + text).encode())
            duplicates[signature] += 1
            identity = self.opaque("p_", f"{doc_id}:{signature}:{duplicates[signature]}")
            self.db.execute("INSERT INTO fragments VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (identity, doc_id, section, start, end, offset, stop))
            values = (identity, self.policy.sensitive_fold(row["title"] + " " + section),
                      self.policy.sensitive_fold(text))
            self.db.execute("INSERT INTO terms VALUES (?, ?, ?)", values)
            if not row["reason"]:
                # Link labels and destinations are never remote lexical signals until resolved.
                # Unresolved lines are still recoverable through authorized semantic candidates.
                heading = row["title"] + " " + section
                hard, aliases = identities
                safe_title = "" if (LINK_RE.search(heading) or PERSONAL.search(heading)
                                    or PERSONAL_TOPIC.search(heading) or ACCESS_RISK.search(heading)
                                    or (hard and hard.search(heading)) or self.redact(
                                        heading, self.state)[1]) else values[1]
                safe_body = "\n".join(fragment(lines, i, i + 1, offset, stop) for i in range(start, end)
                                      if i not in blocked and not LINK_RE.search(lines[i]))
                if aliases:
                    safe_title = self.policy.sensitive_fold(aliases.sub("[operator]", safe_title))
                    safe_body = aliases.sub("[operator]", safe_body)
                if safe_body.strip():
                    self.db.execute("INSERT INTO remote_terms VALUES (?, ?, ?)",
                                    (identity, safe_title, self.policy.sensitive_fold(safe_body)))

    def synthetic_bytes(self, record):
        return json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")

    def refresh(self):
        self.generated_baseline = {}
        start_time = time.perf_counter()
        self.exclusions = Exclusions(self,save=True)
        self.ready = False
        records, receipts = lookup_rows(self.state)
        by_path = defaultdict(list)
        for rec_id, rec in records:
            if rec.get("source"):
                by_path[rec["source"]].append((rec_id, rec))
        context = self.policy_context()
        try:
            identities = self._identities()
        except (OSError, ValueError):
            identities = None
        # Include current settings, including a malformed file's marker, in incremental invalidation.
        settings = {}
        for name in (".beyin-remote.json", ".beyin-projects.json"):
            try:
                settings[name] = sha(self.file_bytes(name))
            except (OSError, ValueError):
                settings[name] = None
        try:
            secret_patterns = self.state / "secret-patterns.txt"
            settings["secret-patterns"] = (secret_patterns.stat().st_mtime_ns, secret_patterns.stat().st_size)
        except OSError:
            settings["secret-patterns"] = None
        try:
            settings["excluded-folders"] = [sorted(names) for names in self.excluded_folders()]
        except (OSError, ValueError):
            settings["excluded-folders"] = None
        settings["identity-patterns"] = None if identities is None else [
            pattern.pattern if pattern else "" for pattern in identities]
        # V3 reads credential policy itself on every outward operation.
        policy_sha = sha(encoded((self._policy_key(), settings, context[2],
                                  sorted(self.exclusions.core))).encode())
        stats = defaultdict(Counter)
        omissions, operations = Counter(), Counter()
        hit_paths, seen, receipt_events = set(), set(), set()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            marker = self.db.execute("SELECT value FROM settings WHERE name='policy'").fetchone()
            if not marker or marker[0] != self._policy_key():
                # Rebuild both projections in the same transaction. Keep stable IDs
                # and the previous committed inventory until the new snapshot succeeds.
                self.db.execute("DELETE FROM terms")
                self.db.execute("DELETE FROM remote_terms")
                self.db.execute("DELETE FROM docs")
            previous = {row["locator"]: row for row in self.db.execute("SELECT * FROM docs")}

            def ingest(locator, rel, raw, rec_id, rec, synthetic=""):
                group = stats["receipt" if synthetic == "receipts" else
                              "v3_record" if synthetic else area_for(rel)]
                group["read"] += 1
                self.exclusions.track(self, locator, rel, raw, rec)
                if locator in self.exclusions.omitted:
                    group["excluded"] += 1
                    return
                raw_hash = sha(raw)
                old = previous.get(locator)
                record_signature = self.signature(rec)
                if (old and old["sha"] == raw_hash and old["policy_sha"] == policy_sha and
                        old["record_signature"] == record_signature and old["record_id"] == rec_id):
                    row = old
                    operations["unchanged"] += 1
                else:
                    try:
                        row, lines, blocked = self._analyze(locator, rel, raw, raw_hash, rec_id, rec,
                                                            context, synthetic, identities)
                    except UnicodeDecodeError:
                        group["errors"] += 1
                        group["reason:invalid_utf8"] += 1
                        return
                    row["policy_sha"] = policy_sha
                    self._store(row, lines, blocked, identities)
                    operations["changed" if old else "added"] += 1
                seen.add(locator)
                if row["event"]:
                    receipt_events.add(row["event"])
                group["indexed"] += 1
                if row["reason"]:
                    group["local_only"] += 1
                    group["reason:" + row["reason"]] += 1
                else:
                    group["remote_document_candidates"] += 1

            for rel in self.scan(omissions):
                group = stats[area_for(rel)]
                group["total"] += 1
                try:
                    raw = self.file_bytes(rel)
                except (OSError, ValueError) as err:
                    group["errors"] += 1
                    group["reason:" + (str(err) if isinstance(err, ValueError) else "source_read_error")] += 1
                    continue
                # Local change detection only, never add excluded files to model inputs.
                self.generated_baseline[rel] = sha(raw)
                registered = by_path[rel]
                if registered:
                    hit_paths.add(rel)
                    group["v3_records_mapped"] += len(registered)
                rec_id, rec = registered[0] if len(registered) == 1 else ("", None)
                ingest("file:" + rel, rel, raw, rec_id, rec)
            for rec_id, rec in records:
                rel = rec.get("source", "")
                if rel not in hit_paths:
                    group = stats["v3_record"]
                    group["total"] += 1
                    ingest("records:" + rec_id, rel, self.synthetic_bytes(rec), rec_id, rec, "records")
            for rec_id, rec in receipts:
                group = stats["receipt"]
                group["v3_records"] += 1
                event = rec.get("event_id")
                if event and self.opaque("e_", str(event)) in receipt_events:
                    group["v3_records_mapped"] += 1
                    # Duplicate renderings, and the canonical V3 row, share this evidence identity.
                    continue
                group["total"] += 1
                ingest("receipts:" + rec_id, "", self.synthetic_bytes(rec), rec_id, rec, "receipts")
            # Remove transitive copies before committing the index transaction.
            for locator in self.exclusions.resolve() & seen:
                self._remove_doc(self.opaque("d_", locator))
                operations["excluded_derivatives"] += 1
            for locator in previous.keys() - seen:
                self._remove_doc(previous[locator]["id"])
                operations["removed"] += 1
            for row in self.db.execute("""
                SELECT area, count(DISTINCT docs.id), count(fragments.id)
                FROM docs LEFT JOIN fragments ON fragments.doc_id = docs.id WHERE fragments.id IS NOT NULL
                GROUP BY area
            """):
                stats[row[0]]["searchable"], stats[row[0]]["chunks"] = row[1:]
            for group in stats.values():
                group["unsearchable"] = group["total"] - group["searchable"]
            result = dict(areas={area: dict(values) for area, values in sorted(stats.items())},
                          skipped_directories=dict(omissions), operations=dict(operations),
                          v3_records=len(records), v3_receipts=len(receipts),
                          seconds=round(time.perf_counter() - start_time, 3))
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('inventory', ?)", (encoded(result),))
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('policy', ?)", (self._policy_key(),))
        self.ready = True
        return result

    def inventory(self):
        row = self.db.execute("SELECT value FROM settings WHERE name='inventory'").fetchone()
        return json.loads(row[0]) if row else {}

    def _source_now(self, doc):
        """Resolve only an indexed identity and return the exact current source bytes."""
        try:
            if not self.ready or CENTER_NAME.search(doc["path"]):
                return None
            if doc["source_key"]:
                with closing(open_v3(self.state)) as db:
                    table = doc["source_key"]
                    if table not in {"records", "receipts"}:
                        return None
                    current = db.execute(f"SELECT payload FROM {table} WHERE id=?",
                                         (doc["record_id"],)).fetchone()
                if not current:
                    return None
                raw = self.synthetic_bytes(json.loads(current[0]))
            else:
                raw = self.file_bytes(doc["path"])
            if sha(raw) == doc["sha"]:
                return physical_lines(raw)
        except (OSError, ValueError, sqlite3.Error):
            pass
        return None

    def remote_session(self):
        """New call boundary. Policy/record permissions are never stored for reuse across calls."""
        policy_context = self.policy_context()
        self.exclusions = Exclusions(self)
        try:
            identities = self._identities()
        except (OSError, ValueError):
            identities = None
        catalog = defaultdict(list)
        try:
            with closing(open_v3(self.state)) as db:
                for key, payload in db.execute("SELECT id,payload FROM records"):
                    record = json.loads(payload)
                    if record.get("source"):
                        catalog[record["source"]].append((key, record))
        except (OSError, ValueError, sqlite3.Error):
            catalog.clear()
        survey = Survey(self, policy_context[0], {rel: [rec for _,rec in rows] for rel,rows in catalog.items()},
                        self.exclusions, expanded=self.expanded)
        return policy_context, catalog, {}, {}, identities, survey

    def _live_remote(self, doc, session):
        context, records, checks, exclusions, identities, survey = session
        if doc["id"] in checks:
            return checks[doc["id"]]
        checks[doc["id"]] = None
        if (not self.ready or doc["reason"] or doc["source_key"] or identities is None
                or not survey.shareable(doc["path"])):
            return None
        current = self._source_now(doc)
        paired = records[doc["path"]]
        if (current is None or len(paired) != 1 or paired[0][0] != doc["record_id"]
                or self.signature(paired[0][1]) != doc["record_signature"]):
            return None
        text = "\n".join(current)
        try:
            meta, _, _, invalid = self.parse(text)
            if not invalid and not self.remote_reason(doc["path"], doc["area"], meta, text, doc["sha"],
                                                      paired[0][1], context):
                dependencies = [entry for source in (meta, paired[0][1])
                                for key in LINKED_KEYS
                                for entry in self._dependency_values(source.get(key))]
                if all(self._known_dependency(doc, entry, session) for entry in dependencies):
                    exclusions[doc["id"]] = self._withheld_lines(current, identities[0], doc["path"], survey)
                    checks[doc["id"]] = current
        except (OSError, ValueError, RecursionError):
            return None
        return checks[doc["id"]]

    def _known_dependency(self, doc, entry, session):
        destinations = self._link_targets(doc, entry.strip().removeprefix("[[").removesuffix("]]"))
        return len(destinations) == 1 and self._live_remote(destinations[0], session) is not None

    def remote_line_blocked(self, doc_id, number, session):
        return number - 1 in session[3].get(doc_id, ())

    def _doc(self, identity):
        return self.db.execute("SELECT * FROM docs WHERE id=?", (identity,)).fetchone()

    def _fragment(self, identity):
        return self.db.execute("SELECT * FROM fragments WHERE id=?", (identity,)).fetchone()

    def _evidence(self, doc):
        return dict(doc_id=doc["id"], version=self.opaque("v_", doc["sha"]), source_hash=doc["sha"],
                    path=doc["path"], area=doc["area"], derived=bool(doc["derived"]), event=doc["event"],
                    v3_record_id=doc["record_id"], representation=doc["source_key"] or "file")

    def _chunk(self, doc, row, lines):
        evidence = dict(self._evidence(doc), start=row["start"] + 1, end=row["end"],
                        offset=row["offset"], stop=row["stop"])
        return Chunk(
            row["id"], doc["id"], doc["path"], doc["title"], row["section"],
            row["start"] + 1, row["end"], fragment(lines, row["start"], row["end"], row["offset"], row["stop"]),
            doc["sha"], doc["kind"], doc["date"], tuple(json.loads(doc["links"])),
            tuple(json.loads(doc["tags"])), evidence
        )

    def _safe_text(self, chunk, lines, session):
        clean = []
        for number in range(chunk.start, chunk.end + 1):
            original = lines[number - 1]
            scanned = self.safe_line(chunk.doc_id, original, session)
            if scanned is None or self.remote_line_blocked(chunk.doc_id, number, session):
                clean.append("")
            elif chunk.evidence["stop"] is None:
                clean.append(scanned)
            else:
                clean.append(scanned[chunk.evidence["offset"]:chunk.evidence["stop"]]
                             if scanned == original else "")
        return "\n".join(clean)

    def _safe_chunk(self, chunk, lines, session):
        return replace(chunk, path="", source_hash="", links=(), tags=(), kind="",
                       text=self._safe_text(chunk, lines, session), title=self.label(chunk.doc_id, chunk.title, session),
                       section=self.label(chunk.doc_id, chunk.section, session),
                       date=chunk.date if re.fullmatch(r"\d{4}-\d{2}-\d{2}", chunk.date) else "",
                       evidence=public_evidence(chunk.evidence))

    def candidate_ids(self):
        """Coarse lexical/index permission. Only final serialization may confirm access."""
        if not self.ready:
            return set()
        return {row[0] for row in self.db.execute("SELECT id FROM remote_terms")}

    def chunks(self, remote=False):
        session = self.remote_session() if remote else None
        for doc in self.db.execute("SELECT * FROM docs ORDER BY locator"):
            lines = self._live_remote(doc, session) if remote else self._source_now(doc)
            if lines is None:
                continue
            for row in self.db.execute("SELECT * FROM fragments WHERE doc_id=? ORDER BY start,offset",
                                       (doc["id"],)):
                chunk = self._chunk(doc, row, lines)
                yield self._safe_chunk(chunk, lines, session) if remote else chunk

    def open_text(self):
        """Passage text as a prompt could show it now, by ID. The local E5 worker gets nothing else."""
        session, found = self.remote_session(), {}
        for doc in self.db.execute("SELECT * FROM docs WHERE reason='' ORDER BY locator"):
            lines = self._live_remote(doc, session)
            for row in self.db.execute("SELECT * FROM fragments WHERE doc_id=?", (doc["id"],)) if lines else ():
                text = self._safe_text(self._chunk(doc, row, lines), lines, session)
                if text.strip():
                    found[row["id"]] = text
        return found

    def get_chunk(self, identity, remote=False, *, session=None):
        row = self._fragment(identity)
        if row is None:
            return None
        doc = self._doc(row["doc_id"])
        if doc is None:
            return None
        if remote:
            session = session or self.remote_session()
            lines = self._live_remote(doc, session)
        else:
            lines = self._source_now(doc)
        if lines is None:
            return None
        chunk = self._chunk(doc, row, lines)
        return self._safe_chunk(chunk, lines, session) if remote else chunk

    def _fts_ids(self, query, limit, remote):
        tokens = list(dict.fromkeys(re.findall(r"[^\W_]+", self.policy.sensitive_fold(query))))[:24]
        if not tokens or limit < 1:
            return []
        phrase = " OR ".join(f'"{token}"' + ("*" if len(token) >= 5 else "") for token in tokens)
        table = "remote_terms" if remote else "terms"
        return [row["id"] for row in self.db.execute(
            f"SELECT id FROM {table} WHERE {table} MATCH ? ORDER BY bm25({table}, 0, 2, 1), id LIMIT ?",
            (phrase, limit))]

    def search(self, query, limit=12, remote=False, *, session=None):
        if limit <= 0:
            return []
        session = (session or self.remote_session()) if remote else None
        hits = []
        tokens = re.findall(r"[^\W_]+", self.policy.sensitive_fold(query))
        for identity in self._fts_ids(query, limit * 4, remote):
            chunk = self.get_chunk(identity, remote, session=session)
            if remote and chunk:
                # A line withheld since the last refresh must not answer through its neighbours either.
                shown = self.policy.sensitive_fold(" ".join((chunk.title, chunk.section, chunk.text)))
                if not any(token in shown for token in tokens):
                    continue
            if chunk and chunk.text.strip():
                hits.append(chunk)
                if len(hits) >= limit:
                    break
        return hits

    def _get_lines(self, doc_id, remote, session):
        doc = self._doc(doc_id)
        if doc is None:
            return None, None
        lines = self._live_remote(doc, session or self.remote_session()) if remote else self._source_now(doc)
        return doc, lines

    def read(self, doc_id, start=1, limit=100, remote=False, *, offset=0, session=None):
        session = (session or self.remote_session()) if remote else None
        doc, lines = self._get_lines(doc_id, remote, session)
        if lines is None:
            return None
        index = max(start - 1, doc["body_start"] if remote else 0)
        page, used, next_offset = [], 0, 0
        while index < len(lines) and len(page) < limit:
            source_line = lines[index]
            if remote:
                clean = self.safe_line(doc_id, source_line, session)
                if self.remote_line_blocked(doc_id, index + 1, session):
                    clean = None
            else:
                clean = source_line
            if clean is None:
                page.append(dict(number=index + 1, withheld=True))
                index += 1
                offset = 0
                continue
            text = clean[offset:]
            remaining = PAGE_CHARS - used
            if not remaining:
                break
            page.append(dict(number=index + 1, offset=offset, text=text[:remaining]))
            if len(text) > remaining:
                next_offset = offset + remaining
                break
            index += 1
            offset = 0
            used += len(text) + 1
            if used >= PAGE_CHARS:
                break
        evidence = self._evidence(doc)
        return dict(doc_id=doc_id, title=self.label(doc_id, doc["title"], session) if remote else doc["title"],
                    kind="" if remote else doc["kind"],
                    date=doc["date"] if not remote or re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc["date"]) else "",
                    lines=page, next_start=index + 1 if index < len(lines) else None,
                    next_offset=next_offset, total_lines=len(lines),
                    evidence=public_evidence(evidence) if remote else evidence)

    def _link_targets(self, doc, target):
        """Exact wiki name or relative path match; ambiguous names stay ambiguous."""
        link = path_link(target)
        if not link:
            return []
        rel = Path(doc["path"]).parent / link
        try:
            normalized = Path(os.path.normpath(rel)).as_posix()
            if normalized.startswith(("../", "/")) or ":" in normalized:
                return []
        except ValueError:
            return []
        as_paths = {fold(normalized), fold(link).lstrip("/")}
        if Path(link).suffix.casefold() not in NOTE_SUFFIXES:
            as_paths.update(path + ".md" for path in tuple(as_paths))
        docs = list(self.db.execute("SELECT * FROM docs WHERE fold(path) IN (%s)" %
                                    ", ".join("?" for _ in as_paths), tuple(as_paths)))
        if docs or "/" in link or "\\" in link:
            return docs
        name = fold(Path(link).name).removesuffix(".md")
        # The dot of "26.12 toplantısı" starts no extension: a note titled "26" is not meant.
        title = Path(link).stem if FILE_SUFFIX.fullmatch(Path(link).suffix.casefold()) else Path(link).name
        rows = list(self.db.execute("SELECT * FROM docs WHERE fold(title)=fold(?) OR fold(path) LIKE ?",
                                    (title, "%/" + name + ".md")))
        # The file of that name is meant, not another note with the same title.
        return [row for row in rows if fold(Path(row["path"]).stem) == name] or rows

    def safe_line(self, doc_id, line, session):
        """Preserve plain source text and suppress lines with unverifiable linked provenance."""
        doc = self._doc(doc_id)
        if doc is None:
            return None
        matches = list(LINK_RE.finditer(line))
        for match in matches:
            targets = self._link_targets(doc, match[1] or match[2])
            if len(targets) != 1 or self._live_remote(targets[0], session) is None:
                return None
        line = unlinked(line)
        if "[[" in line or re.search(r"\]\s*\(", line) or re.search(r"<(?:img|a|iframe)\b", line, re.I):
            return None
        hard, aliases = session[4]
        if PERSONAL.search(line) or PERSONAL_TOPIC.search(line) or ACCESS_RISK.search(line) or (hard and hard.search(line)):
            return None
        return aliases.sub("[operator]", line) if aliases else line

    def related(self, doc_id, limit=20, remote=False, *, session=None):
        session = (session or self.remote_session()) if remote else None
        doc, lines = self._get_lines(doc_id, remote, session)
        if lines is None:
            return None
        candidates = {}
        for target in json.loads(doc["links"]):
            for candidate in self._link_targets(doc, target):
                candidates[candidate["id"]] = (candidate, "linked")
        for candidate in self.db.execute("SELECT * FROM docs WHERE links <> '[]' AND id <> ?", (doc_id,)):
            names = {Path(doc["path"]).stem.casefold(), doc["title"].casefold()}
            if any(Path(path_link(link)).stem.casefold() in names for link in json.loads(candidate["links"])):
                for link in json.loads(candidate["links"]):
                    matches = self._link_targets(candidate, link)
                    if any(target["id"] == doc_id for target in matches):
                        candidates.setdefault(candidate["id"], (candidate, "backlink"))
                        break
        results = []
        for candidate, relation in candidates.values():
            current = self._live_remote(candidate, session) if remote else self._source_now(candidate)
            if current is not None and candidate["id"] != doc_id:
                evidence = self._evidence(candidate)
                title = self.label(candidate["id"], candidate["title"], session) if remote else candidate["title"]
                results.append(dict(doc_id=candidate["id"], title=title, relation=relation,
                                    evidence=public_evidence(evidence) if remote else evidence))
                if len(results) >= limit:
                    break
        return results

    def nearby(self, chunk_id, radius=2, remote=False, *, session=None):
        session = (session or self.remote_session()) if remote else None
        chunk = self._fragment(chunk_id)
        if chunk is None:
            return None
        doc, lines = self._get_lines(chunk["doc_id"], remote, session)
        if lines is None:
            return None
        rows = list(self.db.execute("SELECT * FROM fragments WHERE doc_id=? ORDER BY start,offset", (doc["id"],)))
        index = next(i for i, row in enumerate(rows) if row["id"] == chunk_id)
        chunks = [self._chunk(doc, row, lines) for row in rows[max(0, index - radius):index + radius + 1]]
        return [self._safe_chunk(chunk, lines, session) for chunk in chunks] if remote else chunks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vault", required=True, type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("action", choices=("refresh", "inventory"))
    options = parser.parse_args()
    corpus = Corpus(options.vault, options.state, options.index)
    try:
        result = corpus.refresh() if options.action == "refresh" else corpus.inventory()
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        corpus.close()


if __name__ == "__main__":
    main()
