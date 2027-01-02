"""The search: which notes answer a question. One index, one ranking, for the hook, the command and the panel.

A note is cut into passages of about 900 characters. Every word of a passage is one row of `postings`, with the
value that word has there (BM25: how often, in how long a passage; a word of the note's own name counts three times,
one of its folder or project once). A question adds up the rows of its words. A word counts more the fewer notes hold
it, and little when everybody says it all day (EVERYDAY): in a small vault "acaba" is as rare as a customer's name.
SQLite does the adding, so a question reads a handful of notes and never the whole vault.

An automatic turn stays silent below CERTAIN, and earlier when the prompt does not sound like a question about
something of the person ("ne konuşmuştuk", "kaçtaydı", "did we ..."): code and small talk share words with some note
as well. Every number here was measured with bench/search_eval.py.

The index is search.sqlite3 beside memory.sqlite3: derived data, and nothing that happens to it can harm the notes.
memory.sqlite3 is only read here. Its `events` table, which every release writes in the transaction of the change
itself, says which notes changed since the index was last complete, and each note keeps the digest of the row it was
read from: a passage whose row is another one by now is never delivered.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import hashlib
import json
import math
import os
from pathlib import PurePosixPath
import re
import sqlite3
import time
import unicodedata

from beyin_v3 import (CONTEXT_MARKER, CONTEXT_SHARE_MODES, HARNESSES, STOPWORDS, TASK_SEARCH_FIELDS,
                      TERM_DICTIONARY_SOURCE, asks_about_topic, blank_person_form, effective_visibility, is_due_task,
                      pack_context, pack_list_context, pack_widened, resolve_supersedes, sensitive_source,
                      _allowed_statuses, _check_deadline, _context_deadline, _delivered_text, _dictation_aliases,
                      _dictionary_expansion, _fold, _folded_counts, _grouped_numbers, _is_closed_task, _is_task,
                      _link_topic, _name_candidates, _rejected_inference, _ROOTS_IN_N, _scope_key, _short_root,
                      _status_allowed, _stem, _term_dictionary, _tokens, _untrusted)
try:
    from beyin_v3_files import remove_file, sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    remove_file, sqlite_uri = os.unlink, lambda file, mode="ro": file.as_uri() + "?mode=" + mode
try:
    from beyin_v3 import stored_record
except ImportError:  # an older core reads rows as they are
    stored_record = json.loads
try:
    from beyin_v3 import _certified_map
except ImportError:  # an older core has no certificate for sync's source map
    _certified_map = lambda db: None
from beyin_v3_passage import (ACK_WORDS, FLOOR, LONG_CHARS, LONG_TERMS, META_CHARS, _CASE_SUFFIX, _CODE, _DATED,
                              _compile_dotted_patterns, _dotted_match_score, _folded_identifiers, _matches_keep, _path_key,
                              _query_dotted_names, _query_terms, _requested_name, note_name, pool, second_stems,
                              settings, split_blocks, written_names)

# What people say to each other and to an assistant in any conversation, whatever it is about.
EVERYDAY = frozenset(map(_stem, """
    hatirla hatirlat hatirlatir konusunu konusuna sectik sectim secmistik secmistim zamandi
    eder edilir ediyor yapilir yapilacak yapiliyor yapmaliyim
    abi abla acaba acil adam adet ait aklima aksam alan aldim aldik aliyor alir almak alsana ama anda anladim anlat anlatti
    ara arada arasinda arkadas artik asil aslinda asagi atalim ay ayni ayri az bak bakalim baksana baska basla basladi bazi
    belki belli ben bence benden beni beri bey bile bilgi bilmiyorum biraz birisi birkac birlikte bitti biz bizde bize bizi
    bos boyle bugun buldum bulur buna bunda bundan bunlar bunu bunun bura buyuk butun canim cevap cabuk calis calisiyor cikar
    cikti cok cunku daha dakika dedi dedik dedim degil demek demisti den der devam disari diger diye diyor dogru dolayi durum
    dun dusun eger eksik eski et etmek etti evet fakat falan fark fazla filan fikir galiba gece gecen gel geldi geliyor gelir
    gene genel gerek gerekiyor gercekten geri gibi gidecegim git gitti gonderecegim gonder gor gore gorunuyor gun guzel hadi
    hafta hala halde halletmek hani hanim hatirla hatirlat hatirliyorum hayir hazir hem hemen henuz hep hepsi her herhalde
    herkes hic hoca iki ikinci ilgili ilk ise iste istiyor iyi kac kaca kacta kadar kalan kaldi kalsin kanka karar kendi kez
    kisa kisaca kimden kime kisi konu konus konustuk konusmustuk koy kotu kucuk lazim lutfen mesaj mesela neden nerede neyse
    nihayet niye normal not oldugu olmaz olsun olur oluyor ona onlar onu onun ora orada orta obur once onceki oyle ozet ogren
    para peki resmen saat sabah sadece sakin sana sanirim sen senin sence sey seyi simdi suna surada siz size sonra sonuc
    sor sordu soruyor soru soyledi soylemisti sure sart tam tamam tane tarih tek tekrar tum tut tutar ugras unuttum uzun uc
    uzerinde ustune vakit var vardi ver verdi veriyor ya yahu yan yani yap yapacagim yaptik yapiyor yapar yarin yaz yazacagim
    yazar yazdi yazi yaziyor yeni yer yerine yerde yoksa yukari yuzden zaman zaten zor yazsana soylesene bakar misin olmus
    olacak olmasi yapmak yapmasi istemiyorum bilmem birden ariyor arayacagim bekle buradaki suradaki yardim liste basina
    notunu ac goster oku bul getir proje asama belge open read show tell please note document sonuna sira ornek kontrol metin cumle acikla cevir duzelt ekle sil degistir dosya
    actually after again all also always another any anything as ask back be because been before being best better between but
    by call can change check come could day doing don done down each english even ever every explain first fix give go going
    good got had help here him his i if into just keep know last less let like little long look made make many maybe me mean
    more most much need new next note now off old one only other out over own put quick really right run said same see send set
    she should since so some something still such take text than thanks their them then there these they thing things think
    those time today tomorrow too two under up update us use very want way we week well went while will without work would
    write yes yesterday yet you your
""".split()))
CODE = frozenset(map(_stem, """
    api app array async backend bash bug build button branch cache class cli code commit component config console container css
    database debug deploy docker endpoint error export file form framework frontend function github hook html http import index
    input install interface issue java javascript js json kod kodu kodlama key kubernetes lib library link linux log loop main
    merge method modal module node npm null object output package page parse patch php pr python push query react refactor regex
    release repo repository request response route script server sql state string sunucu table tablo terminal test token type
    typescript uygulama url user value variable veri veritabani version web yaml fonksiyon hata satir sutun sayfa buton klasor
    ekran degisken dizi sorgu derle calistir yukle ayar
""".split()))
_LIGHT = EVERYDAY | CODE
# A note about Türkan need not call her Hanım, nor hold what is asked about her: her number, or where she lives.
_TITLE = re.compile(r"(?:hanim|bey|hanimefendi|beyefendi|efendi|abi|abla|hoca|dayi|amca|teyze|yenge|eniste|usta|mudur)"
                    r"(?:n?[iu]n|[yn]?[aeiu]|[dt][ae]n?|y?l[ae])?")
_TITLE_ALSO = {"doktor": "dr", "avukat": "av", "profesor": "prof"}
# zammı is zam and reddi ret, in a vault that writes only the other one.
_DOUBLED = {"zamm": "zam", "zam": "zamm", "redd": "ret", "ret": "redd"}
# hakkım is hak, hattı hat and hissi his. Not hatta, hisse and hakkında; and Hakkı is a man too, so only for a command.
_DOUBLED_ENDING = re.compile(r"\b(hakk(?=i(?!n?m?(?:iz)?da(?!n)))|hatt(?=i)|hiss(?=i)|sirr(?=i))")
_ASKS = frozenset(map(_stem, "kim kimdi kimin kime kac kaca kacta kacti kadar kadardi zaman zamandi nerede nere nereye lira tl kisi".split()))
_ASKED_OF = re.compile(r"\b(?:numarasi|telefonu|adresi|maili|ibani|\w+[iu]yor)\b")
# A name of nothing but these says no more than a folder does; every project has its Kurallar.md (#811).
_STOCK = frozenset(map(_stem, "durum proje projeler not notlar karar kararlar arsiv sablon genel ozet guncel kural kurallar".split()))
_STOCK_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+kural(?:lar)?(?:[ \t]+#+)?[ \t]*\r?$", re.I | re.M)
# The person means something that was said, done or decided before.
_REMEMBERED = re.compile(r"\b(?!(?:artik|plastik|klasik|otomatik|grafik|pratik|elastik|mantik|sandik|yastik|bitik|acik)\b)"
                         r"(?:\w{2,}[dt][iu]k|\w{2,}m[iu]s(?:t[iu][kmn]?|[iu][mz])|\w+[iu]yordu\w*|\w+[ae]cakt[iu]\w*|ney[dt]i|kimdi|"
                         r"hangisiydi|neresiydi|nere[dy]e?ydi|zamandi|hatirlat|kacti|kactaydi|kadardi|did (?:we|i)|our)\b")

INDEX = "search.sqlite3"
# Another way to read words is another index: the version holds what this release makes of a few. Not the Unicode
# version: with two Pythons on one computer each would build the index of the other again.
_PROBE = "Kütüphanesindeki notlarımızı güncellediler, kutudakini; running tests İstanbul ŞEHİR 2026 kurulmalı D-68 2026_481 2026-12-03 3 ocakta lab 4 plan-2026-11-04 izni kağıdı kilide cüzdanını"
PASSAGE = 900  # characters
TEXT_CHARS = 3_600_000  # leading text of a note that is searched
BITS = 13  # a passage is note << BITS | its number
QUERY_WORDS = 32  # the rarest words of a prompt
# Pasted text (LONG_CHARS, LONG_TERMS) holds every common word of the vault: only its rarest words ask, and several
# of them have to stand together.
LONG_WORDS, LONG_TOGETHER, LONG_COMMON = 12, 4, 0.25
LEVELS = {"public": 0, "internal": 1, "private": 2}
NOBODY = 9  # the level of a note that no search may bring
CERTAIN = 1.7  # below this an automatic turn stays silent
UNASKED = 0.3  # more is needed when nothing says that the person asks about something of theirs
CODED = 1.0  # and more again when such a prompt speaks of code, in two words or more
LENGTHY = 0.2  # and for every time that a prompt is 2.7 times as long as one of 8 words: it meets more by chance
WHOLE = 0.66  # "X hakkında ne var" asks for notes: one that holds this share of X is certain
NAMED = 0.8  # and so is one that holds every word of a prompt that says nothing but names ("zirkon"), from this score on
BY_NAME = 1.5  # a note whose name holds all that was asked for goes before others by this much; it makes none certain
EVERYDAY_WEIGHT = 0.3
NUMBERED_WEIGHT = 1.1  # of "lab 4", which stands beside lab as one more spelling of it: Lab 4 goes before every other lab
CALLED_WEIGHT = 2  # of the full name of a note, for a question that says "my" with it: kiram, and the note is Kira
SPELLED_WEIGHT = 0.6  # of a word one letter away from the one that was written, or that the user's dictionary has for it
WEAKER = 0.7  # an automatic turn leaves out notes below this share of the best one
MOST = 3  # notes with one automatic turn
DAY = 300  # and of a day in daily/ about this much
ROOMY = 3 * PASSAGE  # a note up to this long is delivered whole where there is room, of a longer one the parts around
FEW, PENDING = 5, 0.02  # so many notes and this share of the vault may wait for the index before an automatic turn is silent
INCOMPLETE = "Arama dizini henüz tamam değil: notların hepsi aranmadı. Birkaç dakika sonra yeniden ara."
STEP = 0.3  # seconds of one write: a prompt that wants to index its own change waits no longer
_SCHEMA = (
    "CREATE TABLE state(made_for TEXT NOT NULL, sequence INTEGER NOT NULL, event TEXT NOT NULL)",
    "CREATE TABLE notes(note INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, digest BLOB NOT NULL, level INTEGER NOT NULL, "
    "replaces INTEGER NOT NULL, retired INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL, words TEXT NOT NULL)",
    "CREATE TABLE postings(word TEXT, passage INTEGER, value INTEGER, PRIMARY KEY(word, passage)) WITHOUT ROWID",
)


def passages(record):
    """[(start, end)] of about PASSAGE characters, cut after a line, else after a word."""
    text = "" if blank_person_form(record) else record["text"]
    if record.get("chat_trace"):  # a month of other conversations: one summary never brings the next one along
        return [match.span() for match in re.finditer(r"(?s)\S.*?(?=\n[ \t]*\n|\Z)", text[:TEXT_CHARS])][:1 << BITS] or [(0, 0)]
    spans, start, size = [], 0, min(len(text), TEXT_CHARS)
    while size - start > PASSAGE:
        half, full = start + PASSAGE // 2, start + PASSAGE
        end = max(text.rfind("\n", half, full), text.rfind(" ", half, full) if "\n" not in text[half:full] else -1) + 1 or full
        spans.append((start, end))
        start = end
    return spans + [(start, size)]


def _counts(text):
    folded = _fold(text)
    counts = _folded_counts(folded)
    for word in _folded_identifiers(folded):  # D-68 is one word more, D68
        counts.setdefault(word, 1)
    return counts


# With an older core the passages are those of 11, and the next complete update builds the index of 13.
VERSION = ("11:" if stored_record is json.loads else "13:") + hashlib.sha256(" ".join(sorted(_counts(_PROBE))).encode()).hexdigest()[:16]


@contextmanager
def _open(store, mode):
    """The index with the notes beside it. mode: "rwc", "ro" or "memory" for one that is gone with the connection."""
    path, timeout = store.state_dir / INDEX, min(store.busy_timeout, 1.0)
    if _context_deadline.get() is not None:
        timeout = min(timeout, max(0, _context_deadline.get() - time.monotonic()))
    if mode != "memory" and path.is_symlink():
        raise OSError("the search index is a link")
    if mode == "rwc":
        # Without O_BINARY, Windows drops a last byte of 0x1A when it opens a file for reading and writing.
        os.close(os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600))
    db = sqlite3.connect(":memory:" if mode == "memory" else sqlite_uri(path, mode), uri=True, timeout=timeout, isolation_level=None)
    try:
        db.execute("ATTACH ? AS vault", (sqlite_uri(store.database.resolve()),))
        yield db
    finally:
        db.close()


def _made_for(db):
    return VERSION + " " + (db.execute("SELECT value FROM vault.metadata WHERE key='index_id'").fetchone() or ("",))[0]


def _newest(db):
    """(sequence, event) of the last change of a note. A copy of memory.sqlite3 from yesterday has another one there."""
    return db.execute("SELECT sequence, record_id || ' ' || revision FROM vault.events ORDER BY sequence DESC LIMIT 1").fetchone() or (0, "")


def _sound(db):
    """Whether this index is ours and was made from these notes."""
    try:
        made_for, sequence, event = db.execute("SELECT made_for, sequence, event FROM state").fetchone()
        there = db.execute("SELECT record_id || ' ' || revision FROM vault.events WHERE sequence=?", (sequence,)).fetchone()
        return made_for == _made_for(db) and sequence <= _newest(db)[0] and (there is None or there[0] == event)
    except (sqlite3.OperationalError, TypeError) as error:
        if "no such" in str(error) or isinstance(error, TypeError):
            return False
        raise


def _waiting(db):
    """The notes whose passages are missing or may be old, the latest ones first."""
    changed = [id for id, in db.execute("SELECT record_id FROM vault.events WHERE sequence > (SELECT sequence FROM state) "
                                        "GROUP BY record_id ORDER BY MAX(sequence) DESC")]
    lost = db.execute("SELECT id FROM vault.records WHERE id NOT IN (SELECT id FROM notes) UNION ALL "
                      "SELECT id FROM notes WHERE id NOT IN (SELECT id FROM vault.records)")
    return list(dict.fromkeys([*changed, *(id for id, in lost)]))


def _step(db, seconds, rebuild=False):
    """One write of at most about `seconds`. Returns how many notes still wait."""
    until = time.monotonic() + seconds
    db.execute("PRAGMA secure_delete=ON")  # the words of a deleted note do not live on in free pages
    db.execute("BEGIN IMMEDIATE")
    if rebuild or not _sound(db):
        for table in ("state", "notes", "postings"):
            db.execute("DROP TABLE IF EXISTS " + table)
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO state VALUES (?, ?, ?)", (_made_for(db), *_newest(db)))
    waiting, rows, done, edges = _waiting(db), [], 0, 0
    for done, id in enumerate(waiting, 1):
        payload = (db.execute("SELECT payload FROM vault.records WHERE id=?", (id,)).fetchone() or (None,))[0]
        digest = hashlib.sha256(payload.encode("utf-8", "surrogatepass")).digest() if payload is not None else None
        old = db.execute("SELECT note, digest, replaces, words FROM notes WHERE id=?", (id,)).fetchone()
        if old and old[1] == digest:
            continue
        if old:
            count, *words = old[3].split(" ")
            last = max(0, int(count) - 1)
            db.executemany("DELETE FROM postings WHERE word=? AND passage BETWEEN ? AND ?",
                           [(word, old[0] << BITS, (old[0] << BITS) + last) for word in words])
            db.execute("DELETE FROM notes WHERE id=?", (id,))
        if payload is not None:
            try:
                _add(db, id, stored_record(payload), digest, rows)
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):  # an odd row costs only itself
                db.execute("INSERT INTO notes(id, digest, level, replaces, updated, words) VALUES (?,?,?,0,'','1')", (id, digest, NOBODY))
        edges += 1
        if time.monotonic() >= until:
            break
    db.executemany("INSERT INTO postings VALUES (?,?,?)", sorted(rows))
    if edges:
        # Superseded notes leave the search; one hidden replacement needs the whole graph.
        db.execute("UPDATE notes SET retired=0 WHERE retired")
        if db.execute("SELECT 1 FROM notes WHERE replaces LIMIT 1").fetchone():
            records = [json.loads(payload) for payload, in db.execute("SELECT payload FROM vault.records")]
            db.executemany("UPDATE notes SET retired=1 WHERE id=?", [(id,) for id in resolve_supersedes(records)[0]])
    if done == len(waiting):
        db.execute("UPDATE state SET sequence=?, event=?", _newest(db))
    db.execute("COMMIT")
    return len(waiting) - done


def _whole(name):
    """The full name of a note as one word of the index: İş and Su stand in too many texts to be found by their words."""
    return "=" + "_".join(_fold(name).split())


def _numbers(name):
    """2025/733 of a file or folder called 2025-733-kiraci-tahliye or dava-2025-733."""
    return _folded_identifiers(re.sub("(?<=[a-z])-|-(?=[a-z])", " ", _fold(name)))


def _add(db, id, record, digest, rows):
    hidden = _untrusted(record) or _rejected_inference(record) or sensitive_source(record.get("source"))
    level = NOBODY if hidden else LEVELS.get(effective_visibility(record), NOBODY)
    spans, counts, beside, name, fields, whole = passages(record), [], set(), set(), {}, set()
    if level != NOBODY:
        source = PurePosixPath(str(record.get("source", "")))
        # 2026-12-01-GÖREV-42 is named in the raw stem only
        name = set(_counts(" ".join(_name_candidates(record)))) | _folded_identifiers(_fold(source.stem)) | _numbers(source.stem)
        # Of the folder the part a person named: without the numbered shelves of the vault.
        shelf = " ".join([part for part in source.parts[:-1] if not re.search(r"\d00-", part)][-2:])
        place = (set(_counts(shelf + " " + str(record.get("project") or ""))) | _numbers(shelf)) - STOPWORDS - name
        if name <= _STOCK:
            place, name = place | name - {_stem("kural")}, set()
        beside, blank = name | place, blank_person_form(record)
        whole = {_whole(candidate) for candidate in _name_candidates(record)}
        counts = [_counts(_STOCK_HEADING.sub("", record["text"][start:end])) for start, end in spans]
        for word, often in _counts(json.dumps(record["facts"], ensure_ascii=False)[:META_CHARS]).items() if record.get("facts") and not blank else ():
            counts[0][word] = counts[0].get(word, 0) + often
        if _is_task(record):
            fields = _counts(" ".join(record[key] for key in TASK_SEARCH_FIELDS if isinstance(record.get(key), str)))
            fields = fields.keys() - beside.union(*counts)
    note = db.execute("INSERT INTO notes(id, digest, level, replaces, updated, words) VALUES (?,?,?,?,?,?)", (
        id, digest, level, bool(record.get("supersedes")), str(record.get("updated_at") or ""),
        " ".join([str(len(spans)), *sorted(beside.union(fields, whole, *counts))]))).lastrowid
    rows += [(word, note << BITS, 600) for word in {*fields, *whole}]  # what a task is about says its text
    for number, found in enumerate(counts):
        length = 1.2 * (0.25 + 0.75 * sum(often for word, often in found.items() if ":" not in word) / 100)
        for word in beside.union(found):
            often = found.get(word, 0) + 3 * (word in name) + (word in beside and word not in name)
            rows.append((word, note << BITS | number, round(2200 * often / (often + length))))


def _refused(error):
    """Another process writes, or this one may not: neither says anything about the index itself."""
    return isinstance(error, OSError) or getattr(error, "sqlite_errorcode", 0) & 255 in (
        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_IOERR, sqlite3.SQLITE_PERM)


def forget_index(state, names=(INDEX,)):
    """Delete a search index with all that SQLite keeps beside it. Returns the files that stay with their contents."""
    left = []
    for path in (state / (name + end) for name in names for end in ("", "-journal", "-wal", "-shm")):
        try:
            remove_file(path)
        except OSError:  # Windows, while another process reads it: an empty one is as harmless
            try:
                os.truncate(path, 0)
            except OSError:
                left.append(path)
    return left


# What releases before 3.40.0 kept: words of notes that nobody would ever clean again.
OLD_FILES = ("passages.sqlite3", "passages.json", "token-counts.json", "passage-warm.json")


def fill(store, seconds=600.0, rebuild=False):
    """Bring the index up to date in short writes, so that nobody waits long. Returns how many notes still wait, None when
    it could not write. A damaged index is thrown away and begun again; the notes themselves are safe without it."""
    until, left, again = time.monotonic() + seconds, None, True
    while True:
        try:
            with _open(store, "rwc") as db:
                left = _step(db, min(STEP, max(0.0, until - time.monotonic())), rebuild)
                rebuild = False
        except (sqlite3.DatabaseError, TypeError, ValueError, OSError) as error:
            if _refused(error) or not again:
                return left
            again = False
            forget_index(store.state_dir)
            continue
        if left == 0 or time.monotonic() >= until:
            if left == 0 and any((store.state_dir / name).exists() for name in OLD_FILES):
                forget_index(store.state_dir, OLD_FILES)
            return left
        time.sleep(0.02)  # for whoever else wants to write


def missing(store):
    """Whether notes wait for the index, or there is none."""
    try:
        with _open(store, "ro") as db:
            return not _sound(db) or bool(_waiting(db))
    except (sqlite3.DatabaseError, OSError, UnicodeDecodeError):
        return True


def _spelled(db, word, level):
    """The words of visible notes one letter away from a word the vault does not hold. A short word with another
    letter, or without its last one, is another word: kural is not kurul, nor altın altı."""
    letters, near = "abcdefghijklmnopqrstuvwxyz", set()
    for i in range(len(word) + 1):
        left, right = word[:i], word[i:]
        near |= {left + right[1:], left + right[1:2] + right[:1] + right[2:]}
        near |= {left + letter + rest for letter in letters for rest in (right, right[1:])[:1 + (len(word) > 5)]}
    near = sorted(near - {word, "", word[:-1] if len(word) < 6 else ""})
    return [found for at in range(0, len(near), 900) for found, in db.execute(  # an older SQLite takes 999 values
        f"SELECT DISTINCT word FROM postings AS p WHERE word IN ({','.join('?' * len(near[at:at + 900]))}) AND EXISTS("
        "SELECT 1 FROM notes WHERE note = p.passage >> ? AND level <= ? AND NOT retired)", [*near[at:at + 900], BITS, level])]


def rank(db, words, level, long=False, light=frozenset(), meant={}, aside=frozenset()):
    """([[score, note id, digest, passage number, the note's second passage or None, share]], {word: spellings one letter
    away}, {spelling: its weight}), best first.

    words: {word: [spellings, those of a vault without the first ones]}. meant: {word: the user's own words for it}.
    A score is counted in words that only one note holds: 1.0 is one such word, met once. share: how much of what was
    asked, without the words of `light` and `aside`, the passage holds; 9 for a code like D-68, 10 for a file number.
    """
    # Three notes say nothing about which words are rare, so a small vault counts as one of a hundred.
    # Only the notes this reader may see count: private ones must not change what the others bring.
    notes = db.execute("SELECT COUNT(*) FROM notes WHERE level <= ? AND NOT retired", (level,)).fetchone()[0]
    total, common = max(100, notes), max(3, LONG_COMMON * notes) if long else notes
    asked, fixes, seen = [], {}, set()

    def ask(word, spellings, share=1.0):
        # boyum boyun: one "boy" answers one word. The numbers of a long pasted list ask for nothing.
        spellings = [spelled for spelled in spellings if spelled not in seen and not (long and ":" in spelled)]
        seen.update(spellings)
        rows = [(spelled, db.execute(
            "SELECT COUNT(DISTINCT note) FROM postings CROSS JOIN notes ON note = passage >> ? WHERE word=? AND level <= ? "
            "AND NOT retired", (BITS, spelled, level)).fetchone()[0]) for spelled in spellings]
        for spelled, found in rows:
            if 0 < found <= common:
                weight = share * math.log(1 + (total - found + 0.5) / (found + 0.5)) / math.log(2 * total + 2)
                asked.append((weight * (NUMBERED_WEIGHT if ":" in spelled else EVERYDAY_WEIGHT if word in light else 1), spelled, word,
                              10 if "/" in word else 9 if _CODE.fullmatch(word) else word in subject))
        return any(found for _, found in rows)
    subject = words.keys() - light - aside
    for word in sorted(words, key=lambda word: (-len(word), word)):
        ask(word, [name for name in words[word][-1] if name.startswith("=")])  # beside the others, never instead of them
        if (not any(ask(word, sorted(spellings)) for spellings in words[word])
                and len(fixes) < 12 and 5 <= len(word) <= 24 and word.isalpha()):
            fixes[word] = [near for near in _spelled(db, word, level) if near not in words]
            ask(word, fixes[word], SPELLED_WEIGHT)
        ask(word, sorted(meant.get(word, ())), SPELLED_WEIGHT)
        # One line "kiramı yatırdım" in a diary does not hide the note called Kira; another note that says kiram still does.
        if _without_my(word) in words[word][-1] and not db.execute(
                "SELECT 1 FROM postings CROSS JOIN notes ON note = passage >> ? JOIN vault.records USING (id) WHERE word=? AND level <= ? "
                """AND NOT retired AND payload NOT LIKE '%"source":"daily/%' LIMIT 1""", (BITS, word, level)).fetchone():
            ask(word, [_without_my(word, name=True)], CALLED_WEIGHT)
    asked = sorted(asked, key=lambda row: (-row[0], row[1]))[:LONG_WORDS if long else QUERY_WORDS]
    if not asked:
        return [], fixes, {}
    best, weights, numbered = {}, {row[1]: row[0] for row in asked}, {}
    for score, id, digest, number, held, labels, plain, hit in db.execute(
            f"WITH asked(weight, word, meant, subject) AS (VALUES {','.join(['(?,?,?,?)'] * len(asked))}), "
            "held AS (SELECT passage, subject, MAX(weight * value) AS score, MAX(instr(word, ':') > 0) AS label, "
            "MAX(weight * value * (instr(word, ':') = 0)) AS plain FROM asked CROSS JOIN postings "
            "USING (word) GROUP BY passage, meant), "
            "added AS (SELECT passage, ROUND(SUM(score) / 1000, 6) AS score, SUM(subject) AS held, SUM(label) AS labels, "
            "SUM(plain) / 1000 AS plain, MAX(subject) AS hit FROM held "
            "GROUP BY passage HAVING COUNT(*) >= ? OR hit >= 9) "
            "SELECT score, id, digest, passage & ?, held, labels, plain, hit FROM added JOIN notes ON note = passage >> ? "
            "WHERE level <= ? AND NOT retired ORDER BY score DESC, updated DESC, id, passage",
            [value for row in asked for value in row] + [LONG_TOGETHER if long else 1, (1 << BITS) - 1, BITS, level]):
        if id not in best:
            held -= 0.01 * (hit < 9 and labels and plain < NAMED)  # the 2 of "2. adımı yap" makes no note NAMED that adım does not
            best[id] = [score, id, digest, number, None, hit if hit >= 9 else held / len(subject) if subject else 0]
            numbered[id] = labels
        elif hit >= 9 and hit > best[id][5]:
            # A lower scoring passage may be the only one that holds the requested file number.
            best[id][3:] = number, best[id][3], hit
        elif best[id][5] < 9 and labels > numbered[id]:  # Bölüm 8 of a book, unless a code already settled it
            best[id][3:5], numbered[id] = (number, best[id][3]), labels
        elif best[id][4] is None:
            best[id][4] = number
    return list(best.values()), fixes, weights


_ROOTS_IN_M = ("kalem", "ekim", "ilim", "izin", "hacim")  # a pen is not my castle, nor leave your trace


def _without_my(stem, name=False):
    """kiram, kiran and kiramın are kira to a note, evimiz is ev; _stem peels what follows a longer consonant root."""
    stem = re.sub("(?<=..[mn])[iu]z$", "", stem)
    if len(stem) < 4 or stem in _ROOTS_IN_N or stem in _ROOTS_IN_M or not re.search("[aeiou][mn]$", stem):
        return None
    root = stem[:-2] if len(stem) == 4 and stem[2] in "iu" else stem[:-1]
    return _whole(root) if name else _stem(root)


def _question(query, project, automatic):
    """({word: [spellings, those of a vault without the first ones]}, the words that name the project, those only a pasted
    link holds, {word: (second stem, test)}). No words: nothing was asked."""
    own = _tokens(project or "")
    terms, joined = _query_terms(query, STOPWORDS, loose=not automatic)
    if automatic and terms - own <= ACK_WORDS or terms <= own:
        return {}, own, set(), {}
    second = second_stems(query, terms, STOPWORDS)
    second = {term: found for term, found in second.items() if term.isalpha()}
    mine = not automatic or len(terms) <= 4  # in a longer message kere for Kerem would only add up
    doubled = () if automatic else _DOUBLED_ENDING.findall(_fold(query))
    # durum is a word of its own, and dur only what is left of it in a vault that never says durum.
    words = {term: [{term, second.get(term, (term,))[0], _TITLE_ALSO.get(term, term)},
                    {_short_root(term), mine and _without_my(term), _DOUBLED.get(term), term in doubled and term[:-1]}
                    - own - {None, False}] for term in terms}
    # Selman'ın is not "your Selma" in a vault that knows a Selman. But many people write Annem'in and Kedim'in.
    for term in {_stem(name) for name in re.findall(r"\b[a-z]{2,29}n(?=['’][a-z])", _fold(query))} & words.keys():
        words[term].append(set())
    grouped = _grouped_numbers(query)
    for term in terms:  # a note writes 18.500, a question 18500
        if re.fullmatch(r"[\d.]+", term):
            words[term][0].add(term.replace(".", "") if "." in term else grouped.get(term, (0, term))[1])
    for part, name in joined.items():  # claude-mem is also claudemem, and no more than its two words
        words.setdefault(part, [{part}])[0].add(name)
    for label in _folded_identifiers(_fold(query)):
        for word in {label.partition(":")[0], label.replace(":", "")} & words.keys():  # lab 4, or lab4 as one word
            words[word][0].add(label)
    # The command "kira" also finds Kiram, "anne telefonu" Annem. But "bu sene ne yaptım" is not about Senem, nor yapı about Yapım.
    alone = "" if automatic else _ASKED_OF.sub("", _fold(query)).strip()
    if re.fullmatch("[a-z]{3,}[aeo]", alone) and _stem(alone) in words and alone + "m" not in _ROOTS_IN_M:
        words[_stem(alone)][-1].add(_whole(alone + "m"))
    # The project was chosen by its name: all its notes hold that, so it says nothing about any of them.
    return {word: words[word] for word in words if word not in own}, own & terms, set(_link_topic(query, terms)[1]), second


def _needed(query, words):
    """The score below which an automatic turn stays silent."""
    line = CERTAIN + LENGTHY * math.log(len(words) / 8)
    if not _REMEMBERED.search(_fold(query)):
        line += UNASKED + CODED * (len(CODE.intersection(words)) >= 2)
    return line


def _dictionary_payloads(store, db):
    """The indexed, not retired records that may be the term dictionary."""
    # A connection of its own: the certificate names its tables unqualified, which through `db` would be the index.
    with store._connect() as own:
        found = own.execute("SELECT id, payload FROM records WHERE id IN (SELECT id FROM markdown_sources WHERE source=?)",
                            (TERM_DICTIONARY_SOURCE,)).fetchall() if _certified_map(own) else None
    if found is not None:
        return [payload for id, payload in found
                if db.execute("SELECT 1 FROM notes WHERE id=? AND NOT retired", (id,)).fetchone()]
    # Without that certificate a record may be missing from the map (never synced, ingested JSON): read them all.
    return [payload for payload, in db.execute(
        "SELECT payload FROM vault.records JOIN notes USING (id) WHERE NOT retired AND instr(payload, ?)",
        (TERM_DICTIONARY_SOURCE,))]


def _users_words(store, db, words, audience, project):
    """{word: the user's own words for it}, of knowledge/Sozluk.md, unless it is another project's, and the dictation aliases."""
    records = [record for record in map(json.loads, _dictionary_payloads(store, db))
               if record["source"] == TERM_DICTIONARY_SOURCE
               and (project is None or (record.get("project") or project) == project)]
    meant = {}
    if records:
        _dictionary_expansion(_term_dictionary(store._eligible(audience, records=records)[0]), set(words), meant)
    for heard, name in _dictation_aliases(store.vault_root).items():
        meant.setdefault(_stem(heard), set()).add(_stem(name))
    return meant


_PLAIN = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _named(query, records, project, own, current):
    """Those of `records` that the prompt asks for by name: "KVKK notunu göster" and "MQTT'yi aç" the only note of
    that name, "Lale Bahçe kararlar" the notes of that project whose names hold the rest. Only `current` ones count."""
    if own and len(query) <= 160:
        rest = _question(query, project, True)[0].keys()
        found = {r["id"] for r in records if rest and rest <= _counts(" ".join(_name_candidates(r))).keys() and current(r)}
        return found if len(found) <= 5 else set()  # a word many names hold asks for none of them
    name = _requested_name(query)
    if not name:
        return set()
    whole = re.compile(r"""(?<![^\s(“"'‘\[`])""" + re.escape(name.translate(_PLAIN)) + "(?=(?:['’](?:"  # MQTT is not MQTT-2
                       + "|".join(sorted(_CASE_SUFFIX)) + r""")?)?[.,:;!?…]{0,4}(?:$|[\s)\]”"`]))""")
    found = {r["id"] for r in records
             if whole.search(unicodedata.normalize("NFC", str(r.get("title") or "")).translate(_PLAIN)) and current(r)}
    return found if len(found) == 1 else set()


def _asked_of(query, words, light):
    """(the words that a note about the name in this question need not hold, whether the name is a person with a title)."""
    said = re.findall(r"\w+", _fold(query))
    aside = _tokens(" ".join(_ASKED_OF.findall(_fold(query)))) & words.keys()
    aside |= {word for word in words if _ASKS & (words[word][0] | {word})}
    asks = aside or not {"kim", "ne"}.isdisjoint(said)
    # Behind a name only: "abi bana kod yaz" speaks to somebody, and so does "olmadı abi", which asks nothing.
    titles = {word for name, title in zip(said, said[1:]) if _TITLE.fullmatch(title) and not _TITLE.fullmatch(name)
              and (asks or title not in ("abi", "abla", "hoca", "usta"))
              and _tokens(name) & words.keys() - light for word in _tokens(title) & words.keys()}
    aside |= titles
    return (aside, bool(titles)) if words.keys() - light - aside else (frozenset(), False)


def _only_name(query, subject):
    """The one name a prompt asks about, as it was typed. None: it asks for more, or the name is no plain word."""
    name = _requested_name(query)
    if name is None and len(subject) == 1:
        name = next((part for part in re.split(r"['’]\w*|[^\w.+#/-]+", query) if subject <= _tokens(part)), None)
    return name if name and name.isalnum() else None


_ADDRESS = re.compile(r"(?<!\S)\S*?(?:://|@|\\)\S*")
# A sign parts two words unless it can belong to a name: a dot, a hyphen, a slash, an underscore, the plus of NET+. A dot and
# a hyphen part them too where a capital and a small letter follow: Dr.Selin, İzmir-Bodrum, but not NET-next or api.NET.
_PARTS = re.compile(r"[+#](?=[^\W\d])|[^\w.\-/+#\u0300-\u036f\u2010\u2011\uff0e]+|(?<=\w)[.\-](?=[A-ZÇĞİÖŞÜ][a-zçğıöşü])|(?<=\d)\.(?=[^\W\d])")


def _stands(name, wanted, record):
    """Whether a note names it: NET is not folder\\NET, NET-next, NET.txt or a part of an address. 18.500 is 18500, not 500."""
    text = unicodedata.normalize("NFC", "\n".join((*_name_candidates(record), record["text"][:200_000])))
    plain = []
    for part in _PARTS.split(_ADDRESS.sub(" ", text)):
        part = re.sub(r"(?<=\d)\.(?=\d{3}(?!\d))", "", part.strip(".-_").replace("-", ""))
        plain += [piece for piece in part.split("/", part.count("/") == 1) if piece.isalnum()]
    if _LIGHT & wanted and written_names(name):  # VaR, and not every "var"
        return any(piece.startswith(name) for piece in plain)
    return not wanted.isdisjoint(_counts(" ".join(plain)))


def _look(db, row, record, asked, dotted, doubts):
    """What only the note itself can tell: that mavi.example.com is one name and not three words, that kulübesini is not
    kulüp, and (returned) whether its name holds all that was asked for."""
    if dotted or doubts:
        start, end = passages(record)[row[3]]
    if dotted:
        row[0] += _dotted_match_score(record, start, end, dotted)
    text = "\n".join((*_name_candidates(record), record["text"][start:end])) if doubts else ""
    for word, stem, test, weight in doubts:
        if not test(text) and word not in _tokens(text):
            for value, in db.execute("SELECT value FROM postings WHERE word=? AND passage = (SELECT note FROM notes WHERE id=?) << ? | ?",
                                     (stem, row[1], BITS, row[3])):
                row[0], row[5] = row[0] - weight * value / 1000, 0
    names = _counts(" ".join(_name_candidates(record))) if asked else ()
    return bool(asked) and not any(forms.isdisjoint(names) for forms in asked)


def _later(store, record, other):
    """Whether a note was last written on a later day than the other: by the dates in them or in front of their names, or by
    their files when one has none. A vault that was copied or cloned has one day for all its files, and then none is later."""
    days = [re.match(r"\d{4}-\d\d-\d\d", str(r.get("updated_at") or PurePosixPath(r["source"]).name)) for r in (record, other)]
    try:
        days = [day[0] for day in days] if all(days) else [
            time.localtime(os.stat(store.vault_root / r["source"]).st_mtime)[:3] for r in (record, other)]
    except (OSError, ValueError, OverflowError):
        return False
    return days[0] > days[1]


def _find(store, db, wordings, project, audience, statuses, automatic, limit, gone, today=None, diary=False, plenty=None,
          user_exclude=False):
    """([[score, record, passage number, second one, its wording]], [{word: spellings} of each wording], notes changed
    since the sync, how many were not read), best first: fresh, visible and of the statuses asked for; `limit` of them, or
    None for all. Of all, those that only stand behind `plenty` open notes are not read, unless a project or a status is
    asked for: the index does not know these."""
    query, about, spelled, best, names, doubts = wordings[0], automatic and asks_about_topic(wordings[0]), [], {}, [], []
    asks = set()  # the words of all wordings
    for wording in wordings:
        words, own, linked, second = _question(wording, project, automatic)
        asks |= words.keys()
        meant = {} if automatic else _users_words(store, db, words, audience, project)
        # The site of a link that only goes along with a question is not what it asks for.
        beside = " ".join(word for word in wording.split() if "://" not in word)
        names += _query_dotted_names(beside if _tokens(beside) - STOPWORDS else wording)
        length = sum(len(word) + 1 for word in wording.split() if len(word) <= 64)  # a pasted key or hash is one word
        # Beside the name of a project an everyday word is the topic: "Lale Bahçe kontrol listesi".
        common = frozenset() if own else EVERYDAY if about else _LIGHT
        light = linked | {word for word in words if common & (words[word][0] | {word})} - written_names(wording)
        aside, person = _asked_of(wording, words, light) if automatic else (frozenset(), False)
        rows, fixes, weights = rank(db, words, LEVELS[audience], length > LONG_CHARS or len(words) > LONG_TERMS, light, meant, aside)
        # A longer wording has more chances to score. Divide by the square root of its indexed
        # term count, keeping both scores and stem corrections in the first wording's units.
        if wording == query:
            first_terms = len(weights)
        elif best and rows:
            scale = math.sqrt(first_terms / len(weights))
            for row in rows:
                row[0] *= scale
            weights = {word: weight * scale for word, weight in weights.items()}
        spelled.append({**meant, **{word: near for word, near in fixes.items() if near}})
        doubts += [(word, stem, test, weights[stem]) for word, (stem, test) in second.items() if stem in weights]
        for row in rows:  # a note is as good as the better wording says, and better when both bring it
            better, worse = sorted((best.get(row[1], [0]), [*row, wording]), key=lambda row: -row[0])
            # Keep the combined score, but cut around the wording that actually found the code.
            evidence = worse if len(worse) > 1 and worse[5] >= 9 and worse[5] > better[5] else better
            best[row[1]] = [better[0] + 0.3 * worse[0], *evidence[1:5], max(better[5:6] + worse[5:6]), evidence[6]]
    found = sorted(best.values(), key=lambda row: -row[0]) if len(wordings) > 1 else list(best.values())
    if not asks and not automatic and project and own & _tokens(query):
        # Nothing but the name of the project: its notes, the latest ones first.
        found = [[0, id, digest, 0, None, 0, query] for id, digest in db.execute(
            "SELECT id, digest FROM notes WHERE level <= ? AND NOT retired ORDER BY updated DESC, id", (LEVELS[audience],))]
    numbered = any("/" in word and word[0].isdigit() for word in asks)
    if numbered:  # another file can match all the rest of 2026/481, and D-68 beside it: the note of another case never comes
        cases = {}
        for id, word in db.execute("SELECT DISTINCT id, word FROM postings JOIN notes ON note = passage >> ? WHERE "
                                   "word > '19' AND word < '21' AND word LIKE '____/%'", (BITS,)):
            cases[id] = cases.get(id) or word in asks
        found = [row for row in found if cases.get(row[1])] or [row for row in found if row[1] not in cases]
    coded = [row for row in found if row[5] >= 9]  # a code is certain, and then nothing else is
    if coded and numbered or automatic and (coded or numbered):
        found = coded
    allowed, config = _allowed_statuses(statuses), settings(store.state_dir)
    dotted, chosen, stale, days, checked = _compile_dotted_patterns(tuple(names)), [], 0, {}, {}
    readings = lambda path: (_path_key(path), _path_key(path.replace("I", "ı")))  # as in pool
    left_out = tuple(key for path in config["exclude"][2:] for key in readings(path))  # by the user, behind the two defaults

    def eligible(records):
        nonlocal stale
        fresh, old = store._eligible(audience, project, records=records)
        stale += old
        kept = {r["id"] for r in fresh}
        checked.update((r["id"], r["id"] in kept) for r in records)
        return fresh

    def current(record):
        """Whether the file of a note is still the one that was indexed. On a cold disk or behind a virus scanner this is
        the slowest step: a prompt asks it of a note that is about to be chosen, not of every match."""
        if record["id"] not in checked:
            eligible([record])
        return checked[record["id"]]

    def read(rows):
        """{id: record} of those of these rows that may be delivered, once `current` agrees."""
        records = []
        for _, id, digest, *_ in rows:
            payload = (db.execute("SELECT payload FROM vault.records WHERE id=?", (id,)).fetchone() or (None,))[0]
            if payload and id not in gone and hashlib.sha256(payload.encode("utf-8", "surrogatepass")).digest() == digest:
                records.append(stored_record(payload))
        # A homepage is made of other notes: it is put together before anything is read in it.
        unread = automatic and not store._homepage_dependent(records)
        fresh = records if unread else eligible(records)
        if automatic:
            seen, fresh = fresh, pool(store, fresh, statuses, config["exclude"], superseded=(), strict_keep=config.get("strict_keep", ()))
            kept = {r["id"] for r in fresh}
            days.update((r["id"], r) for r in seen if diary and r["id"] not in kept and _path_key(r["source"]).startswith("daily/")
                        and not any(key.startswith(left_out) for key in readings(r["source"])) and _status_allowed(r, allowed))
        elif user_exclude and left_out:  # before the limit: a big archive must not take the place of the other notes
            keep = config.get("strict_keep", ())
            paths = {r["id"]: readings(unicodedata.normalize("NFC", r["source"])) for r in fresh}
            fresh = [r for r in fresh if not any(key.startswith(left_out) for key in paths[r["id"]])
                     or any(_matches_keep(key, keep) for key in paths[r["id"]])]
        return {r["id"]: r for r in fresh if _status_allowed(r, allowed)}
    exact = {}  # of two wordings, none may bring a name past the file number that the other asks for
    for wording in wordings if config["floor"] < 1 and not (numbered and len(wordings) > 1) else ():
        name = note_name(wording)
        if not name and not automatic and (len(wordings) > 1 or not words and not found) and _tokens(wording) <= STOPWORDS:
            name = wording.strip()
        if not name:
            continue
        rows = rank(db, {_whole(name): [{_whole(name)}]}, LEVELS[audience])[0]
        rows = rows if project else rows[:64]  # the index does not know which of them are of the project
        fresh = read(rows)
        rows = [[*row, wording] for row in rows
                if row[1] in fresh and _fold(name) in map(_fold, _name_candidates(fresh[row[1]])) and current(fresh[row[1]])]
        # Up to three notes called Kira all answer "Kira notuna bak". Kurallar, which every project has, is a question.
        if automatic and (len(rows) == 1 or len(rows) in (2, 3) and _tokens(name) - STOPWORDS - _STOCK - _LIGHT):
            called = [[row[0], fresh[row[1]], row[3], row[4], query] for row in rows]
            return called[:limit], spelled, stale, 0 if limit is None else max(0, len(called) - limit)
        exact.update((row[1], row) for row in rows if not automatic and row[1] not in exact)
        stale = 0
        checked.clear()
    for row in exact.values():
        row[0] += 2 * BY_NAME + max((other[0] for other in found), default=0)
    found = [*exact.values(), *(row for row in found if row[1] not in exact)]
    ratio = config["floor"] / FLOOR  # strict_floor of the user's settings moves the lines in the same proportion
    line = certain = _needed(query, words) * ratio if automatic and words else 0
    enough = WHOLE if about else 1 if person or words.keys().isdisjoint(light - aside) else 9
    # Below both thresholds only a dotted name can gain enough on reading. A project or a request
    # by name can still use the fallback and its later diary entry.
    weak = (automatic and all(row[0] < line and row[5] < enough for row in found)
            and not (own or _requested_name(query)))
    # "dolar ne kadar" is about the world, unless a note is called so; and Kerem is kere (kiram is kira) only by name.
    called = not about and not person and not aside.isdisjoint(light) or automatic and any(
        words[word][0].isdisjoint(weights) and _without_my(word) in weights for word in words)
    asked = [set().union(*words[word]) for word in words.keys() - light - aside] if words and len(wordings) == 1 else []
    asked = asked if len(asked) <= 3 else []
    alone = _only_name(query, words.keys() - light - aside) if automatic and words else None
    wanted = set().union(*(forms for word in _tokens(alone or "") & words.keys()
                           for forms in (*words[word], fixes.get(word, ()))))
    said = automatic and len(words) > 3 and re.compile(  # - (20:00) Ben: "the question", and nothing else on that line; no heading
        r"(?m)^(?! *#)(?:[^\w\n]|[\d_])*(?:\w+:[^\w\n]*)?" + re.escape(_fold(query).strip(" .!?")) + r"(?:[^\w\n]|[\d_])*$")
    size, at, named, held, later, top = 24 if dotted or doubts or asked else 8, 0, set(), 0, [], 0
    while at < len(found) and (limit is None or len(chosen) < limit or limit and statuses is None and all(
            _is_closed_task(row[1]) for row in chosen)):  # an open note goes before them, wherever it stands
        _check_deadline()
        if (plenty and at >= 2 * size and project is None and statuses is None and found[at][0] < found[at - 1][0]
                and sum(not _is_closed_task(row[1]) for row in chosen) >= plenty):
            break
        if weak and not chosen and (not dotted or at >= 2 * size):
            break
        part, at = found[at:at + size], at + size
        fresh = read(part)
        if (dotted or doubts or asked) and at <= 2 * size:  # farther down nothing is delivered, only counted
            named |= {row[1] for row in part if (record := fresh.get(row[1]) or days.get(row[1]))
                      and _look(db, row, record, asked, dotted, doubts)}
            part.sort(key=lambda row: -row[0] - BY_NAME * (row[1] in named))
        for score, id, _, number, second, share, wording in part:
            if limit and len(chosen) >= limit and not any(_is_closed_task(row[1]) for row in chosen) and (
                    score + BY_NAME * (id in named) < min(row[0] + BY_NAME * (row[1]["id"] in named) for row in chosen)):
                break  # all places are taken by better ones, and only a closed task would make room
            if id not in fresh:
                continue
            # The best note a reader may get decides, not the best one there is.
            weaker = automatic and share < 9 and score < WEAKER * top
            if weaker:
                # It may hold the newer decision. That the person asks for notes is settled by now. One with the name
                # in it stands before stronger ones, so those still get their turn.
                if (not later and score >= CERTAIN * ratio and share >= held / 2
                        and _later(store, fresh[id], chosen[0][1]) and (not alone or _stands(alone, wanted, fresh[id]))
                        and current(fresh[id])):
                    later = [[score, fresh[id], number, second, wording]]
                if id in named or not current(fresh[id]):
                    continue
                at = len(found)
                break
            if share < 9 and score < line and (share < enough or score < NAMED * ratio or called and id not in named):
                # a weaker one may hold more of what was asked
                if id in named or not chosen and score >= NAMED * ratio or not current(fresh[id]):
                    continue
                at = len(found)
                break
            if alone and not _stands(alone, wanted, fresh[id]) or not current(fresh[id]):
                continue
            if said and not chosen and said.search(_fold(fresh[id]["text"][slice(*passages(fresh[id])[number])])):
                limit = min(limit, 2)  # a diary that repeats the question measures no other note: the best of those comes too
            else:
                line, top = 0 if score >= line or not called else line, top or score
            held = held if chosen else share
            chosen.append([score, fresh[id], number, second, wording])
    if limit is None or len(chosen) < limit:
        chosen += later
    if certain and not chosen and config["floor"] < 1 and (own or _requested_name(query)):
        fresh = read(found[:64])
        only = _named(query, [r for r in fresh.values() if statuses or not _is_closed_task(r)], project, own, current)
        chosen = [[row[0], fresh[row[1]], row[3], row[4], query] for row in found[:64] if row[1] in only]
    # Closed tasks last; of two that match alike, the one that is due first.
    chosen.sort(key=lambda row: (statuses is None and _is_closed_task(row[1]), -row[0] - BY_NAME * (row[1]["id"] in named),
                                 not is_due_task(row[1], today)))
    chosen = chosen[:limit]
    # The new decision often stands only in the diary of a day. A day never comes by itself, the long ones match everything
    # (#43): one passage of one later day comes last, after the note that it may have changed.
    shares = {row[1]: row[5] for row in found}
    for score, id, _, number, _, share, wording in sorted(found, key=lambda row: -row[0]) if days and chosen and limit > 1 else ():
        if score < CERTAIN * ratio:
            break
        if (id in days and share >= held / 2 and (not alone or _stands(alone, wanted, days[id])) and _later(store, days[id], chosen[0][1])
                # Where all places are taken it does not push out a note that holds as much and is not older.
                and (len(chosen) < limit or shares[chosen[-1][1]["id"]] < share or _later(store, days[id], chosen[-1][1]))
                and current(days[id])):
            chosen[limit - 1:] = [[score, days[id], number, number, wording]]
            break
    return chosen, spelled, stale, max(0, len(found) - at)


def _ask(store, seconds, write, ask):
    """ask(db, waiting) with an index that is as complete as `seconds` allow; in memory when the file cannot be used."""
    tried, damaged = not write, False
    deadline = _context_deadline.get()
    if deadline is not None:
        seconds = min(seconds, max(0, (deadline - time.monotonic()) / 2))
    while True:
        try:
            with _open(store, "ro") as db:
                if deadline is not None:
                    db.set_progress_handler(lambda: time.monotonic() >= deadline, 1000)
                waiting = _waiting(db) if _sound(db) else None
                if waiting == [] or tried and waiting is not None:
                    return ask(db, len(waiting))
        except (sqlite3.DatabaseError, OSError, UnicodeDecodeError) as error:  # the last: SQLite quotes a damaged schema
            _check_deadline()
            damaged = not _refused(error)
        if tried:
            break
        tried = True
        if fill(store, seconds, rebuild=damaged) is None and deadline is None:
            break  # the file cannot be written: a command has the time to read every note again
    with _open(store, "memory") as db:
        return ask(db, _step(db, seconds))


def search(store, query, project=None, audience="internal", statuses=None, limit=5, strict=False, today=None, also=None,
           write=True, every=False, diary=False, user_exclude=False):
    """([[score, record, passage number, second one, its wording]], [{word: spellings} of each wording], notes changed
    since the sync, how many more match and were not read, whether notes are missing in the index), best first.
    strict: an automatic turn, which may stay silent. every: for a caller that counts what it leaves out; 2 * limit of
    them are ready to be delivered.
    diary: a later day of daily/ may stand last, for a prompt; the second passage is then the first one again.
    user_exclude: a search that is not strict leaves out the strict_exclude folders of the user too, but not daily/ by itself."""
    if audience not in LEVELS or not isinstance(query, str) or type(limit) is not int or limit < 0:
        raise ValueError("invalid query, audience or limit")
    statuses = [statuses] if isinstance(statuses, str) else statuses
    wordings = [query] if also is None or also == query else [query, also]

    def ask(db, waiting):
        if strict and waiting > FEW + PENDING * db.execute("SELECT COUNT(*) FROM vault.records").fetchone()[0]:
            return [], [], 0, 0, True
        gone = store._superseded_ids() if waiting else ()  # a waiting note may replace one that would still be delivered
        return *_find(store, db, wordings, project, audience, statuses, strict, None if every else limit, gone, today,
                      diary, 4 * limit if every else None, user_exclude), bool(waiting)
    # A read-only store protects the notes, not this file: a prompt during a sync still keeps its progress. A search that
    # promised to write nothing (--no-sync, the panel) takes the index as it is.
    chosen, spelled, stale, unread, partial = _ask(store, 1.0 if strict else 20.0, write and (strict or not store.read_only), ask)
    # A note can move or turn private while others were read: look once more before it leaves.
    # One that drops out lets the next ones in: these are looked at in the same way.
    if limit == 0:
        return (chosen if every else []), spelled, stale, unread, partial
    ready, more = [], chosen
    while True:
        part, more = more[:2 * limit], more[2 * limit:]
        still = {r["id"] for r in store._eligible(audience, project, records=[row[1] for row in part])[0]}
        part = [row for row in part if row[1]["id"] in still]
        if any(_is_task(row[1]) for row in part):
            # Secrets in the title and the fields of a task stay here, and a note that only they brought.
            screen = store.task_screen()
            for row in part[:]:
                shown = screen(row[1])
                if shown != row[1]:
                    asked = _question(row[4], project, strict)[0]
                    if asked and asked.keys().isdisjoint(_counts(_delivered_text([shown.get(key) for key in shown if key != "source_sha256"]))):
                        part.remove(row)
                    row[1] = shown
        ready += part
        if not more or len(ready) >= 2 * limit:
            return ready + more, spelled, stale, unread, partial


def _originals(chosen):
    """Without the sync copy ("Kira 2.md") of a note that came too: only a command shows both sides of a clash. A person
    names notes like that as well, so a copy says nearly the same; "Toplantı 2" with a text of its own stays."""
    lines = {row[1]["source"]: set(filter(str.strip, row[1]["text"].splitlines())) for row in chosen}
    names = set(map(_scope_key, lines))  # "kira.md" is the original of "Kira 2.md" too

    def copied(source):
        name = _scope_key(source)
        if not any(other != name and name.startswith(other[:-3]) for other in names):
            return False
        from beyin_v3_index import dir_key
        from beyin_v3_sync import numbered_copy_of
        first = numbered_copy_of(source, {key(other): other for key in (dir_key, str.casefold) for other in lines})
        return first and (re.search("-(DESKTOP|LAPTOP)-", source) or 3 * len(lines[source] & lines[first]) >= 2 * len(lines[source]))
    return [row for row in chosen if not copied(row[1]["source"])]


def _hide_halves(store, result, around):
    """With the secret filter on, hide what a cut left of a key: no pattern knows half of one."""
    screen = store.task_screen()
    for shown, record in zip(result["records"], result.sources):
        text, reach = record["text"], len(shown["text"]) + 4000  # a private key has about 3300 characters
        near = list(dict.fromkeys(text[max(0, start - reach):end + reach] for start, end in around[record["id"]][1:]))
        if not shown.get("text_truncated") or (whole := screen(near)) is near:
            continue
        head, body, tail = re.fullmatch(r"(?s)(\.\.\.)?(.*?)(\.\.\.| \[truncated\])?", shown["text"]).groups("")
        body = re.sub(r"\S+", lambda word: word[0] if word[0] == "[…]" or any(word[0] in part for part in whole) else "[REDACTED]",
                      screen([body])[0])
        shown["text"] = head + re.sub(r"\[REDACTED\](?:\s+\[REDACTED\])+", "[REDACTED]", body) + tail


def context_for(store, harness, query, project=None, audience="internal", statuses=None, limit=5, budget_chars=8000,
                strict=False, today=None, explicit=False, share="top", list_mode=False, also=None, near_name=False,
                term_dictionary=False, write=True, user_exclude=False):
    """The records that answer `query`, packed. near_name, term_dictionary: older callers, the command always does both."""
    if harness not in HARNESSES:
        raise ValueError("unsupported harness")
    if type(budget_chars) is not int or budget_chars < 0 or type(list_mode) is not bool or share not in CONTEXT_SHARE_MODES:
        raise ValueError("invalid budget, share or list")
    if also is not None and (not explicit or strict or not isinstance(also, str) or not also.strip()):
        raise ValueError("also requires a nonempty alternate for explicit local context")
    chosen, fixes, stale, unread, partial = search(store, query, project, audience, statuses, min(limit, MOST) if strict else limit,
                                                   strict, today, also, write, every=not strict, diary=strict,
                                                   user_exclude=user_exclude)
    chosen = chosen if explicit else _originals(chosen)
    if strict:
        return _strict_pack(chosen, limit, budget_chars, stale, project)
    chosen, more = chosen[:2 * limit], len(chosen[2 * limit:]) + unread
    wording, records = {row[1]["id"]: row[4] for row in chosen}, [row[1] for row in chosen]
    # A note without the word that was typed is cut around the one that brought it.
    around, other = dict(wording), dict(zip((query, also), fixes))
    asked = {words: _question(words, project, False)[0] for words in set(wording.values())}
    for _, record, number, second, words in chosen:
        spans = passages(record)
        text = record["text"][slice(*spans[number])]
        held = _counts(text).keys()
        for word, spellings in sorted(asked[words].items()):
            forms = () if word in held else held & set().union(*spellings) or other[words].get(word, ())  # kiram: kira
            if re.fullmatch(r"\d+\.[a-z]{3}", word):  # 3 Aralık stands there as 2026-12-03
                days = _DATED.finditer(text if word in held else record["text"])
                forms = [day[0] for day in days if word in _folded_identifiers(day[0])][:1]
            around[record["id"]] += "".join(" " + form for form in sorted(forms))
        near = [spans[at] for at in (number, second) if at is not None]
        if near[1:] and abs(number - second) == 1:  # a heading can end one passage and its text open the next
            near = [(min(near)[0], max(near)[1])]
        around[record["id"]] = (around[record["id"]], *near)
    if list_mode:
        result = pack_list_context([dict(row[1], score=round(row[0], 3)) for row in chosen], limit, budget_chars, stale, around, project)
    else:
        result = pack_context(records, limit, budget_chars, stale, query=around, project=project, share=share,
                              scores=[row[0] for row in chosen])
    with suppress(AttributeError):  # an older core (interrupted update) screens no list
        _hide_halves(store, result, around)
    for key, words, found in zip(("corrected_terms", "also_corrected_terms"), (query, also), fixes) if explicit else ():
        if spelled := _corrections(words, found, [r for r in result["records"] if wording[r["id"]] == words]):
            result[key] = spelled
    result["omitted_count"] += more
    result["truncated"] = bool(more) or result["truncated"]
    if partial:
        result["incomplete"] = INCOMPLETE
    return result


def _corrections(query, fixes, records):
    """{a word of the question: how the only word found for it is spelled in the text that is shown}"""
    shown, spelled = {}, {}
    texts = [_delivered_text([r["text"].removesuffix(CONTEXT_MARKER), *map(r.get, ("title", "facts", "aliases"))]) for r in records]
    for word in re.findall(r"[a-z0-9]+", _fold(" ".join(texts))):
        shown.setdefault(_stem(word), set()).add(word)
    for word in re.findall(r"[a-z0-9]+", _fold(query)):
        near = fixes.get(_stem(word), ())
        forms = shown.get(next(iter(near)), ()) if len(near) == 1 else ()
        if len(forms) == 1:
            spelled[word], = forms
    return spelled


def _strict_pack(chosen, limit, budget_chars, stale, project=None):
    """The passages that match, each note as whole as the room allows."""
    from beyin_v3_evidence import reference
    excerpts, evidence, matching, beside, wider = [], {}, {}, {}, {}
    for _, record, first, second, wording in chosen:
        text, spans = record["text"], passages(record)
        blocks = split_blocks(text) if len(text) < 100_000 else []
        if second == first:  # of a day only the lines that match, the rest is about other things
            (start, end), asked = spans[first], _counts(wording).keys()
            topic = asked - STOPWORDS - EVERYDAY

            def told(part):
                words = _counts(part[0] + " " + text[start + part[1]:start + part[2]]).keys()
                return len(topic & words), len(asked & words)
            _, at, stop = max(split_blocks(text[start:end], DAY, 0) or [("", 0, end - start)], key=told)
            part = start + at, start + stop
            spans, first, second = [part, *spans][:1 + (text[slice(*part)] != text.strip())], 0, 0

        def cut(numbers):
            """The record with these passages only, each under its heading, and where they stand in the note."""
            places = []
            for start, end in (spans[min(number, len(spans) - 1)] for number in sorted(set(numbers))):
                heading = next((head for head, _, stop in blocks if stop > start), "")
                shown = heading.split(" > ")[-1] in text[start:end]
                places.append(("" if shown else heading, start, end))
            proof = reference(record, places, "strict")
            # The passages that match stay last: they are the advisor's card, not what stands around them.
            evidence.setdefault(record["id"], dict(proof, variants=[]))["variants"] += proof["variants"]
            return dict(record, text=proof["variants"][0]["text"], text_truncated=len(spans) > len(places))
        found, around, choices = [first] if second in (None, first) else [first, second], [], []
        if second != first and not record.get("chat_trace"):
            around = [number for number in (first - 1, first + 1) if 0 <= number < len(spans) and number != second]
            choices = [range(len(spans))] * (len(text) <= ROOMY) + [[*around, *found]] * bool(around)
        wider[record["id"]] = [cut(numbers) for numbers in choices]
        beside[record["id"]] = [cut([number]) for number in around]
        matching[record["id"]] = [cut([number]) for number in found]
        excerpts.append(matching[record["id"]][0])
        if len(found) > 1:
            wider[record["id"]].append(cut(found))
    # A passage that finds no room is cut around the words that were asked.
    packed = pack_widened(excerpts, wider, limit, budget_chars, stale, project=project,
                          query={row[1]["id"]: row[4][:4000] for row in chosen})
    packed.evidence = {r["id"]: evidence[r["id"]] for r in packed["records"]}
    packed.matching, packed.beside = matching, beside
    return packed
