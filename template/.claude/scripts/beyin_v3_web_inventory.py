"""Read-only inventory for the optional web view. Only project known metadata fields."""
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata

from beyin_v3_bridge import _global_json_stamp
from beyin_v3_recap import _is_link_or_reparse
import beyin_v3_companion as companion
import beyin_v3_scheduled as scheduled

LAYERS = {
    'Core.md': 'Kimlik ve çalışma biçimi · oturum açılışında',
    'Soul.md': 'Kimlik ve çalışma biçimi · oturum açılışında',
    'Kurallar.md': 'Çalışma kuralları · oturum açılışında',
    'Last-Session.md': 'Son oturum kartları · oturum açılışında',
    'Threads.md': 'Açık işler · oturum açılışında',
    'Journal.md': 'Öğrenimler · oturum açılış bütçesine göre',
}

# Header fields of the client's own format: free text, hints and nested settings. Claude Code accepts spellings
# that the strict note parser refuses (`description: >`), and none of these fields says who may see the file.
CLIENT_FIELD = re.compile(r'(?:description|when_to_use|argument-hint|compatibility|allowed-tools|tools|paths|globs|'
                          r'hooks|mcpServers):')
_GATE_NAMES = (r'visibility|trust|trusted|untrusted|remote[_-]?allowed|private|gizli|gizlilik|'
               r'[öo]zel|g[öo]r[üu]n[üu]rl[üu]k|status|durum|kind|tags?|etiket(?:ler)?')
NESTED_GATE = re.compile(r'[\s-]*["\']?(?:' + _GATE_NAMES + r')["\']?\s*:', re.IGNORECASE)
INLINE_GATE = re.compile(r'(?:^|[\s,{\[\-])["\']?(?:' + _GATE_NAMES + r')["\']?\s*:', re.IGNORECASE)
INCOMPLETE = 'Okunamayan klasör var, liste eksik'


def safe_entry(root, path, directory=False):
    """Reject links and Windows reparse points at every component below the selected root."""
    try:
        current = root
        for name in ('', *path.relative_to(root).parts):
            current = current / name
            info = current.lstat()
            if _is_link_or_reparse(info):
                return False
        return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink < 2
    except (ValueError, OSError):
        return False


def bounded_read(root, path, limit):
    """Check the selected name, opened file, and final name before accepting the bytes."""
    if not safe_entry(root, path):
        return None
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    try:
        initial = path.lstat()
        if initial.st_nlink > 1 or not stat.S_ISREG(initial.st_mode) or initial.st_size > limit:
            return None
        stamp = _global_json_stamp(initial)
        with os.fdopen(os.open(path, flags), 'rb') as stream:
            if _global_json_stamp(os.fstat(stream.fileno())) != stamp:
                return None
            data = stream.read(limit + 1)
            if len(data) != initial.st_size or _global_json_stamp(os.fstat(stream.fileno())) != stamp:
                return None
            if safe_entry(root, path) and _global_json_stamp(path.lstat()) == stamp:
                return data
    except OSError:
        pass
    return None


def configuration(root, path):
    try:
        content = bounded_read(root, path, 1024 * 1024)
        data = json.loads(content) if content else {}
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def client_root():
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    return Path(configured).expanduser().absolute() if configured else (Path.home() / '.claude').absolute()


def folder_entries(folder, unreadable):
    """One unreadable folder does not empty the whole view; the caller says that something is missing."""
    try:
        return sorted(folder.iterdir())
    except OSError:
        unreadable.append(folder)
        return []


def nested_entries(root, folder, unreadable):
    """Claude Code also reads subfolders (`commands/git/commit.md`)."""
    for item in folder_entries(folder, unreadable):
        if not safe_entry(root, item, directory=True):
            yield item
            continue
        if item.name.startswith('.') or item.name == 'node_modules':
            continue  # a cloned collection's .git, .github and packages are no commands or agents
        yield from nested_entries(root, item, unreadable)


def markdown_paths(vault, state):
    client = client_root()
    comp = companion.directory(vault)
    limits, _ = companion.read_limits(state)
    if comp:
        for name, detail in LAYERS.items():
            path = comp / name
            if safe_entry(vault, path):
                limit = limits.get(name)
                if limit is not None:
                    detail += f' · {limit} karakter' if limit else ' · sınır kapalı'
                yield vault, 'Hafıza', 'Companion', name, path, detail
                if name == 'Kurallar.md':
                    yield vault, 'Kurallar', 'Companion', name, path, detail

    for label, root, config in (('Kasa', vault, vault / '.claude'), ('Claude Code', client, client)):
        rule = root / 'CLAUDE.md'
        if safe_entry(root, rule):
            yield root, 'Kurallar', label, rule.name, rule, 'Claude Code talimatları'
        groups = [('Skill’ler', config / 'skills', True), ('Alt ajanlar', config / 'agents', False),
                  ('Komutlar', config / 'commands', False), ('Kurallar', config / 'rules', False)]
        if root == vault:
            groups.append(('Skill’ler', vault / '.agents/skills', True))
        for category, folder, skills in groups:
            if not safe_entry(root, folder, directory=True):
                continue
            unreadable = []
            for item in folder_entries(folder, unreadable) if skills else nested_entries(root, folder, unreadable):
                path = item / 'SKILL.md' if skills else item
                if path.suffix.lower() == '.md' and safe_entry(root, path):
                    yield root, category, label, item.relative_to(folder).as_posix(), path, None
            if unreadable:  # never the subfolder's own name: it may be a private one
                yield root, category, label, folder.name, folder, INCOMPLETE


def read_header(text):
    """On retry omit only client fields. Even nested privacy and trust marks still block it."""
    from beyin_v3_sync import parse
    try:
        return parse(text)
    except ValueError:
        lines = text.splitlines(keepends=True)
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
        if end is None or not lines[end].startswith('---'):  # an indented one may be text inside a block
            raise
        kept, skipping = [], False
        for line in lines[1:end]:
            if line[0] not in ' \t\n-':  # indented lines, blank lines and `- item` belong to the field above
                skipping = bool(CLIENT_FIELD.match(line))
                if skipping and INLINE_GATE.search(unicodedata.normalize('NFC', line[line.index(':') + 1:])):
                    raise  # inline privacy/trust mark inside a skipped client field
            elif skipping and NESTED_GATE.match(unicodedata.normalize('NFC', line)):
                raise  # misplaced, but someone wanted it to count
            if not skipping:
                kept.append(line)
        return parse(''.join([lines[0], *kept, *lines[end:]]))


def markdown_items(vault, state, selected=None):
    yield from _visible(vault, state, markdown_paths(vault, state), selected)


def _visible(vault, state, paths, selected=None):
    from beyin_v3 import _untrusted, effective_visibility, sensitive_source
    from beyin_v3_index import exclusions, path_excluded, root_keys
    from beyin_v3_lint import _withheld_metadata

    excluded, report = exclusions(state, vault)
    root_excluded = root_keys(report)
    if report and report.get('error'):
        return
    for root, category, label, name, path, detail in paths:
        if selected is not None and str(path) != selected:
            continue
        relative = path.relative_to(root)
        if (sensitive_source(relative.as_posix())
                or path_excluded(relative.as_posix(), excluded, root_excluded if root == vault else frozenset())):
            continue
        data = bounded_read(root, path, 65536)
        if data is None:
            continue
        try:
            text = data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
            metadata, body = read_header(text)
            if (_withheld_metadata(metadata) or effective_visibility(metadata) not in ('internal', 'public')
                    or _untrusted(metadata)):
                continue
        except (ValueError, TypeError, RecursionError):
            continue
        yield body, category, label, name, path, detail or f'{len(data)} bayt'


def inventory(vault, state):
    client = client_root()
    categories = {name: [] for name in ('Hafıza', 'Kurallar', 'Skill’ler', 'Zamanlanmış işler',
                                        'Hook’lar', 'MCP', 'Eklentiler', 'Alt ajanlar', 'Komutlar')}

    def add(category, group, name, path, detail):
        categories[category].append({'grup': group, 'ad': name, 'yol': str(path), 'bilgi': detail})

    paths = list(markdown_paths(vault, state))
    for _, category, label, name, path, detail in paths:
        if detail == INCOMPLETE:
            add(category, label, name, path, detail)
    withheld = {path for *_, path, detail in paths if detail != INCOMPLETE}  # Kurallar.md appears twice
    for _, category, label, name, path, detail in _visible(vault, state, paths):
        add(category, label, name, path, detail)
        withheld.discard(path)

    for label, root, config in (('Kasa', vault, vault / '.claude'), ('Claude Code', client, client)):
        for path in (config / 'settings.json', config / 'settings.local.json', root / '.mcp.json'):
            data = configuration(root, path)
            for key, category in (('hooks', 'Hook’lar'), ('mcpServers', 'MCP'), ('enabledPlugins', 'Eklentiler')):
                entries = data.get(key)
                if isinstance(entries, dict):
                    for name, value in sorted(entries.items()):
                        detail = key
                        if key == 'enabledPlugins':
                            detail = 'Etkin' if value is True else 'Kapalı'
                        add(category, label, name, path, detail)

    # User-scoped MCP servers; CLAUDE_CONFIG_DIR moves this file into that folder as well.
    path = (client if os.environ.get('CLAUDE_CONFIG_DIR') else Path.home()) / '.claude.json'
    data = configuration(path.parent, path)
    projects = data.get('projects')
    # Windows keys use forward slashes (D:/notes/vault); Path equality also ignores case there.
    project = next((value for key, value in projects.items() if Path(key) == Path(vault)),
                   {}) if isinstance(projects, dict) else {}
    for label, config in (('Claude Code', data), ('Kasa', project)):
        servers = config.get('mcpServers') if isinstance(config, dict) else {}
        if isinstance(servers, dict):
            for name in sorted(servers):
                add('MCP', label, name, path, 'mcpServers')

    home = Path.home()
    if sys.platform == 'darwin':
        timers = home / 'Library/LaunchAgents'
        suffix = '.plist'
    elif os.name == 'nt':
        timers = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/Tasks'
        suffix = ''
    else:
        timers = home / '.config/systemd/user'
        suffix = '.timer'
    if safe_entry(timers.parent, timers, directory=True):
        try:
            for path in sorted(timers.iterdir()):
                if path.name.endswith(suffix) and safe_entry(timers, path):
                    add('Zamanlanmış işler', 'Zamanlayıcı tanımları', path.name, path, 'Yerel görev tanımı')
        except PermissionError:
            add('Zamanlanmış işler', 'Zamanlayıcı tanımları', timers.name, timers, 'Okuma izni yok')
    status = scheduled.doctor(state)
    add('Zamanlanmış işler', 'Beyin', 'scheduled-check', Path(state) / scheduled.RECORD_FILE,
        status.get('finished_at', 'Henüz koşu kaydı yok') + ' · ' + status['status'])
    return {'kategoriler': categories, 'gizlenen': len(withheld)}


def preview(vault, state, selected):
    from beyin_v3_secrets import redact
    if not selected:
        return None
    for body, *_ in markdown_items(vault, state, selected):
        text = redact(body, state)[0]
        return text if len(text) <= 2000 else text[:2000] + '\n\n[Kısaltıldı]'
    return None
