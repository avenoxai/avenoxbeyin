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
otherwise silently hide a note. Every reader and writer uses one short transaction. A save holds
the updater's lock: none runs during a rollback, and no two at once. Nothing here
waits long for a lock and no error leaves this module: a failed write only costs speed. Deleted
words are overwritten (secure_delete), so a removed note does not live on in free pages. SQLite does not
clear the unused space of a page it rearranges: about one deleted word in a thousand stays there until later
writes reach it. VACUUM would clear that too, but it writes the whole file again.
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
LOCK, JOURNAL = "update-lock.sqlite3", "update-journal.json"  # of beyin_v3_update
VERSION = 2  # 1 never left its branch
GROUP = 1024  # documents per group
SHARDS = 1024  # rows a group's words are spread over
BLOCK_BITS = 10  # a passage number is document << BLOCK_BITS | passage (beyin_v3_passage.MAX_PASSAGES)
BLOCK_MASK = (1 << BLOCK_BITS) - 1
MAX_DOCUMENTS = 1 << (32 - BLOCK_BITS)
STEP = 1024  # documents per write transaction of a prompt: about a second of tokenising. A stopped one can lose them
WAIT = 1.0  # seconds to wait for another process's commit, or for its readers before our own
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
        shard = self[word] = zlib.crc32(word.encode()) % SHARDS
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

    def characters(self):
        """Characters of the words of all passages: how much the notes hold, whatever the file looks like."""
        return sum(struct.unpack_from("<I", spans, 4)[0] for _key, _payload, spans in self.docs.values())

    def sizes(self, doc):
        """Token count of each passage of a document."""
        return _numbers(self.docs[doc][2][8:8 + 4 * self.passage_count(doc)])

    def spans(self, doc):
        """[[head, start, end], ...]: the passages of a document."""
        return json.loads(self.docs[doc][2][8 + 4 * self.passage_count(doc):])


@contextmanager
def _reading(path, read_only, wait=None):
    wait = WAIT if wait is None else wait
    if read_only:
        try:
            from beyin_v3_files import sqlite_uri
        except ImportError:  # an older one or none beside this file (interrupted update, rollback)
            sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
        db = sqlite3.connect(sqlite_uri(path.resolve()), uri=True, timeout=wait, isolation_level=None)
    else:  # may have to roll back what a killed writer left
        db = sqlite3.connect(path, timeout=wait, isolation_level=None)
    with closing(db):
        db.execute("BEGIN")
        yield db


@contextmanager
def _writing(path, until):
    """until: when a hook has to go on with its search. A prompt waits for no other writer, whose work is as
    good as its own, and for readers no longer than that."""
    with closing(sqlite3.connect(path, timeout=WAIT if until is None else 0, isolation_level=None)) as db:  # closing rolls back
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA cache_spill=OFF")  # no early exclusive lock: readers wait for the commit only
        db.execute("BEGIN IMMEDIATE")
        yield db
        left = WAIT if until is None else max(0.0, min(WAIT, until - time.monotonic()))
        db.execute(f"PRAGMA busy_timeout={int(left * 1000)}")
        db.execute("COMMIT")


@contextmanager
def _saving(state_dir, wait):
    """One save at a time, and none while an update or a rollback replaces this module (beyin_v3_update.locked)."""
    with closing(sqlite3.connect(Path(state_dir) / LOCK, timeout=wait, isolation_level=None)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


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


# What may pass by itself: a lock, a full disk, a missing permission. Everything else SQLite says about this
# file is damage. One flipped bit has many names there, SQLITE_ERROR and no code at all (text that is no UTF-8)
# among them; taken for a lock, such a file would stay unusable for good.
_PASSING = {getattr(sqlite3, "SQLITE_" + name) for name in (
    "PERM", "BUSY", "LOCKED", "NOMEM", "READONLY", "INTERRUPT", "IOERR", "FULL", "CANTOPEN", "PROTOCOL", "AUTH")}


def _is_damage(exc):
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None) or 0
        return code & 0xFF not in _PASSING or code == sqlite3.SQLITE_IOERR_SHORT_READ  # the file was cut
    return not isinstance(exc, OSError)


def _check_header(path):
    """Read and write version, bytes 18 and 19, are 1 here. SQLite never writes a file again whose write version
    it does not know, and 2 adds a -wal file. 0 or nothing: another process is creating the file."""
    with open(path, "rb") as file:
        if any(version > 1 for version in file.read(20)[18:]):
            raise Damaged("header")


_ERRORS = (OSError, sqlite3.Error, Damaged, ValueError, TypeError, struct.error)


def mark(state_dir):
    """What tells one state of the file from another without reading it, None when there is none."""
    try:
        with open(Path(state_dir) / NAME, "rb") as file:
            info = os.fstat(file.fileno())
            return info.st_ino, info.st_size, info.st_mtime_ns, file.read(28)[24:]  # SQLite's change counter
    except OSError:
        return None


def read(state_dir, format, words=(), read_only=False, wait=None, every=False):
    """(Snapshot, "ok"), or None with why there is no index to use: missing, foreign, damaged or busy.

    every: check the rows of all words, not only of those asked for. wait: seconds for a lock, WAIT if None."""
    path = Path(state_dir) / NAME
    try:
        if path.is_symlink():
            return None, "busy"  # not ours to read, replace or delete
        if not path.is_file():
            return None, "missing"
        _check_header(path)
        with _reading(path, read_only, wait) as db:
            docs, groups = _load(db, format)
            for group in groups if every else ():
                for shard in range(SHARDS):
                    _slot(db, groups, group * SHARDS + shard)
            postings, shards = {}, {}
            for word in dict.fromkeys(words):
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


def _create(path, format, until):
    """Empty tables, in a new file or over a sound file of another format."""
    try:
        # Created here and not by SQLite: 0600 from the first byte, and never through a link.
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
    except FileExistsError:
        pass
    with _writing(path, until) as db:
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
    for name in (NAME, NAME + "-journal", NAME + "-wal", NAME + "-shm"):
        try:
            os.unlink(Path(state_dir) / name)
        except FileNotFoundError:
            pass
        except OSError:
            return False
    return True


def settled(state_dir, seen):
    """Whether the file is still the one mark() saw, now that no save is on its way."""
    try:
        with _saving(state_dir, WAIT):
            return mark(state_dir) == seen
    except (OSError, sqlite3.Error):
        return False


def save(state_dir, format, status, added=(), payloads=None, gone=None, until=None, seen=None, standing=None):
    """Bring the file up to date; True when everything given is stored, None when another process was in the
    way, False when nothing can be written.

    status: what read() said. added: [(key, payload, entry)], entry as beyin_v3_passage._passages
    returns it. payloads: {document: (key, payload)} to note, gone: {document: key} to drop. Works in
    batches of their own transactions, removals first; `until` (time.monotonic) stops before the next. The
    first is written even when `until` has passed: else a slow machine would never have an index. Without it
    nobody waits, and larger batches rewrite each row less often. seen: the mark() from before a read() that
    found damage. standing(added): those that may still be stored; asked under the lock, so whoever takes a
    note out after that finds the document of this save.
    """
    state_dir = Path(state_dir)
    try:
        with _saving(state_dir, WAIT if until is None else 0):
            if os.path.lexists(state_dir / JOURNAL):
                return False  # a stopped update may be undone by a release that does not know the index
            if status == "busy" or status == "damaged" and seen is not None and mark(state_dir) != seen:
                return None  # the second: another process has made a new one
            added = list(added) if standing is None else standing(added)
            return _save(state_dir / NAME, format, status, added, payloads or {}, list((gone or {}).items()), until)
    except (OSError, sqlite3.Error) as exc:
        return _refused(exc)


def _refused(exc):
    return None if (getattr(exc, "sqlite_errorcode", None) or 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else False


def _save(path, format, status, added, payloads, gone, until):
    try:
        if not os.path.exists(__file__) or path.is_symlink():
            return False  # a rollback took this release away while it ran: nobody would clean its index
        if status == "damaged" and not remove(path.parent):
            return False
        if status != "ok":
            _create(path, format, until)
        step = GROUP if until is None else STEP
        while added or gone or payloads:
            with _writing(path, until) as db:
                _change(db, format, added[:step], payloads, dict(gone[:step]))
            added, gone, payloads = added[step:], gone[step:], {}
            if (added or gone) and until is not None and time.monotonic() > until:
                return False
        return True
    except (Foreign, *_ERRORS) as exc:
        if isinstance(exc, Foreign):
            return None
        if _is_damage(exc):
            return None if remove(path.parent) else False  # the next step or prompt starts over
        return _refused(exc)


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
    fresh = {}  # {group: ({word: text passages}, {word: inherited passages}, {word: documents})} of the added ones
    for key, payload, entry in added:
        if key in present or len(entry) > BLOCK_MASK + 1:
            continue
        while number in docs:  # the number of a document dropped above is free again
            number += 1
        if number >= MAX_DOCUMENTS:
            break
        text, inherited, counts = fresh.setdefault(number // GROUP, (defaultdict(list), defaultdict(list), Counter()))
        seen, sizes = set(), array("I")
        for block, (_head, _start, _end, tokens, head_only) in enumerate(entry, number << BLOCK_BITS):
            words, only = tokens.split(), head_only.split()
            sizes.append(len(words))
            words = set(words)
            seen |= words
            for word in only:
                inherited[word].append(block)
            for word in words.difference(only):
                text[word].append(block)
        counts.update(seen)
        bits = bytearray(SHARDS // 8)
        for shard in set(map(shard_of.__getitem__, seen)):
            bits[shard >> 3] |= 1 << (shard & 7)
        characters = sum(len(item[3]) + len(item[4]) for item in entry)
        spans = (struct.pack("<II", len(entry), characters) + sizes.tobytes()
                 + json.dumps([item[:3] for item in entry], separators=(",", ":")).encode("ascii"))
        docs[number] = (key, payload, bytes(bits), spans)
        present.add(key)
        db.execute("INSERT INTO docs VALUES (?,?,?,?,?)", (number, *docs[number]))
    changed = {number: [] for number in dropped}  # {slot: words of the added documents}
    for group, (_text, _inherited, counts) in fresh.items():
        for word in counts:
            changed.setdefault(group * SHARDS + shard_of[word], []).append(word)
    touched = set()
    for number in sorted(changed):
        old = _slot(db, groups, number)
        group, shard = divmod(number, SHARDS)
        entries = {} if old is None else dict(old.entries())
        if number in dropped:
            entries = _without(entries.items(), dropped[number])
        if changed[number]:
            text, inherited, counts = fresh[group]
        for word in changed[number]:
            known = entries.get(word)
            if known is None:
                entries[word] = text.get(word, ()), inherited.get(word, ()), counts[word]
                continue
            body, head, count = known
            body.extend(text.get(word, ()))
            head.extend(inherited.get(word, ()))
            entries[word] = body, head, count + counts[word]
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
