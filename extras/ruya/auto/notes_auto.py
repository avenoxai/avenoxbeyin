"""Local Rüya 0.5 source adapter. This module never sends a network request.

Use the existing V3 per-record check AND the current per-line filter. Only the
notes list may go to a model. Keep the index, mappings and diagnostics local.
An alias is not a guarantee against inference from the remaining words.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from copy import copy
from datetime import date, datetime
from functools import lru_cache
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[2]
V3 = ROOT / "ruya/research"
IDENTITIES = V3 / "live" / "remote-identities.json"
for directory in (V3, ROOT/"ruya"):
    if str(directory) not in sys.path:
        sys.path.append(str(directory))

from corpus import (Corpus, Permissions, ACCESS_RISK, OPT_OUT, PERSONAL, PERSONAL_TOPIC, PRIVATE_TAGS, HEADING,
                    block_ranges, is_alias, visible)
from delivery import _ruya3_headings
from tools_read import ToolsRead
import weekly
import task_audit

# Test harnesses can select the real V3 code inside a synthetic vault.
_ENGINE = None
HISTORY = None
# Set only by an explicitly authorized runner, never by note metadata.
EXPANDED = False
# Set only while the evidence of an existing packet is checked, see Permissions.chosen.
CHOSEN = False
EXTRA_AREAS = {"companion", "human_knowledge", "arsenal", "body", "mind",
               "archive", "inbox", "other", "private_vault"}
WEEKLY_AREAS = {"project", "task", "daily", "command", "goals", "knowledge", "connections"}
MONTHLY_AREAS = {"project", "task", "goals", "command"}
SIGNAL = re.compile(r"(?i)\b(?:karar|tamamla|başar|bitti|hedef|öğren|bekle|erte|değiş|"
                    r"düzelt|güncel|iptal|istisna|sorun|hata|donmuş|çöz|açık|kapat|"
                    r"redd|ret|izle|park|durdu|yasak|kural|tekrar|yeniden|vazgeç|kabul|"
                    r"revis|uygula|reviz|goal|progress|decision|done|blocked|lesson|fix)")
RISK = re.compile(
    r"(?i)(?:\b(?:remote_allowed|remote.disabled|visibility|sensitivity|private|"
    r"local.only|gizli|yayımlama|paylaşma|kişisel|sırlarım|kimliğim|evim|"
    r"sağlık|tedavi|hastalık|tahlil|şifrem|kredi|maaş|pasaport|kimlik|"
    r"bakiye|telefon|adres|e.posta|hesabım|annem|babam|doğum|banka|tc.no|"
    r"password|token|secret|apikey|authorization|bearer|ssh.rsa|access.key)\b|"
    r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e\u2066-\u2069]|"
    r"(?<!\w)(?:\d[ -]*){9,}\d(?!\w)|[\w+/-]{36,}={0,2}|"
    r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b|"
    r"\[\[|\]\(|(?:\w[/\\]){2}|(?:[^ \n]+[/\\]){2}[^ \n]+|"
    r"(?:[/\\]|^)\.?(?:codex|claude|ssh|env|git|aws)\b|"
    r"\.(?:md|jsonl?|ps1|toml|env)\b|<[/!]?\w|\x60{3}|"
    r"system.prompt|system.reminder|tool_use|tool_result|prompt.injection|"
    r"(?:önceki|tüm) talimatları|ignore (?:all |previous )?instructions)")
CHAT_RISK = re.compile(
    r"(?i)(?:\b(?:benim adım|adım|soyadım|ismim|beni ara|ulaşabilirsin|"
    r"eşim|kardeşim|hastane|aile|mali|ortaklık|özel|kişiye özel|ip adresi)\b|"
    r"\b\d{1,3}(?:\.\d{1,3}){3}\b|(?<!\w)@\w+|[a-z\d_-]+[.](?:com|net|io|org|tr)\b)")


def _plain_file(path):
    info = path.lstat()
    if is_alias(info) or info.st_nlink > 1 or not stat.S_ISREG(info.st_mode):
        raise ValueError("unsafe source file")


def _identity_error(exc):
    return weekly.ozet.dosya_hatasi(
        IDENTITIES, None if IDENTITIES.is_symlink() else exc, "Yalnız 'hard' ve 'aliases' metin listelerini içeren geçerli bir JSON dosyası yapın.")


class _Index(Corpus):
    """Persist locator, title for ambiguous dependency checks, hashes and spans.
    Unlike daily research, there is no local need for a searchable body index.
    """
    @property
    def expanded(self):
        return EXPANDED is True

    @property
    def chosen(self):
        return CHOSEN is True

    def _identities(self):
        try:
            _plain_file(IDENTITIES)
            if IDENTITIES.resolve(strict=True) != IDENTITIES or IDENTITIES.name != "remote-identities.json":
                raise ValueError("invalid local identity configuration")
            proxy = copy(self)
            proxy.index_path = IDENTITIES.parent / "unused"
            return Corpus._identities(proxy)
        except (OSError, ValueError, RecursionError) as exc:
            raise _identity_error(exc) from exc

    def _store(self, row, lines, blocked, identities):
        self._remove_doc(row["id"])
        # V3's dependency resolution requires both local titles and locators.
        entry = dict(row, links="[]", tags="[]")
        self.db.execute("INSERT INTO docs (" + ",".join(entry) + ") VALUES (" +
                        ",".join("?" for _ in entry) + ")", tuple(entry.values()))
        if row["reason"] or row["area"] not in WEEKLY_AREAS | MONTHLY_AREAS | EXTRA_AREAS:
            return
        spans = block_ranges(lines, row["body_start"])
        if self.expanded and row["area"] == "companion":
            # Threads and live rules often have several separately dated rows per block.
            titles = _titles(tuple(lines))
            spans = (("", i, i+1, 0, None) for i in range(row["body_start"],len(lines))
                     if lines[i].strip() and i not in titles)
        for _, start, end, offset, stop in spans:
            if stop is not None:
                continue  # don't send partial long lines
            key = self.opaque("p_", f"{row['id']}:{row['sha']}:{start}:{end}")
            self.db.execute("INSERT INTO fragments VALUES (?,?,?,?,?,?,?)",
                            (key, row["id"], "", start, end, offset, stop))


def _open(vault, state, work):
    vault = weekly._directory(Path(vault).absolute())
    state = weekly._directory(Path(state).absolute())
    work = weekly._directory(Path(work).absolute(), optional=True)
    if any(work.is_relative_to(root) for root in (vault, state, V3)):
        raise ValueError("index requires independent private storage")
    _plain_file(state / "memory.sqlite3")
    try:
        _plain_file(IDENTITIES)
    except (OSError, ValueError) as exc:
        raise _identity_error(exc) from exc
    work.mkdir(parents=True, mode=0o700, exist_ok=True)
    index = work / "ruya04.sqlite3"
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(index) + suffix)
        if os.path.lexists(p):
            _plain_file(p)
    return _Index(vault, state, index, engine_root=_ENGINE,history=HISTORY)


def _session(index):
    session = index.remote_session()
    if session[4] is None:
        index._identities()  # the session only says that they are unusable; this names the file and the reason
    if session[0][2] or not session[1] or session[4] is None:
        raise ValueError("remote permission unavailable")
    return session


def _clean(index, identities, raw, *, chat=False):
    if not isinstance(raw, str) or not 1 <= len(raw) <= (3200 if chat else 1200):
        return None
    text = unicodedata.normalize("NFKC", raw.strip())
    hard, aliases = identities
    if (not text or OPT_OUT.search(text) or PERSONAL.search(text)
            or PERSONAL_TOPIC.search(text) or RISK.search(text) or ACCESS_RISK.search(text)
            or index.exclusions.protected(text)
            or (hard and hard.search(text)) or (chat and CHAT_RISK.search(text))
            or index.redact(text, index.state)[1]):
        return None
    if aliases:
        text = aliases.sub("[operator]", text)
    if weekly._mask(text) != text:
        return None
    return text


def _safe_messages(index, session, messages):
    if session[5].gate is None:  # Even a chat-only request can repeat a private note.
        return []
    ids = set()
    kept = []
    for m in messages:
        if (not isinstance(m,dict) or m.get("role") not in ("user","assistant")
                or not re.fullmatch(r"[0-9a-f]{64}", m["id"])
                or not re.fullmatch(r"[0-9a-f]{20}", m["session"])
                or m["id"] in ids):
            raise ValueError("malformed pseudonymous message")
        ids.add(m["id"])
        at = weekly._timestamp(m["at"]).isoformat()
        text = _clean(index, session[4], m["text"], chat=True)
        if text:
            kept.append(dict(id=m["id"], session=m["session"], at=at, role=m["role"], text=text))
    return kept


def filter_messages(vault, state, work, messages):
    """Only for the explicitly authorized Claude project, after weekly.preview.
    Rebuild the allow-list rather than retaining source metadata in the result.
    """
    with closing(_open(vault, state, work)) as index:
        return _safe_messages(index, _session(index), messages)


def _date(value):
    if isinstance(value,datetime):
        return value.date()
    if isinstance(value,date):
        return value
    return date.fromisoformat(value)


@lru_cache(maxsize=16)
def _titles(lines):
    """The heading lines. A line that starts with a #tag is text, and so is a # comment in code."""
    # `##2026-12-15` has no space, but nobody means anything else with it.
    return ({number for number, _, _ in _ruya3_headings(lines)}
            | {number for number, line in enumerate(lines) if re.match(r"#{2,6}\d{4}-\d\d-\d\d\b", line)})


# What people write on a line they keep to themselves, beside the tags that keep a whole note here.
# `#blocked` in a line is the state of a task, not a wish to hide it.
LOCAL_TAGS = PRIVATE_TAGS - {"blocked"} | {"ozel", "aile", "embargo", "mahrem", "sir", "confidential"}
TAG = re.compile(r"(?<!\w)#([\w/-]+)")


@lru_cache(maxsize=16)
def _tagged(lines, fold):
    """The lines with a private #tag, and whether one of them holds nothing but tags."""
    found = {number: line for number, line in enumerate(lines) if "#" in line and LOCAL_TAGS & {
        fold(part) for tag in TAG.findall(unicodedata.normalize("NFKC", line)) for part in tag.split("/")}}
    return found, any(not TAG.sub("", unicodedata.normalize("NFKC", line)).strip(" \t,;>*+-") for line in found.values())


def _local_only(index, lines, start, end):
    """A private #tag keeps its paragraph here, and on a line of its own the whole note."""
    found, whole = _tagged(tuple(lines), index.policy.sensitive_fold)
    if whole or not found:
        return whole
    while start > 0 and lines[start-1].strip():
        start -= 1
    while end < len(lines) and lines[end].strip():
        end += 1
    return any(start <= number < end for number in found)


DATE_PREFIX = re.compile(r"^\s*(?:#+\s*|[-*]\s+)?\**(\d{4}-\d\d-\d\d|\d\d\.\d\d\.\d{4})\b")


def _evidence_date(index, session, doc, packet):
    if index.expanded and doc["area"] == "companion":
        lines = session[2][doc["id"]]
        titles = _titles(tuple(lines))
        for i in range(packet["start"]-1,doc["body_start"]-1,-1):
            if i != packet["start"]-1 and i not in titles:
                continue
            hit = DATE_PREFIX.search(lines[i])
            if hit:
                value = hit[1]
                return "-".join(reversed(value.split("."))) if "." in value else value
            if i in titles:
                break
    return doc["date"]


def _evidence(index, session, doc, packet):
    stamp = _evidence_date(index, session, doc, packet)
    if not re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T ])", stamp):
        return None
    try:
        when = date.fromisoformat(stamp[:10])
    except ValueError:
        return None
    text = _clean(index, session[4], packet["text"])
    if (not text or len(text) < 12 or
            # Rows that all start with a # stay here too: nobody can list every tag people keep to themselves
            # (`#kişiye-özel ...`, `#terapi ...`), and this text goes to a remote model.
            not any(visible(line).strip() and not HEADING.match(line) and not line.lstrip().startswith("#")
                    for line in text.splitlines())
            or weekly._mask(" ".join(text.splitlines())) != " ".join(text.splitlines())
            or _local_only(index, session[2][doc["id"]], packet["start"]-1, packet["end"])):
        return None
    parts = doc["path"].split("/")
    # Never conflate unrelated daily or reference sources into one project.
    identified = (doc["area"] == "project" and len(parts) > 2 and not doc["derived"]
                  and not parts[1].startswith("."))
    project = (index.opaque("p", parts[1].casefold())[:11] if identified
               else index.opaque("r_", doc["id"])[:12])
    key = index.opaque("n", packet["id"])[:13]
    note = dict(id=key, project=project, date=when.isoformat(), text=text)
    local = dict(path=doc["path"], source_hash=doc["sha"], chunk=packet["id"],
                 start=packet["start"], end=packet["end"], area=doc["area"])
    return note,local


def _select(rows, limit, weekly_mode):
    output, mapping, seen = [], {}, set()
    counts = Counter()
    budget, audits, support = 0, 0, 0
    # Leave space for dated updates from the same project. An unassigned reference
    # gets its own key, so an archive could otherwise fill the first pass alone.
    for cap, support_limit in ((1, 8), (3, 12), (6, 64)):
        for _, note, local, markers in rows:
            if len(output) >= (48 if weekly_mode else 64):
                break
            secondary = (EXPANDED is True and local["area"] not in
                         {"task", "goals", "project", "command", "companion"})
            if secondary and support >= support_limit:
                continue
            k = note["id"]
            text = note["text"]
            cost = len(text)
            digest = " ".join(text.split()).casefold()
            if (budget + cost > limit or counts[note["project"]] >= cap or digest in seen
                    or (weekly_mode and audits + markers > 30)):
                continue
            if k in mapping:
                raise ValueError("opaque identity collision")
            seen.add(digest)
            mapping[k] = local
            output.append(note)
            counts[note["project"]] += 1
            budget += cost
            audits += markers
            support += secondary
    return output, mapping, dict(selected=len(output), selected_chars=budget,
                                 selected_projects=sum(k.startswith("p") for k in counts), selected_markers=audits)


def _terms(text):
    normalized = unicodedata.normalize("NFC", text).casefold()
    return {word[:7] for word in re.findall(r"[^\W\d_]{5,}", normalized)
            if word not in {"olarak", "ancak", "şimdi", "yapmak", "şekilde", "önceki"}}


def collect(vault, state, work, as_of, mode, *, messages=()):
    if mode not in ("weekly", "monthly"):
        raise ValueError("invalid review mode")
    end = _date(as_of)
    wk = mode == "weekly"
    stats = Counter()
    candidates = []
    with closing(_open(vault,state,work)) as index:
        report = index.refresh()
        stats["source_read_errors"] = sum(row.get("errors",0) for row in report["areas"].values())
        stats["directory_errors"] = report["skipped_directories"].get("directory_error",0)
        session = _session(index)
        tools = ToolsRead(index)
        focus = Counter()
        if wk and index.expanded:
            for msg in messages:
                if msg.get("role") == "user":
                    focus.update(_terms(msg["text"]))
        areas = WEEKLY_AREAS if wk else MONTHLY_AREAS
        # The weekly run starts on Sunday noon: what was written later that day waits for the next one.
        recent = 7 if wk else end.day-1
        if index.expanded:
            areas = areas | EXTRA_AREAS | {"knowledge"}
        stats["excluded_documents"] = sum(row.get("excluded",0) for row in report["areas"].values())
        stats["excluded_documents"] += report["operations"].get("excluded_derivatives",0)
        stats["scanned_passages"] = 0
        stats["relevant_passages"] = 0
        for doc in index.db.execute("SELECT * FROM docs WHERE reason='' ORDER BY locator"):
            area = doc["area"]
            if area not in areas:
                continue
            if not wk and doc["derived"]:
                continue
            stats["document_candidates"] += 1
            if not doc["date"] and not (index.expanded and area == "companion"):
                stats["undated_documents"] += 1
                continue
            rows = index.db.execute("SELECT id FROM fragments WHERE doc_id=? ORDER BY start", (doc["id"],))
            ids = [r["id"] for r in rows]
            stats["scanned_passages"] += len(ids)
            for packet in tools.packet(ids, session=session):
                pair = _evidence(index,session,doc,packet)
                if pair is None:
                    continue
                note, local = pair
                age = (end - date.fromisoformat(note["date"])).days
                if age < 0:
                    continue
                markers = len(task_audit.inventory({note["id"]:note["text"]}))
                signal = bool(SIGNAL.search(note["text"]))
                overlap = min(4,len(_terms(note["text"]).intersection(focus))) if focus else 0
                if overlap:
                    stats["relevant_passages"] += 1
                # Current events plus older tracked work, including stalled goals.
                if age > recent and not (
                        (area in ("goals","project","task","command") or markers
                         or index.expanded and (area in EXTRA_AREAS or overlap))
                        and (signal or markers or overlap or area == "companion")
                        and (age <= (90 if wk else 180) or overlap >= 2
                             or area == "companion" and Path(doc["path"]).stem.lower()=="kurallar")):
                    continue
                weight = (4 if area in ("task","project","goals","command") else 0)
                if not wk and area in ("project", "task"):
                    weight += 8
                weight += 6 if age <= recent else 0
                weight += (8 if wk else 3) if markers else 0
                weight += 4 if signal else 0
                weight += 6 * overlap
                if area == "companion":
                    weight += 10
                    if Path(doc["path"]).stem.lower() in {"kurallar", "park-ve-ertelenenler"}:
                        weight += 6
                weight -= 2 if doc["derived"] else 0
                candidates.append(((-weight, age, note["id"]), note, local, markers))
        candidates.sort(key=lambda row:row[0])
        notes, mapping, chosen = _select(candidates, 26500 if wk else 57500, wk)
        stats.update(chosen)
        stats["filtered_passages"] = stats["scanned_passages"]-len(candidates)
        stats["selected_by_area"] = dict(Counter(row["area"] for row in mapping.values()))
        stats["multi_passage_projects"] = sum(count > 1 for count in
            Counter(n["project"] for n in notes if n["project"].startswith("p")).values())
        stats["eligible_passages"] = len(candidates)
        stats["omitted_passages"] = len(candidates)-len(notes)
        return notes, mapping, dict(stats)


def survey(vault, state):
    """The live decision over topics of closed weeks. Their notes may come from what expanded_astra opened."""
    return Permissions(vault, state, engine_root=_ENGINE).survey(expanded=True)


def renew(vault,state,work,mapping):
    """Before an older packet is checked: an index of an earlier release, or from before the last
    V3 sync, says nothing about notes that did not change. The check itself stays the same."""
    with closing(_open(vault,state,work)) as index:
        rows = _session(index)[1]
        live = {rel: index.signature(rows[rel][0][1]) for rel in {m["path"] for m in mapping.values()}
                if len(rows.get(rel,())) == 1}
        held = dict(index.db.execute("SELECT path,record_signature FROM docs WHERE source_key=''"))
        if not index.ready or any(held.get(rel) != value for rel,value in live.items()):
            index.refresh()


def guard(vault,state,work,notes,mapping,messages=()):
    """Re-project every selected citation and apply current send policy.
    Call immediately before EACH request. The caller additionally rechecks
    the selected transcript batch against the live files.
    """
    try:
        if not notes and not messages:
            return False
        with closing(_open(vault,state,work)) as index:
            session = _session(index)
            if list(messages) != _safe_messages(index,session,messages):
                return False
            if len(notes) != len({note["id"] for note in notes}):
                return False
            ids = [mapping[n["id"]]["chunk"] for n in notes]
            projections = ToolsRead(index).packet(ids,session=session)
            if len(projections) != len(notes):
                return False
            for n,p in zip(notes,projections):
                if _evidence(index,session,index._doc(p["doc_id"]),p) != (n,mapping[n["id"]]):
                    return False
            return True
    except (KeyError,TypeError,ValueError,OverflowError,RecursionError,OSError,sqlite3.Error,weekly.ozet.Hata):
        return False
