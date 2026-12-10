"""Sohbet kaydı: register this vault's local chat server in desktop clients' own config files.

`beyin.py sohbet kur | kaldir | durum`. The server itself (`sohbet calistir`) lives in its own
module; nothing here starts it, and install, update and rollback never call this module.

Every file touched here belongs to another program and holds other servers' settings and
secrets, and the app may write it too. So, as with the bridge and Kapı: nothing is written until
the person names the client; the install record is written before a client file is touched; the
file is edited as text, so every byte outside our one entry stays as it was; the edited text is
parsed and compared with the original, and must differ in exactly our entry before it replaces
anything; a private backup is kept beside it and never overwritten; and a file that changed while
we worked is left alone. Stdlib only.
"""
import argparse
import contextlib
import copy
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import os
from pathlib import Path
import posixpath
import re
import stat
import subprocess
import sys
import unicodedata

import beyin_v3_kapi as kapi

sys.dont_write_bytecode = True

RECORD = 'sohbet-kur.json'
LOCK = 'sohbet-kur.lock'
SCHEMA = 1
LAST_START = ('sohbet', 'son-baslatma.json')
SERVER_MODULE = 'beyin_v3_sohbet.py'
CLIENTS = ('claude', 'codex', 'antigravity')
LABELS = {'claude': 'Claude Desktop', 'codex': 'Codex', 'antigravity': 'Antigravity'}
DEFAULT_NAME = 'beyin'
# A bare TOML key and a plain JSON key: no quoting rules to get wrong in either file.
_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
MAX_BYTES = 8 * 1024 * 1024
CLAUDE_FILE = 'claude_desktop_config.json'
TOML_START = '# >>> beyin-v3-sohbet: beyin.py sohbet kur yazdı, beyin.py sohbet kaldir siler'
TOML_END = '# <<< beyin-v3-sohbet'
MIN_PYTHON = (3, 11)
_PROBE = 'import sys; print("%d.%d" % sys.version_info[:2])'
# Tests point this at another OS layout; nothing else changes it.
PLATFORM = sys.platform


class SohbetError(ValueError):
    """A refusal that stops the whole command; the message is Turkish and names no secret."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class _Refused(Exception):
    """One client is left untouched for a reason the person can act on."""

    def __init__(self, reason, **detail):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class _Changed(OSError):
    """The config file is no longer the bytes that were read and checked."""


# --- where each client keeps its config -----------------------------------------------------

def _folder(variable, fallback):
    """A folder named by an environment variable, used only when it is absolute: a relative one
    would name a different file from every other working directory (and be stored that way)."""
    value = os.environ.get(variable)
    if not value:
        return fallback
    if not _native_absolute(value):
        raise _Refused('relative_home', variable=variable)
    return Path(value)


def config_candidates(client):
    """Every place the client may read its MCP servers from on this OS, existing or not."""
    home = Path.home()
    if not _native_absolute(str(home)):
        raise _Refused('relative_home', variable='HOME')
    if client == 'claude':
        if PLATFORM == 'darwin':
            return [home / 'Library' / 'Application Support' / 'Claude' / CLAUDE_FILE]
        if PLATFORM == 'win32':
            roaming = _folder('APPDATA', home / 'AppData' / 'Roaming')
            found = [roaming / 'Claude' / CLAUDE_FILE]
            # An MSIX install may see a per-package copy of AppData instead (unverified which one
            # wins), so every package folder is a candidate and kur refuses to choose between two.
            packages = _folder('LOCALAPPDATA', home / 'AppData' / 'Local') / 'Packages'
            try:
                folders = sorted(p for p in packages.glob('Claude_*') if p.is_dir())
            except OSError:
                folders = []
            found += [p / 'LocalCache' / 'Roaming' / 'Claude' / CLAUDE_FILE for p in folders]
            return found
        return []  # no documented Claude Desktop build on this OS
    if client == 'antigravity':
        return [home / '.gemini' / 'config' / 'mcp_config.json']
    return [_folder('CODEX_HOME', home / '.codex') / 'config.toml']


def _exists(path):
    return os.path.lexists(path)


def choose_config(client):
    """(path, candidates) for kur: the one existing file, or the one place whose folder exists."""
    candidates = config_candidates(client)
    if not candidates:
        raise _Refused('unsupported')
    present = [p for p in candidates if _exists(p)]
    distinct = []
    for path in present:
        if not any(kapi._same_place(path, seen) for seen in distinct):
            distinct.append(path)
    if len(distinct) > 1:
        raise _Refused('ambiguous', files=[str(p) for p in distinct])
    if distinct:
        return distinct[0], candidates
    folders = [p for p in candidates if p.parent.is_dir()]
    if len(folders) > 1:
        raise _Refused('ambiguous', files=[str(p) for p in folders])
    if not folders:
        raise _Refused('not_found', folder=str(candidates[0].parent))
    return folders[0], candidates


# --- reading a config ------------------------------------------------------------------------

def _snapshot(path):
    import beyin_v3_bridge as bridge
    return bridge._global_json_snapshot(Path(path))


def _read(path, repair=False):
    """(bytes or None when absent, snapshot). The file is regular, bounded and unchanged by the read.

    repair: a writer under the config lock may first remove a staging name left by an interrupted
    create of ours; readers (durum, --plan) never change anything."""
    path = Path(path)
    if path.is_symlink() and not path.exists():
        raise _Refused('unreadable')
    try:
        snapshot = _snapshot(path)
        target, stamp = snapshot
        if stamp is None:
            return None, snapshot
        if stamp[2] > 1 and repair and _drop_staging_twins(target):
            snapshot = _snapshot(path)
            target, stamp = snapshot
        if stamp[2] > 1:  # st_nlink: another name shares this file; no safe replace exists
            raise _Refused('hardlink')
        if stamp[-1] > MAX_BYTES:
            raise _Refused('too_big')
        with open(target, 'rb') as source:
            data = source.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise _Refused('too_big')
        if _snapshot(path) != snapshot:
            raise _Refused('changed_during')
    except OSError:
        raise _Refused('unreadable') from None
    return data, snapshot


def _decode(data):
    """(bom, body, eol) of the file text; invalid UTF-8 is refused, not repaired."""
    if data is None:
        return '', '', '\n'
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise _Refused('invalid') from None
    bom = ''
    if text.startswith('\ufeff'):
        bom, text = '\ufeff', text[1:]
    return bom, text, '\r\n' if '\r\n' in text else '\n'


# --- entry shape and ownership ---------------------------------------------------------------

class _Missing:
    """A server name that is not in the file at all (a JSON null is a value, not this)."""

    def __repr__(self):
        return 'MISSING'


MISSING = _Missing()


def entry_for(vault, python, read_only=False):
    # Deferred: the registered command does not add Python's isolation flag (-I). The command line
    # is fixed by the shared contract and recognised in ownership checks; a change has to move
    # both together, and -I alone would not stop site-packages startup hooks either.
    args = [os.path.join(vault, 'beyin.py'), 'sohbet', 'calistir'] + ([READ_ONLY] if read_only else [])
    return {'command': python, 'args': args}


def entry_sha(entry):
    text = json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def _split(path):
    return [part for part in re.split(r'[\\/]+', path) if part]


def _windows_style(path):
    return bool(re.match(r'[A-Za-z]:[\\/]|\\\\', path))


def _vault_of(script):
    """The vault folder of `<vault>/beyin.py` in either separator style; a drive or file system
    root stays a root (`C:\\`, `/`), never the drive-relative `C:`."""
    return (ntpath if _windows_style(script) or '\\' in script else posixpath).dirname(script)


def _same_vault(registered, vault):
    """Text comparison only. The registered path comes from a config file someone else may have
    written: it is never touched on disk (a UNC path would reach the network). kur writes the
    vault's real path, so its own entries compare equal as text."""
    if registered == vault:
        return True
    if os.name == 'nt':
        return ntpath.normcase(ntpath.normpath(registered)) == ntpath.normcase(ntpath.normpath(vault))
    return unicodedata.normalize('NFC', registered) == unicodedata.normalize('NFC', vault)


READ_ONLY = '--salt-okunur'


def beyin_shaped(entry):
    """The registered vault when entry runs some vault's `beyin.py sohbet calistir`, else None."""
    if not isinstance(entry, dict):
        return None
    args = entry.get('args')
    if (not isinstance(args, list) or len(args) < 3 or not all(isinstance(a, str) for a in args)
            or args[1:3] != ['sohbet', 'calistir'] or (_split(args[0]) or [''])[-1] != 'beyin.py'):
        return None
    return _vault_of(args[0])


def read_only_of(entry):
    """True when a Beyin entry starts the server without capture."""
    return isinstance(entry, dict) and isinstance(entry.get('args'), list) and READ_ONLY in entry['args'][3:]


def _exact(entry):
    """The shape kur writes, in either mode: command and args only, nothing added."""
    return (isinstance(entry, dict) and set(entry) == {'command', 'args'} and isinstance(entry['command'], str)
            and _absolute(entry['command']) and entry['args'][3:] in ([], [READ_ONLY]))


def classify(entry, vault, recorded_sha=None):
    """absent | mine | changed | other | foreign, and the registered vault for a Beyin entry.

    `mine` needs the record's digest of what kur wrote; without a record only the exact shape
    kur writes counts (a lost state folder must not strand the entry). Any other difference in
    this vault's entry is a person's edit: `changed`, which only --zorla overrides. A key that
    is present with a null value is somebody's entry, not an absent one."""
    if entry is MISSING:
        return 'absent', None
    registered = beyin_shaped(entry)
    if registered is None:
        return 'foreign', None
    if not _same_vault(registered, vault):
        return 'other', registered
    if recorded_sha is not None:
        return ('mine' if entry_sha(entry) == recorded_sha else 'changed'), registered
    return ('mine' if _exact(entry) else 'changed'), registered


def _absolute(path):
    """Absolute in either OS's spelling: only for recognising entries, never for opening a file."""
    return isinstance(path, str) and (ntpath.isabs(path) if _windows_style(path) else posixpath.isabs(path))


def _native_absolute(path):
    """Absolute for the system we run on, before anything is opened: on Windows a drive or UNC
    share is required (a rooted `\\x` is relative to the current drive), and a Windows path is
    not absolute on POSIX."""
    if not isinstance(path, str) or not path or '\x00' in path:
        return False
    if os.name == 'nt':  # pragma: no cover - Windows only
        return ntpath.isabs(path) and bool(ntpath.splitdrive(path)[0])
    return posixpath.isabs(path)


# --- JSON configs (Claude Desktop, Antigravity) -----------------------------------------------

_WS = re.compile(r'[ \t\n\r]*')


class _Member:
    __slots__ = ('key', 'key_start', 'value_start', 'value_end')

    def __init__(self, key, key_start, value_start, value_end):
        self.key, self.key_start, self.value_start, self.value_end = key, key_start, value_start, value_end


def _members(text, open_index):
    """Members of the object whose '{' is at open_index, with text spans, and the '}' index."""
    decoder = json.JSONDecoder()
    members = []
    i = _WS.match(text, open_index + 1).end()
    if text.startswith('}', i):
        return members, i
    while True:
        if not text.startswith('"', i):
            raise ValueError('key expected')
        key_start = i
        key, i = json.decoder.scanstring(text, i + 1)
        i = _WS.match(text, i).end()
        if not text.startswith(':', i):
            raise ValueError('colon expected')
        value_start = _WS.match(text, i + 1).end()
        _, value_end = decoder.raw_decode(text, value_start)
        members.append(_Member(key, key_start, value_start, value_end))
        i = _WS.match(text, value_end).end()
        if text.startswith(',', i):
            i = _WS.match(text, i + 1).end()
            continue
        if text.startswith('}', i):
            return members, i
        raise ValueError('comma expected')


def _line_indent(text, index):
    """Whitespace before index on its line, or None when something else precedes it there."""
    start = max(text.rfind('\n', 0, index), text.rfind('\r', 0, index)) + 1
    prefix = text[start:index]
    return prefix if prefix.strip(' \t') == '' else None


def _value_text(value, indent, unit, eol):
    if indent is None:
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, indent=unit, ensure_ascii=False).replace('\n', eol + indent)


def _only(members, key):
    found = [m for m in members if m.key == key]
    if len(found) > 1:
        raise _Refused('duplicate')
    return found[0] if found else None


class _JsonDoc:
    """A parsed JSON config and the text spans needed to change one server entry in place."""

    def __init__(self, data):
        self.bom, self.text, self.eol = _decode(data)
        self.empty = not self.text.strip()
        if self.empty:
            self.data = {}
            return
        try:
            self.data = json.loads(self.text)
        except ValueError:
            raise _Refused('invalid') from None
        if not isinstance(self.data, dict):
            raise _Refused('not_object')
        servers = self.data.get('mcpServers')
        if 'mcpServers' in self.data and not isinstance(servers, dict):
            raise _Refused('shape')
        try:
            self.open = _WS.match(self.text).end()
            self.top, self.close = _members(self.text, self.open)
            self.parent = _only(self.top, 'mcpServers')
            self.servers, self.servers_close = (_members(self.text, self.parent.value_start)
                                                if self.parent else ([], None))
        except ValueError:
            raise _Refused('invalid') from None
        unit = next((_line_indent(self.text, m.key_start) for m in self.top), None)
        self.unit = unit if unit else '  '

    def servers_dict(self):
        servers = self.data.get('mcpServers')
        return servers if isinstance(servers, dict) else {}

    def entry(self, name):
        if not self.empty:
            _only(self.servers, name)
        return self.servers_dict().get(name, MISSING)

    def _member_text(self, key, value, indent):
        return json.dumps(key, ensure_ascii=False) + ': ' + _value_text(value, indent, self.unit, self.eol)

    def _insert(self, text, open_index, members, close, key, value):
        if members:
            last = members[-1]
            indent = _line_indent(text, last.key_start)
            piece = (', ' if indent is None else ',' + self.eol + indent) + self._member_text(key, value, indent)
            return text[:last.value_end] + piece + text[last.value_end:]
        outer = _line_indent(text, open_index)
        if outer is None:
            body = '{' + self._member_text(key, value, None) + '}'
        else:
            inner = outer + self.unit
            body = '{' + self.eol + inner + self._member_text(key, value, inner) + self.eol + outer + '}'
        return text[:open_index] + body + text[close + 1:]

    def with_entry(self, name, value):
        """(new text, created_parent) with mcpServers[name] set to value, everything else as it was."""
        if self.empty:
            fresh = {'mcpServers': {name: value}}
            return self.bom + json.dumps(fresh, indent=2, ensure_ascii=False).replace('\n', self.eol) + self.eol, False
        text = self.text
        if self.parent is None:
            return self.bom + self._insert(text, self.open, self.top, self.close, 'mcpServers', {name: value}), True
        current = _only(self.servers, name)
        if current is not None:
            indent = _line_indent(text, current.key_start)
            new = text[:current.value_start] + _value_text(value, indent, self.unit, self.eol) + text[current.value_end:]
            return self.bom + new, False
        new = self._insert(text, self.parent.value_start, self.servers, self.servers_close, name, value)
        return self.bom + new, False

    def without_entry(self, name, drop_parent=False):
        """New text with mcpServers[name] removed; the mcpServers key too when we created it and it is now empty."""
        text = self.text
        if drop_parent and self.parent is not None and [m.key for m in self.servers] == [name]:
            members, target = self.top, self.parent
        else:
            members, target = self.servers, _only(self.servers, name)
        index = members.index(target)
        if index + 1 < len(members):
            new = text[:target.key_start] + text[members[index + 1].key_start:]
        elif index > 0:
            new = text[:members[index - 1].value_end] + text[target.value_end:]
        else:
            owner = self.open if members is self.top else self.parent.value_start
            close = self.close if members is self.top else self.servers_close
            new = text[:owner + 1] + text[close:]
        return self.bom + new


def _json_check(new_text, expected):
    body = new_text[1:] if new_text.startswith('\ufeff') else new_text
    try:
        if json.loads(body) != expected:
            raise _Refused('verify')
    except ValueError:
        raise _Refused('verify') from None


# --- TOML config (Codex) ----------------------------------------------------------------------

_TOML_KEY = r'''(?:mcp_servers|"mcp_servers"|'mcp_servers')'''
_TOML_DOTTED = re.compile(r'^[ \t]*' + _TOML_KEY + r'[ \t]*[.=]', re.M)
_TOML_PARENT = re.compile(r'^[ \t]*\[[ \t]*' + _TOML_KEY + r'[ \t]*\][ \t]*(?:#[^\r\n]*)?\r?$', re.M)


def _toml_string(value):
    out = ['"']
    for char in value:
        code = ord(char)
        if char == '"':
            out.append('\\"')
        elif char == '\\':
            out.append('\\\\')
        elif code < 0x20 or code == 0x7f:
            out.append('\\u%04x' % code)
        else:
            out.append(char)
    out.append('"')
    return ''.join(out)


def toml_block(name, entry, eol='\n'):
    lines = [TOML_START, '[mcp_servers.' + name + ']', 'command = ' + _toml_string(entry['command']),
             'args = [' + ', '.join(_toml_string(a) for a in entry['args']) + ']', TOML_END]
    return eol.join(lines) + eol


def _toml_loads(text):
    import tomllib
    try:
        return tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError):
        return None


def _toml_blocks(text, name):
    """Spans (start, end) of our marked blocks that open the table [mcp_servers.<name>]."""
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    header = '[mcp_servers.' + name + ']'
    found = []
    i = 0
    while i < len(lines):
        if lines[i].rstrip('\r\n') == TOML_START:
            j = i + 1
            while j < len(lines) and lines[j].rstrip('\r\n') not in (TOML_START, TOML_END):
                j += 1
            if j < len(lines) and lines[j].rstrip('\r\n') == TOML_END:
                if i + 1 < j and lines[i + 1].rstrip('\r\n') == header:
                    found.append((offsets[i], offsets[j + 1]))
                i = j + 1
                continue
        i += 1
    return found


def _toml_unsafe(text):
    """True when mcp_servers is written as dotted keys or inline anywhere: a text append could
    then mean something else to the next parser, so the file is left to the person."""
    if _TOML_DOTTED.search(text):
        return True
    for match in _TOML_PARENT.finditer(text):
        for line in text[match.end():].splitlines()[1:]:
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if not stripped.startswith('['):
                return True
            break
    return False


class _TomlDoc:
    def __init__(self, data):
        self.bom, self.text, self.eol = _decode(data)
        parsed = _toml_loads(self.text)
        if parsed is None:
            raise _Refused('invalid')
        self.data = parsed
        servers = parsed.get('mcp_servers')
        if 'mcp_servers' in parsed and not isinstance(servers, dict):
            raise _Refused('shape')

    def servers_dict(self):
        servers = self.data.get('mcp_servers')
        return servers if isinstance(servers, dict) else {}

    def entry(self, name):
        return self.servers_dict().get(name, MISSING)

    def block(self, name):
        """The text of our one marked block for name, or None when there is not exactly one."""
        spans = _toml_blocks(self.text, name)
        return self.text[spans[0][0]:spans[0][1]] if len(spans) == 1 else None

    def _outside_blocks(self, name):
        text = self.text
        for start, end in reversed(_toml_blocks(text, name)):
            text = text[:start] + text[end:]
        return text

    def with_entry(self, name, value):
        """(new text, prefix added before an appended block)."""
        if _toml_unsafe(self._outside_blocks(name)):
            raise _Refused('shape')
        block = toml_block(name, value, self.eol)
        if name in self.servers_dict():
            spans = _toml_blocks(self.text, name)
            if len(spans) != 1:
                raise _Refused('unmarked')
            start, end = spans[0]
            return self.bom + self.text[:start] + block + self.text[end:], None
        prefix = ''
        if self.text:
            prefix = ('' if self.text.endswith('\n') else self.eol) + self.eol
        return self.bom + self.text + prefix + block, prefix

    def without_entry(self, name, prefix=None):
        spans = _toml_blocks(self.text, name)
        if len(spans) != 1:
            raise _Refused('unmarked')
        start, end = spans[0]
        head, tail = self.text[:start], self.text[end:]
        if not tail and prefix and head.endswith(prefix):
            head = head[:-len(prefix)]
        return self.bom + head + tail


def _toml_check(new_text, expected):
    body = new_text[1:] if new_text.startswith('\ufeff') else new_text
    parsed = _toml_loads(body)
    if parsed is None:
        raise _Refused('verify')
    if expected.get('mcp_servers') == {} and 'mcp_servers' not in parsed:
        expected = {k: v for k, v in expected.items() if k != 'mcp_servers'}
    if parsed != expected:
        raise _Refused('verify')


def _document(client, data):
    return _TomlDoc(data) if client == 'codex' else _JsonDoc(data)


def _servers_key(client):
    return 'mcp_servers' if client == 'codex' else 'mcpServers'


def _expected(doc, client, name, value):
    """The parsed config after the change: the original with only our entry set or removed."""
    expected = copy.deepcopy(doc.data)
    key = _servers_key(client)
    if value is None:
        servers = expected.get(key)
        if isinstance(servers, dict):
            servers.pop(name, None)
    else:
        expected.setdefault(key, {})[name] = value
    return expected


def _remaining_empty(client, text):
    """True when the file holds nothing but an empty server list: what kur found when it created it."""
    body = text[1:] if text.startswith('\ufeff') else text
    if client == 'codex':
        return not body.strip()
    try:
        return json.loads(body) in ({}, {'mcpServers': {}})
    except ValueError:
        return False


def _changed_text(doc, client, name, value, record_entry=None):
    """(new text, extra record fields), verified to change exactly the servers' <name>.

    For a removal the new text is None when the file should go: kur created it, and nothing
    else has been put in it since."""
    expected = _expected(doc, client, name, value)
    row = record_entry or {}
    if value is None and row.get('file_state') in ('absent', 'empty'):
        stripped = (doc.without_entry(name, row.get('toml_prefix')) if client == 'codex'
                    else doc.without_entry(name, drop_parent=bool(row.get('created_parent'))))
        if _remaining_empty(client, stripped):
            # The file was missing or empty before kur: leave it exactly that way again.
            return (None if row['file_state'] == 'absent' else row.get('empty_text', '')), {}
    if client == 'codex':
        extra = {}
        if value is None:
            text = doc.without_entry(name, row.get('toml_prefix'))
        else:
            text, prefix = doc.with_entry(name, value)
            if prefix is not None:
                extra['toml_prefix'] = prefix
        _toml_check(text, expected)
        return text, extra
    if value is None:
        created = bool(row.get('created_parent'))
        text = doc.without_entry(name, drop_parent=created)
        if created and expected.get('mcpServers') == {}:
            body = text[1:] if text.startswith('\ufeff') else text
            try:
                if 'mcpServers' not in json.loads(body):
                    expected.pop('mcpServers')
            except ValueError:
                raise _Refused('verify') from None
        _json_check(text, expected)
        return text, {}
    text, created = doc.with_entry(name, value)
    _json_check(text, expected)
    return text, {'created_parent': created}


def _file_state(data):
    """How kur found the file, so kaldir can put back exactly that: absent, empty or present."""
    if data is None:
        return {'file_state': 'absent'}
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        return {'file_state': 'present'}
    if not text.lstrip('\ufeff').strip():
        return {'file_state': 'empty', 'empty_text': text}
    return {'file_state': 'present'}


# --- writing a config ------------------------------------------------------------------------

_BACKUP = re.compile(r'\.bak(?:\.(\d+))?$')


def _private_backup(path, data):
    # Deferred (A15): on Windows a new file takes its access list from the folder, so 0600 here
    # does not make the backup more private than the client's own folder; a config with a tighter
    # explicit ACL can therefore get a broader copy. Documented as a known limit.
    """<config>.bak, .bak.1 ... beside the configured path, created 0600 and never overwritten.

    A backup with exactly these bytes already there is reused: every copy also holds the other
    servers' settings, so an install and removal cycle must not keep multiplying them."""
    path = Path(path)
    try:
        siblings = sorted(path.parent.iterdir())
    except OSError:
        siblings = []
    for sibling in siblings:
        name = sibling.name
        if not name.startswith(path.name) or not _BACKUP.fullmatch(name[len(path.name):]):
            continue
        try:
            info = sibling.lstat()
            if stat.S_ISREG(info.st_mode) and info.st_size == len(data) and sibling.read_bytes() == data:
                return sibling
        except OSError:
            continue
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    for index in range(10000):
        backup = path.with_name(path.name + '.bak' + ('.' + str(index) if index else ''))
        try:
            fd = os.open(backup, flags, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, 'wb') as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        return backup
    raise OSError('no free backup name')


STAGING = '.beyin-sohbet-yeni-'


class _Partial(OSError):
    """A config we created could not be completed nor taken back out; the path is named."""


def _remove_if_same(path, created):
    """Take back a file this run created, and only that file (same device and inode)."""
    try:
        current = os.lstat(path)
    except FileNotFoundError:
        return
    if (current.st_dev, current.st_ino) != (created.st_dev, created.st_ino):
        return  # someone else's file now: not ours to remove
    try:
        os.unlink(path)
    except OSError:
        raise _Partial(str(path)) from None


def _create_exclusive(target, text):
    """Create an absent config without replacing one that appeared meanwhile, and never leave a
    half-made one behind: the complete file is published under its name in one step where the
    system allows it, and anything this run created is removed again if a later step fails."""
    import tempfile
    payload = text.encode('utf-8')
    fd, staged = tempfile.mkstemp(prefix=STAGING, dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        if os.name == 'nt':  # pragma: no cover - Windows only
            try:
                os.rename(staged, target)  # a Windows rename never replaces: atomic and exclusive
            except FileExistsError:
                raise _Changed('config appeared') from None
            return
        try:
            os.link(staged, target)  # fails when the name exists: an exclusive, complete create
        except FileExistsError:
            raise _Changed('config appeared') from None
        except (OSError, NotImplementedError):
            pass  # no hard links on this file system: the direct create below
        else:
            published = os.lstat(target)
            try:
                os.unlink(staged)
            except OSError:
                # The staging name would keep sharing the config: take the new name back out.
                _remove_if_same(target, published)
                raise
            return
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        try:
            out_fd = os.open(target, flags, 0o600)
        except FileExistsError:
            raise _Changed('config appeared') from None
        created = os.fstat(out_fd)
        try:
            with os.fdopen(out_fd, 'wb') as out:
                out.write(payload)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            _remove_if_same(target, created)
            raise
    finally:
        if os.path.lexists(staged):
            with contextlib.suppress(OSError):
                os.unlink(staged)


def _drop_staging_twins(target):
    """After an interrupted create the config still shares its inode with our staging name (and
    so looks hard-linked). Remove only such a name of ours; True when one was removed."""
    try:
        info = os.lstat(target)
        names = [n for n in os.listdir(target.parent) if n.startswith(STAGING)]
    except OSError:
        return False
    removed = False
    for name in names:
        twin = target.parent / name
        try:
            if os.path.samestat(os.lstat(twin), info):
                os.unlink(twin)
                removed = True
        except OSError:
            continue
    return removed


def _commit(path, old, snapshot, text):
    """Replace the config with text (or delete it when text is None) if it is still exactly
    `old`; return the backup path.

    The write follows the bridge: through symlinks, metadata copied onto the replacement, and a
    snapshot and byte check right before the replace. A hard-linked config is refused before we
    get here (_read): rewriting it in place would expose a half-written file through every name."""
    import beyin_v3_bridge as bridge
    from beyin_v3_sync import atomic
    path = Path(path)
    target, stamp = snapshot

    def check():
        if _snapshot(path) != snapshot:
            raise _Changed('config changed')
        if stamp is not None:
            with open(target, 'rb') as source:
                if source.read(MAX_BYTES + 1) != old:
                    raise _Changed('config changed')

    check()
    if stamp is None:
        _create_exclusive(target, text)
        return None
    if text is None:
        # Only a file kur created and that holds nothing else; no backup of our own entry.
        os.unlink(target)
        return None
    backup = _private_backup(path, old)
    check()
    current = bridge._global_json_stat(target)
    if current is None or current.st_nlink > 1:
        raise _Changed('config changed')

    def prepare(staged):
        check()
        bridge._copy_global_json_metadata(target, staged, current)

    atomic(target, text, prepare_replace=prepare, before_replace=check)
    return backup


# --- interpreter -----------------------------------------------------------------------------

def _store_stub(path):
    """An app execution alias directly in WindowsApps: the Store placeholder when no Python is
    installed, and a pointer that can turn into one later. A versioned package folder under it
    is a real install and is only accepted after it runs."""
    parts = _split(path)
    return len(parts) >= 2 and parts[-2].casefold() == 'windowsapps'


def _prefer_console(path):
    """python.exe beside pythonw.exe: a windowless interpreter has no stdio for the client to talk to."""
    if os.path.basename(path).lower() == 'pythonw.exe':
        sibling = os.path.join(os.path.dirname(path), 'python.exe')
        if os.path.isfile(sibling):
            return sibling
    return path


def probe_python(path):
    """{'path', 'state': runs | missing | too_old | store_stub | not_absolute | fails, 'version'}.

    Only for an interpreter kur chose itself or recorded in its own ledger: it is executed.
    `-I` keeps the user's PYTHON* variables and user site out, and it runs from its own folder."""
    result = {'path': path, 'state': 'missing', 'version': None}
    if not isinstance(path, str) or not path:
        return result
    if not _absolute(path):
        return dict(result, state='not_absolute')
    if _store_stub(path):
        return dict(result, state='store_stub')
    if not os.path.isfile(path):
        return result
    try:
        done = subprocess.run([path, '-I', '-c', _PROBE], **_isolated(path))
    except (OSError, subprocess.SubprocessError, ValueError):
        return dict(result, state='fails')
    match = re.fullmatch(rb'\s*(\d+)\.(\d+)\s*', done.stdout or b'')
    if done.returncode != 0 or not match:
        return dict(result, state='fails')
    version = (int(match.group(1)), int(match.group(2)))
    return dict(result, state='runs' if version >= MIN_PYTHON else 'too_old', version='%d.%d' % version)


def _isolated(path):
    options = {'stdin': subprocess.DEVNULL, 'capture_output': True, 'timeout': 5,
               'cwd': os.path.dirname(path) or None}
    if os.name == 'nt':
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return options


def _which(name):
    """shutil.which without the current folder: Windows' 3.11 lookup tries it first, and a
    program planted where the command runs must never be started. Relative PATH entries
    (an empty one means the current folder on POSIX) are skipped too."""
    try:
        here = os.path.normcase(os.path.realpath(os.getcwd()))
    except OSError:
        here = None
    suffixes = ['']
    if os.name == 'nt':
        suffixes = [s for s in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').lower().split(';') if s]
    for folder in os.environ.get('PATH', os.defpath).split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        try:
            if os.path.normcase(os.path.realpath(folder)) == here:
                continue
        except OSError:
            continue
        for suffix in suffixes:
            candidate = os.path.join(folder, name + suffix)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return None


_NAMES = ('python3.15', 'python3.14', 'python3.13', 'python3.12', 'python3.11', 'python3', 'python')


def _same_file(left, right):
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        return False


def _launcher_python(launcher):
    """The interpreter `py -3` would start, asked with the same isolation as every probe."""
    try:
        done = subprocess.run([launcher, '-3', '-I', '-c', 'import json, sys; print(json.dumps(sys.executable))'],
                              **_isolated(launcher))
        found = json.loads(done.stdout.decode('ascii')) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return found if isinstance(found, str) and _absolute(found) else None


def python_candidates():
    """Interpreters to try, lazily and in order; the first that runs wins, so nothing after it is
    looked up or started.

    The running interpreter comes first, spelled the way a person reaches it: a PATH name such
    as /opt/homebrew/bin/python3.15 that is the same file outlives the patch release folder it
    points into, which a toolchain upgrade removes. Then other PATH names, then `py -3`."""
    current = _prefer_console(sys.executable) if sys.executable else None
    if current:
        version = 'python%d.%d' % sys.version_info[:2]
        for name in (version, 'python3', 'python'):
            hit = _which(name)
            if hit and _same_file(hit, current):
                yield _prefer_console(hit)
                break
        yield current
    for name in _NAMES:
        hit = _which(name)
        if hit:
            yield _prefer_console(hit)
    if os.name == 'nt':
        launcher = _which('py')
        if launcher:
            found = _launcher_python(launcher)
            if found:
                yield _prefer_console(found)


def find_python():
    """The first candidate that runs as Python 3.11+, never a bare name; and what was rejected."""
    rejected, seen = [], set()
    for candidate in python_candidates():
        if candidate in seen:
            continue
        seen.add(candidate)
        result = probe_python(candidate)
        if result['state'] == 'runs':
            return dict(result, identity=python_identity(candidate)), rejected
        rejected.append(result)
    return None, rejected


def python_identity(path):
    """Which file the recorded interpreter was when kur probed it. durum runs it again only if
    the same path still names that same file, unchanged."""
    try:
        real = os.path.realpath(path)
        info = os.stat(real)
    except (OSError, TypeError, ValueError):
        return None
    return {'real': real, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}


# --- record ----------------------------------------------------------------------------------

_HEX64 = re.compile(r'[0-9a-f]{64}')
_ENTRY_KEYS = {'file', 'name', 'sha256', 'python', 'python_version', 'python_id', 'read_only', 'file_state',
               'empty_text', 'toml_prefix', 'created_parent', 'at'}
# What the first build wrote. Its fields are not carried over: such an entry proves only which
# file and name kur wrote (by digest); its mode and restore notes are ignored until kur runs again.
_OLD_KEYS = {'file', 'name', 'sha256', 'python', 'at', 'toml_prefix', 'created_parent', 'was_empty'}


def _whitespace(text):
    return isinstance(text, str) and not text.lstrip('\ufeff').strip(' \t\r\n')


def _valid_entry(row):
    """The entry as this version uses it, or None when it is not one kur could have written."""
    if not isinstance(row, dict) or not set(row) >= {'file', 'name', 'sha256'}:
        return None
    if (not _native_absolute(row['file']) or not isinstance(row['name'], str) or not _NAME.fullmatch(row['name'])
            or not isinstance(row['sha256'], str) or not _HEX64.fullmatch(row['sha256'])):
        return None
    if not {'read_only', 'file_state', 'python_id'} & set(row):
        if not set(row) <= _OLD_KEYS:
            return None
        return {'file': row['file'], 'name': row['name'], 'sha256': row['sha256'], 'old': True}
    identity = row.get('python_id')
    checks = (
        set(row) <= _ENTRY_KEYS,
        _native_absolute(row.get('python')),
        isinstance(row.get('python_version'), str) and re.fullmatch(r'3\.\d{1,3}', row['python_version']),
        identity is None or (isinstance(identity, dict) and set(identity) == {'real', 'size', 'mtime_ns'}
                             and _native_absolute(identity['real']) and type(identity['size']) is int
                             and type(identity['mtime_ns']) is int),
        type(row.get('read_only')) is bool,
        row.get('file_state') in ('absent', 'empty', 'present'),
        'empty_text' not in row or (row['file_state'] == 'empty' and _whitespace(row['empty_text'])),
        'toml_prefix' not in row or (isinstance(row['toml_prefix'], str) and not row['toml_prefix'].strip('\r\n')),
        'created_parent' not in row or type(row['created_parent']) is bool,
        isinstance(row.get('at'), str),
    )
    return dict(row) if all(checks) else None


def _read_record(state):
    path = Path(state) / RECORD
    try:
        with path.open(encoding='utf-8') as source:
            data = json.load(source)
    except FileNotFoundError:
        return {'vault': None, 'entries': {}}
    except (OSError, ValueError) as exc:
        raise SohbetError('unreadable', 'Sohbet kurulum kaydı okunamadı: ' + str(path)) from exc
    if isinstance(data, dict) and type(data.get('schema')) is int and data['schema'] > SCHEMA:
        raise SohbetError('too_new', 'Sohbet kurulum kaydı daha yeni bir Beyin sürümünden; önce kasayı güncelle.')
    unreadable = SohbetError('unreadable', 'Sohbet kurulum kaydı okunamadı: ' + str(path))
    if (not isinstance(data, dict) or set(data) != {'schema', 'vault', 'entries'} or data['schema'] != SCHEMA
            or not isinstance(data['entries'], dict)
            or not (data['vault'] is None or _native_absolute(data['vault']))):
        raise unreadable
    entries = {}
    for client, row in data['entries'].items():
        valid = _valid_entry(row) if client in CLIENTS else None
        if valid is None:
            raise unreadable  # never guess which file or mode a damaged ledger meant
        entries[client] = valid
    return {'vault': data['vault'], 'entries': entries}


def _write_record(state, record):
    # Deferred (rest of A16): the ledger stores the config's path, not the identity of the file
    # it resolved to, so a symlink retargeted between kur and kaldir sends kaldir to the new
    # target (where the ownership check still applies); and the ledger is written before the
    # config, so a crash between the two leaves an entry that kaldir finds absent and forgets.
    path = Path(state) / RECORD
    if not record['entries']:
        path.unlink(missing_ok=True)
        return
    value = {'schema': SCHEMA, 'vault': record['vault'], 'entries': record['entries']}
    kapi._write_bytes(path, (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))


class _FileLock:
    """An exclusive advisory lock (flock on POSIX, msvcrt on Windows), as in Kapı. The lock file
    is opened without following a link and must belong to this user; it is never deleted, so a
    waiter cannot end up locking a file nobody else sees."""

    def __init__(self, path, seconds=10.0):
        self.path = os.fspath(path)
        self.seconds = seconds
        self.fd = None

    def __enter__(self):
        import time
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
        try:
            if os.path.lexists(self.path):  # Windows has no O_NOFOLLOW: refuse a link or reparse point first
                existing = os.lstat(self.path)
                if not stat.S_ISREG(existing.st_mode) or getattr(existing, 'st_file_attributes', 0) & 0x400:
                    raise OSError('not a regular file')
            self.fd = os.open(self.path, flags, 0o600)
        except OSError:
            raise SohbetError('busy', 'Kilit dosyası açılamadı: ' + self.path) from None
        info = os.fstat(self.fd)
        if not stat.S_ISREG(info.st_mode) or (hasattr(os, 'geteuid') and info.st_uid != os.geteuid()):
            os.close(self.fd)
            raise SohbetError('busy', 'Kilit dosyası bu kullanıcının değil: ' + self.path)
        deadline = time.monotonic() + self.seconds
        while True:
            try:
                if os.name == 'nt':  # pragma: no cover - Windows only
                    import msvcrt
                    os.lseek(self.fd, 0, 0)
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    os.close(self.fd)
                    raise SohbetError('busy', 'Sohbet kaydı başka bir işlemde açık; biraz sonra yeniden dene.') from None
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            if os.name == 'nt':  # pragma: no cover - Windows only
                import msvcrt
                os.lseek(self.fd, 0, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(self.fd)
        return False


def _state_lock(state):
    """One kur or kaldir at a time per state folder: the ledger."""
    return _FileLock(os.path.join(os.fspath(state), LOCK))


def _lock_dir():
    """The private per-user folder for per-config locks: <base>/beyin-v3/sohbet-kilit, with the
    same base the engine uses for every vault's default state (Application Support on macOS,
    LOCALAPPDATA on Windows, XDG_STATE_HOME or ~/.local/state elsewhere). Every vault of this
    account finds the same lock whatever TMPDIR says, and no other account can plant a file in it.
    There is no fallback: without such a folder, kur and kaldir refuse rather than lock in a
    shared place."""
    home = Path.home()
    if sys.platform == 'win32':  # pragma: no cover - Windows only
        local = os.environ.get('LOCALAPPDATA')
        base = Path(local) if local and _native_absolute(local) else home / 'AppData' / 'Local'
    elif sys.platform == 'darwin':
        base = home / 'Library' / 'Application Support'
    else:
        xdg = os.environ.get('XDG_STATE_HOME')
        base = Path(xdg) if xdg and _native_absolute(xdg) else home / '.local' / 'state'
    folder = base / 'beyin-v3' / 'sohbet-kilit'
    refusal = SohbetError('lock_dir', 'Kilit klasörü kullanılamıyor: ' + str(folder) + '. Bu kullanıcıya ait, '
                          'bağlantı olmayan bir klasör olmalı.')
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = os.lstat(folder)
    except OSError:
        raise refusal from None
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:  # link or reparse point
        raise refusal
    if hasattr(os, 'geteuid'):
        if info.st_uid != os.geteuid():
            raise refusal
        if stat.S_IMODE(info.st_mode) & 0o077:
            try:
                os.chmod(folder, 0o700)
            except OSError:
                raise refusal from None
    return folder


def _config_key(path):
    """The destination's identity, the same for every spelling and whether or not it exists yet:
    the real parent folder's device and inode, plus the file name in NFC, case-folded."""
    real = os.path.realpath(path)
    parent = os.stat(os.path.dirname(real))
    name = unicodedata.normalize('NFC', os.path.basename(real)).casefold()
    text = '%d:%d:%s' % (parent.st_dev, parent.st_ino, name)
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()[:32]


def _config_lock(path):
    """One Beyin writer at a time per config file, whichever vault or state folder it comes from."""
    try:
        key = _config_key(path)
    except OSError:
        raise _Refused('unreadable') from None
    return _FileLock(_lock_dir() / (key + '.lock'))


def _guard(vault, record):
    """A copied vault that kept the state pin must not change the original's registrations."""
    if kapi._other_installed_vault(record.get('vault'), Path(vault)):
        raise SohbetError('other_vault', 'Bu durum klasörünün sohbet kaydı başka bir kasaya ait: ' + record['vault'] +
                          '. Kasayı kopyaladıysan kopyayı install_v3.py ile kendi durum klasörüyle kur.')


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


# --- kur -------------------------------------------------------------------------------------

def _check_name(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise SohbetError('bad_name', 'Geçersiz sunucu adı: harf, rakam, - ve _ kullan (en çok 64 karakter).')


def _vault_files(vault):
    return Path(vault) / 'beyin.py', Path(vault) / '.claude' / 'scripts' / SERVER_MODULE


def _found(client):
    """What kur with no client lists: where the config is and what is under our default name."""
    row = {'client': client, 'label': LABELS[client]}
    try:
        path, candidates = choose_config(client)
    except _Refused as exc:
        return dict(row, state=exc.reason, **exc.detail)
    row.update(file=str(path), exists=_exists(path))
    return row


def _owner(client, doc, name, vault, recorded_sha):
    """classify() for the entry under name, plus Codex's text check: an entry that is not inside
    exactly one marked block of exactly the lines kur writes cannot be removed as text without
    losing something, so it is `unmarked` (never adopted) or `changed` (a person's line inside)."""
    entry = doc.entry(name)
    owner, registered = classify(entry, vault, recorded_sha)
    if client == 'codex' and owner in ('mine', 'changed'):
        block = doc.block(name)
        if block is None:
            return 'unmarked', registered, entry
        if owner == 'mine' and block != toml_block(name, entry, '\r\n' if '\r\n' in block else '\n'):
            owner = 'changed'
    return owner, registered, entry


def _lock_unless(plan, make, *args):
    """A plan only reads: it takes no lock, so it creates no lock file and no state folder."""
    return contextlib.nullcontext() if plan else make(*args)


def install(vault, state, clients=None, name=None, replace=False, force=False, plan=False, mode=None):
    """mode: None (Codex read-only, the others with capture; an existing entry of ours keeps
    its mode), 'salt' (read-only everywhere) or 'yakala' (capture everywhere)."""
    vault = kapi._real(vault)
    if name is not None:
        _check_name(name)
    if not clients:
        return {'command': 'kur', 'status': 'listed', 'clients': [_found(c) for c in CLIENTS]}
    script, module = _vault_files(vault)
    if not script.is_file():
        raise SohbetError('no_entry', 'Bu kasada beyin.py yok: ' + str(script) + '. Kasayı install_v3.py ile kur.')
    if not module.is_file():
        raise SohbetError('no_server', 'Bu kasanın Beyin sürümünde sohbet sunucusu yok; önce kasayı güncelle.')
    python, rejected = find_python()
    if python is None:
        raise SohbetError('no_python', 'Python 3.11 ya da daha yenisi bulunamadı; hiçbir istemciye kayıt yapılmadı. '
                          'Python 3.11+ kur, sonra yeniden dene.')
    results = []
    with _lock_unless(plan, _state_lock, state):
        record = _read_record(state)
        _guard(vault, record)
        for client in dict.fromkeys(clients):
            row = {'client': client, 'label': LABELS[client]}
            results.append(row)
            try:
                _install_one(row, client, vault, state, record, python, name, replace, force, plan, mode)
            except _Refused as exc:
                row.update(action='refused', reason=exc.reason, **exc.detail)
            row.setdefault('entry', entry_for(vault, python['path'], _read_only_for(client, mode)))
    refused = [r for r in results if r['action'] in ('refused', 'error')]
    status = 'planned' if plan else ('installed' if not refused else ('partial' if len(refused) < len(results) else 'refused'))
    return {'command': 'kur', 'status': status, 'python': python['path'], 'python_version': python['version'],
            'clients': results}


def _read_only_for(client, mode, current=MISSING, owner='absent', previous=None, recorded_sha=None):
    """Whether to register without capture.

    An explicit flag in this run decides. Otherwise Codex is read-only (its config is shared with
    coding sessions) unless this version's ledger records the person's --yakala for exactly this
    entry; an entry's own arguments are no evidence of a choice, and an old ledger records none.
    The other clients default to capture and keep a read-only setting of ours."""
    if mode == 'salt':
        return True
    if mode == 'yakala':
        return False
    if client == 'codex':
        chosen = (owner == 'mine' and recorded_sha is not None and previous is not None
                  and not previous.get('old') and previous.get('read_only') is False)
        return not chosen
    return owner in ('mine', 'changed') and read_only_of(current)


_SETTLED = ('absent', 'other', 'foreign')  # the recorded entry is verifiably no longer ours


def _install_one(row, client, vault, state, record, python, name, replace, force, plan, mode):
    previous = record['entries'].get(client)
    if previous is not None and name is not None and previous['name'] != name:
        if _recorded_state(client, previous, vault) not in _SETTLED:
            raise _Refused('other_name', recorded=previous['name'])
    name = name or (previous or {}).get('name') or DEFAULT_NAME
    row['name'] = name
    path, _candidates = choose_config(client)
    row['file'] = str(path)
    if previous is not None and previous['file'] != str(path):
        # The old file may still hold a live entry, or be unreadable now: never abandon it.
        if _recorded_state(client, previous, vault) not in _SETTLED:
            raise _Refused('other_config', recorded_file=previous['file'])
        previous = None
    with _lock_unless(plan, _config_lock, path):
        old, snapshot = _read(path, repair=not plan)
        doc = _document(client, old)
        recorded_sha = previous['sha256'] if previous is not None and previous['name'] == name else None
        owner, _registered, current = _owner(client, doc, name, vault, recorded_sha)
        row['entry_state'] = owner
        if owner in ('foreign', 'unmarked'):
            raise _Refused(owner)
        if owner == 'other' and not replace:
            raise _Refused('other')
        if owner == 'changed' and not force:
            raise _Refused('changed')
        read_only = _read_only_for(client, mode, current, owner, previous, recorded_sha)
        entry = entry_for(vault, python['path'], read_only)
        row.update(entry=entry, read_only=read_only)
        fields = {'file': str(path), 'name': name, 'sha256': entry_sha(entry), 'python': entry['command'],
                  'python_version': python['version'], 'python_id': python.get('identity'), 'read_only': read_only}
        if owner == 'mine' and current == entry:
            row['action'] = 'unchanged'
            fresh = previous is not None and not previous.get('old') and all(
                previous.get(k) == v for k, v in fields.items() if k != 'file')
            if not plan and not fresh:
                record['vault'] = vault
                # Adopted or from an old ledger: kaldir removes the entry and keeps the file.
                kept = previous if previous is not None and not previous.get('old') else {'file_state': 'present'}
                record['entries'][client] = dict(kept, **fields, at=_now())
                _write_record(state, record)
            return
        text, extra = _changed_text(doc, client, name, entry)
        row['action'] = 'add' if owner == 'absent' else 'update'
        if plan:
            return
        before = copy.deepcopy(record)
        if owner == 'absent':
            how = dict(extra, **_file_state(old))  # how this kur added it, so kaldir undoes exactly that
        else:
            # An update in place keeps how the entry was first added; another vault's entry has no such note.
            same = previous is not None and previous['name'] == name
            how = {k: v for k, v in (previous or {}).items()
                   if same and k in ('toml_prefix', 'created_parent', 'file_state', 'empty_text')}
            how.setdefault('file_state', 'present')
        record['vault'] = vault
        record['entries'][client] = dict(how, **fields, at=_now())
        _write_record(state, record)  # before the client file: an interrupted kur stays removable
        try:
            backup = _commit(path, old, snapshot, text)
        except (_Changed, OSError) as exc:
            record.clear()
            record.update(before)
            _write_record(state, record)
            if isinstance(exc, _Changed):
                raise _Refused('changed_during') from None
            if isinstance(exc, _Partial):
                raise _Refused('partial') from None
            row.update(action='error', reason='write_failed', error=_plain(str(exc))[:200])
            return
    row['backup'] = str(backup) if backup else None
    row['action'] = 'added' if owner == 'absent' else 'updated'


def _recorded_state(client, row, vault):
    """How the recorded entry looks now in the recorded file; 'unreadable' when that cannot be told."""
    try:
        old, _ = _read(row['file'])
        return _owner(client, _document(client, old), row['name'], vault, row['sha256'])[0]
    except _Refused:
        return 'unreadable'


# --- kaldir ----------------------------------------------------------------------------------

def uninstall(vault, state, clients=None, name=None, force=False, plan=False):
    vault = kapi._real(vault)
    if name is not None:
        _check_name(name)
    results = []
    with _lock_unless(plan, _state_lock, state):
        record = _read_record(state)
        _guard(vault, record)
        chosen = list(dict.fromkeys(clients or record['entries']))
        for client in chosen:
            row = {'client': client, 'label': LABELS[client]}
            results.append(row)
            try:
                _uninstall_one(row, client, vault, state, record, name, force, plan)
            except _Refused as exc:
                row.update(action='refused', reason=exc.reason, **exc.detail)
    refused = [r for r in results if r['action'] in ('refused', 'error')]
    if plan:
        status = 'planned'
    elif not results:
        status = 'nothing'
    else:
        status = 'uninstalled' if not refused else ('partial' if len(refused) < len(results) else 'refused')
    return {'command': 'kaldir', 'status': status, 'clients': results}


def _uninstall_one(row, client, vault, state, record, name, force, plan):
    previous = record['entries'].get(client)
    if previous is not None:
        path, name = Path(previous['file']), previous['name']
    else:
        path, _ = choose_config(client)
        name = name or DEFAULT_NAME
    row.update(file=str(path), name=name)
    with _lock_unless(plan, _config_lock, path):
        if not _exists(path):
            row['action'] = 'absent'
            _forget(state, record, client, plan)
            return
        old, snapshot = _read(path, repair=not plan)
        doc = _document(client, old)
        owner, _registered, _entry = _owner(client, doc, name, vault, previous['sha256'] if previous else None)
        row['entry_state'] = owner
        if owner in _SETTLED:
            # Our entry is gone; whatever holds the name now is not ours to remove.
            row['action'] = 'absent' if owner == 'absent' else 'not_ours'
            _forget(state, record, client, plan)
            return
        if owner == 'unmarked':
            raise _Refused('unmarked')
        if owner == 'changed' and not force:
            raise _Refused('changed')
        text, _ = _changed_text(doc, client, name, None, previous)
        row['action'] = 'remove'
        if plan:
            return
        try:
            backup = _commit(path, old, snapshot, text)
        except _Changed:
            raise _Refused('changed_during') from None
        except _Partial:
            raise _Refused('partial') from None
        except OSError as exc:
            row.update(action='error', reason='write_failed', error=_plain(str(exc))[:200])
            return
    row.update(action='removed', backup=str(backup) if backup else None, deleted=text is None)
    _forget(state, record, client, plan)


def _forget(state, record, client, plan):
    if plan or client not in record['entries']:
        return
    record['entries'].pop(client)
    _write_record(state, record)


# --- durum -----------------------------------------------------------------------------------

_PRINTABLE = re.compile(r'[\x00-\x1f\x7f-\x9f\u2028\u2029]')


def _plain(value, limit=200):
    return _PRINTABLE.sub(' ', str(value))[:limit]


# The start record is written by the server module (another lane); these mirror its own checks so
# durum shows only what that writer could have written.
_START_LIMIT = 16 * 1024
_START_AT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)')
_START_FIELDS = {
    'name': re.compile(r'[A-Za-z0-9][A-Za-z0-9._ -]{0,63}'),
    'client_version': re.compile(r'[A-Za-z0-9][A-Za-z0-9.+_-]{0,39}'),
    'protocol': re.compile(r'\d{4}-\d{2}-\d{2}'),
    'version': re.compile(r'(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})'),
}
SESSION_VARIABLES = ('CLAUDE_CODE_SESSION_ID', 'ANTIGRAVITY_CONVERSATION_ID', 'PI_SESSION_ID',
                     'BEYIN_V3_SESSION_ID', 'CODEX_THREAD_ID')


def _read_start(path):
    """The record's bytes: a regular file, opened without following a link, at most 16 KiB."""
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise OSError('not a regular file')
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
                 | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(fd, 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError('not a regular file')
        data = source.read(_START_LIMIT + 1)
    if len(data) > _START_LIMIT:
        raise OSError('too large')
    return data


def last_start(state):
    """The server's own note of its last start, reduced to fields that pass the writer's grammar
    and carry nothing the secret filter recognises; anything else is left out."""
    path = Path(state).joinpath(*LAST_START)
    try:
        data = json.loads(_read_start(path).decode('utf-8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {'unreadable': True}
    if not isinstance(data, dict) or data.get('schema') != 1:
        return {'unreadable': True}
    import beyin_v3_secrets as secrets

    def pick(value, pattern):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            return None
        try:
            return None if secrets.redact(value, state)[1] else value
        except (ValueError, OSError):
            return None

    client = data.get('client') if isinstance(data.get('client'), dict) else {}
    python = data.get('python')
    scrubbed = data.get('scrubbed') if isinstance(data.get('scrubbed'), list) else []
    return {'at': pick(data.get('at'), _START_AT),
            'client': {'name': pick(client.get('name'), _START_FIELDS['name']),
                       'version': pick(client.get('version'), _START_FIELDS['client_version'])},
            'protocol': pick(data.get('protocol'), _START_FIELDS['protocol']),
            'python': python if _native_absolute(python) and len(python) <= 1024 and not _PRINTABLE.search(python) else None,
            'version': pick(data.get('version'), _START_FIELDS['version']),
            'scrubbed': sorted({name for name in scrubbed if name in SESSION_VARIABLES})}


def status(vault, state, clients=None):
    vault = kapi._real(vault)
    try:
        record = _read_record(state)
        record_problem = None
    except SohbetError as exc:
        # Without a trustworthy ledger nothing is "ours": no entry is probed or reported as healthy.
        record, record_problem = {'vault': None, 'entries': {}}, exc.code
    if record_problem is None and kapi._other_installed_vault(record.get('vault'), Path(vault)):
        record_problem = 'other_vault'
        record = {'vault': None, 'entries': {}}
    rows = [_status_one(client, vault, record) for client in clients or CLIENTS]
    return {'command': 'durum', 'status': 'record_problem' if record_problem else 'ok',
            'record': record_problem or 'ok', 'clients': rows, 'last_start': last_start(state)}


def _status_one(client, vault, record):
    previous = record['entries'].get(client)
    row = {'client': client, 'label': LABELS[client], 'recorded': previous is not None}
    try:
        candidates = config_candidates(client)
    except _Refused as exc:
        return dict(row, candidates=[], state=exc.reason, **exc.detail)
    row['candidates'] = [{'file': str(p), 'exists': _exists(p)} for p in candidates]
    if previous is not None:
        path = Path(previous['file'])
        row['recorded_at'] = previous.get('at')
    else:
        try:
            path, _ = choose_config(client)
        except _Refused as exc:
            return dict(row, state=exc.reason, **exc.detail)
    name = previous['name'] if previous else DEFAULT_NAME
    row.update(file=str(path), name=name)
    if not _exists(path):
        return dict(row, state='no_file', entry_state='absent')
    try:
        old, _ = _read(path)
        owner, registered, entry = _owner(client, _document(client, old), name, vault,
                                          previous['sha256'] if previous else None)
    except _Refused as exc:
        return dict(row, state=exc.reason, **exc.detail)
    row.update(state='ok', entry_state=owner)
    if registered is None:
        return row
    row['this_vault'] = owner in ('mine', 'changed', 'unmarked')
    if not row['this_vault']:
        return row  # another vault's entry: none of its paths are touched or run
    script, module = _vault_files(vault)  # this vault's own files, not the config's spelling of them
    row.update(entry_script=script.is_file(), server_module=module.is_file(), read_only=read_only_of(entry))
    row['python'] = _status_python(entry, previous, owner)
    if client == 'codex':
        row['marked'] = owner != 'unmarked'
    return row


def _status_python(entry, previous, owner):
    """What is known about the interpreter, without running anything: durum executes nothing.

    It reports the interpreter kur probed and recorded, whether that path still exists, and
    whether its recorded identity (real path, size, modification time) still matches. Matching
    metadata is not proof of unchanged contents, so the state says only that it looks the same;
    kur is the one step that runs an interpreter, and only one it chose itself."""
    command = entry.get('command') if isinstance(entry, dict) else None
    result = {'path': command if isinstance(command, str) else None, 'state': 'unverified', 'version': None}
    if previous is not None and previous.get('old') and owner == 'mine':
        return dict(result, state='old_record')
    if previous is None or owner != 'mine' or command != previous.get('python'):
        return result
    result['version'] = previous.get('python_version')
    if not os.path.lexists(command):
        return dict(result, state='missing')
    if _store_stub(command):
        return dict(result, state='store_stub')
    identity = previous.get('python_id')
    if identity is None or python_identity(command) != identity:
        return dict(result, state='replaced')
    return dict(result, state='recorded')


# --- output ----------------------------------------------------------------------------------

def _snippet(client, name, entry):
    if entry is None:
        return []
    if client == 'codex':
        return ['  ' + line for line in toml_block(name, entry).splitlines()[1:-1]]
    text = json.dumps({'mcpServers': {name: entry}}, indent=2, ensure_ascii=False)
    return ['  ' + line for line in text.splitlines()]


_REASONS = {
    'unsupported': 'Bu işletim sisteminde Claude Desktop için bilinen bir ayar dosyası yok.',
    'not_found': 'Bu bilgisayarda bulunamadı (ayar klasörü yok: {folder}). İstemciyi bir kez açıp kapat, sonra yeniden dene.',
    'ambiguous': 'Birden çok olası ayar dosyası var ve istemcinin hangisini okuduğu bilinmiyor; hiçbirine dokunulmadı: '
                 '{files}. Kaydı istemcinin kullandığı dosyaya elle ekle.',
    'unreadable': 'Ayar dosyası okunamadı; dokunulmadı.',
    'too_big': 'Ayar dosyası 8 MB\'tan büyük; dokunulmadı.',
    'invalid': 'Ayar dosyası okunabilir bir biçimde değil (bozuk ya da yarım); dokunulmadı. Önce istemcide düzelt.',
    'not_object': 'Ayar dosyası beklenen biçimde değil (en dışta bir JSON nesnesi yok); dokunulmadı.',
    'shape': 'Sunucu listesi beklenen biçimde yazılmamış (satır içi tablo, noktalı anahtar ya da başka bir yapı); '
             'dokunulmadı. Kaydı elle ekle.',
    'duplicate': 'Aynı anahtar dosyada birden çok kez geçiyor; dokunulmadı.',
    'foreign': '"{name}" adını başka bir sunucu kullanıyor; dokunulmadı. Başka bir ad seç: --ad beyin-kasa',
    'other': '"{name}" adı başka bir Beyin kasasına kayıtlı. Bu kasayla değiştirmek için --replace ekle.',
    'changed': '"{name}" kaydı bu kasanın ama elle değiştirilmiş; dokunulmadı. Yine de yapmak için --zorla ekle.',
    'other_name': 'Bu kasa bu istemcide zaten "{recorded}" adıyla kayıtlı. Önce: beyin.py sohbet kaldir --istemci {client}',
    'other_config': 'Bu istemcinin önceki kaydı başka bir ayar dosyasında: {recorded_file}. '
                    'Önce: beyin.py sohbet kaldir --istemci {client}',
    'unmarked': 'Kayıt Beyin işaret satırları olmadan duruyor (dosyayı başka bir araç yeniden yazmış olabilir); '
                'metin olarak güvenle değiştirilemez, dokunulmadı. [mcp_servers.{name}] tablosunu elle düzenle.',
    'verify': 'Değişiklik dosyanın geri kalanını aynı bırakmıyordu; dokunulmadı. Kaydı elle ekle.',
    'changed_during': 'Ayar dosyası bu işlem sürerken değişti (istemci açık olabilir); dokunulmadı. '
                      'İstemciyi tamamen kapatıp yeniden dene.',
    'write_failed': 'Ayar dosyası yazılamadı; olduğu gibi kaldı.',
    'hardlink': 'Ayar dosyasının başka bir adı daha var (sabit bağlantı); bütün adlarıyla güvenle değiştirilemez, '
                'dokunulmadı. Kaydı elle ekle.',
    'relative_home': '{variable} tam bir yol değil; ayar dosyasının yeri belirsiz, dokunulmadı.',
    'partial': 'Ayar dosyası oluşturulurken hata oldu ve yarım kalan dosya geri alınamadı: {file}. '
               'Bu dosyayı sil, sonra yeniden dene.',
}

_MANUAL = ('ambiguous', 'shape', 'verify', 'invalid', 'hardlink')

_ENTRY_WORDS = {'absent': 'kayıt yok', 'mine': 'bu kasanın kaydı', 'changed': 'bu kasanın kaydı, elle değiştirilmiş',
                'other': 'başka bir Beyin kasasının kaydı', 'foreign': 'bu adla başka bir sunucu var',
                'unmarked': 'bu kasanın kaydı, ama Beyin işaret satırları olmadan'}

_PYTHON_WORDS = {'runs': 'çalışıyor', 'missing': 'bulunamadı', 'too_old': 'sürümü 3.11\'den eski',
                 'store_stub': 'Microsoft Store yer tutucusu', 'not_absolute': 'tam yol değil', 'fails': 'çalışmadı',
                 'unverified': 'doğrulanmadı: kayıt kur\'un yazdığıyla aynı değil',
                 'replaced': 'dosya kur\'dan sonra değişmiş (güncelleme olabilir)',
                 'recorded': 'kur\'un doğruladığı; dosya yerinde ve kayıttaki haliyle aynı görünüyor',
                 'old_record': 'eski kayıt, kur\'u yeniden çalıştır'}

_MODE = {True: 'salt okunur, yakala kapalı', False: 'yakala açık'}

# Who else reads the same file, told only for the clients actually written.
_SHARED = {'claude': 'Claude Desktop kaydı uygulamanın Code sekmesindeki kod oturumlarında da görünür.',
           'codex': 'Codex kaydı ChatGPT masaüstü uygulaması, Codex CLI ve IDE eklentisinde de görünür; '
                    'yakala orada varsayılan olarak kapalıdır (açmak için --yakala).'}


def _reason(row):
    detail = dict(row)
    detail['files'] = ', '.join(row.get('files') or ())
    try:
        return _REASONS[row['reason']].format(**detail)
    except (KeyError, IndexError):
        return row.get('reason', '')


def _lines(result):
    command = result['command']
    lines = []
    if command == 'kur' and result['status'] == 'listed':
        lines.append('Hiçbir istemciye kayıt yapılmadı. Bulunan istemciler:')
        for row in result['clients']:
            if 'file' in row:
                lines.append('- ' + row['label'] + ': ' + row['file'] + ('' if row['exists'] else ' (dosya yok, kur oluşturur)'))
            else:
                lines.append('- ' + row['label'] + ': ' + _reason(dict(row, reason=row['state'])))
        lines.append('Kaydetmek için istemciyi adıyla seç, örneğin: beyin.py sohbet kur --istemci claude')
        lines.append('Seçenekler: --istemci claude, codex, antigravity (birden çok kez yazılabilir); '
                     'önce görmek için --plan.')
        return lines
    if command == 'kur':
        words = {'add': 'eklenecek', 'update': 'güncellenecek', 'added': 'eklendi', 'updated': 'güncellendi',
                 'unchanged': 'zaten kayıtlı, değişiklik yok'}
        lines.append('Plan (hiçbir şey yazılmadı):' if result['status'] == 'planned' else 'Sohbet kaydı:')
        lines.append('Python: ' + result['python'] + ' (' + str(result['python_version']) + ')')
        for row in result['clients']:
            head = '- ' + row['label'] + (' [' + row['name'] + ']' if row.get('name') else '')
            if row['action'] in words:
                mode = ' [' + _MODE[row['read_only']] + ']' if 'read_only' in row else ''
                lines.append(head + ': ' + words[row['action']] + mode + (' (' + row['file'] + ')' if row.get('file') else ''))
                if row.get('backup'):
                    lines.append('  Önceki dosyanın yedeği: ' + row['backup'])
            else:
                lines.append(head + ': ' + _reason(row))
                if row.get('error'):
                    lines.append('  Hata: ' + row['error'])
                if row.get('reason') in _MANUAL:
                    lines.append('  Elle eklenecek kayıt:')
                    lines.extend(_snippet(row['client'], row.get('name') or DEFAULT_NAME, row.get('entry')))
        written = [row for row in result['clients'] if row['action'] in ('added', 'updated')]
        if written:
            lines.append('Değişikliğin geçmesi için şu istemcileri tamamen kapatıp yeniden aç (yalnız pencereyi '
                         'kapatmak yetmez): ' + ', '.join(row['label'] for row in written) + '.')
            lines.extend(_SHARED[row['client']] for row in written if row['client'] in _SHARED)
            lines.append('Geri almak için: beyin.py sohbet kaldir')
        return lines
    if command == 'kaldir':
        words = {'remove': 'silinecek', 'removed': 'silindi', 'absent': 'kayıt zaten yok',
                 'not_ours': 'bu addaki kayıt artık bu kasanın değil, dokunulmadı'}
        if not result['clients']:
            return ['Bu kasanın kayıtlı bir sohbet sunucusu yok; hiçbir şey değişmedi.']
        lines.append('Plan (hiçbir şey yazılmadı):' if result['status'] == 'planned' else 'Sohbet kaydı kaldırma:')
        for row in result['clients']:
            head = '- ' + row['label'] + (' [' + row['name'] + ']' if row.get('name') else '')
            if row['action'] in words:
                lines.append(head + ': ' + words[row['action']] + (' (' + row['file'] + ')' if row.get('file') else ''))
                if row.get('deleted'):
                    lines.append('  Dosyayı kur oluşturmuştu ve içinde başka bir şey yoktu; dosya da silindi.')
                if row.get('backup'):
                    lines.append('  Önceki dosyanın yedeği: ' + row['backup'])
            else:
                lines.append(head + ': ' + _reason(row).replace('Yine de yapmak için', 'Yine de silmek için'))
                if row.get('error'):
                    lines.append('  Hata: ' + row['error'])
        done = [row['label'] for row in result['clients'] if row['action'] == 'removed']
        if done:
            lines.append('Şu istemcileri tamamen kapatıp yeniden aç: ' + ', '.join(done) + '.')
        return lines
    # durum
    if result['record'] == 'too_new':
        lines.append('Sohbet kurulum kaydı daha yeni bir Beyin sürümünden; önce kasayı güncelle.')
    elif result['record'] == 'unreadable':
        lines.append('Sohbet kurulum kaydı okunamadı.')
    elif result['record'] == 'other_vault':
        lines.append('Sohbet kurulum kaydı başka bir kasaya ait. Bu kopyayı kendi durum klasörüyle kur.')
    for row in result['clients']:
        lines.append(row['label'] + ':')
        if len(row['candidates']) > 1:
            for candidate in row['candidates']:
                lines.append('  Olası ayar dosyası: ' + candidate['file'] + (' (var)' if candidate['exists'] else ' (yok)'))
        if row.get('file'):
            lines.append('  Ayar dosyası: ' + row['file'])
        if row['state'] not in ('ok', 'no_file'):
            lines.append('  ' + _reason(dict(row, reason=row['state'], name=row.get('name', DEFAULT_NAME))))
            continue
        if row['state'] == 'no_file':
            lines.append('  Ayar dosyası yok; kayıt yok.')
            continue
        unrecorded = not row['recorded'] and row['entry_state'] in ('mine', 'changed', 'unmarked')
        lines.append('  Kayıt "' + row['name'] + '": ' + _ENTRY_WORDS[row['entry_state']] +
                     (' (kayıt defterinde ' + str(row['recorded_at']) + ')' if row.get('recorded_at') else '') +
                     (' (kur\'un kayıt defterinde yok)' if unrecorded else ''))
        if 'this_vault' in row:
            lines.append('  Kayıtlı kasa bu kasa: ' + ('evet' if row['this_vault'] else 'hayır'))
        if 'entry_script' in row:
            lines.append('  beyin.py: ' + ('var' if row['entry_script'] else 'yok') +
                         '; sohbet sunucusu modülü: ' + ('var' if row['server_module'] else 'yok'))
            lines.append('  Mod: ' + _MODE[row['read_only']])
        if row.get('python'):
            probe = row['python']
            text = '  Python: ' + _plain(probe['path']) + ' (' + _PYTHON_WORDS[probe['state']]
            text += (', ' + probe['version'] + ')') if probe.get('version') else ')'
            lines.append(text)
            if probe['state'] == 'unverified':
                lines.append('  Kaydı bu kasadan yeniden yazmak için: beyin.py sohbet kur --istemci ' + row['client'] +
                             (' --zorla' if row['entry_state'] == 'changed' else ''))
            elif probe['state'] != 'recorded':
                lines.append('  Yeniden kaydet: beyin.py sohbet kur --istemci ' + row['client'])
        if row.get('marked') is False:
            lines.append('  Uyarı: kayıt Beyin işaret satırları olmadan duruyor; kaldir onu elle silmeni isteyecek.')
        if row['entry_state'] == 'mine' and row.get('this_vault') and not row.get('server_module'):
            lines.append('  Sohbet sunucusu modülü yok; kasayı güncelle ya da kaydı kaldır.')
    # One server, whichever client started it last: shown once, apart from the client list.
    lines.append('')
    start = result.get('last_start')
    if start is None:
        lines.append('Sunucunun son başlatılması: kayıt yok (sunucu bu kasayla hiç başlamamış).')
    elif start.get('unreadable'):
        lines.append('Sunucunun son başlatılması: kayıt okunamadı.')
    else:
        client = start['client']
        who = ' '.join(v for v in (client.get('name'), client.get('version')) if v) or 'bilinmeyen istemci'
        parts = [start['at'] or 'zamanı okunamadı', 'başlatan ' + who]
        if start['protocol']:
            parts.append('protokol ' + start['protocol'])
        if start['version']:
            parts.append('Beyin ' + start['version'])
        lines.append('Sunucunun son başlatılması (hangi istemciden olursa olsun): ' + ', '.join(parts))
        if start['scrubbed']:
            lines.append('  Başlarken kaldırılan oturum değişkenleri: ' + ', '.join(start['scrubbed']))
    return lines


def _print(text, stream):
    try:
        print(text, file=stream)
    except UnicodeEncodeError:  # a legacy console code page: keep the line, lose the letters
        encoding = getattr(stream, 'encoding', None) or 'ascii'
        print(text.encode(encoding, 'replace').decode(encoding), file=stream)


def main(argv, vault, state, as_json=False):
    """argv[0] is one of 'kur', 'kaldir', 'durum'. Prints for a person in Turkish, or JSON with
    --json. Returns the exit code."""
    parser = argparse.ArgumentParser(prog='beyin.py sohbet', description='Sohbet sunucusunu masaüstü istemcilere kaydet')
    sub = parser.add_subparsers(dest='komut', required=True)
    setup = sub.add_parser('kur', help='Sohbet sunucusunu seçilen istemcilerin ayarına yaz')
    setup.add_argument('--istemci', action='append', choices=CLIENTS, help='Bu istemci (tekrarlanabilir)')
    setup.add_argument('--ad', help='Sunucu adı (varsayılan: beyin)')
    setup.add_argument('--replace', action='store_true', help='Aynı addaki başka bir kasanın kaydını değiştir')
    setup.add_argument('--zorla', action='store_true', help='Elle değiştirilmiş kaydın üzerine yaz')
    setup.add_argument('--plan', action='store_true', help='Ne değişeceğini göster, hiçbir şey yazma')
    modes = setup.add_mutually_exclusive_group()
    modes.add_argument('--salt-okunur', dest='mode', action='store_const', const='salt',
                       help='Yalnız okuma araçları; yakala kapalı (Codex için varsayılan)')
    modes.add_argument('--yakala', dest='mode', action='store_const', const='yakala',
                       help='Yakala açık (Claude Desktop ve Antigravity için varsayılan)')
    teardown = sub.add_parser('kaldir', help='kur\'un yazdığı kayıtları sil')
    teardown.add_argument('--istemci', action='append', choices=CLIENTS)
    teardown.add_argument('--ad', help='Kayıt defterinde olmayan bir kaydın adı (varsayılan: beyin)')
    teardown.add_argument('--zorla', action='store_true', help='Elle değiştirilmiş kaydı da sil')
    teardown.add_argument('--plan', action='store_true')
    show = sub.add_parser('durum', help='İstemcilerdeki kayıt, Python ve son başlatma')
    show.add_argument('--istemci', action='append', choices=CLIENTS)
    for each in (setup, teardown, show):
        each.add_argument('--json', action='store_true', help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    as_json = as_json or args.json
    try:
        if args.komut == 'kur':
            result = install(vault, state, args.istemci, args.ad, args.replace, args.zorla, args.plan, args.mode)
        elif args.komut == 'kaldir':
            result = uninstall(vault, state, args.istemci, args.ad, args.zorla, args.plan)
        else:
            result = status(vault, state, args.istemci)
    except SohbetError as exc:
        if as_json:
            print(json.dumps({'error': exc.code, 'message': str(exc)}, ensure_ascii=True))
        else:
            _print(str(exc), sys.stderr)
        return 1
    if as_json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        _print('\n'.join(_lines(result)), sys.stdout)
    planned_refusal = any(row.get('action') in ('refused', 'error') for row in result.get('clients', ()))
    return 1 if result['status'] in ('partial', 'refused', 'record_problem') or planned_refusal else 0
