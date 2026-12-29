"""Doctor checks local links outside code examples in instructions and skills."""
import os
from pathlib import Path
import re
import stat
import unicodedata
from urllib.parse import unquote

# A masked comment can occur within a Markdown label, but must not splice a link or target.
# No class runs over the next candidate's opener ('[' in a label, '<' in <...>): a line of them stays linear.
WIKI = re.compile(r'!?\[\[([^\[\]\n\x00]+)\]\]')
LINK = re.compile(r'!?\[[^\[\]\n]*\]\([ \t]*(<[^<>\n\x00]+>|(?:[^()\s\x00]|\([^()\s\x00]*\))+)'
                  r'(?:\s+(?:"[^"\n]*"|\'[^\'\n]*\'))?[ \t]*\)')
SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')
DRIVE = re.compile(r'^(?:[A-Za-z]:[\\/]|\\\\)')  # a drive or a UNC share, not a one-letter URI
PLACEHOLDER = set('<>{}*$')
LIMIT = 20
TARGET_LIMIT = 200  # a runaway match never floods the doctor output


def _is_type(path, kind):
    """Keep missing optional paths normal, but do not hide an inspection failure."""
    try:
        return kind(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False


def _walk(root, *, skip_hidden=False):
    """Like walk without suppressed scan/type errors; never descend directory symlinks."""
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                directory = entry.is_dir()
                if directory and skip_hidden and entry.name.startswith('.'):
                    continue
                path = Path(entry.path)
                yield path
                if directory and not entry.is_symlink():
                    pending.append(path)


def instruction_files(vault):
    import beyin_v3_companion
    files = [vault / 'AGENTS.md', vault / 'CLAUDE.md']
    folder = beyin_v3_companion.directory(vault, strict=True)
    if folder is not None:
        files.append(folder / 'Kurallar.md')
    for root in ('.agents/skills', '.claude/skills', '.kiro/skills'):
        if _is_type(vault / root, stat.S_ISDIR):
            files += sorted(path for path in _walk(vault / root) if path.match('*.md'))
    unique = {}
    for path in files:
        if not _is_type(path, stat.S_ISREG):
            continue
        # Report identical client mirrors once, under .agents.
        parts = path.relative_to(vault).parts
        if parts[:2] in (('.claude', 'skills'), ('.kiro', 'skills')):
            twin = vault.joinpath('.agents', *parts[1:])
            if _is_type(twin, stat.S_ISREG) and twin.read_bytes() == path.read_bytes():
                continue
        unique.setdefault(os.path.realpath(path), path)  # CLAUDE.md -> AGENTS.md is read once
    return list(unique.values())


def _key(text):
    """Obsidian ignores case; macOS may store names in NFD."""
    return unicodedata.normalize('NFC', text).casefold()


def _note_index(vault):
    """Index all suffixes for Obsidian's case-insensitive partial links."""
    keys, root = set(), len(vault.parts)
    for path in _walk(vault, skip_hidden=True):
        full = path.parts[root:]
        for start in range(len(full)):
            tail = _key('/'.join(full[start:]))
            keys.add(tail)
            if tail.endswith('.md'):
                keys.add(tail[:-3])
    return keys


def _blank_code(text):
    from beyin_v3_lint import _blank_inline_code
    from beyin_v3_passage import visible_lines
    return '\n'.join('' if line is None else _blank_inline_code(line) for line in visible_lines(text.split('\n')))


def _inside(vault, path):
    try:
        return path.resolve().is_relative_to(vault)
    except (ValueError, OSError):
        return False


def _exists(path):
    """Python 3.11 and Windows raise for over-long or invalid names instead of answering False."""
    try:
        return path.exists() or (path.suffix.lower() != '.md' and path.with_name(path.name + '.md').exists())
    except (OSError, ValueError):
        return False


def _exists_folded(vault, local):
    """Match a vault-root link component by component with case and Turkish dotted-İ folding."""
    from beyin_v3 import _scope_key
    try:
        parts = Path(os.path.normpath(local)).relative_to(vault).parts
    except ValueError:
        return False
    if not parts:
        return False
    fold = lambda value: _scope_key(value).replace('i\u0307', 'i')
    parents = [vault]
    for index, part in enumerate(parts):
        wanted = {fold(part)}
        if index == len(parts) - 1 and not part.lower().endswith('.md'):
            wanted.add(fold(part + '.md'))
        next_parents = []
        for current in parents:
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        if fold(entry.name) in wanted:
                            entry_path = Path(entry.path)
                            if not _inside(vault, entry_path):
                                continue
                            if index == len(parts) - 1:
                                if entry_path.exists():
                                    return True
                            elif entry.is_dir():
                                next_parents.append(entry_path)
            except OSError:
                continue
        if not next_parents:
            return False
        parents = next_parents
    return False


def _dead(vault, source, target, index):
    """Report only missing targets with at least one in-vault interpretation."""
    if not target or PLACEHOLDER.intersection(target):
        return False
    windows = target.startswith('\\') or DRIVE.match(target)
    if windows or target.startswith('/'):
        # Never probe a UNC share or interpret a Windows path as a POSIX filename.
        if windows and (os.name != 'nt' or target.startswith('\\\\')):
            return False
        written = Path(target)
        inside = _inside(vault, written)
        if _exists(written):
            return False
        # A leading slash can also mean the vault root in Obsidian.
        if target.startswith('/'):
            local = vault / target.lstrip('/')
            if _inside(vault, local):
                return not (_exists(local) or _exists_folded(vault, local))
        return inside

    bases = [source.parent, vault]
    for folder in source.parents:
        if (folder / 'SKILL.md').is_file():
            bases.append(folder)
            break
        if folder == vault:
            break
    inside = False
    for base in dict.fromkeys(bases):
        path = base / target
        if _inside(vault, path):
            inside = True
            relative = os.path.relpath(os.path.normpath(path), vault)
            if _exists(path) or _key(Path(relative).as_posix()) in index:
                return False
    return inside


def check(vault):
    from beyin_v3_sync import header_hides
    vault = Path(vault).resolve()
    files = instruction_files(vault)
    dead, index = [], None
    for source in files:
        text = source.read_text(encoding='utf-8-sig')
        if header_hides(text):  # doctor never names a private note, nor what it links to
            continue
        for number, line in enumerate(_blank_code(text).split('\n'), 1):
            wikis, links = WIKI.findall(line), LINK.findall(line)
            if (wikis or links) and index is None:
                index = _note_index(vault)
            targets = [name.split('|', 1)[0].rstrip('\\').split('#', 1)[0].split('^', 1)[0].strip()
                       for name in wikis]
            for link in links:
                name = unquote(link.strip('<>').split('#', 1)[0].split('?', 1)[0]).strip()
                if not name.startswith('//') and (not SCHEME.match(name) or DRIVE.match(name)):
                    targets.append(name)
            for target in targets:
                if _dead(vault, source, target, index):
                    dead.append({'file': source.relative_to(vault).as_posix(), 'line': number,
                                 'target': target[:TARGET_LIMIT]})
    return {'checked_files': len(files), 'dead_count': len(dead), 'dead': dead[:LIMIT],
            'truncated': len(dead) > LIMIT}
