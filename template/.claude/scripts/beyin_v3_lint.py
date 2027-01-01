"""Vault lint (broken links, orphans, link graph) and Maps of Content (MOC). Standard library only."""
from collections import defaultdict
from contextlib import suppress
from functools import cache
import codecs
import os
import posixpath
from pathlib import Path
import re
import stat
import time
import unicodedata
import urllib.parse

from beyin_v3 import _scope_key
from beyin_v3_index import dir_key, turkish_order
from beyin_v3_source_paths import EXCLUDED_DIRS as EXCLUDED_DIR_NAMES, EXCLUDED_FILES as EXCLUDED_FILE_NAMES, stamped_copy
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, *, before_replace=None, **_):
        from beyin_v3_update import atomic
        if before_replace is not None:
            before_replace(path)
        atomic(path, data)

WIKILINK_PATTERN = re.compile(r"!?\[\[([^\[\]\r\n]{1,500})\]\]")

MOC_START_MARKER = "<!-- beyin-moc:start -->"
MOC_END_MARKER = "<!-- beyin-moc:end -->"

# A heading line; [ \t] instead of \s so a lone "#" never joins the next line into a heading.
HEADING_PATTERN = re.compile(r" {0,3}#{1,6}[ \t]+(.+)")
H1_PATTERN = re.compile(r" {0,3}#[ \t]+(.+)")
# An optional closing "#" sequence must follow a space: "# C#" keeps its "#".
CLOSING_HASHES_PATTERN = re.compile(r"(?:^|(?<![ \t])[ \t]+)#+[ \t]*$")
LINE_END_PATTERN = re.compile(r"\r\n?|\n")
# What Obsidian leaves out of a heading when it compares it with a link.
HEADING_MARKS_PATTERN = re.compile(r"""[!"#$%&()*+,.:;<=>?@^`{|}~/\\\[\]]""")
BLOCK_ID_PATTERN = re.compile(r"(?:^|[ \t])\^([A-Za-z0-9-]+)[ \t]*$")
BACKTICK_RUN_PATTERN = re.compile(r"`+")

ARCHIVE_DIR_NAMES = ("arsiv", "arsivler", "archive", "archives")
_LEADING_NON_LETTERS = re.compile(r"^[\W\d_]+")

# A MOC lists a note only when every reader of the MOC may also read that note.
VISIBILITY_RANK = {"public": 0, "internal": 1, "private": 2}
MAX_MOC_TITLE_CHARS = 120
MOC_SETTLE_READS = 10
MOC_SETTLE_SECONDS = 0.02
LINT_REPORT_LIMIT = 100
MAX_RAW_LINK_CHARS = 200
_WITHHELD_SENTINEL = object()
# A larger note is indexed as present but never read into lint or the MOC.
NOTE_READ_MAX_BYTES = 32 * 1024 * 1024


def _norm_key(text):
    return _scope_key(text).strip() if isinstance(text, str) else ""


def _inline_code_candidates(line):
    """Yield each valid backtick opener and its next same-length closer, including overlaps."""
    later, spans = {}, []
    for start, stop in reversed([match.span() for match in BACKTICK_RUN_PATTERN.finditer(line)]):
        before = start
        while before and line[before - 1] == "\\":
            before -= 1
        # A backslash may escape the first opening tick. Inside a span all ticks close literally.
        opener = start + (start - before) % 2
        if stop - opener in later:
            spans.append((opener, later[stop - opener]))
        later[stop - start] = stop
    yield from reversed(spans)


def _blank_inline_code(line):
    parts, kept = [], 0
    for start, stop in _inline_code_candidates(line) if "`" in line else ():
        if start >= kept:
            parts += [line[kept:start], " " * (stop - start)]
            kept = stop
    return "".join(parts) + line[kept:]


def _lines_outside_code(text, *, blank_inline_code=True):
    """Number only CR and LF line breaks, keeping editor line numbers across pasted text."""
    from beyin_v3_passage import visible_lines
    for line_idx, line in enumerate(visible_lines(LINE_END_PATTERN.split(text)), 1):
        if line is None:
            continue
        line = line.replace("\0", " ")
        yield line_idx, _blank_inline_code(line) if blank_inline_code else line


def _heading_rows(text):
    """(level, title without comments, title as written) of each ATX heading outside code and comments."""
    raw = LINE_END_PATTERN.split(text)
    for line_idx, line in _lines_outside_code(text, blank_inline_code=False):
        # Match the raw line: a masked `a` span must not pass for heading indentation.
        match = HEADING_PATTERN.fullmatch(line)
        if match:
            title = re.sub(" +", " ", line[match.start(1):])
            yield line.count("#", 0, match.start(1)), title, raw[line_idx - 1][match.start(1):]


def _loose_heading(title):
    """Obsidian drops punctuation but keeps the words inside backticks."""
    return " ".join(_norm_key(HEADING_MARKS_PATTERN.sub(" ", title)).split())


def _headings(text):
    headings = set()
    for _level, title, raw in _heading_rows(text):
        headings |= {_loose_heading(title), _loose_heading(raw)}
        headings |= {_norm_key(CLOSING_HASHES_PATTERN.sub("", value)) for value in (title, raw)}
    return headings - {""}


def _heading_paths(text):
    """Last title -> the titles above each heading that has it, for [[note#Heading#Subheading]]."""
    paths, above = defaultdict(list), []
    for level, _shown, raw in _heading_rows(text):
        while above and above[-1][0] >= level:
            above.pop()
        key = _loose_heading(raw)
        paths[key].append([title for _, title in above])
        above.append((level, key))
    return paths


def _block_ids(text):
    return {match[1].lower() for _, line in _lines_outside_code(text) for match in BLOCK_ID_PATTERN.finditer(line)}


def _heading_anchors(text):
    """Number duplicate Markdown slugs before adding plain-i aliases. Wikilinks use literal headings."""
    anchors, next_suffix = set(), {}
    for _, line in _lines_outside_code(text, blank_inline_code=False):
        match = HEADING_PATTERN.fullmatch(line)
        if not match:
            continue
        heading = unicodedata.normalize('NFC', match.group(1).strip().rstrip('#').strip()).lower()
        slug = ''.join(c for c in heading if c in ' -_' or
                       unicodedata.category(c)[0] in 'LNM').replace(' ', '-')
        if not slug:
            continue
        suffix = next_suffix.get(slug, 0)
        anchor = f'{slug}-{suffix}' if suffix else slug
        while anchor in anchors:
            suffix += 1
            anchor = f'{slug}-{suffix}'
        next_suffix[slug] = suffix + 1
        anchors.add(anchor)
    return anchors | {anchor.replace('i\u0307', 'i') for anchor in anchors if 'i\u0307' in anchor}


# A destination is <angle bracketed> (group 3: may hold parentheses, a title may follow) or bare
# (group 4: one level of balanced parentheses), as CommonMark reads it: [a](Toplantı%20(eski).md).
# \[ opens no link; after \\ or \! one does.
MARKDOWN_LINK_PATTERN = re.compile(r"(?:(?<!\\)|(?<=(?<!\\)\\\\))(!?)\["
                                   r"((?:[^\]\\\r\n]|\\[^\r\n]){1,500}+|(?<=!\[))\]\("  # \] is text in a label
                                   r"(?:[ \t]{0,500}<([^<>\r\n]{1,500})>"
                                   # an optional "title", 'title' or (title) after <...> may hold parentheses
                                   r"(?:[ \t]{1,500}(?:\"[^\"\r\n]{0,500}\"|'[^'\r\n]{0,500}'|\([^()\r\n]{0,500}\)))?"
                                   r"[ \t]{0,500}"
                                   r"|((?:[^()\r\n]|\([^()\r\n]{0,500}\)){1,500}))\)")


def _extract(text, *, wiki=True, markdown=True, positions=False):
    """Mask code and comments once, preserving wiki-before-Markdown report order."""
    def link(raw, target, heading, display):
        return {
            "raw": raw,
            "file_target": target,
            "heading": heading,
            "display": display,
            "is_embed": raw.startswith("!"),
            "line": line_idx,
            **({"column": match.start() + 1} if positions else {}),
        }

    wikilinks, markdown_links = [], []
    wiki = wiki and isinstance(text, str) and "[[" in text
    markdown = markdown and isinstance(text, str) and "](" in text
    if not wiki and not markdown:
        return wikilinks, markdown_links
    for line_idx, shown in _lines_outside_code(text, blank_inline_code=False):
        line = _blank_inline_code(shown)
        for match in WIKILINK_PATTERN.finditer(line) if wiki else ():
            # Find the link and alias outside code, then recover code in the destination at the same offsets.
            target, alias, display = match.group(1).partition("|")
            target = shown[match.start(1):match.start(1) + len(target)].strip()
            if alias:
                # A table row escapes the alias pipe as \| ([[note#heading\|alias]]), as Obsidian writes it.
                target = target.removesuffix("\\").strip()
            file_target, fragment, heading = target.partition("#")
            wikilinks.append(link(shown[match.start():match.end()], file_target.strip(),
                                  heading.strip() if fragment else None, display.strip() if alias else None))

        for match in MARKDOWN_LINK_PATTERN.finditer(line) if markdown else ():
            if match.group(3) is not None:
                target = shown[match.start(3):match.end(3)].strip()
            else:
                target = shown[match.start(4):match.end(4)].strip()
                # An unclosed <draft.md is not a destination in CommonMark (an unfinished edit).
                if target.startswith("<"):
                    continue
                parts = target.split(None, 1)
                if len(parts) == 2 and parts[1].startswith(('"', "'", "(")):
                    target = parts[0]
            if not target or target.startswith(("#", "//")) or re.match(r"[A-Za-z][A-Za-z0-9+.-]*:", target):
                continue

            file_target, fragment, heading = target.partition("#")
            # Strip the URI query before unquoting so %3F remains part of the filename.
            file_target = file_target.strip().partition("?")[0]
            if file_target:
                anchor = urllib.parse.unquote(heading.strip()) if fragment else None
                raw = shown[match.start():match.end()]
                markdown_links.append(link(raw, urllib.parse.unquote(file_target), anchor, match[2].strip()))
    return wikilinks, markdown_links


def extract_wikilinks(text):
    return _extract(text, markdown=False)[0]


def extract_markdown_links(text):
    return _extract(text, wiki=False)[1]


def _withheld_path(relative):
    from beyin_v3 import sensitive_fold, sensitive_source
    return sensitive_source(relative) or any(
        _LEADING_NON_LETTERS.sub("", sensitive_fold(part)) in ARCHIVE_DIR_NAMES
        for part in Path(relative).parts[:-1]
    )


def _withheld_metadata(metadata):
    from beyin_v3 import RETIRED_STATUSES, _status_word
    return (metadata.get("visibility", "internal") not in ("public", "internal")
            or _status_word(metadata) in RETIRED_STATUSES)


class _NoteTooLarge(ValueError):
    pass


def _read_note_text(path):
    """Check both the directory entry and the open file. A swapped-in pipe must never block lint."""
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return None
    if info.st_size > NOTE_READ_MAX_BYTES:
        raise _NoteTooLarge()
    flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    with open(path, 'rb', opener=lambda name, mode: os.open(name, mode | flags)) as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            return None
        # read(n) allocates n bytes first, so ask for the note's size and not for the cap.
        data = handle.read(min(opened.st_size, NOTE_READ_MAX_BYTES) + 1)
        if len(data) > opened.st_size:  # a file growing after the check stays bounded
            data += handle.read(NOTE_READ_MAX_BYTES + 1 - len(data))
    if len(data) > NOTE_READ_MAX_BYTES:
        raise _NoteTooLarge()
    return data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')


def _note_metadata(vault_root, path, *, include_withheld=False, include_content=False):
    """Return visibility and content from one read. Lint also needs to know if a hidden target exists."""
    import beyin_v3_sync
    from beyin_v3_sync import _has_conflict_markers, parse
    # An older one beside this file (interrupted update, rollback) does not have it.
    captured = getattr(beyin_v3_sync, '_captured_files', lambda directory: False)
    try:
        relative = path.relative_to(vault_root).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(vault_root.resolve()):
            return None
        if (_withheld_path(relative) or  # Yakala's copy of a file is as private as its card
                any(map(captured, path.parents[:relative.count('/')]))):
            return _WITHHELD_SENTINEL if include_withheld and path.is_file() else None
        try:
            text = _read_note_text(path)
        except FileNotFoundError:
            return None
        except (_NoteTooLarge, UnicodeDecodeError, OSError):
            # Not UTF-8, held by another program or a cloud file that is not on this computer:
            # the note exists, so it is not a broken target.
            return _WITHHELD_SENTINEL if include_withheld else None
        if text is None:
            return None
        try:
            metadata, body = parse(text)
        except (ValueError, RecursionError):
            if include_withheld and path.is_file() and not _has_conflict_markers(text):
                return _WITHHELD_SENTINEL
            return None
    except (OSError, ValueError):
        return None
    if not include_withheld and _withheld_metadata(metadata):
        return None
    return (metadata, body, text) if include_content else metadata


def _files(folder):
    for root, dirs, files in os.walk(folder):
        path = Path(root)
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() not in EXCLUDED_DIR_NAMES
                   and not (path / d).is_symlink()]
        for name in files:
            if not name.startswith("."):
                yield path / name


def build_vault_index(vault_root, *, preview_move=None):
    vault_root = Path(vault_root)
    if not vault_root.exists():
        return {"by_rel": {}, "by_basename": {}, "attachments": {}}

    attachments = defaultdict(list)
    withheld_attachments = defaultdict(list)
    records = []
    withheld_paths = []

    for full_path in _files(vault_root):
        f = full_path.name
        rel_path = full_path.relative_to(vault_root).as_posix()
        if not f.lower().endswith(".md"):
            if not full_path.is_symlink():
                (withheld_attachments if _withheld_path(rel_path) else attachments)[_norm_key(f)].append(rel_path)
            continue
        if f.casefold() in EXCLUDED_FILE_NAMES or stamped_copy(f):
            # Never read here, but a link to an existing AGENTS.md, Codex.md or conflict copy is not broken.
            if full_path.is_file() and not full_path.is_symlink():
                withheld_paths.append(rel_path)
            continue

        metadata = _note_metadata(vault_root, full_path, include_withheld=True)
        if metadata is _WITHHELD_SENTINEL:
            withheld_paths.append(rel_path)
        elif metadata is not None:
            records.append(dict(metadata, source=rel_path))

    index = _indexed_notes(records, withheld_paths)
    index["attachments"] = dict(attachments)
    index["receipts"] = _receipt_targets(vault_root)
    index["withheld_attachments"] = dict(withheld_attachments)
    if preview_move:
        index["moved"] = _move_index(vault_root, index, records, withheld_paths, *preview_move)
    return index


def _indexed_notes(records, withheld_paths):
    # A trusted replacement can retire a note even if the replacement itself is private.
    # Resolve relative references and path-derived ids anew for each location.
    from beyin_v3 import resolve_supersedes
    from beyin_v3_sync import _hash
    records = [r if isinstance(r.get("id"), str) and r["id"] else dict(r, id="md-" + _hash(r["source"])[:24])
               for r in records]
    candidates = [r for r in records if r.get("generated") is not True and r.get("kind") != "receipt"]
    retired = resolve_supersedes(candidates)[0]
    visible, withheld = [], list(withheld_paths)
    for record in records:
        hidden = _withheld_metadata(record) or record["id"] in retired
        (withheld if hidden else visible).append(record["source"])
    index = _note_targets(visible)
    index.update({"withheld_" + key: value for key, value in _note_targets(withheld).items()})
    return index


def _receipt_targets(vault_root):
    """Receipt files by name, never read: generated views link them as [[receipts/<sha256>.md]]."""
    receipts = Path(vault_root) / "receipts"
    if receipts.is_symlink() or not receipts.is_dir():
        return {}
    targets = {}
    try:
        with os.scandir(receipts) as entries:
            for entry in entries:
                if entry.name.startswith(".") or not entry.name.lower().endswith(".md"):
                    continue
                with suppress(OSError):
                    if entry.is_file(follow_symlinks=False):
                        path = "receipts/" + entry.name
                        targets[_norm_key(path)] = path
    except OSError:
        return {}
    return targets


def _attachment_path(vault_index, target, source_file=None, markdown_key=None):
    """Markdown uses an exact path. Wikilinks can name an attachment in another folder."""
    files = vault_index.get("attachments", {})
    if markdown_key is not None:
        candidates = files.get(posixpath.basename(markdown_key), ())
        return next((path for path in candidates if _norm_key(path) == markdown_key), None)
    norm = target.replace("\\", "/").strip().strip("/")
    candidates = files.get(_norm_key(posixpath.basename(norm)), ())
    if "/" not in norm:
        return next(iter(candidates), None)
    if norm.startswith(("./", "../")):
        parent = posixpath.dirname(source_file or "")
        key = _norm_key(posixpath.normpath(posixpath.join(parent, norm)))
        return next((path for path in candidates if _norm_key(path) == key), None)
    suffix = "/" + _norm_key(norm)
    return next((path for path in candidates if ("/" + _norm_key(path)).endswith(suffix)), None)


def resolve_wikilink(vault_root, link_target, source_file=None, vault_index=None):
    """Try exact path, source-relative path, then basename. Only the last may be ambiguous."""
    if vault_index is None:
        vault_index = build_vault_index(vault_root)

    if not link_target:
        return {"exists": bool(source_file), "resolved_path": source_file or None, "is_internal": True}

    by_rel = vault_index.get("by_rel", {})
    receipts = vault_index.get("receipts", {})
    norm_target = link_target.replace("\\", "/").strip().strip("/")
    # Only ".md" is a note extension: "Sürüm v1.2" is the note "Sürüm v1.2.md" and
    # "diagram.png" is never the note "diagram.md".
    target_with_ext = norm_target if norm_target.lower().endswith(".md") else f"{norm_target}.md"

    key = _norm_key(target_with_ext)
    for paths in (by_rel, receipts):
        if key in paths:
            return {"exists": True, "resolved_path": paths[key]}
    if source_file:
        beside = _norm_key(posixpath.normpath(posixpath.join(posixpath.dirname(source_file), target_with_ext)))
        if beside in by_rel:
            return {"exists": True, "resolved_path": by_rel[beside]}

    candidates = vault_index.get("by_basename", {}).get(_norm_key(posixpath.basename(target_with_ext)[:-3]), [])
    if norm_target.startswith(("./", "../")):
        candidates = []  # relative only
    elif "/" in norm_target:
        # A partial path must match whole trailing components.
        candidates = sorted((path for path in candidates if ("/" + _norm_key(path)).endswith("/" + key)),
                            key=lambda path: (path.count("/"), path))
    if candidates:
        return {"exists": True, "resolved_path": candidates[0], "candidate_count": len(candidates)}
    return {"exists": False, "resolved_path": None}


def _scanned_first(root, proposed, other):
    # os.walk visits the parent's files before subfolders, then subtrees in directory order.
    left, right = Path(proposed).parent.parts, Path(other).parent.parts
    for a, b in zip(left, right):
        if a != b:
            try:
                siblings = os.listdir(root)
            except OSError:
                raise OSError("lint folder read failed") from None
            if a in siblings and b in siblings:
                return siblings.index(a) < siblings.index(b)
            # No entry yet. Estimate NTFS name order, otherwise keep the existing candidate first.
            return os.name == "nt" and a.upper() < b.upper()
        root = root / a
    return len(left) < len(right)


def _move_index(root, index, records, withheld_paths, old, new):
    """Keep the original note identity and contents. Only visible note names move."""
    from beyin_v3_notes import _unlinked, validate_source_name
    from beyin_v3_sync import _captured_files
    # Normalized path aliases may overwrite an earlier entry. Bare names retain scan order.
    paths = index["by_basename"].get(_norm_key(Path(old).stem), ())
    if old not in paths or sum(_norm_key(path) == _norm_key(old) for path in paths) != 1:
        raise ValueError("preview-move requires one visible Markdown source")
    try:
        validate_source_name(new)
        name = Path(new).name
        if (not name.lower().endswith(".md") or name.casefold() in EXCLUDED_FILE_NAMES or stamped_copy(name)
                or _withheld_path(new) or _norm_key(new) in index["by_rel"]
                or _norm_key(new) in index["withheld_by_rel"]):
            raise ValueError
        parent = root
        for part in new.split("/")[:-1]:
            parent = parent / part
            info = _unlinked(parent)
            if (part.casefold() in EXCLUDED_DIR_NAMES or info and not stat.S_ISDIR(info.st_mode)
                    or _captured_files(parent)):
                raise ValueError
        if _unlinked(root / new) is not None:
            raise ValueError
    except (ValueError, OSError):
        raise ValueError("preview-move requires a vacant visible Markdown destination in the vault") from None
    # Keep the original scan order, including notes that become visible again.
    proposed = [r for r in records if r["source"] != old]
    proposed.append(dict(next(r for r in records if r["source"] == old), source=new))
    moved = _indexed_notes(proposed, withheld_paths)
    # Only bare names use the first candidate in scan order. Partial paths sort their own matches.
    choices = moved["by_basename"].get(_norm_key(Path(new).stem), ())
    if len(choices) > 1 and choices[-1] == new and _scanned_first(root, new, choices[0]):
        choices.insert(0, choices.pop())
    return {**index, **moved}


def _note_targets(paths):
    names = defaultdict(list)
    for path in paths:
        names[_norm_key(Path(path).stem)].append(path)
    return {"by_rel": {key(path): path for key in (_norm_key, str) for path in paths},  # iş.md beside İş.md
            "by_basename": dict(names)}


def lint_vault(vault_root, folder=None, *, state=None, preview_move=None):
    vault_root = Path(vault_root)
    if folder:
        # A mistyped folder must not read as a clean "0 files scanned" result.
        folder_path = (vault_root / folder.strip().strip("/")).resolve()
        if not folder_path.is_relative_to(vault_root.resolve()) or not folder_path.is_dir():
            raise ValueError(f"lint folder not found in vault: {folder}")
        folder = folder_path.relative_to(vault_root.resolve()).as_posix()
    vault_index = build_vault_index(vault_root, preview_move=preview_move)
    visible = vault_index["by_rel"]
    receipts = vault_index.get("receipts", {})
    target_set = set(visible.values())
    if folder and folder != ".":
        prefix = _norm_key(folder.strip().strip("/")) + "/"
        target_set = {path for path in target_set if _norm_key(path).startswith(prefix)}

    broken_links = []
    ambiguous_links = []
    withheld_count = 0
    outgoing, incoming = set(), set()
    all_extracted_count = 0
    target_text = {}

    @cache
    def parsed(path, extract):
        return extract(target_text[path])

    def has_heading(path, heading, markdown):
        if path not in target_text:
            try:
                target_text[path] = (vault_root / path).read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                target_text[path] = None
        if target_text[path] is None:
            return False
        titles = parsed(path, _headings)
        if _norm_key(heading) in titles:
            return True
        loose = _loose_heading(heading)
        if loose and not heading.startswith('^') and not heading.endswith('\\'):  # the odd pipe escape
            if loose in titles:
                return True
            if '#' in heading:
                *above, last = [part for part in map(_loose_heading, heading.split('#')) if part] or [None]
                for titles in parsed(path, _heading_paths).get(last, ()):
                    rest = iter(titles)
                    if all(part in rest for part in above):
                        return True
        if heading.startswith('^'):
            return heading[1:].lower() in parsed(path, _block_ids)
        return markdown and unicodedata.normalize('NFC', heading).lower() in parsed(path, _heading_anchors)

    def links(content):
        wiki, markdown = _extract(content, positions=bool(preview_move))
        for kind, rows in (("wikilink", wiki), ("markdown", markdown)):
            for link in rows:
                yield kind, link

    def finding(source, link, **details):
        return {"source": source, "line": link["line"],
                "target": link["file_target"][:MAX_RAW_LINK_CHARS], **details}

    def hidden_targets(index):
        return {key: index.get("withheld_" + key, {}) for key in ("by_rel", "by_basename", "attachments")}

    def check(index, withheld, source, kind, link):
        """Return the chosen target, ambiguity count and failure kind for either location."""
        target = link["file_target"]
        markdown = kind == "markdown"
        count = 0
        if markdown:
            name = target.replace("\\", "/")
            relative = name.lstrip("/") if name.startswith("/") else posixpath.join(posixpath.dirname(source), name)
            key = _norm_key(posixpath.normpath(relative))
            resolved = index["by_rel"].get(key) or receipts.get(key)
        else:
            match = resolve_wikilink(vault_root, target, source, index)
            resolved = match["resolved_path"]
            count = match.get("candidate_count", 0)
        if resolved:
            # Read headings at the actual path, never at the proposed one.
            actual = old if resolved == new else resolved
            if (not link["heading"] or _norm_key(resolved) in receipts
                    or has_heading(actual, link["heading"], markdown)):
                return actual, count, None
            return actual, count, kind

        # A visible dotted note wins over attachments. Hidden targets never create edges.
        hidden = markdown and key in withheld["by_rel"]
        if not hidden and (markdown or Path(target).suffix) and not target.lower().endswith(".md"):
            exact = key if markdown else None
            attachment = _attachment_path(index, target, source, exact)
            if attachment:
                # Compare file identities only in previews. Attachments do not create note graph edges.
                return (attachment if preview_move else None), 0, None
            hidden = _attachment_path(withheld, target, source, exact)
            if link["is_embed"]:
                kind = "embed"
        if hidden or (not markdown and resolve_wikilink(vault_root, target, source, withheld)["exists"]):
            return None, 0, _WITHHELD_SENTINEL
        return None, 0, kind

    def issues(count, failure):
        return ({"ambiguous"} if count > 1 else set()) | ({"broken"} if failure else set())

    old, new = preview_move or (None, None)
    withheld = hidden_targets(vault_index)
    if preview_move:
        moved = vault_index["moved"]
        hidden_after = hidden_targets(moved)
        visible_after = set(moved["by_rel"].values())
        changes = []
        affected = 0

    for source in dict.fromkeys(visible.values()):
        after = new if source == old else source
        if preview_move and after not in visible_after:
            continue  # Only report from sources visible on both sides.
        try:
            content = (vault_root / source).read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            # Without this source the report is incomplete, not clean.
            raise OSError('lint source read failed') from None  # never expose the path or note bytes

        selected = source in target_set
        for kind, link in links(content):
            all_extracted_count += selected
            resolved, count, failure = check(vault_index, withheld, source, kind, link)
            if preview_move:
                destination, candidates, problem = check(moved, hidden_after, after, kind, link)
                if _WITHHELD_SENTINEL in (failure, problem):
                    continue  # Neither side of a hidden link belongs in a diff.
                before_issues, after_issues = issues(count, failure), issues(candidates, problem)
                changed = bool(resolved and destination and resolved != destination)
                if changed or before_issues != after_issues:
                    affected += 1
                    if len(changes) < LINT_REPORT_LIMIT:
                        changes.append(dict(source=after, line=link["line"], column=link["column"], type=kind,
                                            new_issues=sorted(after_issues - before_issues),
                                            resolved_issues=sorted(before_issues - after_issues),
                                            target_changed=changed))
                continue
            if not failure and resolved and resolved != source:
                outgoing.add(source)
                incoming.add(resolved)
            if selected:
                if count > 1:
                    ambiguous_links.append(finding(source, link, candidate_count=count))
                if failure is _WITHHELD_SENTINEL:
                    withheld_count += 1
                elif failure:
                    broken_links.append(finding(source, link, raw=link["raw"][:MAX_RAW_LINK_CHARS], type=failure))

    if preview_move:
        return dict(status="ok", preview_move={"from": old, "to": new}, scanned_files_count=len(target_set),
                    total_links_count=all_extracted_count, affected_links_count=affected,
                    affected_links=changes, report_limit=LINT_REPORT_LIMIT)

    # Keep excluded notes in the graph, but omit their orphan/unlinked findings.
    from beyin_v3_index import applied_keys, exclusions, root_applied_keys, root_keys
    if state is not None:
        excluded_raw, report = exclusions(state, vault_root)
        excluded = applied_keys(excluded_raw, EXCLUDED_DIR_NAMES)
        root_excluded = root_applied_keys(root_keys(report), EXCLUDED_DIR_NAMES)
    else:
        excluded = root_excluded = ()

    def classified(path):
        parts = tuple(dir_key(part) for part in path.split('/')[:-1])
        if parts[:2] in (('knowledge', 'v3'), ('daily', 'v3')) or parts[-2:] == ('yakala', 'ajan'):
            return False
        if any(part in excluded for part in parts):
            return False
        return not (parts and parts[0] in root_excluded)

    # Backlinks from outside --folder count too.
    unreferenced = {path for path in target_set - incoming if classified(path)}
    orphans = sorted(unreferenced - outgoing)
    unlinked = sorted(unreferenced & outgoing)
    lists = {"broken_links": broken_links, "ambiguous_links": ambiguous_links,
             "orphans": orphans, "unlinked": unlinked}
    result = {
        "status": "ok" if not broken_links else "issues_found",
        "scanned_files_count": len(target_set),
        "total_links_count": all_extracted_count,
        "broken_links_count": len(broken_links),
        "ambiguous_links_count": len(ambiguous_links),
        "withheld_targets_count": withheld_count,
        "orphan_count": len(orphans),
        "unlinked_count": len(unlinked),
    }
    result.update({name: items[:LINT_REPORT_LIMIT] for name, items in lists.items()})
    # Count before pagination and keep the old report shape where no link is ambiguous.
    # Group full findings, not their first page: a noisy folder must not hide the
    # existence of findings elsewhere. Paths already passed the scan's privacy filter.
    folders = {}
    categories = [name for name in lists if name != 'ambiguous_links' or ambiguous_links]
    for category, items in lists.items():
        for item in items:
            source = item['source'] if isinstance(item, dict) else item
            folder_name = posixpath.dirname(source) or '.'
            row = folders.setdefault(folder_name, {'folder': folder_name, **dict.fromkeys(categories, 0)})
            row[category] += 1
    rows = sorted(folders.values(),
                  key=lambda row: (-sum(row[name] for name in categories), row['folder']))
    result['folder_counts'] = rows[:LINT_REPORT_LIMIT]
    if len(rows) > LINT_REPORT_LIMIT:
        remaining = rows[LINT_REPORT_LIMIT:]
        result['folder_counts_remaining'] = {
            'folders': len(remaining),
            **{name: sum(row[name] for row in remaining) for name in categories},
        }
    truncated = {name: len(items) - LINT_REPORT_LIMIT for name, items in lists.items()
                 if len(items) > LINT_REPORT_LIMIT}
    if truncated:
        result["truncated"] = truncated
        result["report_limit"] = LINT_REPORT_LIMIT
    return result


def _note_title(stem, metadata, body, content):
    title = metadata.get("title")
    if isinstance(title, str):
        title = title.strip()
        try:
            title.encode("utf-8")
        except UnicodeEncodeError:
            title = ""
    if "title" in metadata and (title is None or isinstance(title, (str, int, float))) and title != "":
        # Keep the legacy YAML label, using the same line boundaries as the parser.
        header = "\n".join(content[:len(content) - len(body)].splitlines()[1:]).lstrip()
        if not header.startswith("{"):
            for line in header.splitlines():
                if line.startswith("title:"):
                    raw = line.partition(":")[2].strip()
                    # A quoted label or a text block (`>-`) is a YAML string: the parser already read it.
                    if re.fullmatch(r'[|>][-+]?', raw):
                        title = title or ""
                    elif not (raw[:1] in ('"', "'") and isinstance(title, str)):
                        title = raw  # a final quote in a plain label is literal, as in Monitor 27"
                    break
    if isinstance(title, (int, float)) and not isinstance(title, bool):
        title = str(title)
    if isinstance(title, str) and _link_title(title, ""):
        return title
    for _line_idx, line in _lines_outside_code(body, blank_inline_code=False):
        match = H1_PATTERN.fullmatch(line)
        if match:
            heading = CLOSING_HASHES_PATTERN.sub("", match.group(1)).strip()
            if _link_title(heading, ""):
                return heading
    return stem


class MocConflict(ValueError):
    """The MOC file changed outside this command; nothing of the user's text was replaced."""


# A wikilink target cannot hold these: they end or split it, start a heading or block reference,
# or break the generated block itself.
_UNLINKABLE_PATH = re.compile(r"[\[\]|#^\x00-\x1f\x7f\x85\u2028\u2029]")


def _unlinkable_path(relative):
    return bool(_UNLINKABLE_PATH.search(relative)) or MOC_START_MARKER in relative or MOC_END_MARKER in relative


def _link_title(title, fallback):
    cleaned = " ".join(re.sub(r"[\[\]|]", " ", title).split())
    if MOC_START_MARKER in cleaned or MOC_END_MARKER in cleaned:
        return fallback
    if len(cleaned) > MAX_MOC_TITLE_CHARS:
        cleaned = cleaned[:MAX_MOC_TITLE_CHARS].rstrip() + "…"
    return cleaned or fallback


def _moc_reader(metadata, relative, scopes):
    """(scope, visibility rank) of the MOC exactly as retrieval will gate it."""
    from beyin_v3 import record_scope
    project = metadata.get("project")
    if project is not None and not isinstance(project, str):
        raise ValueError(f"{relative} has a non-text project field; it was left unchanged")
    # An unknown visibility lists only public notes; sync refuses to index such a file anyway.
    rank = VISIBILITY_RANK.get(metadata.get("visibility", "internal"), VISIBILITY_RANK["public"])
    return record_scope({"project": project, "source": relative}, scopes), rank


def _moc_skip_reason(metadata, relative, scopes, moc_scope, moc_rank):
    """Why a note's title must stay out of this MOC, or None when every MOC reader may read it."""
    from beyin_v3 import _rejected_inference, _untrusted, record_scope
    if _untrusted(metadata) or _rejected_inference(metadata):
        return "untrusted"  # the same records retrieval never delivers
    project = metadata.get("project")
    if project is not None and not isinstance(project, str):
        return "other_scope"
    # A nested folder can belong to another project; its titles never enter this MOC.
    if record_scope({"project": project, "source": relative}, scopes) != moc_scope:
        return "other_scope"
    if VISIBILITY_RANK.get(metadata.get("visibility", "internal"), len(VISIBILITY_RANK)) > moc_rank:
        return "narrower_visibility"
    return None


def _moc_name(moc_filename):
    from beyin_v3_companion import NAMES as COMPANION_NAMES
    name = moc_filename if isinstance(moc_filename, str) else ""
    if (not name or name != name.strip() or "/" in name or "\\" in name or name.startswith(".")
            or not name.casefold().endswith(".md")):
        raise ValueError("MOC file must be a plain .md file name inside the target folder")
    # Agents load these as instructions or project rules; a MOC must never become one.
    reserved = EXCLUDED_FILE_NAMES | {item.casefold() for item in COMPANION_NAMES} | {"rules.md"}
    if name.casefold() in reserved or name.casefold().startswith("setup-"):
        raise ValueError(f"MOC file name {name} is reserved for instruction, companion or rule files")
    return name


def _display_name(text):
    """'iş-planı' -> 'İş planı': only the first letter is raised, with Turkish i rules."""
    text = text.replace("-", " ")
    letter = text[:1]
    first = {"i": "İ", "ı": "I"}.get(letter, letter.upper())
    return (first if len(first) == 1 else letter) + text[1:]


def _snapshot(path):
    """Keep the original bytes in the identity, so comparing snapshots needs no digest."""
    try:
        before = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("MOC output must be a regular file")
    with open(path, "rb") as handle:
        data = handle.read()
    return data, (data, before.st_mtime_ns, before.st_size, before.st_ino)


def _read_held(fd):
    after = os.fstat(fd)
    with open(fd, "rb", closefd=False) as handle:
        handle.seek(0)
        return handle.read(), after.st_mtime_ns, after.st_size


def _replace_if_unchanged(path, data, expected):
    """Replace path with data only while it still matches the snapshot the new text came from. Obsidian does
    not take Beyin's lock, so the bytes, mtime, size and inode are checked again right before the rename."""
    held = None

    def last_look(_):
        nonlocal held
        if os.name != "nt" and held is None:  # Windows cannot rename over a file this process holds open.
            try:
                held = os.open(path, os.O_RDONLY)
            except FileNotFoundError:
                raise MocConflict("MOC changed during update; nothing was replaced, rerun moc") from None
        current = _snapshot(path)
        if current is None or current[1] != expected or (held is not None and os.fstat(held).st_ino != expected[3]):
            raise MocConflict("MOC changed during update; nothing was replaced, rerun moc")

    try:
        write_file(path, data, before_replace=last_look)
        if held is not None:
            state = _read_held(held)
            if state != expected[:3]:
                # An editor that truncates before it writes can be caught mid-save: wait until
                # the held file stops changing, so an empty or partial read is not restored.
                for _ in range(MOC_SETTLE_READS):
                    time.sleep(MOC_SETTLE_SECONDS)
                    again = _read_held(held)
                    if again == state:
                        break
                    state = again
                restored = _snapshot(path)
                if restored is not None and restored[0] == data:
                    write_file(path, state[0])
                    raise MocConflict("MOC changed while it was being replaced; the edit was restored, rerun moc")
                raise MocConflict("MOC changed while it was being replaced; the newest file was kept, rerun moc")
    finally:
        if held is not None:
            os.close(held)


def _moc_region(text, body):
    """Find exactly one marker pair outside code and front matter."""
    from beyin_v3_passage import visible_lines
    starts, ends = [], []
    offsets = [len(text) - len(body) + at for at in (0, *(match.end() for match in LINE_END_PATTERN.finditer(body)))]
    lines = LINE_END_PATTERN.split(body)
    for offset, line, shown in zip(offsets, lines, visible_lines(lines)):
        if shown is None:
            continue
        line = _blank_inline_code(line)  # the markers are comments, so `shown` holds them blanked
        for marker, found in ((MOC_START_MARKER, starts), (MOC_END_MARKER, ends)):
            found += [offset + match.start() for match in re.finditer(re.escape(marker), line)]
    if len(starts) != 1 or len(ends) != 1 or ends[0] < starts[0]:
        return None
    return starts[0], ends[0] + len(MOC_END_MARKER)


def is_moc(relative, body):
    """A map `moc` keeps up to date: it lists the notes of its folder and is no task itself."""
    return (relative.replace("\\", "/").casefold().rpartition("/")[2] == "moc.md"
            or (MOC_START_MARKER in body and _moc_region(body, body) is not None))


def generate_moc(vault_root, target_folder="knowledge", moc_filename="MOC.md"):
    from beyin_v3_notes import vault_locked
    with vault_locked(Path(vault_root).resolve()):
        return _generate_moc(vault_root, target_folder, moc_filename)


def _generate_moc(vault_root, target_folder, moc_filename):
    """Replace only the generated block. Preserve bytes outside it, including the BOM and line endings."""
    vault_root = Path(vault_root).resolve()
    folder_path = (vault_root / target_folder).resolve()
    if not folder_path.is_relative_to(vault_root):
        raise ValueError("MOC folder must remain inside the vault")
    if not folder_path.is_dir():
        raise ValueError(f"target folder not found in vault: {target_folder}")
    folder_rel = folder_path.relative_to(vault_root)
    if _withheld_path((folder_rel / "MOC.md").as_posix()) or any(
            part.startswith(".") or part.casefold() in EXCLUDED_DIR_NAMES for part in folder_rel.parts):
        raise ValueError("MOC folder must be a regular note folder, not a private or archive folder")

    moc_path = folder_path / _moc_name(moc_filename)
    # realpath, not resolve(): a looping link raises RuntimeError there on Python 3.11/3.12.
    moc_real = os.path.realpath(moc_path)
    if not Path(moc_real).is_relative_to(vault_root):
        raise ValueError("MOC output must remain inside the vault")
    moc_rel = moc_path.relative_to(vault_root).as_posix()

    # The MOC's own scope and visibility, the marker check and the final replace use one snapshot.
    from beyin_v3 import read_project_scopes
    from beyin_v3_sync import parse
    scopes = read_project_scopes(vault_root) or {"folders": [], "shared_unscoped": False}
    snapshot = _snapshot(moc_path)
    moc_metadata = {}
    if snapshot is not None:
        original, identity = snapshot
        bom = codecs.BOM_UTF8 if original.startswith(codecs.BOM_UTF8) else b""
        try:
            existing_text = original[len(bom):].decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{moc_rel} is not UTF-8 text; it was left unchanged") from None
        try:
            moc_metadata, moc_body = parse(existing_text)
        except ValueError:
            raise ValueError(f"{moc_rel} frontmatter could not be read; it was left unchanged") from None
        region = _moc_region(existing_text, moc_body)
        if region is None:
            raise ValueError(f"{moc_rel} has no single {MOC_START_MARKER} ... {MOC_END_MARKER} pair; "
                             "only that generated block is ever rewritten. Add the pair where the index "
                             "should go, or choose another --file")
    moc_scope, moc_rank = _moc_reader(moc_metadata, moc_rel, scopes)
    # Apply the advisor's policy to both the MOC and its titles before writing anything.
    from types import SimpleNamespace
    from beyin_v3_jev import advisor_gate
    gate = advisor_gate(SimpleNamespace(vault_root=vault_root))

    def remote(metadata, source):  # only sync may fill homepage_dependencies, never front matter
        return gate(dict(metadata, source=source, homepage_dependencies=[]))
    moc_remote = remote(moc_metadata, moc_rel)

    withheld_paths = build_vault_index(vault_root)["withheld_by_rel"]

    notes_by_category = defaultdict(list)
    skipped = {"other_scope": 0, "narrower_visibility": 0, "untrusted": 0, "local_only": 0, "unlinkable": 0}
    for f_path in _files(folder_path):
        if not f_path.name.lower().endswith(".md"):
            continue
        if os.path.realpath(f_path) == moc_real:
            continue
        note = _note_metadata(vault_root, f_path, include_content=True)
        if note is None:
            continue
        metadata, body, content = note

        rel_to_vault = f_path.relative_to(vault_root).as_posix()
        # Lint leaves these file names unread; a map lists such a note like any other.
        if _norm_key(rel_to_vault) in withheld_paths and f_path.name.casefold() not in EXCLUDED_FILE_NAMES:
            continue
        reason = _moc_skip_reason(metadata, rel_to_vault, scopes, moc_scope, moc_rank)
        if not reason and moc_remote and not remote(metadata, rel_to_vault):
            reason = "local_only"
        if not reason and _unlinkable_path(rel_to_vault):
            reason = "unlinkable"
        if reason:
            skipped[reason] += 1
            continue
        title = _link_title(_note_title(f_path.stem, metadata, body, content), f_path.stem)
        folder = f_path.relative_to(folder_path).parent.as_posix()
        category = "Genel" if folder == "." else _display_name(folder)
        notes_by_category[category].append((title, rel_to_vault))

    generated_lines = [MOC_START_MARKER]
    if not notes_by_category:
        generated_lines.append("_Bu klasörde henüz indekslenecek not bulunmuyor._")
    for category in sorted(notes_by_category, key=lambda name: (turkish_order(name), name)):
        generated_lines.append(f"### {category}")
        for title, rel_path in sorted(notes_by_category[category], key=lambda note: (turkish_order(note[0]), note[1])):
            generated_lines.append(f"- [[{rel_path}|{title}]]")
        generated_lines.append("")
    generated_lines.append(MOC_END_MARKER)
    generated_block = "\n".join(generated_lines)

    if snapshot is not None:
        newline = "\r\n" if "\r\n" in existing_text else "\n"
        new_text = (existing_text[:region[0]] + generated_block.replace("\n", newline)
                    + existing_text[region[1]:])
        if new_text == existing_text:
            action_status = "unchanged"
        else:
            _replace_if_unchanged(moc_path, bom + new_text.encode("utf-8"), identity)
            action_status = "updated"
    else:
        folder_display = _display_name(target_folder)
        new_text = f"""# {folder_display} — Map of Content (MOC)

Bu not, `{target_folder}` altındaki notların navigasyon ve içerik haritasıdır.

## Belgeler ve Notlar

{generated_block}
"""
        from beyin_v3_note_metadata import create_note
        try:
            # Exclusive create: a file an editor created after the absence check is never replaced.
            create_note(moc_path, new_text)
        except FileExistsError:
            raise MocConflict("MOC file appeared during update; nothing was replaced, rerun moc") from None
        action_status = "created"

    return {
        "status": action_status,
        "action": "moc",
        "file": moc_rel,
        "indexed_notes_count": sum(map(len, notes_by_category.values())),
        "categories_count": len(notes_by_category),
        "moc_scope": moc_scope,
        "skipped": skipped,
    }


def manage(vault_root, action, folder=None, moc_file="MOC.md", *, state=None, preview_move=None):
    if action == "lint":
        return lint_vault(vault_root, folder=folder, state=state, preview_move=preview_move)
    if action == "moc":
        return generate_moc(vault_root, target_folder=folder or "knowledge", moc_filename=moc_file)
    raise ValueError(f"unknown lint/moc action: {action}")
