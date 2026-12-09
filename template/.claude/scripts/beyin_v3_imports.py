"""Read-only review of an outside skill folder before skill-import (docs/v3/DIS-PARCALAR.md).

The source is untrusted. The review lists it without following symlinks, reads files in bounded
chunks, never imports, runs or loads anything from it, opens no connection and writes nothing:
not to the vault, the state folder or the source. The report carries structure only (escaped
relative paths, sizes, digests, kinds, finding codes, counts); no text of the package reaches it.
`importable` mirrors what beyin_v3_skills.import_skill accepts today; it is not advice.
"""
from pathlib import Path
import hashlib
import json
import os
import stat
import unicodedata

from beyin_v3_managed import SKILL_ROOTS

# Hard bounds: past them the scan stops with large_tree and the tree digest stays unknown.
MAX_ENTRIES = 2000
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_DEPTH = 24
LARGE_FILE = 1024 * 1024
MAX_PATH_CHARS = 200
HEAD_BYTES = 64 * 1024  # SKILL.md frontmatter and definition files are inspected no further
CHUNK = 64 * 1024
FINDINGS = ('symlink', 'missing_skill_md', 'invalid_name', 'name_taken', 'frontmatter', 'executable',
            'hook_definition', 'mcp_definition', 'agent_definition', 'vcs_directory', 'env_file',
            'large_file', 'large_tree', 'odd_path', 'unreadable')
REFUSED = frozenset(('symlink', 'missing_skill_md', 'invalid_name', 'name_taken', 'unreadable'))
SCRIPT_SUFFIXES = frozenset(('.sh', '.bash', '.zsh', '.fish', '.command', '.py', '.pyw', '.js', '.mjs', '.cjs',
                             '.ts', '.rb', '.pl', '.php', '.lua', '.ps1', '.psm1', '.bat', '.cmd', '.vbs', '.exe',
                             '.dll', '.so', '.dylib', '.jar', '.appimage'))
VCS_DIRECTORIES = frozenset(('.git', '.hg', '.svn', '.bzr', '.jj', '_darcs'))
COMPONENT_KINDS = {'hook_definition': 'hook', 'mcp_definition': 'mcp', 'agent_definition': 'agent'}


class _Cut(Exception):
    """A bound was reached; the scan stops here."""


def _escape(text):
    """(shown, odd): a name from the package as one bounded printable line, and whether it was odd."""
    shown = ''.join('\\u%04x' % ord(ch) if ch == '\\' or (unicodedata.category(ch)[0] in 'CZ' and ch != ' ')
                    else ch for ch in text)
    odd = shown != text or len(text) > MAX_PATH_CHARS
    return (shown[:MAX_PATH_CHARS] + '...' if len(shown) > MAX_PATH_CHARS else shown), odd


def _valid_name(name):
    # The test beyin_v3_skills.import_skill applies; tests/v3_imports_plan_test.py keeps them equal.
    return bool(name) and not name.startswith('.') and '/' not in name and '\\' not in name and name not in ('.', '..')


def _open(path):
    """A regular file opened for reading; a link swapped in after lstat is not followed."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    handle = open(os.open(path, flags), 'rb')
    if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
        handle.close()
        raise OSError('not a regular file')
    return handle


def _read(path, digests, budget):
    """Feed a file in chunks to digests; return (size, its first HEAD_BYTES). _Cut past budget."""
    with _open(path) as handle:
        size, head = 0, b''
        while chunk := handle.read(CHUNK):
            head += chunk[:HEAD_BYTES - len(head)]
            size += len(chunk)
            if size > budget:
                raise _Cut()
            for digest in digests:
                digest.update(chunk)
        return size, head


def _walk(source, unreadable):
    """Every entry under source, symlinks not followed; raises _Cut past MAX_ENTRIES or MAX_DEPTH."""
    found, stack = [], [(source, 0)]
    while stack:
        folder, depth = stack.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if len(found) >= MAX_ENTRIES:
                        raise _Cut()
                    found.append(Path(entry.path))
                    if entry.is_dir(follow_symlinks=False):
                        if depth + 1 > MAX_DEPTH:
                            raise _Cut()
                        stack.append((Path(entry.path), depth + 1))
        except OSError:
            unreadable.append(folder)
    return found


def _frontmatter_ok(head):
    lines = head.removeprefix(b'\xef\xbb\xbf').split(b'\n')
    if lines[0].rstrip(b'\r ') != b'---':
        return False
    for end, line in enumerate(lines[1:], 1):
        if line.rstrip(b'\r ') == b'---':
            try:
                block = b'\n'.join(lines[1:end]).decode('utf-8')
            except UnicodeDecodeError:
                return False
            keys = {key for key, _, value in (row.partition(':') for row in block.splitlines())
                    if value.strip() and key[:1].isalpha()}
            return {'name', 'description'} <= keys
    return False


def _definition(rel, head):
    """Which code-carrying or agent definition a file is, by place, name or top-level keys."""
    name, folders = rel.name.lower(), {part.lower() for part in rel.parts[:-1]}
    if name.endswith('.md'):
        return 'agent_definition' if 'agents' in folders else None
    if name in ('.mcp.json', 'mcp.json'):
        return 'mcp_definition'
    if name == 'hooks.json' or 'hooks' in folders:
        return 'hook_definition'
    keys = set()
    if name.endswith('.json'):
        try:
            data = json.loads(head.decode('utf-8-sig'))
        except (ValueError, RecursionError):
            data = None
        keys = set(data) if isinstance(data, dict) else set()
    elif name in ('plugin.yaml', 'plugin.yml'):
        keys = {row.partition(b':')[0].decode('ascii', 'replace') for row in head.splitlines() if row[:1].isalpha()}
    if 'mcpServers' in keys:
        return 'mcp_definition'
    return 'hook_definition' if keys & {'hooks', 'provides_hooks'} else None


def review(source, name=None, vault=None):
    """The plan of `skill-import --source <source> [--name <name>]` into vault. Reads only."""
    source = Path(source).expanduser().resolve()  # as import_skill: a linked source folder is followed
    name = name or source.name
    findings, files, components = [], [], []
    shown_name, odd = _escape(name)
    if odd:
        findings.append({'code': 'odd_path', 'path': shown_name})
    valid, taken = _valid_name(name), None
    if not valid:
        findings.append({'code': 'invalid_name', 'path': shown_name})
    elif vault is not None:
        taken, vault = False, Path(vault).resolve()
        for root in SKILL_ROOTS:
            try:
                (vault / root / 'skills' / name).lstat()  # import_skill's test: an entry, a link included
                taken = True
            except FileNotFoundError:
                pass
        if taken:
            findings.append({'code': 'name_taken', 'path': shown_name})
    layout, blocked, complete, total, digest = 'unknown', False, True, 0, hashlib.sha256()
    try:
        kind = (source / 'SKILL.md').lstat().st_mode if source.is_dir() else 0
    except OSError:
        kind = 0
    if stat.S_ISREG(kind):
        layout = 'single_skill'
        try:
            with _open(source / 'SKILL.md') as handle:
                if not _frontmatter_ok(handle.read(HEAD_BYTES)):
                    findings.append({'code': 'frontmatter', 'path': 'SKILL.md'})
        except OSError:
            pass  # reported as unreadable by the walk below
    elif not stat.S_ISLNK(kind):
        findings.append({'code': 'missing_skill_md', 'path': None})
    unreadable, entries = [], []
    if source.is_dir():
        try:
            entries = sorted(_walk(source, unreadable))  # Path order, exactly as beyin_v3_skills._tree
        except _Cut:
            complete = False
    for path in sorted(unreadable):
        findings.append({'code': 'unreadable', 'path': _escape(path.relative_to(source).as_posix())[0]})
    for path in entries if complete else ():
        rel = path.relative_to(source)
        shown, odd = _escape(rel.as_posix())
        if odd:
            findings.append({'code': 'odd_path', 'path': shown})
        try:
            info = path.lstat()
        except OSError:
            info = None
        if info and stat.S_ISLNK(info.st_mode):
            findings.append({'code': 'symlink', 'path': shown})
            continue
        if info and stat.S_ISDIR(info.st_mode):
            if rel.name in VCS_DIRECTORIES:
                findings.append({'code': 'vcs_directory', 'path': shown})
            continue
        own = hashlib.sha256()
        try:
            label = rel.as_posix().encode()  # import_skill refuses a name it cannot encode
        except UnicodeEncodeError:
            label, blocked = b'', True
        try:
            if not info or not stat.S_ISREG(info.st_mode):
                raise OSError('not a regular file')  # copytree fails on these, so the import does too
            if total + info.st_size > MAX_TOTAL_BYTES:
                raise _Cut()
            digest.update(label + b'\0')
            size, head = _read(path, (digest, own), MAX_TOTAL_BYTES - total)
        except _Cut:
            complete = False
            break
        except OSError:
            findings.append({'code': 'unreadable', 'path': shown})
            continue
        total += size
        executable = bool(info.st_mode & 0o111)
        files.append({'path': shown, 'size': size, 'sha256': own.hexdigest(), 'executable': executable})
        if executable or path.suffix.lower() in SCRIPT_SUFFIXES:
            findings.append({'code': 'executable', 'path': shown})
            components.append({'kind': 'script', 'path': shown, 'executes_code': True})
        if (definition := _definition(rel, head)):
            findings.append({'code': definition, 'path': shown})
            components.append({'kind': COMPONENT_KINDS[definition], 'path': shown,
                               'executes_code': definition != 'agent_definition'})
        lower = rel.name.lower()
        if lower in ('.env', '.envrc') or lower.startswith('.env.') or lower.endswith('.env'):
            findings.append({'code': 'env_file', 'path': shown})
        if size > LARGE_FILE:
            findings.append({'code': 'large_file', 'path': shown})
    if not complete:
        findings.append({'code': 'large_tree', 'path': None})
    codes = {finding['code'] for finding in findings}
    importable = False if codes & REFUSED or blocked else True if complete else None
    hashed = complete and source.is_dir() and not codes & {'symlink', 'unreadable'} and not blocked
    if layout == 'single_skill':
        components.insert(0, {'kind': 'skill', 'path': 'SKILL.md', 'executes_code': False})
    writes = [] if importable is False else [root + '/skills/' + shown_name + '/' for root in SKILL_ROOTS]
    return {'id': {'name': shown_name, 'taken': taken}, 'layout': layout,
            'tree_sha256': digest.hexdigest() if hashed else None, 'files': files, 'components': components,
            'writes': writes + ['.agents/.skill-backups/'] if writes else [],
            'part': {'id': 'external/' + shown_name, 'kind': 'external', 'paths': writes} if writes else None,
            'findings': findings, 'totals': {'files': len(files), 'bytes': total, 'complete': complete},
            'importable': importable}


COMPONENT_NAMES = {'skill': 'skill', 'script': 'betik', 'hook': 'kanca tanımı', 'mcp': 'MCP tanımı',
                   'agent': 'ajan tanımı'}


def format_human(result):
    layout = 'tek skill klasörü' if result['layout'] == 'single_skill' else 'tanınmayan'
    totals = result['totals']
    lines = ['Dış skill incelemesi: ' + result['id']['name'] + ' (hiçbir şey yazılmadı, içe aktarılmadı)',
             'Düzen: ' + layout + '; ' + str(totals['files']) + ' dosya, ' + str(totals['bytes']) + ' bayt' +
             ('' if totals['complete'] else '; tarama sınırda kesildi'),
             'Klasör özeti: ' + (result['tree_sha256'] or 'hesaplanamadı')]
    counts = {}
    for component in result['components']:
        counts[component['kind']] = counts.get(component['kind'], 0) + 1
    lines.append('Bileşenler: ' + (', '.join(COMPONENT_NAMES[kind] + ' ' + str(count) for kind, count in counts.items())
                                   or 'yok') + ' (betik, kanca ve MCP tanımı kod çalıştırır)')
    lines.append('Bulgular (' + str(len(result['findings'])) + ')' + (':' if result['findings'] else '.'))
    lines += ['  ' + item['code'] + (': ' + item['path'] if item['path'] else '') for item in result['findings']]
    verdict = {True: 'kabul eder', False: 'reddeder', None: 'bilinmiyor (tarama kesildi)'}[result['importable']]
    lines.append('Bugünkü skill-import bu klasörü ' + verdict + '. Bu bir öneri değildir.')
    if result['writes']:
        lines.append('İçe aktarılırsa yazılacak yollar: ' + ', '.join(result['writes']))
    lines.append('Bulgu çıkmaması paketin zararsız olduğu anlamına gelmez; karar senindir.')
    return '\n'.join(lines)
