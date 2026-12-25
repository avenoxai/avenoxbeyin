"""Obsidian-Native Knowledge Organization & Lint (RFC #368 P0-E).

ReDoS-safe wikilink parser, vault link linting (broken links, orphans),
backlink graph analysis, and human-friendly MOC (Maps of Content) generation.
Pure stdlib, zero external dependencies.
"""
from collections import defaultdict
import codecs
import hashlib
import os
import posixpath
from pathlib import Path
import re
import stat
import time
import unicodedata
import urllib.parse

from beyin_v3_index import dir_key, turkish_order
from beyin_v3_source_paths import EXCLUDED_FILES as EXCLUDED_FILE_NAMES
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, *, before_replace=None, **_):
        from beyin_v3_update import atomic
        if before_replace is not None:
            before_replace(path)
        atomic(path, data)

# ReDoS-safe wikilink pattern: bounded character class prevents catastrophic backtracking.
# Matches [[target]], [[target|display]], [[target#heading]], [[target#heading|display]], and embeds ![[...]]
WIKILINK_PATTERN = re.compile(r"!?\[\[([^\[\]\r\n]{1,500})\]\]")

EXCLUDED_DIR_NAMES = {
    ".git", ".claude", ".agents", ".gemini", ".codex", ".kiro", ".omp", ".opencode",
    ".obsidian", ".trash", "node_modules", "__pycache__", "receipts",
}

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
# The official template numbers and decorates its folders: "📦 900-Archive" is the archive.
_LEADING_NON_LETTERS = re.compile(r"^[\W\d_]+")

# A MOC lists a note only when every reader of the MOC may also read that note.
VISIBILITY_RANK = {"public": 0, "internal": 1, "private": 2}
MAX_MOC_TITLE_CHARS = 120
# After a save is seen in the replace window, re-read the held file until it is stable.
MOC_SETTLE_READS = 10
MOC_SETTLE_SECONDS = 0.02
# Lint returns every count in full and at most this many entries per list.
LINT_REPORT_LIMIT = 100
MAX_RAW_LINK_CHARS = 200
_UNPARSEABLE_FRONTMATTER = object()
_WITHHELD_SENTINEL = object()
# A larger note is indexed as present but never read into lint or the MOC.
NOTE_READ_MAX_BYTES = 32 * 1024 * 1024


def _norm_key(text):
    """Normalize string for cross-platform case-insensitive comparison."""
    if not isinstance(text, str):
        return ""
    return unicodedata.normalize("NFC", text.replace("\\", "/")).strip().casefold()


def _inline_code_candidates(line):
    """Yield each valid backtick opener and its next same-length closer, including overlaps."""
    runs = [match.span() for match in BACKTICK_RUN_PATTERN.finditer(line)]
    closer, openers, later = [None] * len(runs), [0] * len(runs), {}
    for index in range(len(runs) - 1, -1, -1):
        start, stop = runs[index]
        before = start
        while before and line[before - 1] == "\\":
            before -= 1
        # Outside code an odd backslash escapes the first opening tick. Inside, all ticks close literally.
        opener = start + (start - before) % 2
        openers[index] = opener
        closer[index] = later.get(stop - opener)
        later[stop - start] = index
    for opener, end in zip(openers, closer):
        if end is not None:
            yield opener, runs[end][1]


def _blank_inline_code(line):
    """Blank code spans in opening order, leaving unmatched runs as text."""
    parts, kept = [], 0
    for start, stop in _inline_code_candidates(line):
        if start >= kept:
            parts += [line[kept:start], " " * (stop - start)]
            kept = stop
    return "".join(parts) + line[kept:]


def _lines_outside_code(text, *, blank_inline_code=True):
    """Yield (line number, line) pairs outside fences, blanking comments and, by default, inline code.

    Lines end where an editor ends them, so a pasted U+2028 or form feed does not shift the numbers.
    """
    from beyin_v3_passage import visible_lines
    for line_idx, line in enumerate(visible_lines(LINE_END_PATTERN.split(text)), 1):
        if line is None:
            continue
        line = line.replace("\0", " ")
        if blank_inline_code:
            line = _blank_inline_code(line)
        yield line_idx, line


def _heading_rows(text):
    """(level, title without code and comments, title as written) of each ATX heading outside code and comments."""
    raw = LINE_END_PATTERN.split(text)
    for line_idx, line in _lines_outside_code(text, blank_inline_code=False):
        # Match the raw line: a masked `a` span must not pass for heading indentation.
        match = HEADING_PATTERN.fullmatch(line)
        if match:
            title = _blank_inline_code(re.sub(" +", " ", line[match.start(1):]))
            yield line.count("#", 0, match.start(1)), title, raw[line_idx - 1][match.start(1):]


def _loose_heading(title, blanked=False):
    """A heading as Obsidian compares it: a link cannot hold "Toplantı: bütçe" or "`config`", so it writes a
    space for each such mark, and "Toplantı bütçe" reaches the heading. In a `blanked` text the place of
    inline code stays visible: a link that leaves the code out does not open."""
    if blanked:
        title = re.sub(" {3,}", " \0 ", title)
    return " ".join(_norm_key(HEADING_MARKS_PATTERN.sub(" ", title)).split())


def _headings(text):
    headings = set()
    for _level, title, raw in _heading_rows(text):
        headings |= {_loose_heading(title, blanked=True), _loose_heading(raw)}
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
    """Obsidian block ids (`text ^id`, or `^id` on its own line), lower-cased as Obsidian compares them."""
    return {match[1].lower() for _, line in _lines_outside_code(text) for match in BLOCK_ID_PATTERN.finditer(line)}


def _heading_anchors(text):
    """Slug anchors for the ATX headings recognized by lint, in document order.

    Keep literal heading lookup separate: wikilinks must not silently acquire
    Markdown slug semantics. Duplicate slugs receive the usual numeric suffix.
    Keep inline code text for slugs and skip fenced code.
    """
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
        anchor, suffix = slug, next_suffix.get(slug, 0)
        if suffix:
            anchor = f'{slug}-{suffix}'
        while anchor in anchors:
            suffix += 1
            anchor = f'{slug}-{suffix}'
        next_suffix[slug] = suffix + 1
        anchors.add(anchor)
    # Add plain-i aliases after assigning suffixes to the Unicode slugs.
    return anchors | {anchor.replace('i\u0307', 'i') for anchor in anchors if 'i\u0307' in anchor}


def extract_wikilinks(text):
    """Extract all wikilinks from markdown text safely.

    Returns list of dicts: target, heading, display, is_embed, raw, line.
    """
    if not isinstance(text, str) or not text:
        return []

    results = []
    for line_idx, line in _lines_outside_code(text):
        for match in WIKILINK_PATTERN.finditer(line):
            raw_inside = match.group(1).strip()
            is_embed = match.group(0).startswith("!")

            # Split display text: [[target|display]]
            if "|" in raw_inside:
                target_part, display_part = raw_inside.split("|", 1)
                # A table row escapes the alias pipe as \| ([[note#heading\|alias]]), as Obsidian writes it.
                target_part = target_part.removesuffix("\\").strip()
                display_part = display_part.strip()
            else:
                target_part = raw_inside
                display_part = None

            # Split heading / block reference: [[target#heading]], [[target#heading^block]], [[target^block]]
            if "#" in target_part:
                file_target, heading_part = target_part.split("#", 1)
                file_target = file_target.strip()
                heading_part = heading_part.strip()
                if heading_part and not heading_part.startswith("^") and "^" in heading_part:
                    heading_part = heading_part.split("^", 1)[0].strip()
            elif "^" in target_part:
                file_target, block_part = target_part.split("^", 1)
                file_target = file_target.strip()
                block_id = block_part.strip()
                heading_part = f"^{block_id}" if block_id else None
            else:
                file_target = target_part
                heading_part = None

            results.append({
                "raw": match.group(0),
                "file_target": file_target,
                "heading": heading_part,
                "display": display_part,
                "is_embed": is_embed,
                "line": line_idx,
            })
    return results


# A destination is <angle bracketed> (group 3: may hold parentheses, a title may follow) or bare
# (group 4: one level of balanced parentheses), as CommonMark reads it: [a](Toplantı%20(eski).md).
MARKDOWN_LINK_PATTERN = re.compile(r"(!?)\s*\[([^\]\r\n]{1,500})\]\("
                                   r"(?:[ \t]{0,500}<([^<>\r\n]{1,500})>"
                                   # an optional "title", 'title' or (title) after <...> may hold parentheses
                                   r"(?:[ \t]{1,500}(?:\"[^\"\r\n]{0,500}\"|'[^'\r\n]{0,500}'|\([^()\r\n]{0,500}\)))?"
                                   r"[ \t]{0,500}"
                                   r"|((?:[^()\r\n]|\([^()\r\n]{0,500}\)){1,500}))\)")


def extract_markdown_links(text):
    """Extract all local markdown links from text safely.

    Returns list of dicts: file_target, heading, display, is_embed, raw, line.
    """
    if not isinstance(text, str) or not text:
        return []

    results = []
    for line_idx, line in _lines_outside_code(text):
        for match in MARKDOWN_LINK_PATTERN.finditer(line):
            is_embed = bool(match.group(1))
            display_part = match.group(2).strip()
            if match.group(3) is not None:
                # <...> may hold spaces and parentheses; a title may follow the closing >.
                raw_target = match.group(3).strip()
            else:
                raw_target = match.group(4).strip()
                # An unclosed <draft.md is not a destination in CommonMark (an unfinished edit).
                if raw_target.startswith("<"):
                    continue
                # Trim title attribute if present (e.g. target.md "title")
                parts = raw_target.split(None, 1)
                if len(parts) == 2 and (parts[1].startswith('"') or parts[1].startswith("'") or parts[1].startswith("(")):
                    raw_target = parts[0]

            if not raw_target:
                continue

            # Ignore pure anchor-only links (#section)
            if raw_target.startswith("#"):
                continue

            # Ignore external URLs (http://, https://, mailto:, ftp:, etc., i.e. ^[a-zA-Z][a-zA-Z0-9+.-]*: schemes)
            if raw_target.startswith("//") or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", raw_target):
                continue

            # Separate #heading fragment if present
            if "#" in raw_target:
                file_target, heading_part = raw_target.split("#", 1)
                file_target = file_target.strip()
                heading_part = urllib.parse.unquote(heading_part.strip())
            else:
                file_target = raw_target
                heading_part = None

            # Strip the URI query before unquoting so %3F remains part of the filename.
            file_target = file_target.partition("?")[0]
            if not file_target:
                continue

            # URL-unquote %20 etc. safely
            file_target = urllib.parse.unquote(file_target)

            results.append({
                "raw": match.group(0),
                "file_target": file_target,
                "heading": heading_part,
                "display": display_part,
                "is_embed": is_embed,
                "line": line_idx,
            })
    return results


def _archive_folder(name):
    from beyin_v3 import sensitive_fold
    # sensitive_fold keeps Turkish case rules: "ARŞİV" and NFD "Arşiv" both fold to "arsiv".
    return _LEADING_NON_LETTERS.sub("", sensitive_fold(name)) in ARCHIVE_DIR_NAMES


def _withheld_path(relative):
    """A path inside a sensitive or archive folder never enters the lint or MOC index."""
    from beyin_v3 import sensitive_source
    return sensitive_source(relative) or any(_archive_folder(part) for part in Path(relative).parts[:-1])


def _withheld_metadata(metadata):
    from beyin_v3 import RETIRED_STATUSES, _status_word
    return (metadata.get("visibility", "internal") not in ("public", "internal")
            or _status_word(metadata) in RETIRED_STATUSES)


class _NoteTooLarge(ValueError):
    pass


def _read_note_text(path):
    """Text of a regular, non-link note (as read_text would decode it); None for any other file.

    Only a regular file is a note, as for sync: a named pipe, device or socket with a .md name
    is skipped. The open never blocks and the open descriptor is checked again, so an entry
    swapped after the first check is not read either. Raises _NoteTooLarge past the cap.
    """
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode):
        return None
    if info.st_size > NOTE_READ_MAX_BYTES:
        raise _NoteTooLarge()
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    fd = os.open(path, flags)
    try:
        handle = os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise
    with handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            return None
        # read(n) allocates n bytes first, so ask for the note's size and not for the cap.
        data = handle.read(min(opened.st_size, NOTE_READ_MAX_BYTES) + 1)
        if len(data) > opened.st_size:  # a file growing after the check stays bounded
            data += handle.read(NOTE_READ_MAX_BYTES + 1 - len(data))
    if len(data) > NOTE_READ_MAX_BYTES:
        raise _NoteTooLarge()
    # The same text Path.read_text(encoding='utf-8-sig') returns: universal newlines.
    return data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')


def _note_metadata(vault_root, path, *, include_withheld=False, include_content=False):
    """Read note metadata or flag a withheld path or unparseable frontmatter for the index.

    With include_content, return the metadata, parsed body and source text from the same read.
    """
    from beyin_v3_sync import _has_conflict_markers, parse
    try:
        relative = path.relative_to(vault_root).as_posix()
        if path.is_symlink() or not path.resolve().is_relative_to(vault_root.resolve()):
            return None
        if _withheld_path(relative):
            return _WITHHELD_SENTINEL if include_withheld and path.is_file() else None
        try:
            text = _read_note_text(path)
        except _NoteTooLarge:
            # Present, so a link to it is not broken, but its body is never checked.
            return _WITHHELD_SENTINEL if include_withheld else None
        except FileNotFoundError:
            return None
        except (UnicodeDecodeError, OSError):
            # Not UTF-8, held by another program or a cloud file that is not on this computer:
            # the note exists, so it is not a broken target.
            return _UNPARSEABLE_FRONTMATTER if include_withheld else None
        if text is None:
            return None
        try:
            metadata, body = parse(text)
        except (ValueError, RecursionError):
            if include_withheld and path.is_file() and not _has_conflict_markers(text):
                return _UNPARSEABLE_FRONTMATTER
            return None
    except (OSError, ValueError, UnicodeError):
        return None
    if not include_withheld and _withheld_metadata(metadata):
        return None
    return (metadata, body, text) if include_content else metadata


def build_vault_index(vault_root):
    """Build fast lookup table of markdown files in the vault."""
    from beyin_v3_sync import _hash
    vault_root = Path(vault_root)
    if not vault_root.exists():
        return {"by_rel": {}, "by_basename": {}, "attachments": {}}

    files_by_rel = {}
    files_by_basename = defaultdict(list)
    attachments = defaultdict(list)
    withheld_attachments = defaultdict(list)
    records = []
    withheld_paths = []

    for root, dirs, files in os.walk(vault_root):
        # Prune excluded dirs
        dirs[:] = [
            d for d in dirs
            if not d.startswith(".")
            and d.casefold() not in EXCLUDED_DIR_NAMES
            and not (Path(root) / d).is_symlink()
        ]
        for f in files:
            if f.startswith("."):
                continue
            full_path = Path(root) / f
            if not f.lower().endswith(".md"):
                # Images, PDFs and other attachments: Obsidian finds them by name anywhere.
                try:
                    rel_path = full_path.relative_to(vault_root).as_posix()
                except ValueError:
                    continue
                if not full_path.is_symlink():
                    (withheld_attachments if _withheld_path(rel_path) else attachments)[_norm_key(f)].append(rel_path)
                continue
            try:
                rel_path = full_path.relative_to(vault_root).as_posix()
            except ValueError:
                continue
            if f.casefold() in EXCLUDED_FILE_NAMES:
                # Never read here, but a link to an existing AGENTS.md or Codex.md is not broken.
                if full_path.is_file() and not full_path.is_symlink():
                    withheld_paths.append(rel_path)
                continue

            metadata = _note_metadata(vault_root, full_path, include_withheld=True)
            if metadata is _UNPARSEABLE_FRONTMATTER or metadata is _WITHHELD_SENTINEL:
                withheld_paths.append(rel_path)
                continue
            if metadata is None:
                continue
            record = dict(metadata, source=rel_path)
            if not isinstance(record.get('id'), str) or not record['id']:
                record['id'] = 'md-' + _hash(rel_path)[:24]
            records.append(record)

    # A trusted replacement retires its target even when the replacement belongs to another
    # scope or is private (#201). Only the resulting eligibility is exposed to the reader.
    from beyin_v3 import resolve_supersedes
    candidates = [r for r in records if r.get("generated") is not True and r.get("kind") != "receipt"]
    retired = resolve_supersedes(candidates)[0]
    for record in records:
        rel_path = record['source']
        if _withheld_metadata(record) or record['id'] in retired:
            withheld_paths.append(rel_path)
        else:
            files_by_rel[_norm_key(rel_path)] = rel_path
            files_by_basename[_norm_key(Path(rel_path).stem)].append(rel_path)

    withheld_by_rel = {}
    withheld_by_basename = defaultdict(list)
    for rel_path in withheld_paths:
        withheld_by_rel[_norm_key(rel_path)] = rel_path
        withheld_by_basename[_norm_key(Path(rel_path).stem)].append(rel_path)

    return {
        "by_rel": files_by_rel,
        "by_basename": dict(files_by_basename),
        "attachments": dict(attachments),
        "receipts": _receipt_targets(vault_root),
        "withheld_by_rel": withheld_by_rel,
        "withheld_by_basename": dict(withheld_by_basename),
        "withheld_attachments": dict(withheld_attachments),
    }


def _receipt_targets(vault_root):
    """Receipt files a generated view may link to by their exact vault path.

    Receipts stay out of the scan (they are engine records, not notes to lint), but the
    daily and outcomes views link every entry as [[receipts/<sha256>.md]]: those links
    resolve when the file exists. Only names are listed; no receipt is read here.
    """
    receipts = Path(vault_root) / "receipts"
    if receipts.is_symlink() or not receipts.is_dir():
        return {}
    targets = {}
    try:
        entries = list(os.scandir(receipts))
    except OSError:
        return {}
    for entry in entries:
        name = entry.name
        if name.startswith(".") or not name.lower().endswith(".md"):
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
        except OSError:
            continue
        rel_path = "receipts/" + name
        targets[_norm_key(rel_path)] = rel_path
    return targets


def _attachment_exists(vault_index, target, source_file=None):
    """Resolve a non-note target from the index only; nothing outside the vault is probed."""
    norm = target.replace("\\", "/").strip().strip("/")
    candidates = vault_index.get("attachments", {}).get(_norm_key(posixpath.basename(norm)), [])
    if not candidates or "/" not in norm:
        return bool(candidates)
    keys = {_norm_key(path) for path in candidates}
    if norm.startswith(("./", "../")):
        parent = posixpath.dirname(source_file or "")
        return _norm_key(posixpath.normpath(posixpath.join(parent, norm))) in keys
    suffix = "/" + _norm_key(norm)
    return any(("/" + key).endswith(suffix) for key in keys)


def resolve_wikilink(vault_root, link_target, source_file=None, vault_index=None):
    """Resolve a wikilink target to a vault-relative path.

    Supports exact path, parent-relative path, and Obsidian-style basename lookup.
    Fallbacks retain their original choice and report the size of the candidate set.
    """
    if vault_index is None:
        vault_index = build_vault_index(vault_root)

    by_rel = vault_index.get("by_rel", {})
    by_basename = vault_index.get("by_basename", {})

    # 1. Internal link within same file: [[#Heading]]
    if not link_target:
        if source_file:
            return {"exists": True, "resolved_path": source_file, "is_internal": True}
        return {"exists": False, "resolved_path": None, "is_internal": True}

    norm_target = link_target.replace("\\", "/").strip().strip("/")
    target_has_ext = norm_target.lower().endswith(".md")
    target_with_ext = norm_target if target_has_ext else f"{norm_target}.md"
    # Only ".md" is a note extension: "Sürüm v1.2" is the note "Sürüm v1.2.md" and
    # "diagram.png" is never the note "diagram.md".
    target_stem = posixpath.basename(target_with_ext)[:-3]

    # 2. Check exact relative path from vault root
    k_ext = _norm_key(target_with_ext)
    if k_ext in by_rel:
        return {"exists": True, "resolved_path": by_rel[k_ext]}
    receipts = vault_index.get("receipts", {})
    if k_ext in receipts:
        return {"exists": True, "resolved_path": receipts[k_ext]}

    # 3. Check relative to source_file parent folder if source_file provided ("./x" from a root note too)
    if source_file:
        source_parent = Path(source_file).parent.as_posix()
        base = "" if source_parent in ("", ".") else source_parent + "/"
        candidate_rel = posixpath.normpath(base + target_with_ext)
        k_cand = _norm_key(candidate_rel)
        if k_cand in by_rel:
            return {"exists": True, "resolved_path": by_rel[k_cand]}

    if "/" in norm_target:
        # Obsidian resolves a partial path by its ending ("kavramlar/temel" ->
        # "knowledge/kavramlar/temel.md"), never by the file name alone, so a
        # missing "missing/note" stays broken. "./" and "../" stay relative only.
        if norm_target.startswith(("./", "../")):
            return {"exists": False, "resolved_path": None}
        suffix = "/" + _norm_key(target_with_ext)
        matches = sorted((path for path in by_basename.get(_norm_key(target_stem), [])
                          if ("/" + _norm_key(path)).endswith(suffix)),
                         key=lambda path: (path.count("/"), path))
        if matches:
            return {"exists": True, "resolved_path": matches[0], "candidate_count": len(matches)}
        return {"exists": False, "resolved_path": None}

    # 4. Check basename lookup (Obsidian standard shortest path)
    k_stem = _norm_key(target_stem)
    if k_stem in by_basename:
        candidates = by_basename[k_stem]
        if candidates:
            return {"exists": True, "resolved_path": candidates[0], "candidate_count": len(candidates)}

    return {"exists": False, "resolved_path": None}


def lint_vault(vault_root, folder=None, *, state=None):
    """Lint markdown notes in vault for broken wikilinks, orphans, and link graph health."""
    vault_root = Path(vault_root)
    if folder:
        # A mistyped folder must not read as a clean "0 files scanned" result.
        folder_path = (vault_root / folder.strip().strip("/")).resolve()
        if not folder_path.is_relative_to(vault_root.resolve()) or not folder_path.is_dir():
            raise ValueError(f"lint folder not found in vault: {folder}")
        folder = folder_path.relative_to(vault_root.resolve()).as_posix()
        folder = None if folder == "." else folder
    vault_index = build_vault_index(vault_root)
    all_files = list(vault_index["by_rel"].values())

    # If folder is specified, restrict scan target
    if folder:
        norm_folder = _norm_key(folder.strip().strip("/"))
        target_files = [f for f in all_files if _norm_key(f).startswith(norm_folder + "/") or _norm_key(f) == norm_folder]
    else:
        target_files = all_files
    target_set = set(target_files)

    broken_links = []
    ambiguous_links = []
    withheld_count = 0
    withheld_index = {"by_rel": vault_index.get("withheld_by_rel", {}),
                      "by_basename": vault_index.get("withheld_by_basename", {}),
                      "attachments": vault_index.get("withheld_attachments", {})}
    outgoing_links = defaultdict(set)
    incoming_links = defaultdict(set)
    all_extracted_count = 0
    # One read and one parse per target and run: [text, headings, anchors, block ids, heading paths],
    # or None when unreadable.
    # Re-parsing per link made many links to one large note cost links x target size.
    target_headings = {}

    def has_heading(resolved_path, heading, markdown):
        if resolved_path not in target_headings:
            try:
                text = (vault_root / resolved_path).read_text(encoding='utf-8-sig')
            except (OSError, UnicodeError):
                target_headings[resolved_path] = None
            else:
                blocks = _block_ids(text) if '^' in text else ()
                target_headings[resolved_path] = [text, _headings(text), None, blocks, None]
        entry = target_headings[resolved_path]
        if entry is None:
            return False
        if _norm_key(heading) in entry[1]:
            return True
        loose = _loose_heading(heading, blanked=True)
        if loose and not heading.startswith('^') and not heading.endswith('\\'):  # the odd pipe escape
            if loose in entry[1]:
                return True
            if '#' in heading:
                if entry[4] is None:
                    entry[4] = _heading_paths(entry[0])
                *above, last = [part for part in map(_loose_heading, heading.split('#')) if part]
                for titles in entry[4].get(last, ()):
                    rest = iter(titles)
                    if all(part in rest for part in above):
                        return True
        if heading.startswith('^'):
            return heading[1:].lower() in entry[3]
        if not markdown:
            return False
        if entry[2] is None:
            entry[2] = _heading_anchors(entry[0])
        return unicodedata.normalize('NFC', heading).lower() in entry[2]

    for rel_path in all_files:
        full_path = vault_root / rel_path
        try:
            content = full_path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError):
            # The index admitted this source. Losing it before link extraction
            # makes the report incomplete, not clean. Do not expose the path or
            # exception text (which can contain private note bytes).
            raise OSError('lint source read failed') from None

        wikilinks = extract_wikilinks(content)
        md_links = extract_markdown_links(content)
        if rel_path in target_set:
            all_extracted_count += len(wikilinks) + len(md_links)

        all_links = [(l, "wikilink") for l in wikilinks] + [(l, "markdown") for l in md_links]

        for link, link_type in all_links:
            file_target = link["file_target"]

            if link_type == "markdown":
                target = file_target.replace("\\", "/")
                relative = target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(rel_path), target)
                key = _norm_key(posixpath.normpath(relative))
                resolved = vault_index["by_rel"].get(key) or vault_index.get("receipts", {}).get(key)
                res = {"exists": resolved is not None, "resolved_path": resolved}
                if not resolved and key in withheld_index["by_rel"]:
                    withheld_count += int(rel_path in target_set)
                    continue
            else:
                res = resolve_wikilink(vault_root, file_target, source_file=rel_path, vault_index=vault_index)
                # Count only visible fallback matches. The withheld lookup below never supplies candidates.
                if rel_path in target_set and res.get("candidate_count", 0) > 1:
                    ambiguous_links.append({
                        "source": rel_path,
                        "line": link["line"],
                        "target": file_target[:MAX_RAW_LINK_CHARS],
                        "candidate_count": res["candidate_count"],
                    })
            # An attachment (image, PDF) unless a note itself has a dotted name ("Sürüm v1.2").
            if (not res["exists"] and Path(file_target).suffix
                    and not file_target.lower().endswith(".md")):
                def found(index):
                    if link_type == "markdown":
                        return any(_norm_key(path) == key for path in index["attachments"].get(posixpath.basename(key), ()))
                    return _attachment_exists(index, file_target, rel_path)
                exists = found(vault_index)
                if not exists and (found(withheld_index) or link_type == "wikilink" and
                                   resolve_wikilink(vault_root, file_target, rel_path, withheld_index)["exists"]):
                    withheld_count += int(rel_path in target_set)
                elif not exists:
                    broken_links.append({
                        "source": rel_path,
                        "line": link["line"],
                        "target": file_target[:MAX_RAW_LINK_CHARS],
                        "raw": link["raw"][:MAX_RAW_LINK_CHARS],
                        "type": "embed" if link["is_embed"] else link_type,
                    })
                continue

            public_target = res["exists"]
            # Receipt targets prove file existence only; their bodies are never lint input.
            if (res['exists'] and link['heading']
                    and _norm_key(res['resolved_path']) not in vault_index.get('receipts', {})
                    and not has_heading(res['resolved_path'], link['heading'], link_type == 'markdown')):
                res = {'exists': False, 'resolved_path': None}
            if res["exists"]:
                resolved = res["resolved_path"]
                outgoing_links[rel_path].add(resolved)
                incoming_links[resolved].add(rel_path)
            else:
                if link_type == "wikilink" and not public_target and resolve_wikilink(vault_root, file_target, rel_path, withheld_index)["exists"]:
                    withheld_count += int(rel_path in target_set)
                else:
                    broken_links.append({
                        "source": rel_path,
                        "line": link["line"],
                        "target": file_target[:MAX_RAW_LINK_CHARS],
                        "raw": link["raw"][:MAX_RAW_LINK_CHARS],
                        "type": link_type,
                    })

    broken_links = [link for link in broken_links if link["source"] in target_set]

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
        if parts[:2] in (('knowledge', 'v3'), ('daily', 'v3')):
            return False
        if any(part in excluded for part in parts):
            return False
        return not (parts and parts[0] in root_excluded)

    classification_files = [path for path in target_files if classified(path)]

    # Identify orphans (no incoming and no outgoing)
    orphans = []
    for f in classification_files:
        if len(outgoing_links[f]) == 0 and len(incoming_links[f]) == 0:
            orphans.append(f)

    # Identify unlinked notes (has outgoing but no incoming)
    unlinked = []
    for f in classification_files:
        if len(incoming_links[f]) == 0 and f not in orphans:
            unlinked.append(f)

    lists = {"broken_links": broken_links, "ambiguous_links": ambiguous_links,
             "orphans": sorted(orphans), "unlinked": sorted(unlinked)}
    result = {
        "status": "ok" if not broken_links else "issues_found",
        "scanned_files_count": len(target_files),
        "total_links_count": all_extracted_count,
        "broken_links_count": len(broken_links),
        "ambiguous_links_count": len(ambiguous_links),
        "withheld_targets_count": withheld_count,
        "orphan_count": len(orphans),
        "unlinked_count": len(unlinked),
    }
    result.update({name: items[:LINT_REPORT_LIMIT] for name, items in lists.items()})
    # Group full findings, not their first page: a noisy folder must not hide the
    # existence of findings elsewhere. Paths already passed the scan's privacy filter.
    folders = {}
    # Preserve the existing folder summary shape for reports without ambiguous links.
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
        # The counts above stay complete; lint a narrower --folder to list every entry.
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
            # A JSON escape can decode to a lone surrogate even in a UTF-8 source.
            title = ""
    if "title" in metadata and (title is None or isinstance(title, (str, int, float))) and title != "":
        # Keep the legacy YAML label, using the same line boundaries as the parser.
        header = "\n".join(content[:len(content) - len(body)].splitlines()[1:]).lstrip()
        if not header.startswith("{"):
            for line in header.splitlines():
                if line.startswith("title:"):
                    raw = line.partition(":")[2].strip()
                    # A quoted label is a YAML string: the parser already removed its quotes and escapes.
                    if not (raw[:1] in ('"', "'") and isinstance(title, str)):
                        title = raw.strip('"').strip("'")
                    break
    if isinstance(title, (int, float)) and not isinstance(title, bool):
        title = str(title)
    if isinstance(title, str) and _link_title(title, ""):
        return title
    for _line_idx, line in _lines_outside_code(body, blank_inline_code=False):
        # Only an ATX H1 with at most three spaces of indent: four make an indented code block.
        match = H1_PATTERN.fullmatch(line)
        if match:
            heading = CLOSING_HASHES_PATTERN.sub("", match.group(1)).strip()
            if _link_title(heading, ""):
                return heading
    return stem


class MocConflict(ValueError):
    """The MOC file changed outside this command; nothing of the user's text was replaced."""


# A wikilink cannot carry these in its target: brackets and "|" end or split it, "#" and
# "^" start a heading or block reference, and a line break or the MOC markers would break
# the generated block itself. Obsidian refuses such names for the same reason.
_UNLINKABLE_PATH = re.compile(r"[\[\]|#^\x00-\x1f\x7f\x85\u2028\u2029]")


def _unlinkable_path(relative):
    return bool(_UNLINKABLE_PATH.search(relative)) or MOC_START_MARKER in relative or MOC_END_MARKER in relative


def _link_title(title, fallback):
    # "]]", "[[" or "|" inside a title would end or split the generated wikilink.
    cleaned = " ".join(re.sub(r"[\[\]|]", " ", title).split())
    if MOC_START_MARKER in cleaned or MOC_END_MARKER in cleaned:
        return fallback
    if len(cleaned) > MAX_MOC_TITLE_CHARS:
        cleaned = cleaned[:MAX_MOC_TITLE_CHARS].rstrip() + "…"
    return cleaned or fallback


def _moc_reader(metadata, relative, scopes):
    """(scope, visibility rank) of the MOC exactly as retrieval will gate it.

    retrieval delivers a record to an explicit --project only inside its scope
    (beyin_v3.record_scope) and to an audience only by its visibility.
    """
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


def _plain_folder_parts(vault_root, folder_path):
    relative = folder_path.relative_to(vault_root)
    for part in relative.parts:
        if part.startswith(".") or part.casefold() in EXCLUDED_DIR_NAMES:
            raise ValueError("MOC folder must be a regular note folder")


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
    """'iş-planı' -> 'İş planı': only the first letter is raised, with Turkish i rules.

    str.title() turns 'KİŞİSEL' into 'Ki̇şi̇sel' and 'iş' into 'Iş'.
    """
    text = text.replace("-", " ")
    if not text:
        return text
    first = {"i": "İ", "ı": "I"}.get(text[0], text[0].upper())
    return (first if len(first) == 1 else text[0]) + text[1:]


def _snapshot(path):
    """(bytes, identity) of a regular file, None when absent. identity = hash, mtime, size, inode."""
    try:
        before = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("MOC output must be a regular file")
    with open(path, "rb") as handle:
        data = handle.read()
    return data, (hashlib.sha256(data).hexdigest(), before.st_mtime_ns, before.st_size, before.st_ino)


def _read_held(fd):
    """((mtime, size), bytes) of the file behind an open descriptor."""
    after = os.fstat(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    chunks = []
    while True:
        chunk = os.read(fd, 1 << 16)
        if not chunk:
            break
        chunks.append(chunk)
    return (after.st_mtime_ns, after.st_size), b"".join(chunks)


def _replace_if_unchanged(path, data, expected):
    """Replace path with data only while it still matches the snapshot the new text came from.

    Obsidian does not take Beyin's lock, so the bytes, mtime, size and inode are checked
    again right before the rename. On POSIX the old file stays open across the rename: an
    in-place save that lands in the remaining window is detected and its bytes put back.
    """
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
            if (*state[0], hashlib.sha256(state[1]).hexdigest()) != (expected[1], expected[2], expected[0]):
                # An editor that truncates before it writes can be caught mid-save: wait until
                # the held file stops changing, so an empty or partial read is not restored.
                for _ in range(MOC_SETTLE_READS):
                    time.sleep(MOC_SETTLE_SECONDS)
                    again = _read_held(held)
                    if again == state:
                        break
                    state = again
                user = state[1]
                restored = _snapshot(path)
                if restored is not None and restored[0] == data:
                    write_file(path, user)
                    raise MocConflict("MOC changed while it was being replaced; the edit was restored, rerun moc")
                raise MocConflict("MOC changed while it was being replaced; the newest file was kept, rerun moc")
    finally:
        if held is not None:
            os.close(held)


def _moc_region(text, body):
    """(start, end) of the only marker pair in a MOC, or None. A marker shown as an example, in code
    or in the front matter, is the user's text and marks nothing."""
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


def generate_moc(vault_root, target_folder="knowledge", moc_filename="MOC.md"):
    from types import SimpleNamespace
    from beyin_v3_notes import locked
    with locked(SimpleNamespace(root=Path(vault_root).resolve())):
        return _generate_moc(vault_root, target_folder, moc_filename)


def _generate_moc(vault_root, target_folder="knowledge", moc_filename="MOC.md"):
    """Generate or update an Obsidian Map of Content (MOC) note.

    Only a file this command created, or one carrying exactly one marker pair, is
    rewritten, and only between the markers; user text outside them is kept byte for byte.
    """
    vault_root = Path(vault_root).resolve()
    folder_path = (vault_root / target_folder).resolve()
    if not folder_path.is_relative_to(vault_root):
        raise ValueError("MOC folder must remain inside the vault")
    if not folder_path.is_dir():
        raise ValueError(f"target folder not found in vault: {target_folder}")
    _plain_folder_parts(vault_root, folder_path)

    moc_path = folder_path / _moc_name(moc_filename)
    # realpath, not resolve(): a looping link raises RuntimeError there on Python 3.11/3.12.
    moc_real = os.path.realpath(moc_path)
    if not Path(moc_real).is_relative_to(vault_root):
        raise ValueError("MOC output must remain inside the vault")
    moc_rel = moc_path.relative_to(vault_root).as_posix()

    # One snapshot: the MOC's own scope and visibility, the marker check and the final
    # replace all use exactly these bytes.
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
    # A title kept local never enters a MOC remote models may read. The advisor's own gate decides (front
    # matter, .beyin-remote.json, daily/). An unusable policy raises here, before anything is written.
    from types import SimpleNamespace
    from beyin_v3_jev import advisor_gate
    gate = advisor_gate(SimpleNamespace(vault_root=vault_root))

    def remote(metadata, source):  # only sync may fill homepage_dependencies, never front matter
        return gate(dict(metadata, source=source, homepage_dependencies=[]))
    moc_remote = remote(moc_metadata, moc_rel)

    withheld_paths = build_vault_index(vault_root)["withheld_by_rel"]

    # Collect notes in folder (excluding moc itself)
    notes_by_category = defaultdict(list)
    skipped = {"other_scope": 0, "narrower_visibility": 0, "untrusted": 0, "local_only": 0, "unlinkable": 0}
    for root, dirs, files in os.walk(folder_path):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.casefold() not in EXCLUDED_DIR_NAMES]
        for f in files:
            if not f.lower().endswith(".md") or f.startswith("."):
                continue
            f_path = Path(root) / f
            if f_path == moc_path or os.path.realpath(f_path) == moc_real:
                continue
            note = _note_metadata(vault_root, f_path, include_content=True)
            if note is None:
                continue
            metadata, body, content = note

            rel_to_vault = f_path.relative_to(vault_root).as_posix()
            # Lint leaves these file names unread; a map lists such a note like any other.
            if _norm_key(rel_to_vault) in withheld_paths and f.casefold() not in EXCLUDED_FILE_NAMES:
                continue
            reason = _moc_skip_reason(metadata, rel_to_vault, scopes, moc_scope, moc_rank)
            if reason is not None:
                skipped[reason] += 1
                continue
            if moc_remote and not remote(metadata, rel_to_vault):
                skipped["local_only"] += 1
                continue
            # The path is written raw into the link and its folders into category headings.
            if _unlinkable_path(rel_to_vault):
                skipped["unlinkable"] += 1
                continue
            rel_to_folder = f_path.relative_to(folder_path).as_posix()
            title = _link_title(_note_title(f_path.stem, metadata, body, content), f_path.stem)

            category = Path(rel_to_folder).parent.as_posix()
            if category == ".":
                category = "Genel"
            else:
                category = _display_name(category)

            notes_by_category[category].append({
                "rel_path": rel_to_vault,
                "title": title,
                "stem": f_path.stem,
            })

    # Sort categories and notes
    generated_lines = []
    generated_lines.append(f"{MOC_START_MARKER}")
    total_notes = 0

    if not notes_by_category:
        generated_lines.append("_Bu klasörde henüz indekslenecek not bulunmuyor._")
    else:
        for cat in sorted(notes_by_category, key=lambda name: (turkish_order(name), name)):
            cat_notes = sorted(notes_by_category[cat], key=lambda x: (turkish_order(x["title"]), x["rel_path"]))
            generated_lines.append(f"### {cat}")
            for n in cat_notes:
                generated_lines.append(f"- [[{n['rel_path']}|{n['title']}]]")
                total_notes += 1
            generated_lines.append("")

    generated_lines.append(f"{MOC_END_MARKER}")
    generated_block = "\n".join(generated_lines).strip()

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
        # Create fresh MOC file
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
        "indexed_notes_count": total_notes,
        "categories_count": len(notes_by_category),
        # Notes this MOC's readers may not read: another project's scope, a narrower
        # visibility than the MOC's own, untrusted ingested text, or a title kept from remote models.
        "moc_scope": moc_scope,
        "skipped": skipped,
    }


def manage(vault_root, action, folder=None, moc_file="MOC.md", *, state=None):
    """CLI dispatcher for beyin.py lint and moc commands."""
    vault_root = Path(vault_root)
    if action == "lint":
        return lint_vault(vault_root, folder=folder, state=state)
    elif action == "moc":
        target = folder or "knowledge"
        return generate_moc(vault_root, target_folder=target, moc_filename=moc_file)
    else:
        raise ValueError(f"unknown lint/moc action: {action}")
