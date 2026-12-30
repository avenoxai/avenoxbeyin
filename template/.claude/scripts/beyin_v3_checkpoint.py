"""Save a session handoff, receipt, learning candidates and chat trace."""
from collections import Counter
from contextlib import suppress
from datetime import datetime, timezone
import glob
import hashlib
import io
from itertools import pairwise
import json
import os
import re
import stat
from pathlib import Path
import unicodedata

from beyin_v3 import _receipt_lf, _trusted_record
from beyin_v3_companion import FENCE, directory as locate_companion, enabled, excerpt, headings, item_line_fence, thread_section
import beyin_v3_compact
from beyin_v3_compact import (ITEM, LINE, _archive_history, _close_fence, _line_starts, _open_fence, archive_directory,
                              blocks, compact as companion_compact)
from beyin_v3_notes import read as note_read, apply as note_apply, NoteConflict, locked, _index_excluded, _unlinked
from beyin_v3_learning import stage_candidate
from beyin_v3_writelog import _regular_bytes, receipt_evidence_for, session_key, touched
from beyin_v3_parallel import receipt_session
import beyin_v3_chat_trace
try:
    from beyin_v3_files import remove_file, rename_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
    rename_file = os.rename

_MAX_PREVIEW_BYTES = 8 * 1024 * 1024
_SAVED_KEYS = 300
_without_marks = getattr(beyin_v3_compact, "without_marks", str)  # none in an older one beside this file (interrupted update)
_EMPTY_THREADS_PLACEHOLDER = "Henüz açık bir konu kaydedilmedi."


class HiddenThread(ValueError):
    """A next step would land outside the Threads section the opening shows (#1407), or the file holds a secret."""


def goal_setting(state, setting=None):
    path = Path(state) / 'session-goal.enabled'
    if setting == 'on':
        with suppress(FileExistsError):
            path.touch(mode=0o600, exist_ok=False)
    if setting == 'off':
        remove_file(path)
    try:
        entry = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(entry.st_mode) and not getattr(entry, 'st_reparse_tag', 0) and entry.st_size == 0


def session_goal(store, harness, key, text=None, *, replace=False, history=False):
    from beyin_v3_secrets import redact
    from beyin_v3_hook import has_opt_out
    if not key or not harness or not goal_setting(store.state_dir):
        return None
    suppressed = has_opt_out(text)
    # Redact before truncating. A clipped secret may no longer match.
    # The hook caps its JSON payload at one million characters. The secret filter reads all of it before
    # the cut to 240 below: a clipped secret would no longer be recognized.
    if text is not None and not suppressed and (not isinstance(text, str) or len(text) > (12000 if replace else 1000000)):
        return None
    if not re.fullmatch('[0-9a-f]{32}', store.index_id or ''):
        return None
    path = store.state_dir / ('session-goals-' + store.index_id + '.sqlite3')
    from beyin_v3_writelog import connect_bound_database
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
        if not (rows and rows[-1][0] == 0):  # [kaydetme] may arrive after a goal, or while goal_context is off
            from beyin_v3_chat_trace import _reminder_opt_out
            if _reminder_opt_out(store.state_dir, key):
                rows = [(0, '')]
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
        # A value may have joined secret-patterns.txt after the goal was saved.
        goals = [redact(row[1], store.state_dir)[0] for row in (reversed(rows) if history else rows[:1])]
        return goals if history else goals[0] if goals else None


def goal_review(goal, observations):
    paths = [row['source'] for row in observations.get('notes', [])]
    named = {path for path in paths if re.search(r'(?<!\w)' + re.escape(Path(path).stem) + r'(?!\w)',
                                                  goal, re.IGNORECASE)}
    others = [path for path in paths if path not in named] if named else []
    return {'text': goal, 'other_named_sources': others, 'matched_source': bool(named),
            'more': observations.get('more', 0)}


def _step_key(session, step, *content):
    data = json.dumps([session, step, *content], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _saved_keys(state, new=None):
    """Keys of the cards and Threads edits saved on this machine, newest first: hashes in one state file, no text.

    A session's own key holds the key of its last card. While an edit is being saved its key holds the hash of
    the note it changes, and None after a refusal.
    Without the file (another device, a reset state) no card counts as unedited, so the one in the note stays."""
    path, keys = Path(state) / "checkpoint-saved.json", {}
    with suppress(OSError, ValueError, TypeError, RecursionError):
        keys = dict(json.loads(_regular_bytes(path, _MAX_PREVIEW_BYTES)))
    if new and new != {key: keys.get(key, 0) for key in new}:
        keys = {**new, **{key: value for key, value in keys.items() if key not in new}}
        with suppress(OSError):  # costs a second card later, never this one
            if path.is_dir():  # nothing of Beyin's; it would block the record for good
                rename_file(path, path.with_name(path.name + "." + os.urandom(4).hex()))
            write_file(path, json.dumps(dict(list(keys.items())[:_SAVED_KEYS])).encode("utf-8"), mode=0o600, durable=False)
    return keys


def _newline(content):
    return "\r\n" if "\r\n" in content else "\n"


def _blank_line_after(text, newline):
    """What `text` needs so that the next line stands below an empty one."""
    return "" if text in ("", "\ufeff") or text.endswith(newline * 2) else newline if text.endswith(newline) else newline * 2


def _update_note(sync, source, previous, updated):
    if updated == previous["content"]:
        return "unchanged"
    change = {"content": updated} if previous["content"] is None else {"edits": [{"old": previous["content"], "new": updated}]}
    return note_apply(sync, {"source": source, "expected_sha256": previous["sha256"], **change})["status"]


def _confirm_replayed_note(sync, source, previous):
    # A crash after the note write can leave the index behind.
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


def _read_plain_note(path, vault):
    try:
        for entry in (path, *path.parents):
            if entry == vault:
                break
            _unlinked(entry)
    except ValueError:
        raise ValueError("reparse point in companion path") from None
    if not path.resolve().is_relative_to(vault):
        raise ValueError("companion path escapes vault")
    try:
        if path.lstat().st_size > _MAX_PREVIEW_BYTES:
            raise ValueError("companion path exceeds preview read bound")
    except FileNotFoundError:
        return ""
    return _regular_bytes(path, _MAX_PREVIEW_BYTES).decode("utf-8")


def _line_headings(content, level):
    return _line_starts(content, headings(content, level))


def _left_open(text):
    """The code fence, with its indent, that text opens and never closes, as headings() reads it."""
    opened, lines = None, [line.rstrip("\r\n") for line in io.StringIO(text)]
    in_item = item_line_fence(lines)
    for index, line in enumerate(lines):
        mark = FENCE.match(line)
        if not opened:
            opened = not in_item(index) and mark
        elif mark and mark[1].startswith(opened[1]) and not line[mark.end():].strip():
            opened = None
    return opened[0] if opened else ""


def _own_cards(content, short):
    """(start, end, label, text) of the cards with this session's id, without the ones it replaced."""
    if f" · {short}" not in content:  # an archive can be long
        return
    starts = _line_headings(content, "1,2")  # `#` and `##`: the card's own headings stand at `###`
    for start, end in pairwise([*starts, len(content)]):
        heading, _, text = content[start:end].partition("\n")
        card = re.fullmatch(rf"## \d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}} · (.*) · {short}\s*", heading)
        if card and not card[1].endswith("(önceki)"):
            yield start, end, card[1], _receipt_lf(text).strip()


_GOAL_QUESTION = 'Hedef tamamlandı mı? Hedef dışında neye dokunuldu?'


def _card_body(text):
    body = _receipt_lf(text.strip())
    # An open fence would hide the cards written below it. Close it with its own indent: at the margin it
    # would open a new fence over the rest of the file.
    if fence := _left_open(body):
        body += "\n" + fence
    # A card ends at the next `## `, so its own `#` and `##` headings become `###`.
    for start in reversed(_line_headings(body, "1,2")):
        body = body[:start] + "###" + body[start:].lstrip("#")
    return body


def _prepare_card(content, card, session, now, seen=None, saved=None):
    """(the note with the card, mode, the card's (id, label, text), keys to save before and after the write)."""
    label = (card.get("label") or card.get("title") or "").strip().removesuffix("(önceki)").strip() or "oturum"
    if label.splitlines() != [label]:
        raise ValueError("checkpoint card label must be one line")
    body = _card_body(card.get("body") or "")
    intro = _card_body(card.get("_goal_intro", ""))
    short = ((session if re.fullmatch(r"[0-9a-f]{24}", session) else receipt_session(session)) if session
             else _step_key(session, "card", label, body))[:8]
    # The id in a heading proves no ownership, and a person may have typed into the card. Only a text that is
    # still the one saved here is replaced. Any other stays below the new card.
    saved = saved or {}
    cards = [(card[2:] == (label, body) or _step_key(session, "card", *card[2:]) in saved, *card)
             for card in _own_cards(content, short)]
    ours, start, stop, *known = max(cards, key=lambda card: card[0], default=(False, 0, 0))
    generated = ""
    if ours and not body and card.get("body", "") is not None:
        body = known[1]  # a new label alone keeps the text
        generated = saved.get(_step_key(session, "card", *known), "")
        if intro and generated:
            # Remove only a prefix whose hash this machine stored when generating the previous card.
            head, sep, tail = body.partition("\n" + _GOAL_QUESTION)
            if sep and _step_key(session, "card-goal", head + sep) == generated:
                body = tail.removeprefix("\n")
    if intro:
        generated = _step_key(session, "card-goal", intro)
        if body != intro and not body.startswith(intro + "\n"):
            body = (intro + "\n" + body).strip()
    owner, key = _step_key(session, "card-owner"), _step_key(session, "card", label, body)
    asked = (short, label, body), {key: generated, owner: saved.get(owner, "")}, {owner: key}
    if seen is not None:
        seen.append(content[start:stop].rstrip())
    if known == [label, body] or cards and not ours and saved.get(owner) == key:
        return None, "replayed", *asked
    if cards and known[1] and card.get("body", "") is None:
        raise ValueError("card body is null; this session's card keeps its text")
    newline = _newline(content)
    # Hand-written cards and the hook's now= are local wall time; an aware UTC default would
    # stamp this card hours apart from its siblings. Naive input is already local.
    local_now = now if now.tzinfo is None else now.astimezone()
    card_text = newline.join([f"## {local_now:%Y-%m-%d %H:%M} · {label} · {short}",
                              *([body.replace("\n", newline)] if body else ()), ""])
    # A `merge=union` pull writes the lines that two devices' cards end with only once, also the blank line
    # between cards. So below a heading without that blank line this card may hold the end of one above it.
    if ours and not re.search(r"(?m)^(?!\ufeff?#(?:\s|$)).*\S[ \t]*\r?\n## \d{4}-\d{2}-\d{2}", content[:start + 13]):
        rest = content[stop:]
        return content[:start] + card_text + (newline + rest if rest else ""), "replace", *asked
    if cards and owner in saved:
        old = content[start:stop].replace(f" · {short}", f" (önceki) · {short}", 1)
        if fence := _left_open(old):  # a code block typed without its end would hide the cards below
            below = re.compile(r"^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} · ", re.MULTILINE).search(old, 1)
            end = below.start() if below else len(old)
            old = old[:end].rstrip() + newline + fence + newline * 2 + old[end:]
        content = content[:start] + old + content[stop:]
    start = next(iter(_line_headings(content, 2)), len(content))
    updated = (content[:start] + _blank_line_after(content[:start], newline) + card_text +
               (newline + content[start:] if start < len(content) else ""))
    return updated, "beside" if cards else "prepend", *asked


def _shareable(content):
    from beyin_v3_sync import parse
    try:
        metadata, _ = parse(content)
    except (ValueError, TypeError):
        return False
    return (metadata.get("visibility", "internal") in ("internal", "public")
            and metadata.get("remote_allowed", True) is True and _trusted_record(metadata))


def _step_end(content, start, end):
    """Insert above newest-first updates so compaction cannot archive the step with an old update."""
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
    lines = [content[pos:].split("\n", 1)[0].rstrip("\r \t") for pos in starts]
    asked = f"### {heading}"
    same = unicodedata.normalize("NFC", asked)
    return asked if asked in lines else next(
        (line for line in lines if unicodedata.normalize("NFC", line) == same), asked)


def _topic_step(item):
    """The topic and its step, without the marks they carry when copied from Threads (`### Topic`, `- step`)."""
    return (re.sub(r"^#+[ \t]+", "", (item.get("heading") or "").strip()),
            re.sub(r"^[-*+][ \t]+", "", (item.get("next_step") or "").strip()))


def _replaces(item):
    """True for an edit of existing text. An empty `new` takes the text out; without the field it is no edit."""
    return bool(item.get("old") and (item.get("new") or item.get("new") == "" and not item.get("next_step")))


def _prepare_threads(content, threads, session, saved=None):
    from beyin_v3_sync import parse
    newline = _newline(content)
    # A note that still reads as before an edit does not hold it: the save was cut off.
    before = hashlib.sha256(content.encode("utf-8")).hexdigest()
    applied = {key for key, changed in (saved or {}).items() if changed not in (None, before)}
    keys = {}
    original, not_written = content, []
    replayed = False
    placed = {}  # topic -> the step this call wrote last, so its steps keep their order
    for item in threads:
        if _replaces(item):
            old, new = _receipt_lf(item["old"]), _receipt_lf(item["new"])
            key = _step_key(session, "thread-replace", old, new)
            anchor, result = old.replace("\n", newline), new.replace("\n", newline)
            # Reapply only a reverted edit whose anchor identifies the topic.
            rest = iter(new.split("\n"))
            # An edit that only adds keeps its old text, so that text proves nothing: always a retry.
            adds = old in new or all(line in rest for line in old.split("\n"))
            if key in applied and (adds or content.count(anchor) != 1 or result in content
                                   or not re.search(r"^### ", old, re.MULTILINE)):
                replayed = True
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
            above, _, below = content.partition(anchor)
            if anchor not in content or anchor in (anchor + below)[1:]:
                raise NoteConflict("Threads edit anchor must occur exactly once")
            if adds:  # what stands in the topic already is not added twice, also on a machine that saved no key
                topic = _changed_topics(content, [item])[0].splitlines()
                added = [line for line in new.split("\n") if re.search(r"\w", line) and line not in old.split("\n")]
                if result in content or added and all(line in topic for line in added):
                    replayed = True
                    continue
            content = above + result + below
        else:
            heading, next_step = _topic_step(item)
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
                # Report a removed step unless this request reworded it.
                topic = "".join(content[match.end():min((pos for pos in starts if pos >= match.end()), default=None)]
                                for match in matches) if matches else content
                if (f"- {next_step}" not in topic.splitlines()
                        and not any(next_step in (other.get("old") or "") for other in threads)):
                    not_written.append(next_step)
                continue
            if len(matches) > 1:
                raise NoteConflict("Threads heading must occur at most once")
            line = f"- {next_step}"
            try:
                _, body = parse(content)
            except ValueError:
                body = content  # a later batch edit can repair intermediate frontmatter
            if matches:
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
                    replayed = True  # a save that was cut off can have left the index behind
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
                body_start = len(content) - len(body)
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
                    content += _blank_line_after(content, newline) + block
        applied.add(key)
        keys[key] = before

    return None if content == original else content, replayed, not_written, keys


def _changed_topics(content, threads):
    newline = _newline(content)
    starts = sorted(pos for level in (1, 2, 3) for pos in _line_headings(content, level))
    topics = []
    for item in threads:
        heading = _topic_step(item)[0]
        if _replaces(item):
            at = content.find(_receipt_lf(item["old"]).replace("\n", newline))
        else:
            line = _heading_line(content, starts, heading)
            at = next((pos for pos in starts if heading and
                       content[pos:].split("\n", 1)[0].rstrip("\r \t") == line), -1)
        topics.append(None if at < 0 else content[max((pos for pos in starts if pos <= at), default=0):
                                                  min((pos for pos in starts if pos > at), default=None)].rstrip())
    return topics


def _handoff(sync, vault, state, path, data, session, now, preview, seen, saved):
    """Plan the same edit for preview and save. Only a save touches the index or checks retries."""
    source = path.relative_to(vault).as_posix()
    if preview is None:
        previous = note_read(sync, source)
        content = previous["content"] or ""
    else:
        content = _read_plain_note(path, vault)

    details, note, card = {}, content, path.name == "Last-Session.md"
    # The marks of 3.44 and older hold the same keys. They move to the state file with this write.
    old_keys = dict.fromkeys(re.findall(r":([a-f0-9]{64})(?=:| -->)", note), "")
    saved, content = {**old_keys, **saved}, _without_marks(note)

    def remember(keys):
        with locked(sync):
            _saved_keys(state, {**old_keys, **keys})
    if card:
        name = "This session's card in Last-Session"
        updated, mode, (short, *asked), keys, done = _prepare_card(content, data, session, now, seen, saved)
        replayed = mode == "replayed"
        if preview is None:
            path = sync.root / previous["source"]
        if mode == "prepend" and content and (path.parent / archive_directory(path.parent)).is_dir():
            moves, _ = _archive_history(path.parent, path.name, vault, now=now)
            # An archived card has one `../` more in its links.
            archived = [[part.replace("../", "") for part in known] for moved, _ in moves.values() if short in moved
                        for _, _, *known in _own_cards(_without_marks(moved), short)]
            if [part.replace("../", "") for part in asked] in archived:
                updated, replayed = None, True
            elif preview is None and session and archived and _shareable(content):
                details["previous_card_archived"] = True
    else:
        name = "The topic in Threads that this step changes"
        seen.append(content)
        updated, replayed, missing, keys = _prepare_threads(content, data, session, saved)
        done = dict.fromkeys(keys, "")
        if missing:
            details["threads_not_written"] = missing

    if preview is not None:
        if updated is not None:
            preview[path.name] = updated
        return "planned", details
    # Someone edited the same card or topic in between. Redoing the step over it would drop that edit.
    if updated is not None and seen[-1] != seen[0] and (card or _changed_topics(seen[0], data) != _changed_topics(content, data)):
        raise NoteConflict(f"{name} was edited while this checkpoint was being saved. The edit is kept and this "
                           "step was not written; read it, take the edit into account and send the step again")
    remember(keys)  # before the note: a save that is cut off here or right after the note is recognized
    if updated is None:
        if replayed:
            remember(done)
        return _confirm_replayed_note(sync, source, previous) if replayed else "unchanged", details
    try:
        status = _update_note(sync, source, previous, updated)
    except Exception as exc:
        with suppress(Exception):
            if not card and note_read(sync, source)["content"] != updated:
                remember(dict.fromkeys(keys))  # refused, so the next try is no repeat
        # The filter reads the whole file. A step that adds no secret must not be blamed for what is in there already.
        if not str(exc).startswith("secret_filter rejected") and type(exc).__name__ != "OutsideSecretRefused":
            raise
        from beyin_v3_secrets import redact
        held, found = (Counter(text.split()) - Counter(redact(text, sync.state, preserve_status=True)[0].split())
                       for text in (content, updated))
        if not held or found - held:
            raise
        kind = "card" if card else "next step"
        raise HiddenThread(f"The {kind} was not written: {path.name} already holds a password or key, and this file opens in "
                           f"every session. Ask the user to take it out of that file, then send the same {kind} again.") from exc
    remember(done)
    return status, {} if card and status != "written" else details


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
_RECEIPT_FIELDS = ("event_id", "summary", "refs", "links", "evidence", "reason")


def _known_fields(value, known, where, state):
    # A misspelled field must not pass in silence: `card.text` would write an empty card over the last one.
    unknown = sorted(str(key) for key in value if key not in known) if isinstance(value, dict) else []
    if unknown:
        # A name that does not look like a field may be a value in the wrong place: only counted (#1741).
        from beyin_v3_secrets import redact
        shown = [key for key in unknown if re.fullmatch(r"[^\W\d][\w-]{0,39}", key) and not redact(key, state)[1]][:10]
        unknown = shown + ([f"{len(unknown) - len(shown)} more"] if len(unknown) > len(shown) else [])
        raise ValueError(f"checkpoint {where} has unknown field: {', '.join(unknown)} "
                         f"(known: {', '.join(known)}); nothing was written")


_STEP_NEEDS = {
    "card": 'card needs "label" (or "title", not both) or "body"',
    "threads": 'every threads item needs "heading" and "next_step", or "old" and "new", not both',
    "learn": 'every learn item needs "candidate" and can add only "source" and "scope"',
}


def _saved_and_lost(name, item):
    """Whether a step's writer saves this card or list item, and whether it leaves out something the item holds:
    after a misspelled or missing field it skips the text in silence."""
    given = {field for field, value in item.items()
             if (value.strip() if isinstance(value, str) and field not in ("old", "new") else value)}
    if name == "card":  # include_goal adds to a card; alone it would leave an empty one when no goal is set
        read = {"label", "body", "include_goal"}
        if not item.get("label") or str(item.get("title") or "").strip() == item["label"].strip():
            read.add("title")
        saved = bool(given & {"label", "title", "body"})
    elif name == "learn":
        read, saved = {"candidate", "source", "scope"}, "candidate" in given
    elif _replaces(item):
        read, saved = {"heading", "old", "new"}, True
    else:
        read = {"heading", "next_step"}
        saved = read <= given
    return saved, bool(given - read if saved else given)


def _cited_sources(request):
    """The vault paths the request names: the receipt's refs and the source of each learning."""
    refs = (request.get("receipt") or {}).get("refs")
    named = [*(refs if isinstance(refs, list) else ()), *(item.get("source") for item in request.get("learn") or ())]
    return list(dict.fromkeys(ref.strip() for ref in named if isinstance(ref, str) and ref.strip()))


def _ref_paths(vault, ref):
    """Also check wikilinks, omitted extensions, anchors and Unicode aliases for privacy."""
    link = re.fullmatch(r"!?\[\[([^\]|#]+)[^\]]*\]\]", ref)
    plain = link[1].strip() if link else ref
    names = [plain, plain.partition("#")[0].strip()]
    names += [name + ".md" for name in names if name and not name.casefold().endswith(".md")]
    names = [unicodedata.normalize(form, name) for name in names if name for form in ("NFC", "NFD")]
    found = [vault / name for name in dict.fromkeys(names) if (vault / name).is_file()]
    if not found:
        # Another spelling: the closest one there is. Obsidian's short link names a note in any folder.
        from beyin_v3_index import dir_key
        names = [str(Path("/", name)) if link else os.path.normpath(vault / name) for name in names]
        files = []
        for folder, folders, entries in os.walk(vault):
            folders[:] = [name for name in folders if not name.startswith(".")]
            files += [os.path.join(folder, name) for name in entries]
        for key in (lambda path: unicodedata.normalize("NFC", path).casefold(), dir_key):
            wanted = tuple(map(key, names))
            found = found or [Path(file) for file in files if key(file).endswith(wanted)]
    base = [vault / ref]
    if link and plain:
        stripped = plain.partition("#")[0].strip().lstrip("/\\")
        if stripped:
            base.append(vault / stripped)
    return [*dict.fromkeys(base), *found]


def _withheld_refs(vault, state, refs, seen=()):
    """The sources whose receipt stays withheld for privacy: a note the header keeps private or may
    want to, anything in a sensitive folder or one the user keeps out of the index, and a receipt about one."""
    if not refs:
        return []
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_index import applied_keys, exclusions, path_excluded, root_applied_keys, root_keys
    from beyin_v3_source_paths import EXCLUDED_DIRS
    from beyin_v3_sync import note_text, parse, raw_header_hides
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
                if not hidden and path.suffix.casefold() == ".md":
                    with path.open("rb") as note:
                        raw = note.read(_MAX_PREVIEW_BYTES)
                    hidden = raw_header_hides(raw)
                    if not hidden and source.casefold().startswith("receipts/") and source not in seen:
                        # sync leaves a .private- marker beside it; the note may have moved since.
                        hidden = any(path.parent.glob(glob.escape(path.name) + ".private-*")) or bool(_withheld_refs(
                            vault, state, _cited_sources({"receipt": parse(note_text(raw))[0]}), (*seen, source)))
            except (OSError, ValueError, RecursionError):  # missing, or outside the vault: its own step says so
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
    vault, state = Path(vault).resolve(), Path(state).resolve()
    if not isinstance(request, dict):
        raise ValueError("checkpoint request must be an object")
    _known_fields(request, _REQUEST_FIELDS, "request", state)
    _known_fields(request.get("card"), _CARD_FIELDS, "card", state)
    _known_fields(request.get("receipt"), (*_RECEIPT_FIELDS, "session", "harness", "client"), "receipt", state)
    for item in request.get("threads") if isinstance(request.get("threads"), list) else ():
        _known_fields(item, _THREAD_FIELDS, "threads item", state)

    # Runs after the card and threads writes, so a new write that pushes a handoff file past its limit is
    # compacted or reported immediately (#952).
    try:
        now_dt = datetime.fromisoformat(request.get("now"))
    except (TypeError, ValueError):  # none given, or not a time
        now_dt = datetime.now(timezone.utc)

    # None from the caller is a failed project lookup: no key, so touched and evidence stay unknown.
    log_key = session if write_session is ... else write_session
    try:
        if log_key and not re.fullmatch(r"[0-9a-f]{24}", log_key):
            log_key = session_key(log_key, vault)
    except Exception:
        log_key = None  # the write log is optional: no key gives unknown evidence, never a failed checkpoint
    for name, kind, expected in (("card", dict, "an object"), ("threads", list, "a list of objects"),
                                 ("learn", list, "a list of objects"), ("receipt", dict, "an object"),
                                 ("chat_trace", str, "a text")):
        value = request.get(name)
        if value and (not isinstance(value, kind) or
                      (kind is list and not all(isinstance(item, dict) for item in value))):
            raise ValueError(f"checkpoint {name} must be {expected}; nothing was written")
    request = {key: value for key, value in request.items() if key != "now" and value}
    card, threads = request.get("card") or {}, request.get("threads") or []
    for name, items, fields in (("card", [card], ("label" if card.get("label") else "title", "body")),
                                ("threads item", threads, ("heading", "next_step"))):
        for field in fields:
            if any(item.get(field) is not None and not isinstance(item[field], str) for item in items):
                raise ValueError(f"checkpoint {name} {field} must be a text; nothing was written")

    steps = {}

    def missed(step, message, status="error"):
        steps[step] = {"status": status, "message": message}

    cited, incomplete = _cited_sources(request), {}
    for name, needs in _STEP_NEEDS.items():
        if name not in request:
            continue
        items = request[name] if isinstance(request[name], list) else [request[name]]
        found = [_saved_and_lost(name, item) for item in items]
        if not any(saved for saved, _ in found):
            missed(name, needs + "; nothing was written", "needs_attention")
            del request[name]
        elif lost := [str(number) for number, (_, left) in enumerate(found, 1) if left]:
            incomplete[name] = (f"text in {name} item {', '.join(lost)} was not saved: {needs}. "
                                "Correct it and send the request again")

    # Handoff notes, searchable chat traces and listed learnings must not expose a withheld source.
    # Last-Session.md and Threads.md open every session in plain text. The receipt of private work is
    # withheld there; its card must not say the same thing in the open. A chat trace is a searchable note.
    private_refs = _withheld_refs(vault, state, cited) if request.keys() - {"receipt"} else []

    companion_dir = locate_companion(vault, strict=False)
    overrides = {} if dry_run else None
    details = {}

    card = request.get("card")
    evidence = review = None
    saved = _saved_keys(state)
    # The hook prints one fixed key for every client that sends no session ID: a card under it is nobody's own.
    owner = None if session in (receipt_session("unknown"), receipt_session("")) else session
    if log_key and goal_setting(state):
        with suppress(Exception):  # The optional goal must never prevent a checkpoint.
            from beyin_v3 import MemoryStore
            goal_store = sync.store if sync is not None else MemoryStore(state, vault, read_only=True)
            if goal := session_goal(goal_store, harness, log_key):
                review = goal_review(goal, touched(goal_store, vault, log_key, harness))
    if review and card and card.get('include_goal') is True:
        # Sharing private machine-local text into a portable card is a separate choice.
        lines = ['Oturum hedefi: ' + review['text']]
        if review['other_named_sources']:
            lines.append('Hedefte adı geçmeyen notlar: ' + ', '.join(review['other_named_sources']))
        lines.append(_GOAL_QUESTION)
        card = dict(card, _goal_intro='\n'.join(lines))
    for step, data, filename, kind in (("card", card, "Last-Session.md", "card"),
                                        ("threads", request.get("threads"), "Threads.md", "next step")):
        if not data:
            continue
        if private_refs:
            steps[step] = _private_text(kind, private_refs)
            continue
        if companion_dir is None:
            missed(step, f"The {kind} was not written: " + (
                "more than one folder looks like the companion folder; ask the user which one to keep." if enabled(vault)
                else "the companion notes (seed/companion) are off or unreadable in .beyin-parts.json."), "needs_attention")
            continue
        try:
            seen = []
            # Another session may save the note after this step read it. Rebuild the edit from a new read: the
            # request carries no hash the caller could correct.
            for attempt in range(3):
                try:
                    steps[step], extra = _handoff(
                        sync, vault, state, companion_dir / filename, data, owner, now_dt, overrides, seen, saved)
                    break
                except NoteConflict:
                    if dry_run or attempt == 2:
                        raise
            details.update(extra)
        except HiddenThread as exc:
            missed(step, str(exc), "needs_attention")
        except Exception as exc:
            missed(step, str(exc))

    try:
        preview = companion_compact(vault, state, dry_run=True, now=now_dt, overrides=overrides or None)
        files_preview = preview["files"].values()
        found = {item["status"] for item in files_preview}
        if not dry_run and found & {"planned", "needs_rewrite"}:
            topics = companion_dir and companion_dir / "Threads.md"
            before = _read_plain_note(topics, vault).splitlines() if topics else []
            compact_res = companion_compact(vault, state, now=now_dt)
            steps["compact"] = compact_res["status"]
            # Open work of an archived card goes on as a topic. This session may just have finished it.
            if topics and (moved := [line for line in _read_plain_note(topics, vault).splitlines()
                                     if line.startswith("- ") and line not in before]):
                details["moved_to_threads"] = moved[:10]
            if sync is not None and any(
                entry.get("status") == "compacted" or entry.get("backup") == "written"
                for entry in compact_res.get("files", {}).values()
            ):
                sync.sync()
        elif preview["status"] != "dry_run":
            steps["compact"] = preview["status"]
        elif dry_run and ("needs_rewrite" in found or any(
                item.get("within_limit_after") is False and not item.get("protected_cards") for item in files_preview)):
            steps["compact"] = "needs_rewrite"
        else:
            steps["compact"] = next((status for status in ("planned", "deferred_active_sessions") if status in found),
                                    "skipped_within_limit")
    except Exception as exc:
        missed("compact", str(exc))

    # A receipt distills earlier candidates, never those from this same request.
    for step in ("receipt", "learn", "chat_trace"):
        data = request.get(step)
        if not data:
            continue
        try:
            if step == "chat_trace" and private_refs:
                steps[step] = _private_text("chat trace", private_refs, "every search can find")
            elif step == "learn" and private_refs:
                missed(step, "The learning was not kept: this request cites a private or excluded note, and later sessions list it "
                       "in plain text. Take what that note says out of it, then send it in a request that does not cite the note.")
            elif dry_run:
                steps[step] = "planned"
            elif step == "receipt":
                sess_id = session or None
                if isinstance(sess_id, str) and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", sess_id):
                    # A raw ID the receipt cannot store (#1415) takes the card's key, the hook's
                    # `Receipt session=`. Accepted IDs are passed on unchanged, as before.
                    sess_id = receipt_session(sess_id)
                receipt = sync.receipt(**{name: data.get(name) for name in _RECEIPT_FIELDS},
                                       harness=harness or "manual", session=sess_id, write_session=log_key)
                steps[step] = receipt.get("status", "succeeded")
                evidence = receipt_evidence_for(sync, vault, receipt.get("source"))
            elif step == "learn":
                recorded = 0
                for item in data:
                    src = (item.get("source") or "").strip()
                    if item.get("candidate"):
                        result = stage_candidate(state, session or "cli", item["candidate"], source=src and _learning_source(sync, src),
                                                 scope=item.get("scope", "global"), deduplicate=True, vault=vault)
                        recorded += not result.get("idempotent")
                steps[step] = {"status": "recorded" if recorded else "unchanged", "count": recorded}
            else:
                sess_id, client = session or "cli", harness or "claude"
                key = _step_key(sess_id, "chat-trace", client, " ".join(data.split()))
                trace = beyin_v3_chat_trace.write(vault, state, client, sess_id, data, checkpoint_key=key,
                                                  secret_policy=getattr(sync, 'secret_policy', None))
                steps[step] = trace.get("status", "written")
        except Exception as exc:
            missed(step, "Learning candidate was not confirmed; check its text and source visibility." if step == "learn" else str(exc))

    failures = {"error", "conflict", "needs_attention", "needs_rewrite"}
    statuses = {value["status"] if isinstance(value, dict) else value for value in steps.values()}
    for name, message in incomplete.items():
        step = steps[name] if isinstance(steps[name], dict) else {"status": steps[name]}
        if step["status"] not in failures:  # a step that failed as a whole says so itself
            steps[name] = {**step, "status": "needs_attention", "message": message}
            statuses.add("needs_attention")
    if not request:
        status = "partial" if steps.get("compact") == "compacted" else "failed"
    elif statuses & failures:
        status = "partial" if statuses - failures - {"skipped_within_limit"} else "failed"
    else:
        status = "succeeded"

    response = {"status": status, "steps": steps, "session": session or "cli"}
    if not request:
        response["message"] = "Nothing of this session was saved: give a card, threads, learn, receipt or chat_trace."
    response.update(details)
    if review is not None:
        response["goal"] = review
    if evidence is not None:
        response["evidence"] = evidence  # read-time receipt evidence (#967), apart from the step status
    if sync is not None and not dry_run:
        try:
            response["touched"] = touched(sync.store, vault, log_key, harness)
        except Exception:
            response["touched"] = {"status": "unknown", "reason": "write log unavailable"}
    return response
