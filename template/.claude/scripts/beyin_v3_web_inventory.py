"""Read-only inventory for the optional web view. Only project known metadata fields."""
import json
import os
from pathlib import Path
import stat
import sys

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


def safe_entry(root, path, directory=False):
    """Reject links and Windows reparse points at every component below the selected root."""
    try:
        current = root
        for name in ('', *path.relative_to(root).parts):
            current = current / name
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
                return False
        return (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
    except (ValueError, OSError):
        return False


def configuration(root, path):
    if not safe_entry(root, path):
        return {}
    try:
        with path.open('rb') as stream:
            content = stream.read(1024 * 1024 + 1)
        data = json.loads(content) if len(content) <= 1024 * 1024 else {}
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def client_root():
    return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude').absolute()


def inventory(vault, state):
    client = client_root()
    categories = {name: [] for name in ('Hafıza', 'Kurallar', 'Skill’ler', 'Zamanlanmış işler',
                                        'Hook’lar', 'MCP', 'Eklentiler', 'Alt ajanlar', 'Komutlar')}

    def add(category, group, name, path, detail):
        categories[category].append({'grup': group, 'ad': name, 'yol': str(path), 'bilgi': detail})

    comp = companion.directory(vault)
    limits, _ = companion.read_limits(state)
    if comp:
        for name, detail in LAYERS.items():
            path = comp / name
            if safe_entry(vault, path):
                limit = limits.get(name)
                if limit is not None:
                    detail += f' · {limit} karakter' if limit else ' · sınır kapalı'
                add('Hafıza', 'Companion', name, path, detail)
                if name == 'Kurallar.md':
                    add('Kurallar', 'Companion', name, path, detail)

    for label, root, config in (('Kasa', vault, vault / '.claude'), ('Claude Code', client, client)):
        rule = root / 'CLAUDE.md'
        if safe_entry(root, rule):
            add('Kurallar', label, rule.name, rule, 'Claude Code talimatları')
        groups = [('Skill’ler', config / 'skills', True), ('Alt ajanlar', config / 'agents', False),
                  ('Komutlar', config / 'commands', False), ('Kurallar', config / 'rules', False)]
        if root == vault:
            groups.append(('Skill’ler', vault / '.agents/skills', True))
        for category, folder, skills in groups:
            if not safe_entry(root, folder, directory=True):
                continue
            for item in sorted(folder.iterdir()):
                path = item / 'SKILL.md' if skills else item
                if path.suffix.lower() == '.md' and safe_entry(root, path):
                    add(category, label, item.name, path, f'{path.stat().st_size} bayt')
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

    # Claude Code stores user-scoped MCP server names beside the default configuration directory.
    if client == Path.home() / '.claude':
        path = Path.home() / '.claude.json'
        data = configuration(Path.home(), path)
        projects = data.get('projects')
        project = projects.get(str(vault)) if isinstance(projects, dict) else {}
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
                if path.suffix == suffix and safe_entry(timers, path):
                    add('Zamanlanmış işler', 'Zamanlayıcı tanımları', path.name, path, 'Yerel görev tanımı')
        except PermissionError:
            add('Zamanlanmış işler', 'Zamanlayıcı tanımları', timers.name, timers, 'Okuma izni yok')
    status = scheduled.doctor(state)
    add('Zamanlanmış işler', 'Beyin', 'scheduled-check', Path(state) / scheduled.RECORD_FILE,
        status.get('finished_at', 'Henüz koşu kaydı yok') + ' · ' + status['status'])
    return {'kategoriler': categories}

def preview(vault, state, selected):
    """A refresh of the inventory is the allowlist. Only explicitly selected Markdown is read."""
    from beyin_v3 import effective_visibility, sensitive_source
    from beyin_v3_index import dir_key, exclusions
    from beyin_v3_lint import _withheld_metadata
    from beyin_v3_secrets import redact
    from beyin_v3_sync import parse

    path = Path(selected)
    if path.suffix.lower() != '.md' or not path.is_absolute():
        return None
    roots = [root for root in (vault, client_root()) if path.is_relative_to(root)]
    if not roots or not any(item['yol'] == selected for rows in inventory(vault, state)['kategoriler'].values()
                            for item in rows):
        return None
    excluded, report = exclusions(state, vault)
    if report and report.get('error'):
        return None
    for root in roots:
        relative = path.relative_to(root)
        if (not safe_entry(root, path) or sensitive_source(relative.as_posix())
                or any(dir_key(part) in excluded for part in relative.parts[:-1])):
            return None
    try:
        with path.open('rb') as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            return None
        text = data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        metadata, body = parse(text)
        if (_withheld_metadata(metadata) or effective_visibility(metadata) not in ('internal', 'public')
                or metadata.get('trust') == 'untrusted' or metadata.get('trusted') is False
                or 'untrusted' in (metadata.get('status'), metadata.get('kind'))):
            return None
        return redact(body, state)[0][:2000]
    except (OSError, ValueError, UnicodeError):
        return None
