"""Unified session checkpoint handoff CLI command (Issue #767).

Orchestrates companion compaction, Last-Session card update, Threads update,
learning candidate staging, receipt submission, and optional chat-trace.
Standard library only.
"""
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import stat
from pathlib import Path
import unicodedata

from beyin_v3 import _trusted_record
from beyin_v3_companion import FENCE, directory as locate_companion, excerpt, headings, item_line_fence, thread_section
from beyin_v3_compact import (ITEM, LINE, REPLACED_CARD, _archive_history, _close_fence, _open_fence, archive_directory,
                              blocks, compact as companion_compact)
from beyin_v3_notes import read as note_read, apply as note_apply, NoteConflict, locked, _index_excluded
from beyin_v3_learning import stage_candidate
from beyin_v3_writelog import receipt_evidence_for, session_key, touched
from beyin_v3_parallel import receipt_session
import beyin_v3_chat_trace
try:
    from beyin_v3_files import remove_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)

_MAX_PREVIEW_BYTES = 8 * 1024 * 1024
_EMPTY_THREADS_PLACEHOLDER = "Henüz açık bir konu kaydedilmedi."


class HiddenThread(ValueError):
    """A next step would land outside the Threads section the opening shows (#1407)."""


def _hidden_thread(error):
    return {"status": "needs_attention", "message": str(error)}

def goal_setting(state, setting=None):
    path = Path(state) / 'session-goal.enabled'
    if setting == 'on':
        try:
            path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
    if setting == 'off':
        remove_file(path)
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(entry.st_mode) and not getattr(entry, 'st_reparse_tag', 0) and entry.st_size == 0


def session_goal(store, harness, key, text=None, *, replace=False, history=False):
    """Keep short filtered goals in the machine-local, vault-bound session log."""
    from beyin_v3_secrets import redact
    from beyin_v3_writelog import connect_bound_database
    from beyin_v3_hook import has_opt_out
    if not key or not harness or not goal_setting(store.state_dir):
        return None
    suppressed = has_opt_out(text)
    # The hook already caps its entire JSON payload at one million characters.
    # Keep the explicit update limit; filter complete automatic input before cutting
    # so clipping cannot turn a recognized secret into an unrecognized fragment.
    if text is not None and not suppressed and (not isinstance(text, str) or len(text) > (12000 if replace else 1000000)):
        return None
    if not re.fullmatch('[0-9a-f]{32}', store.index_id or ''):
        return None
    path = store.state_dir / ('session-goals-' + store.index_id + '.sqlite3')
    with connect_bound_database(store, path, write=text is not None) as db:
        if text is not None:
            db.execute('CREATE TABLE IF NOT EXISTS session_goals '
                       '(client TEXT, session TEXT, revision INTEGER, goal TEXT, created_at INTEGER, '
                       'PRIMARY KEY(client, session, revision))')
            db.execute("DELETE FROM session_goals WHERE created_at < CAST(strftime('%s','now','-30 days') AS INTEGER)")
        elif db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='session_goals'").fetchone():
            return None
        if suppressed:
            # Only an empty marker survives the opted-out prompt. Never pass its
            # text to redaction, SQLite, the opening context, or a checkpoint.
            db.execute("INSERT OR REPLACE INTO session_goals VALUES (?,?,0,'',CAST(strftime('%s','now') AS INTEGER))",
                       (harness, key))
            return None
        rows = db.execute('SELECT revision, goal FROM session_goals WHERE client=? AND session=? '
                          'ORDER BY revision DESC', (harness, key)).fetchall()
        if rows and rows[-1][0] == 0:
            if replace:
                raise ValueError('session goal suppressed by [kaydetme]')
            return None
        if text is not None:
            if rows and not replace:
                return None
            clean, _ = redact(text, store.state_dir)
            text = ' '.join(clean.split())[:240].strip()
            if not text:
                return None
            if rows and rows[0][1] == text:
                return text
            revision = rows[0][0] + 1 if rows else 1
            db.execute("INSERT INTO session_goals VALUES (?,?,?,?,CAST(strftime('%s','now') AS INTEGER))",
                       (harness, key, revision, text))
            return text
        return [row[1] for row in reversed(rows)] if history else rows[0][1] if rows else None


def goal_review(goal, observations):
    """List only notes not named in the goal when at least one note is identifiable."""
    paths = [row['source'] for row in observations.get('notes', [])]
    named = {path for path in paths if re.search(r'(?<!\w)' + re.escape(Path(path).stem) + r'(?!\w)',
                                                  goal, re.IGNORECASE)}
    others = [path for path in paths if path not in named] if named else []
    return {'text': goal, 'other_named_sources': others, 'matched_source': bool(named),
            'more': observations.get('more', 0)}


def _step_key(session, step, *content):
    data = json.dumps([session, step, *content], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _update_note(sync, source, previous, updated):
    if updated == previous["content"]:
        return "unchanged"
    request = {"source": source, "expected_sha256": previous["sha256"]}
    if previous["content"] is None:
        request["content"] = updated
    else:
        request["edits"] = [{"old": previous["content"], "new": updated}]
    return note_apply(sync, request)["status"]


def _fresh_read(step, *args):
    """Run a card or Threads step again when another session saved the note after this step read it.

    The step rebuilds its edit from a new read and recognizes its own finished write, so the caller
    has nothing to resolve: a checkpoint request carries no hash or anchor to correct. Only a change
    elsewhere in the note is passed over like that: see _unchanged_since."""
    seen = []
    for _ in range(3):
        try:
            return step(*args, seen)
        except NoteConflict as exc:
            conflict = exc
    raise conflict


def _unchanged_since(seen, name):
    """Refuse to write when the part this step changes is not as its first read showed it (seen[0]).

    Someone edited the same card or topic in between. Redoing the step over it would drop that edit."""
    if seen[-1] != seen[0]:
        raise NoteConflict(f"{name} was edited while this checkpoint was being saved. The edit is kept and this "
                           "step was not written; read it, take the edit into account and send the step again")


def _confirm_replayed_note(sync, source, previous):
    # The key and source bytes commit together. A crash can still precede the
    # SQLite projection, so verify or repair the readback without rewriting the note.
    def indexed_hash():
        with sync.store._connect() as db:
            row = db.execute("SELECT r.payload FROM records r JOIN markdown_sources m ON r.id=m.id "
                             "WHERE m.source=?", (previous["source"],)).fetchone()
            return json.loads(row[0]).get("source_sha256") if row else None

    with locked(sync):
        if note_read(sync, source)["sha256"] != previous["sha256"]:
            raise NoteConflict("checkpoint source changed; reread and retry")
        if not _index_excluded(sync, previous["source"]) and indexed_hash() != previous["sha256"]:
            result = sync.sync()
            if (sync._source_issues(result, previous["source"]) or indexed_hash() != previous["sha256"]
                    or note_read(sync, source)["sha256"] != previous["sha256"]):
                raise NoteConflict("checkpoint source is written but index readback failed")
    return "unchanged"


def _read_plain_note(path, vault, max_bytes=_MAX_PREVIEW_BYTES):
    """Read an existing UTF-8 regular file inside vault without following links."""
    cursor = path
    while cursor != vault and cursor != cursor.parent:
        try:
            info = cursor.lstat()
        except FileNotFoundError:
            cursor = cursor.parent
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            raise ValueError("reparse point in companion path")
        cursor = cursor.parent
    if not path.resolve().is_relative_to(vault):
        raise ValueError("companion path escapes vault")
    try:
        info = path.lstat()
    except FileNotFoundError:
        return ""
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("companion path is not a regular file")
    if info.st_size > max_bytes:
        raise ValueError("companion path exceeds preview read bound")
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError("companion path exceeds preview read bound")
    return raw.decode("utf-8")


def _line_headings(content, level):
    """headings() offsets that begin a LF line (or follow a leading BOM), as thread_section reads them.

    An offset after U+2028, a form feed or another splitlines() break is mid-line: writing there
    would cut that line and turn its tail into a real heading."""
    return [pos for pos in headings(content, level)
            if pos == 0 or content[pos - 1] == "\n" or (pos == 1 and content[0] == "\ufeff")]


def _left_open(text):
    """The code fence, with its indent, that text opens and never closes, as headings() reads it."""
    from beyin_v3_passage import visible_lines
    lines = text.splitlines()
    if lines and lines[0].startswith("\ufeff"):
        lines[0] = lines[0][1:]
    # visible_lines yields None for fenced code and NUL-masks comments in document order.
    # Restore real fence lines so unclosed fences stay visible while commented fences are hidden.
    masked = [raw if shown is None else shown for raw, shown in zip(lines, visible_lines(lines))]
    in_item = item_line_fence(masked)
    opened = None
    for index, line in enumerate(masked):
        mark = FENCE.match(line)
        if not opened:
            opened = None if in_item(index) else mark
        elif mark and mark[1].startswith(opened[1]) and not line[mark.end():].strip():
            opened = None
    return opened[0] if opened else ""


def _closed_fence(body):
    """body with a code fence it leaves open closed, so it cannot hide the cards written below it.

    The line keeps the indent of the fence: at the margin it would end the list item around
    the fence and open a new fence over the rest of the file."""
    fence = _left_open(body)
    return f"{body}\n{fence}" if fence else body


# A card's opening heading or closing line. A hand-written card has only a date.
_CARD_MARKER = re.compile(r"^(?:## (?:[^\r\n]+ <!-- beyin-checkpoint:([a-f0-9]{64}):[a-f0-9]{64} -->|\d{4}-\d{2}-\d{2}[^\r\n]*)"
                          r"|<!-- /beyin-checkpoint:([a-f0-9]{64}) -->)\r?$", re.MULTILINE)


def _card_span(content, owner, session):
    """(start, end, revision) of the live card this session wrote whole, or None."""
    # Only match at verified line starts, including the first heading after a BOM.
    pattern = re.compile(rf"## [^\r\n]+ <!-- beyin-checkpoint:{owner}:([a-f0-9]{{64}}) -->\r?$",
                         re.MULTILINE)
    opening = next((match for start in _line_headings(content, 2) if (match := pattern.match(content, start))), None)
    if not opening:
        return None
    ending = re.search(rf"^{re.escape(f'<!-- /beyin-checkpoint:{owner} -->')}\r?\n?", content[opening.end():], re.MULTILINE)
    if not ending:
        return None  # compaction archived the other half of an interleaved card (below)
    # A `merge=union` pull can interleave two devices' cards. Replacing such a span would delete
    # the other card's text, so it is left as it is and the new card goes on top.
    inside = content[opening.end():opening.end() + ending.start()]
    # A card that still reads as it was saved is whole, whatever headings or markers its text holds.
    label = re.match(r"## \S+ \S+ · (.*) · \S+ <!--", opening.group())
    if label and opening.group(1) == _step_key(session, "card", label[1], inside.replace("\r\n", "\n").strip("\n")):
        return opening.start(), opening.end() + ending.end(), opening.group(1)
    if _CARD_MARKER.search(inside):
        return None
    return opening.start(), opening.end() + ending.end(), opening.group(1)


def _prepare_card(content, card, session, now):
    label = (card.get("label") or card.get("title") or "oturum").strip() or "oturum"
    if label.splitlines() != [label]:
        raise ValueError("checkpoint card label must be one line")
    body = _closed_fence((card.get("body") or "").strip().replace("\r\n", "\n").replace("\r", "\n"))
    revision = _step_key(session, "card", label, body)
    # An anonymous handoff can replay its own text but has no session whose card it can replace.
    owner = _step_key(session, "card-owner") if session else revision
    newline = "\r\n" if "\r\n" in content else "\n"
    # A receipt key is already normalized. Raw inputs use the same display key as
    # active-session markers without changing the card owner or its replay identity.
    short = owner[:8]
    if session:
        receipt_key = session if re.fullmatch(r"[0-9a-f]{24}", session) else receipt_session(session)
        short = receipt_key[:8]
    marker = f"<!-- beyin-checkpoint:{owner}:{revision} -->"
    suffix = f" · {label} · {short} {marker}"
    end = f"<!-- /beyin-checkpoint:{owner} -->"
    # Hand-written cards and the hook's now= are local wall time; an aware UTC default would
    # stamp this card hours apart from its siblings. Naive input is already local.
    local_now = now if now.tzinfo is None else now.astimezone()
    card_text = (f"## {local_now:%Y-%m-%d %H:%M}{suffix}" + newline
                 + (body.replace("\n", newline) + newline if body else "") + end + newline)
    if span := _card_span(content, owner, session):
        if span[2] == revision:
            return None, owner, marker, end, "replayed"
        live = content[span[0]:span[1]]
        kept = _edited_card(live[:live.rindex(end)], session, owner, (span[2], revision), newline)
        return content[:span[0]] + card_text + kept + content[span[1]:], owner, marker, end, "replace"
    # A legacy eight-character suffix cannot prove ownership. Preserve those cards.
    starts = _line_headings(content, 2)
    start = starts[0] if starts else len(content)
    preamble = content[:start]
    if preamble not in ("", "\ufeff") and not preamble.endswith(newline * 2):
        preamble += newline if preamble.endswith(newline) else newline * 2
    updated = preamble + card_text + (newline + content[start:] if starts else "")
    return updated, owner, marker, end, "prepend"


def _edited_card(card, session, owner, revisions, newline):
    """The live card (up to its end mark) to keep when a person edited it, or '' when nobody did.

    Its mark holds the hash of the text the agent wrote. A card that no longer matches also holds a
    person's words, so it stays below its replacement under a mark of its own, which no session owns."""
    heading, _, body = card.partition("\n")
    label = re.match(r"## \d{4}-\d{2}-\d{2} \d{2}:\d{2} · (.*) · \S+ <!-- beyin-checkpoint:", heading)
    live = _step_key(session, "card", label[1] if label else heading,
                     body.replace("\r\n", "\n").replace("\r", "\n").strip())
    if live in revisions:
        return ""
    if fence := _left_open(card):  # a code block typed without its end would take the cards below as well
        card += fence + newline
    kept = re.sub(rf"beyin-checkpoint:{owner}:[a-f0-9]{{64}} -->\r?\n",
                  lambda _: f"beyin-checkpoint:{live}:{live} -->{newline}{REPLACED_CARD}{newline}", card, count=1)
    return newline + kept + f"<!-- /beyin-checkpoint:{live} -->" + newline


def _leads_file(content, owner):
    """True when this owner's card is still the first level-2 card: nothing was prepended above it."""
    starts = _line_headings(content, 2)
    return bool(starts) and re.match(
        rf"## [^\r\n]+ <!-- beyin-checkpoint:{owner}:[a-f0-9]{{64}} -->\r?$", content[starts[0]:],
        re.MULTILINE) is not None


def _has_archived_card_owner(moves, owner, end):
    from beyin_v3_compact import LINE, _checkpoint_ranges

    for moved, _ in moves.values():
        if end not in moved:
            continue
        # Older compactions could move the file's BOM with the first card or code fence.
        lines = LINE.findall(moved.removeprefix("\ufeff"))
        if any(saved_owner == owner for _, _, saved_owner in _checkpoint_ranges(lines, 0).values()):
            return True
    return False


def _can_report_previous_card(content):
    from beyin_v3_sync import parse
    try:
        metadata, _ = parse(content)
    except (ValueError, TypeError):
        return False
    return (metadata.get("visibility", "internal") in ("internal", "public")
            and metadata.get("remote_allowed", True) is True and _trusted_record(metadata))


def _update_card(sync, source, card, session, now, seen):
    previous = note_read(sync, source)
    content = previous["content"] or ""
    updated, owner, marker, end, mode = _prepare_card(content, card, session, now)
    span = _card_span(content, owner, session)
    seen.append(span and content[span[0]:span[1]])
    if mode == "replayed":
        # A retry after an interrupted or needs_rewrite run finds its card live. While no newer
        # card sits above it, it is still the handoff this call wrote: protect it again so the
        # retry neither archives it nor plans a different archive move than the first run.
        status = _confirm_replayed_note(sync, source, previous)
        return status, owner if _leads_file(content, owner) else None, False
    previous_card_archived = False
    if mode == "prepend":
        # Automatic compaction can move a completed card before its retry.
        note = sync.root / previous["source"]
        if content and (note.parent / archive_directory(note.parent)).is_dir():
            moves, _ = _archive_history(note.parent, note.name, sync.root, now=now)
            if any(marker in moved and end in moved for moved, _ in moves.values()):
                return _confirm_replayed_note(sync, source, previous), None, False
            # The existing replay lookup verifies move records. Share only one bit
            # about this owner's prior card, without exposing the private archive.
            previous_card_archived = bool(
                session and _has_archived_card_owner(moves, owner, end) and _can_report_previous_card(content))
    _unchanged_since(seen, "This session's card in Last-Session")
    status = _update_note(sync, source, previous, updated)
    return status, owner if status == "written" else None, status == "written" and previous_card_archived


def _step_end(content, start, end):
    """Where a next step goes in the topic content[start:end]: its end, or above its first dated update.

    Compaction reads an undated line as part of the dated update above it and moves the oldest
    first, so a step after an older update (newest-first topics) would leave with it."""
    lines = LINE.findall(content[start:end])
    # The topic's only next-step field stays live on its own, but a second one later makes it part
    # of the update above it again, with whatever was written below it. So it does not count here.
    parsed = [block for block in blocks(lines, "Threads.md") if block["kind"] == "entry" or not block.get("field")]
    keys = [block["key"] for block in parsed if block["kind"] == "entry"]
    if parsed[-1]["kind"] != "entry" or keys[-1] == max(keys):
        return end
    first = next(block["start"] for block in parsed if block["kind"] == "entry")
    # A step inside the list item, quote or HTML that holds the update would split or hide it.
    if lines[first][:1] in " \t":
        parent = first
        while parent > 1 and lines[parent][:1] in " \t\r\n":
            parent -= 1
        if ITEM.match(lines[parent].lstrip(" \t")):  # not the end of a fence, table or paragraph
            first = parent
    while first > 1 and lines[first][:1] == lines[first - 1][:1] == ">":
        first -= 1
    # An HTML mark inside a code fence opens nothing; a step above it would land in the fence.
    fence, marks = None, ""
    for line in lines[1:first]:
        bare = line.rstrip("\r\n")
        inside = fence or _open_fence(bare)
        marks += " " * len(line) if inside else line
        fence = None if fence and _close_fence(bare, fence) else inside
    above = "".join(lines[1:first])
    for opened, closed in (("<!--", "-->"), ("<details", "</details")):
        if marks.rfind(opened) > marks.rfind(closed):
            above = above[:above.rfind("\n", 0, marks.rfind(opened)) + 1]
            marks = marks[:len(above)]
    return start + len(lines[0]) + len(above)


def _refuse_open_fence(above, heading):
    """A step below a fence that never closes is code: its topic is not found again and each step adds one."""
    if fence := _left_open(above.removeprefix("\ufeff")):
        raise HiddenThread(f"Threads has a code block that is never closed ({fence.strip()}), so a step for "
                           f"{heading!r} would become part of it; close the block and send the step again. "
                           "No Threads step of this request was written")


def _heading_line(content, starts, heading):
    """The heading line as the file spells it: exactly as asked, else one that differs only in NFC/NFD."""
    lines = [content[pos:].split("\n", 1)[0].rstrip("\r \t") for pos in starts]
    asked = f"### {heading}"
    same = unicodedata.normalize("NFC", asked)
    return asked if asked in lines else next(
        (line for line in lines if unicodedata.normalize("NFC", line) == same), asked)


def _keeps_lines(old, new):
    """True when new holds every line of old in the same order: the edit only added lines between them."""
    rest = iter(new.split("\n"))
    return all(line in rest for line in old.split("\n"))


def _prepare_threads(content, threads, session):
    from beyin_v3_sync import parse
    newline = "\r\n" if "\r\n" in content else "\n"
    applied = set(re.findall(r"^<!-- beyin-checkpoint-thread:([a-f0-9]{64}) -->\r?$",
                             content, re.MULTILINE))
    markers = []
    original, not_written = content, []
    replayed = False
    placed = {}  # topic -> the step this call wrote last, so its steps keep their order
    for item in threads:
        old, new = item.get("old"), item.get("new")
        if old and new:
            old = old.replace("\r\n", "\n").replace("\r", "\n")
            new = new.replace("\r\n", "\n").replace("\r", "\n")
            key = _step_key(session, "thread-replace", old, new)
            anchor, result = old.replace("\n", newline), new.replace("\n", newline)
            # The mark says this session made this edit once. The same request is a retry while its
            # result is in the file; with the old text back and the result gone it is a new edit. That needs
            # the topic's heading in the old text: without it the text may be another topic's by now.
            # An edit that only adds keeps its old text, so that text proves nothing: always a retry.
            adds = old in new or _keeps_lines(old, new)
            if key in applied and (adds or content.count(anchor) != 1 or result in content
                                   or not re.search(r"^### ", old, re.MULTILINE)):
                replayed = True
                # Like a next step below: what is not in the file is named, unless this very request changed it.
                others = [(other.get("old") or "", other.get("new") or "") for other in threads if other is not item]
                if adds:
                    named = any(line.strip() and line not in old.split("\n") and line not in content
                                and not any(line in text for text, _ in others) for line in new.split("\n"))
                elif result not in content:
                    named = not any(text and (text in new or new in text) for text, _ in others)
                else:  # the old text is back, but the result stands elsewhere: a retry cannot be told apart
                    named = anchor in content and not any(old in text for _, text in others)
                if named:
                    not_written.append(new)
                continue
            if old == new:
                continue
            start = content.find(anchor)
            if start < 0 or content.find(anchor, start + 1) >= 0:
                raise NoteConflict("Threads edit anchor must occur exactly once")
            content = content.replace(anchor, result, 1)
        else:
            heading = (item.get("heading") or "").strip()
            next_step = (item.get("next_step") or "").strip()
            if not heading or not next_step:
                continue
            if heading.splitlines() != [heading] or next_step.splitlines() != [next_step]:
                raise ValueError("Threads heading and next step must each be one line")
            key = _step_key(session, "thread-next-step", heading, next_step)
            starts = _line_headings(content, 3)
            pattern = re.compile(re.escape(_heading_line(content, starts, heading)) + r"[ \t]*(?:\r?\n|\Z)")
            matches = [match for start in starts if (match := pattern.match(content, start))]
            if key in applied:
                replayed = True
                # A step that was done and removed, or reworded since, is not added back. The caller
                # hears of it, unless this very request reworded it. The same step may stand in another topic.
                topic = "".join(content[match.end():min((pos for pos in starts if pos >= match.end()), default=None)]
                                for match in matches) if matches else content
                if (f"- {next_step}" not in topic.splitlines()
                        and not any(next_step in (other.get("old") or "") for other in threads)):
                    not_written.append(next_step)
                continue
            if len(matches) > 1:
                raise NoteConflict("Threads heading must occur at most once")
            line = f"- {next_step}"
            if matches:
                try:
                    _, body = parse(content)
                except ValueError:
                    body = content
                shown = excerpt("Threads.md", body)
                # A step outside what the opening shows, as under a closed or parked heading,
                # would be reported written yet never seen. The user closed or parked that
                # thread, so it is not reopened here either.
                if not any(pattern.match(shown, start) for start in headings(shown, 3)):
                    raise HiddenThread(f"Threads heading {heading!r} is outside the active section "
                                       "the opening shows (e.g. under Closed Threads or Beklemede); "
                                       "no Threads step of this request was written")
                start = matches[0].end()
                boundaries = starts + _line_headings(content, 2) + _line_headings(content, 1)
                end = min((pos for pos in boundaries if pos >= start), default=len(content))
                body = content[start:end]
                if line in body.splitlines():
                    continue
                step_end = _step_end(content, matches[0].start(), end)
                _refuse_open_fence(content[matches[0].start():step_end], heading)
                last = content.find(placed[heading], start, end) if heading in placed else -1
                if step_end < end and last >= 0:
                    step_end = last + len(placed[heading])
                placed[heading] = line + newline
                body = content[start:step_end]
                trimmed = body.rstrip("\r\n")
                prefix = content[:start] + trimmed
                separator = "" if prefix.endswith(newline) else newline
                gap = body[len(trimmed):] or newline
                if step_end < end and gap == newline and not ITEM.match(content, step_end):
                    gap += newline  # a dated paragraph right below the step would continue its list item
                content = prefix + separator + line + gap + content[step_end:]
            else:
                block = f"### {heading}" + newline + line + newline
                try:
                    _, body = parse(content)
                except ValueError:
                    # A later batch edit can repair intermediate frontmatter.
                    body = content
                body_start = len(content) - len(body)
                # The section the opening shows (thread_section), so the new thread is seen.
                opening, closed = thread_section(body)
                active, rest = (body, "") if closed is None else (body[:closed], body[closed:])
                _refuse_open_fence(active, heading)
                if opening is not None:
                    # The starter sentence goes only as the section's whole body, never
                    # as a line of the user's own text or of a fenced example.
                    title, lf, section = active[opening:].partition("\n")
                    if section.strip() == _EMPTY_THREADS_PLACEHOLDER:
                        active = active[:opening] + title + lf
                if closed is not None:
                    active_lines = active.splitlines(keepends=True)
                    while active_lines and not active_lines[-1].strip():
                        active_lines.pop()
                    content = content[:body_start] + "".join(active_lines) + newline + block + newline + rest
                else:
                    content = content[:body_start] + active
                    separator = "" if not content or content.endswith(newline * 2) else (
                        newline if content.endswith(newline) else newline * 2)
                    content += separator + block
        if key not in applied:
            applied.add(key)
            markers.append(f"<!-- beyin-checkpoint-thread:{key} -->")

    if not markers:
        return None if content == original else content, replayed, not_written
    # Commit the keys and their edits together. A crash after replacement can be
    # recognized without a second file or a state directory shared across clients.
    # Keep the keys in the preamble so archiving a closed thread cannot move them.
    _, body = parse(content)
    start = len(content) - len(body)
    title = re.match(r"\ufeff?# [^\r\n]*\r?\n", body)
    if title:
        start += title.end()
    elif body.startswith("\ufeff"):
        start += 1
    content = content[:start] + newline.join(markers) + newline + content[start:]
    return content, replayed, not_written


def _changed_topics(content, threads):
    """For each requested step, the text of the topic it changes; None while there is no such topic."""
    newline = "\r\n" if "\r\n" in content else "\n"
    # The keys another session's step leaves below the title are not an edit of the text there.
    content = re.sub(r"(?m)^<!-- beyin-checkpoint-thread:[a-f0-9]{64} -->\r?\n", "", content)
    starts = sorted(pos for level in (1, 2, 3) for pos in _line_headings(content, level))
    topics = []
    for item in threads:
        old, heading = item.get("old"), (item.get("heading") or "").strip()
        if old and item.get("new"):
            at = content.find(old.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline))
        else:
            line = _heading_line(content, starts, heading)
            at = next((pos for pos in starts if heading and
                       content[pos:].split("\n", 1)[0].rstrip("\r \t") == line), -1)
        topics.append(None if at < 0 else content[max((pos for pos in starts if pos <= at), default=0):
                                                  min((pos for pos in starts if pos > at), default=None)].rstrip())
    return topics


def _update_threads(sync, source, threads, session, seen):
    previous = note_read(sync, source)
    content = previous["content"] or ""
    seen.append(_changed_topics(content, threads))
    updated, replayed, not_written = _prepare_threads(content, threads, session)
    if updated is None:
        return _confirm_replayed_note(sync, source, previous) if replayed else "unchanged", not_written
    _unchanged_since(seen, "The topic in Threads that this step changes")
    return _update_note(sync, source, previous, updated), not_written


def _learning_source(sync, source):
    from beyin_v3_sync import parse
    path = sync._path(source, existing=True)
    relative = path.resolve().relative_to(sync.root).as_posix()
    sync._refuse_excluded(relative)
    if path.suffix.casefold() == ".md":
        metadata, _ = parse(path.read_text(encoding="utf-8"))
        if metadata.get("visibility", "internal") not in ("internal", "public") or not _trusted_record(metadata):
            raise ValueError("checkpoint learning source is private or untrusted")
    return relative


_REQUEST_FIELDS = ("card", "threads", "learn", "receipt", "chat_trace", "now")
_CARD_FIELDS = ("label", "title", "body", "include_goal")
_THREAD_FIELDS = ("heading", "old", "new", "next_step")


def _known_fields(value, known, where, state):
    # A misspelled field used to be skipped: `card.text` wrote an empty card over this
    # session's previous one and `receipts` recorded nothing, both reported as succeeded.
    unknown = sorted(str(key) for key in value if key not in known) if isinstance(value, dict) else []
    if unknown:
        # A name that does not look like a field may be a value in the wrong place: only counted (#1741).
        from beyin_v3_secrets import redact
        shown = [key for key in unknown if re.fullmatch(r"[^\W\d][\w-]{0,39}", key) and not redact(key, state)[1]][:10]
        unknown = shown + ([f"{len(unknown) - len(shown)} more"] if len(unknown) > len(shown) else [])
        raise ValueError(f"checkpoint {where} has unknown field: {', '.join(unknown)} "
                         f"(known: {', '.join(known)}); nothing was written")


_STEP_NEEDS = {
    "card": 'card needs "label" or "body"',
    "threads": 'every threads item needs "heading" and "next_step", or "old" and "new"',
    "learn": 'every learn item needs "candidate"',
}


def _empty_step(name, data):
    """True when a step's data holds nothing its writer would save, as after a misspelled field:
    an empty card would replace the session's own card, and empty items are skipped in silence.
    Data of another type is left to the step, which reports it."""
    def given(item, *fields):
        return all(value.strip() if isinstance(value, str) else value for value in map(item.get, fields))

    if name == "card":  # include_goal adds to a card; alone it would leave an empty one when no goal is set
        return isinstance(data, dict) and not any(given(data, field) for field in ("label", "title", "body"))
    if name not in _STEP_NEEDS or not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        return False
    if name == "learn":
        return not any(given(item, "candidate") for item in data)
    return not any((item.get("old") and item.get("new")) or given(item, "heading", "next_step") for item in data)


def _cited_sources(request):
    """The vault paths the request names: the receipt's refs and the source of each learning."""
    receipt, learn = request.get("receipt"), request.get("learn")
    refs = receipt.get("refs") if isinstance(receipt, dict) else None
    named = [*(refs if isinstance(refs, list) else ()),
             *(item.get("source") for item in (learn if isinstance(learn, list) else ()) if isinstance(item, dict))]
    return list(dict.fromkeys(ref.strip() for ref in named if isinstance(ref, str) and ref.strip()))


def _ref_paths(vault, ref):
    """The files a reference can mean. Its receipt step takes the exact path only, but the card is plain
    text, so `[[notes/x]]`, `notes/x.md#heading` and another Unicode form of the name count here too."""
    link = re.fullmatch(r"!?\[\[([^\]|#]+)[^\]]*\]\]", ref)
    plain = link[1].strip() if link else ref
    names = [plain, plain.partition("#")[0].strip()]
    names += [name + ".md" for name in names if name and not name.casefold().endswith(".md")]
    names = [unicodedata.normalize(form, name) for name in names if name for form in ("NFC", "NFD")]
    found = [vault / name for name in dict.fromkeys(names) if (vault / name).is_file()]
    if not found and link and "/" not in plain:  # Obsidian's short link: the name alone, in any folder
        wanted = {unicodedata.normalize("NFC", name).casefold() for name in names}
        for folder, folders, files in os.walk(vault):
            folders[:] = [name for name in folders if not name.startswith(".")]
            found += [Path(folder) / name for name in files if unicodedata.normalize("NFC", name).casefold() in wanted]
    return [vault / ref, *found]


def _withheld_refs(vault, state, refs):
    """The sources whose receipt stays withheld for privacy: a note the header keeps private or may
    want to, and anything in a sensitive folder or one the user keeps out of the index."""
    if not refs:
        return []
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_index import applied_keys, exclusions, path_excluded, root_applied_keys, root_keys
    from beyin_v3_source_paths import EXCLUDED_DIRS
    from beyin_v3_sync import raw_header_hides
    names, report = exclusions(state, vault)
    names, root_names = applied_keys(names, EXCLUDED_DIRS), root_applied_keys(root_keys(report), EXCLUDED_DIRS)
    withheld = []
    for ref in refs:
        try:
            paths = _ref_paths(vault, ref)
        except (OSError, ValueError):
            continue
        for path in paths:
            try:
                path = path.resolve()
                source = path.relative_to(vault).as_posix()
                hidden = sensitive_source(source) or path_excluded(source, names, root_names)
                if not hidden and path.suffix.casefold() == ".md" and path.stat().st_size <= _MAX_PREVIEW_BYTES:
                    hidden = raw_header_hides(path.read_bytes())
            except (OSError, ValueError):  # missing, or outside the vault: its own step says so
                continue
            if hidden:
                withheld.append(ref)
                break
    return withheld


def _private_text(kind, refs, seen="opens in every session"):
    return {"status": "needs_attention", "refs": refs, "message": (
        f"The {kind} was not written: this request cites a private or excluded note, and the {kind} is "
        f"plain text that {seen}. Take what that note says out of the {kind}, then send the {kind} "
        "again in a request that does not cite it.")}


def run_checkpoint(sync, vault, state, request, harness=None, session=None, dry_run=False, *, write_session=...):
    """Execute a unified session checkpoint handoff.

    Accepts a request dict with optional keys:
      - card: {"label": str, "body": str} or {"title": str}
      - threads: list of {"heading": str, "old": str, "new": str} or {"heading": str, "next_step": str}
      - learn: list of {"candidate": str, "source": str, "scope": str}
      - receipt: {"event_id": str, "summary": str, "refs": [...], "links": [...]}
      - chat_trace: str <= 450 chars
      - now: ISO timestamp override for tests or current UTC time
    """
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    if not isinstance(request, dict):
        raise ValueError("checkpoint request must be an object")
    _known_fields(request, _REQUEST_FIELDS, "request", state)
    _known_fields(request.get("card"), _CARD_FIELDS, "card", state)
    for item in request.get("threads") if isinstance(request.get("threads"), list) else ():
        _known_fields(item, _THREAD_FIELDS, "threads item", state)

    now_str = request.get("now")
    if now_str:
        try:
            now_dt = datetime.fromisoformat(now_str)
        except Exception:
            now_dt = datetime.now(timezone.utc)
    else:
        now_dt = datetime.now(timezone.utc)

    # None from the caller is a failed project lookup: no key, so touched and evidence stay unknown.
    log_key = session if write_session is ... else write_session
    try:
        if not dry_run and log_key and not re.fullmatch(r"[0-9a-f]{24}", log_key):
            log_key = session_key(log_key, vault)
    except Exception:
        log_key = None  # the write log is optional: no key gives unknown evidence, never a failed checkpoint
    # A wrong JSON type failed inside its step with a Python message ("'str' object has no
    # attribute 'get'") and exit 0. Refuse it before anything is written; an empty value skips the step.
    for name, kind, expected in (("card", dict, "an object"), ("threads", list, "a list of objects"),
                                 ("learn", list, "a list of objects"), ("receipt", dict, "an object"),
                                 ("chat_trace", str, "a text")):
        value = request.get(name)
        if value and (not isinstance(value, kind) or
                      (kind is list and not all(isinstance(item, dict) for item in value))):
            raise ValueError(f"checkpoint {name} must be {expected}; nothing was written")
    card = request.get("card") or {}
    for name, items, fields in (("card", [card], ("label" if card.get("label") else "title", "body")),
                                ("threads item", request.get("threads") or [], ("heading", "next_step"))):
        for field in fields:
            if any(item.get(field) and not isinstance(item[field], str) for item in items):
                raise ValueError(f"checkpoint {name} {field} must be a text; nothing was written")

    steps = {}
    evidence = None
    empty = [name for name in _STEP_NEEDS if request.get(name) and _empty_step(name, request[name])]
    for name in empty:
        steps[name] = {"status": "needs_attention", "message": _STEP_NEEDS[name] + "; nothing was written"}
    request = {name: value for name, value in request.items() if name not in empty}
    requested = any(request.get(name) for name in (*_STEP_NEEDS, "receipt", "chat_trace"))

    # Last-Session.md and Threads.md open every session in plain text. The receipt of private work is
    # withheld there; its card must not say the same thing in the open. A chat trace is a searchable note.
    private_refs = (_withheld_refs(vault, state, _cited_sources(request))
                    if request.get("card") or request.get("threads") or request.get("chat_trace") else [])

    companion_dir = locate_companion(vault, strict=False)
    protected_owners = set()
    preview_overrides = {}
    previous_card_archived = False
    not_written = []

    # 1. Last-Session card update
    card_data = request.get("card")
    review = None
    if log_key and goal_setting(state):
        try:
            from beyin_v3 import MemoryStore
            goal_store = sync.store if sync is not None else MemoryStore(state, vault, read_only=True)
            goal = session_goal(goal_store, harness, log_key)
            if goal:
                observed = touched(goal_store, vault, log_key, harness)
                review = goal_review(goal, observed)
        except Exception:
            pass  # Unavailable optional state must never prevent a checkpoint.
    if review and isinstance(card_data, dict) and card_data.get('include_goal') is True:
        # Sharing private machine-local text into a portable card is a separate choice.
        lines = ['Oturum hedefi: ' + review['text']]
        if review['other_named_sources']:
            lines.append('Hedefte adı geçmeyen notlar: ' + ', '.join(review['other_named_sources']))
        lines.append('Hedef tamamlandı mı? Hedef dışında neye dokunuldu?')
        card_data = dict(card_data, body='\n'.join(lines) + '\n' + (card_data.get('body') or ''))
    if card_data and private_refs:
        steps["card"] = _private_text("card", private_refs)
    elif card_data:
        if dry_run:
            steps["card"] = "planned"
            if companion_dir is not None:
                try:
                    card_path = companion_dir / "Last-Session.md"
                    content = _read_plain_note(card_path, vault)
                    updated, owner, marker, end, mode = _prepare_card(content, card_data, session, now_dt)
                    if mode == "prepend" and content and (companion_dir / archive_directory(companion_dir)).is_dir():
                        moves, _ = _archive_history(companion_dir, card_path.name, vault, now=now_dt)
                        if any(marker in moved and end in moved for moved, _ in moves.values()):
                            updated = None
                    if updated is not None and updated != content:
                        preview_overrides["Last-Session.md"] = updated
                        protected_owners.add(owner)
                    elif mode == "replayed" and _leads_file(content, owner):
                        protected_owners.add(owner)
                except (ValueError, TypeError, AttributeError, OSError, UnicodeError):
                    pass
        else:
            try:
                last_session_rel = (companion_dir / "Last-Session.md").relative_to(vault).as_posix()
                card_status, written_owner, previous_card_archived = _fresh_read(
                    _update_card, sync, last_session_rel, card_data, session, now_dt)
                steps["card"] = card_status
                if written_owner:
                    protected_owners.add(written_owner)
            except Exception as exc:
                steps["card"] = {"status": "error", "message": str(exc)}
                # The filter reads the whole file. A clean card must not be blamed for what is in there already.
                if str(exc).startswith("secret_filter rejected") and not sync._protect(
                        f"{card_data.get('label') or card_data.get('title')}\n{card_data.get('body')}")[1]:
                    steps["card"] = {"status": "needs_attention", "message": (
                        "The card was not written: Last-Session.md already holds a password or key, and this file "
                        "opens in every session. Ask the user to take it out of that file, then send the same card again.")}

    # 2. Threads update
    threads_data = request.get("threads")
    if threads_data and private_refs:
        steps["threads"] = _private_text("next step", private_refs)
    elif threads_data:
        if dry_run:
            steps["threads"] = "planned"
            if companion_dir is not None:
                try:
                    threads_path = companion_dir / "Threads.md"
                    content = _read_plain_note(threads_path, vault)
                    updated, _, not_written = _prepare_threads(content, threads_data, session)
                    if updated is not None and updated != content:
                        preview_overrides["Threads.md"] = updated
                except HiddenThread as exc:
                    steps["threads"] = _hidden_thread(exc)
                except (ValueError, TypeError, AttributeError, NoteConflict, OSError, UnicodeError):
                    pass
        else:
            try:
                threads_rel = (companion_dir / "Threads.md").relative_to(vault).as_posix()
                steps["threads"], not_written = _fresh_read(_update_threads, sync, threads_rel, threads_data, session)
            except HiddenThread as exc:
                steps["threads"] = _hidden_thread(exc)
            except Exception as exc:
                steps["threads"] = {"status": "error", "message": str(exc)}

    # 3. Companion compaction — runs after card/threads writes so a new write pushing a
    # handoff file past its limit is compacted or reported immediately (#952).
    try:
        owners = protected_owners or None
        preview = companion_compact(
            vault, state, dry_run=True, now=now_dt,
            protected_owners=owners, overrides=(preview_overrides or None) if dry_run else None,
        )
        files_preview = preview["files"].values()
        if dry_run:
            if preview["status"] != "dry_run":
                steps["compact"] = preview["status"]
            elif any(item["status"] == "needs_rewrite"
                     or (item.get("within_limit_after") is False and not item.get("protected_cards"))
                     for item in files_preview):
                steps["compact"] = "needs_rewrite"
            elif any(item["status"] == "planned" for item in files_preview):
                steps["compact"] = "planned"
            elif any(item["status"] == "deferred_active_sessions" for item in files_preview):
                steps["compact"] = "deferred_active_sessions"
            else:
                steps["compact"] = "skipped_within_limit"
        else:
            needs_work = any(item["status"] in ("planned", "needs_rewrite") for item in files_preview)
            if needs_work:
                compact_res = companion_compact(vault, state, now=now_dt, protected_owners=owners)
                steps["compact"] = compact_res["status"]
                if sync is not None and any(
                    entry.get("status") == "compacted" or entry.get("backup") == "written"
                    for entry in compact_res.get("files", {}).values()
                ):
                    sync.sync()
            elif preview["status"] == "dry_run":
                if any(item["status"] == "deferred_active_sessions" for item in files_preview):
                    steps["compact"] = "deferred_active_sessions"
                else:
                    steps["compact"] = "skipped_within_limit"
            else:
                steps["compact"] = preview["status"]
    except Exception as exc:
        steps["compact"] = {"status": "error", "message": str(exc)}

    # 4. Receipt submission — runs before staging new learn candidates so this
    # checkpoint's receipt resolves only previously staged candidates for its
    # refs instead of immediately marking its own freshly staged ones distilled.
    receipt_data = request.get("receipt")
    if receipt_data:
        if dry_run:
            steps["receipt"] = "planned"
        else:
            try:
                event_id = receipt_data.get("event_id")
                summary = receipt_data.get("summary")
                refs = receipt_data.get("refs")
                links = receipt_data.get("links")
                harness_val = harness or "manual"
                sess_id = session or None
                if isinstance(sess_id, str) and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", sess_id):
                    # A raw ID the receipt cannot store (#1415) takes the card's key, the hook's
                    # `Receipt session=`. Accepted IDs are passed on unchanged, as before.
                    sess_id = receipt_session(sess_id)

                receipt_res = sync.receipt(
                    event_id=event_id,
                    summary=summary,
                    refs=refs,
                    harness=harness_val,
                    session=sess_id,
                    links=links, write_session=log_key, evidence=receipt_data.get("evidence"), reason=receipt_data.get("reason")
                )
                steps["receipt"] = receipt_res.get("status", "succeeded")
                evidence = receipt_evidence_for(sync, vault, receipt_res.get("source"))
            except Exception as exc:
                steps["receipt"] = {"status": "error", "message": str(exc)}

    # 5. Learn candidates
    learn_data = request.get("learn")
    if learn_data:
        if dry_run:
            steps["learn"] = "planned"
        else:
            try:
                recorded = 0
                for item in learn_data:
                    cand = item.get("candidate")
                    src = (item.get("source") or "").strip()
                    scp = item.get("scope", "global")
                    sess_id = session or "cli"
                    if cand:
                        if src:
                            src = _learning_source(sync, src)
                        res = stage_candidate(state, sess_id, cand, source=src, scope=scp, deduplicate=True,
                                              vault=vault)
                        if not res.get("idempotent"):
                            recorded += 1
                steps["learn"] = {"status": "recorded" if recorded else "unchanged", "count": recorded}
            except Exception:
                steps["learn"] = {"status": "error", "message":
                                  "Learning candidate was not confirmed; check its text and source visibility."}

    # 6. Chat trace
    chat_trace_data = request.get("chat_trace")
    if chat_trace_data and private_refs:
        steps["chat_trace"] = _private_text("chat trace", private_refs, "every search can find")
    elif chat_trace_data:
        if dry_run:
            steps["chat_trace"] = "planned"
        else:
            try:
                sess_id = session or "cli"
                harness_val = harness or "claude"
                key = _step_key(sess_id, "chat-trace", harness_val, " ".join(chat_trace_data.split()))
                trace_res = beyin_v3_chat_trace.write(
                    vault, state, harness_val, sess_id, chat_trace_data, checkpoint_key=key,
                    secret_policy=getattr(sync, 'secret_policy', None)
                )
                steps["chat_trace"] = trace_res.get("status", "written")
            except Exception as exc:
                steps["chat_trace"] = {"status": "error", "message": str(exc)}

    failures = {"error", "conflict", "needs_attention", "needs_rewrite"}
    statuses = [value["status"] if isinstance(value, dict) else value for value in steps.values()]
    has_error = any(status in failures for status in statuses)
    has_success = any(status not in failures and status != "skipped_within_limit" for status in statuses)
    if not requested:  # compaction alone keeps nothing of this session
        has_error, has_success = True, steps.get("compact") == "compacted"
    status = ("partial" if has_success else "failed") if has_error else "succeeded"

    response = {
        "status": status,
        "steps": steps,
        "session": session or "cli"
    }
    if not requested:
        response["message"] = "Nothing of this session was saved: give a card, threads, learn, receipt or chat_trace."
    if previous_card_archived:
        response["previous_card_archived"] = True
    if not_written:
        response["threads_not_written"] = not_written
    if review is not None:
        response["goal"] = review
    if evidence is not None:
        response["evidence"] = evidence  # read-time receipt evidence (#967), apart from the step status
    if sync is not None and not dry_run:
        # Keep the receipt/card identity and the write log's cwd namespace independent.
        try:
            response["touched"] = touched(sync.store, vault, log_key, harness)
        except Exception:
            response["touched"] = {"status": "unknown", "reason": "write log unavailable"}
    return response
