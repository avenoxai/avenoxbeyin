"""On-disk passage index of the per-turn strict path: which passages hold a word.

A prompt starts a new process, so it must not read the whole index. The tokens of a passage are
kept turned around: a word maps to the numbers of the passages that hold it, and a prompt reads the
few rows its own words live in. Relevance is not decided here. beyin_v3_passage.search scores the
candidates exactly as it scores passages held in memory.

Plain tables, no FTS5: some Python builds ship SQLite without it, and one format needs no second
path. A document is one record of the pool. Documents are numbered in groups of GROUP, and each
group spreads its words over SHARDS rows, so changing one note rewrites a few hundred small rows
however large the vault is.

The file is derived data. Every row read is checked against a checksum, and the sums of all rows are
bound together in one total: damage that SQLite does not notice (a flipped byte, a lost row, pages
of two different commits) makes read() return None and the caller recomputes. A wrong posting could
otherwise silently hide a note. Every reader and writer uses one short transaction. Nothing here
waits long for a lock and no error leaves this module: a failed write only costs speed. Deleted
words are overwritten (secure_delete), so a removed note does not live on in free pages.
"""
from __future__ import annotations

from array import array
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import struct
import time
import zlib

NAME = "passages.sqlite3"
VERSION = 1
GROUP = 1024  # documents per group
SHARDS = 1024  # rows a group's words are spread over
BLOCK_BITS = 10  # a passage number is document << BLOCK_BITS | passage (beyin_v3_passage.MAX_PASSAGES)
BLOCK_MASK = (1 << BLOCK_BITS) - 1
MAX_DOCUMENTS = 1 << (32 - BLOCK_BITS)
STEP = 256  # documents per write transaction of a prompt: what a killed or stopped one can lose
WAIT = 1.0  # seconds to wait for another process's commit, or for its readers before our own
_EMPTY = array("I")
_SCHEMA = """
    CREATE TABLE head(id INTEGER PRIMARY KEY, format TEXT NOT NULL, total INTEGER NOT NULL);
    CREATE TABLE docs(doc INTEGER PRIMARY KEY, key BLOB NOT NULL, payload BLOB NOT NULL, shards BLOB NOT NULL,
                      spans BLOB NOT NULL);
    CREATE TABLE groups(grp INTEGER PRIMARY KEY, sums BLOB NOT NULL);
    CREATE TABLE postings(slot INTEGER PRIMARY KEY, data BLOB NOT NULL);
"""


class Damaged(Exception):
    """The file is no complete index."""


class Foreign(Exception):
    """A sound file with another format: another version, another tokenizer or another machine."""


def _shard(word):
    return zlib.crc32(word.encode()) % SHARDS


class _Shards(dict):
    """{word: shard}, computed once per word."""

    def __missing__(self, word):
        shard = self[word] = _shard(word)
        return shard


def _numbers(data):
    values = array("I")
    values.frombytes(data)
    return values


def _doc_sum(doc, key, payload, shards, spans):
    return zlib.crc32(spans, zlib.crc32(shards, zlib.crc32(payload, zlib.crc32(key, zlib.crc32(
        struct.pack("<IIII", doc, len(key), len(payload), len(shards)))))))


def _slot_sum(slot, data):
    # Never 0, which means "this slot has no row".
    return zlib.crc32(data, slot) or 1


def _group_sum(group, sums):
    return zlib.crc32(sums, group + 1)


class _Slot:
    """One postings row: the words of one shard, each with its passage numbers.

    A word's numbers are split into passages that hold it in their text and passages that only
    inherit it from the title, heading or tags. Its document count is stored as well.
    """

    def __init__(self, data):
        size, = struct.unpack_from("<I", data)
        self.words = data[4:4 + size].decode("ascii").split(" ")
        count = len(self.words)
        at = 4 + size
        counts = _numbers(data[at:at + 12 * count])
        self.body, self.head, self.docs = counts[:count], counts[count:2 * count], counts[2 * count:]
        self.values = _numbers(data[at + 12 * count:])

    def get(self, word):
        """(text passages, inherited passages, documents) or None."""
        try:
            at = self.words.index(word)
        except ValueError:
            return None
        start = sum(self.body[:at]) + sum(self.head[:at])
        middle = start + self.body[at]
        return self.values[start:middle], self.values[middle:middle + self.head[at]], self.docs[at]

    def entries(self):
        start = 0
        for word, body, head, docs in zip(self.words, self.body, self.head, self.docs):
            middle, end = start + body, start + body + head
            yield word, (self.values[start:middle], self.values[middle:end], docs)
            start = end


def _pack(entries):
    """The row of {word: (text passages, inherited passages, documents)}."""
    names = " ".join(entries).encode("ascii")
    counts, values = array("I"), array("I")
    for part in (0, 1):
        counts.extend(len(entry[part]) for entry in entries.values())
    counts.extend(entry[2] for entry in entries.values())
    for body, head, _docs in entries.values():
        values.extend(body)
        values.extend(head)
    return struct.pack("<I", len(names)) + names + counts.tobytes() + values.tobytes()


def _without(entries, gone):
    """entries without the passages of the documents in gone."""
    kept = {}
    for word, (body, head, docs) in entries:
        left = [array("I", [n for n in part if n >> BLOCK_BITS not in gone]) for part in (body, head)]
        if len(left[0]) != len(body) or len(left[1]) != len(head):
            if not left[0] and not left[1]:
                continue
            docs = len({n >> BLOCK_BITS for part in left for n in part})
        kept[word] = (left[0], left[1], docs)
    return kept


class Snapshot:
    """The documents of the index and the postings of the words asked for, as of one moment."""

    def __init__(self, docs, postings):
        self.docs = docs  # {document: (key, payload, spans)}
        self.postings = postings  # {word: (text passages, inherited passages, documents)}
        self.by_key = {row[0]: doc for doc, row in docs.items()}
        self.by_payload = {row[1]: doc for doc, row in docs.items() if row[1]}

    def passage_count(self, doc):
        return struct.unpack_from("<I", self.docs[doc][2])[0]

    def sizes(self, doc):
        """Token count of each passage of a document."""
        return _numbers(self.docs[doc][2][4:4 + 4 * self.passage_count(doc)])

    def spans(self, doc):
        """[[head, start, end], ...]: the passages of a document."""
        return json.loads(self.docs[doc][2][4 + 4 * self.passage_count(doc):])


@contextmanager
def _reading(path, read_only):
    if read_only:
        db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=WAIT, isolation_level=None)
    else:  # may have to roll back what a killed writer left
        db = sqlite3.connect(path, timeout=WAIT, isolation_level=None)
    with closing(db):
        db.execute("BEGIN")
        yield db


@contextmanager
def _writing(path, wait):
    with closing(sqlite3.connect(path, timeout=wait, isolation_level=None)) as db:  # closing rolls back
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA cache_spill=OFF")  # no early exclusive lock: readers wait for the commit only
        db.execute("BEGIN IMMEDIATE")  # a prompt does not wait for another writer: its work is as good as ours
        db.execute(f"PRAGMA busy_timeout={int(WAIT * 1000)}")
        yield db
        db.execute("COMMIT")


def _load(db, format):
    """({document: (key, payload, shards, spans)}, {group: sums}) once the total agrees."""
    row = db.execute("SELECT format, total FROM head").fetchall()
    if len(row) != 1:
        raise Damaged("head")
    if row[0][0] != format:
        raise Foreign
    docs = {doc: tuple(rest) for doc, *rest in db.execute("SELECT doc, key, payload, shards, spans FROM docs")}
    groups = dict(db.execute("SELECT grp, sums FROM groups"))
    if _total(docs, groups) != row[0][1]:
        raise Damaged("checksum of the documents")
    return docs, {group: _numbers(sums) for group, sums in groups.items()}


def _total(docs, groups):
    return (sum(_doc_sum(doc, *row) for doc, row in docs.items())
            + sum(_group_sum(group, sums) for group, sums in groups.items()))


def _slot(db, groups, slot):
    """The checked row of a slot, or None when it holds no words."""
    group, shard = divmod(slot, SHARDS)
    expected = groups[group][shard] if group in groups else 0
    if not expected:
        return None
    row = db.execute("SELECT data FROM postings WHERE slot=?", (slot,)).fetchone()
    if row is None or _slot_sum(slot, row[0]) != expected:
        raise Damaged("checksum of the postings")
    return _Slot(row[0])


def _is_damage(exc):
    """Damage, as opposed to a lock, a full disk or a missing permission that may pass."""
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None) or 0
        return code & 0xFF in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB) or "no such" in str(exc)
    return not isinstance(exc, OSError)


_ERRORS = (OSError, sqlite3.Error, Damaged, ValueError, TypeError, struct.error)


def read(state_dir, format, words=(), read_only=False):
    """(Snapshot, "ok"), or None with why there is no index to use: missing, foreign, damaged or busy."""
    path = Path(state_dir) / NAME
    try:
        if path.is_symlink():
            return None, "busy"  # not ours to read, replace or delete
        if not path.is_file():
            return None, "missing"
        with _reading(path, read_only) as db:
            docs, groups = _load(db, format)
            postings, shards = {}, {}
            for word in words:
                shards.setdefault(_shard(word), []).append(word)
            for group in sorted(groups):
                for shard in sorted(shards):
                    slot = _slot(db, groups, group * SHARDS + shard)
                    for word in shards[shard] if slot is not None else ():
                        entry, known = slot.get(word), postings.get(word)
                        if entry is not None:
                            # Groups hold different documents, so their lists and counts simply add up.
                            postings[word] = entry if known is None else tuple(a + b for a, b in zip(known, entry))
        return Snapshot({doc: (key, payload, spans) for doc, (key, payload, _shards, spans) in docs.items()},
                        postings), "ok"
    except Foreign:
        return None, "foreign"
    except _ERRORS as exc:
        return None, "damaged" if _is_damage(exc) else "busy"


def current(state_dir, format):
    """Whether there is an index in this format, from its first rows only."""
    path = Path(state_dir) / NAME
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with _reading(path, True) as db:
            return db.execute("SELECT format FROM head").fetchall() == [(format,)]
    except _ERRORS:
        return False


def _create(path, format, wait):
    """Empty tables, in a new file or over a sound file of another format."""
    try:
        # Created here and not by SQLite: 0600 from the first byte, and never through a link.
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    except FileExistsError:
        pass
    with _writing(path, wait) as db:
        try:
            if db.execute("SELECT format FROM head").fetchall() == [(format,)]:
                return  # another process was faster
        except sqlite3.OperationalError:
            pass  # no tables yet
        for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
            db.execute('DROP TABLE "' + name.replace('"', '""') + '"')
        for statement in _SCHEMA.split(";"):
            db.execute(statement)
        db.execute("INSERT INTO head VALUES (0,?,0)", (format,))


def remove(state_dir):
    """Delete the index. False when it stays (Windows: another process has it open)."""
    # The database first: a journal without its database is ignored, the reverse is not.
    for name in (NAME, NAME + "-journal"):
        try:
            os.unlink(Path(state_dir) / name)
        except FileNotFoundError:
            pass
        except OSError:
            return False
    return True


def save(state_dir, format, status, added=(), payloads=None, gone=None, until=None):
    """Bring the file up to date; True when everything given is stored.

    status: what read() said. added: [(key, payload, entry)], entry as beyin_v3_passage._passages
    returns it. payloads: {document: (key, payload)} to note, gone: {document: key} to drop. Works in
    batches of their own transactions, removals first; `until` (time.monotonic) stops before the next.
    Without it nobody waits, and larger batches rewrite each row less often.
    """
    path, wait = Path(state_dir) / NAME, WAIT if until is None else 0
    try:
        if status == "busy" or path.is_symlink() or status == "damaged" and not remove(state_dir):
            return False
        if status != "ok":
            _create(path, format, wait)
        added, gone, payloads = list(added), list((gone or {}).items()), payloads or {}
        step = GROUP if until is None else STEP
        while added or gone or payloads:
            with _writing(path, wait) as db:
                _change(db, format, added[:step], payloads, dict(gone[:step]))
            added, gone, payloads = added[step:], gone[step:], {}
            if (added or gone) and until is not None and time.monotonic() > until:
                return False
        return True
    except (Foreign, *_ERRORS) as exc:
        if not isinstance(exc, Foreign) and _is_damage(exc):
            remove(state_dir)  # the next prompt starts over
        return False


def _change(db, format, added, payloads, gone):
    """Apply one batch inside the caller's write transaction; the current rows decide what is new."""
    docs, groups = _load(db, format)
    # Another process may have changed the index since the caller read it: compare keys, not numbers.
    gone = {doc for doc, key in gone.items() if doc in docs and docs[doc][0] == key}
    present = {row[0] for row in docs.values()}
    dropped = {}
    for doc in gone:
        bits = int.from_bytes(docs[doc][2], "little")
        for shard in range(SHARDS):
            if bits >> shard & 1:
                dropped.setdefault(doc // GROUP * SHARDS + shard, set()).add(doc)
        del docs[doc]
        db.execute("DELETE FROM docs WHERE doc=?", (doc,))
    for doc, (key, payload) in payloads.items():
        if doc in docs and docs[doc][0] == key:
            docs[doc] = (key, payload, *docs[doc][2:])
            db.execute("UPDATE docs SET payload=? WHERE doc=?", (payload, doc))
    number, shard_of = 0, _Shards()
    text, inherited, counts = defaultdict(list), defaultdict(list), Counter()
    fresh = {}  # {slot: words of the added documents}
    for key, payload, entry in added:
        if key in present or len(entry) > BLOCK_MASK + 1:
            continue
        while number in docs:  # the number of a document dropped above is free again
            number += 1
        if number >= MAX_DOCUMENTS:
            break
        group, seen, sizes = number // GROUP, set(), array("I")
        for block, (_head, _start, _end, tokens, head_only) in enumerate(entry, number << BLOCK_BITS):
            words, only = tokens.split(), head_only.split()
            sizes.append(len(words))
            seen.update(words)
            for word in only:
                inherited[group, word].append(block)
            for word in set(words).difference(only):
                text[group, word].append(block)
        counts.update((group, word) for word in seen)
        bits = bytearray(SHARDS // 8)
        for shard in set(map(shard_of.__getitem__, seen)):
            bits[shard >> 3] |= 1 << (shard & 7)
        spans = (struct.pack("<I", len(entry)) + sizes.tobytes()
                 + json.dumps([item[:3] for item in entry], separators=(",", ":")).encode("ascii"))
        docs[number] = (key, payload, bytes(bits), spans)
        present.add(key)
        db.execute("INSERT INTO docs VALUES (?,?,?,?,?)", (number, *docs[number]))
    for group, word in counts:
        fresh.setdefault(group * SHARDS + shard_of[word], []).append(word)
    touched = set()
    for number in sorted(dropped.keys() | fresh.keys()):
        old = _slot(db, groups, number)
        group, shard = divmod(number, SHARDS)
        entries = {} if old is None else dict(old.entries())
        if number in dropped:
            entries = _without(entries.items(), dropped[number])
        for word in fresh.get(number, ()):
            place = group, word
            body, head, count = entries.get(word, (_EMPTY, _EMPTY, 0))
            entries[word] = (body + array("I", text.get(place, ())), head + array("I", inherited.get(place, ())),
                             count + counts[place])
        sums = groups.get(group)
        if sums is None:
            sums = groups[group] = array("I", bytes(4 * SHARDS))
        if entries:
            data = _pack(entries)
            db.execute("INSERT OR REPLACE INTO postings VALUES (?,?)", (number, data))
            sums[shard] = _slot_sum(number, data)
        else:
            db.execute("DELETE FROM postings WHERE slot=?", (number,))
            sums[shard] = 0
        touched.add(group)
    packed = {group: sums.tobytes() for group, sums in groups.items()}
    db.executemany("INSERT OR REPLACE INTO groups VALUES (?,?)", [(group, packed[group]) for group in touched])
    db.execute("UPDATE head SET total=?", (_total(docs, packed),))
