"""Local hygiene reports and opt-in hook signals (after MrMerkus/MMS); human lines are ASCII Turkish.

No model call, no network, and nothing is written inside the vault: only cooldown markers, the touch
log and the settings files, under the runtime state. Reports never move a note: records are keyed by
source path, so a move would orphan their history.

The choices live in `<state>/hygiene.json`, never in `.beyin-preferences.json`: an older release
rejects unknown preference keys, so a rollback would break its doctor and hooks.

Folder names are Turkish, may carry an emoji or number prefix and can arrive NFD-encoded from macOS or
iCloud: fold them (NFC, Turkish İ/ı, ASCII) before any word match, or a rule silently stops applying.
"""
from contextlib import suppress
import codecs
from datetime import datetime
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unicodedata

_MODULE_DIR = str(Path(__file__).resolve().parent)
if _MODULE_DIR not in sys.path:
    sys.path.insert(0, _MODULE_DIR)
# Compatibility exports used by the sync/bridge/projection modules and Yakala checks.
try:
    from beyin_v3_files import write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)
from beyin_v3 import SENSITIVE_WORDS, sensitive_fold as fold, sensitive_excluded, sensitive_source
try:
    from beyin_v3 import iso_date_text
except ImportError:  # a 3.36.0 beyin_v3.py beside this file (interrupted update, rollback)
    def iso_date_text(value):
        return value
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

# Companion memory grows by design and companion-compact shortens it: exempt from every scan here.
DEFAULT_COMPANION = '🔮 850-Companion'

SETTINGS_FILE = 'hygiene.json'
SETTINGS_DEFAULTS = {'word_cap_warning': False, 'max_words': 500, 'folder_questions': False, 'promotion': False}
MAX_WORDS_RANGE = (10, 100000)
# Its own file: a release before it rejects unknown hygiene.json keys and would read every signal as off.
INBOX_SETTINGS_FILE = 'inbox-report.json'
INBOX_DEFAULTS = {'enabled': False, 'max_items': 10, 'max_days': 7, 'folders': []}
INBOX_RANGES = {'max_items': (1, 100000), 'max_days': (1, 3650)}
INBOX_MAX_FOLDERS = 20
# Without a folder list, the folded words of a top-level name decide: "📥 000-Inbox", "GelenKutusu".
# "gelen" alone is an ordinary word ("Gelen Belgeler"), so only the phrase counts.
INBOX_WORDS = _pattern(r'(?:inbox|inboxes|gelenkutusu|gelenkutum)')
# The folder's own note: "📥 Gelen Kutusu", "000-Inbox". Never a dated or numbered capture ("Inbox 2").
INDEX_NOTE = _pattern(r'[\W_]*(?:\d{1,3}[\W_]+)?(?:inbox|index|gelen[\W_]*kutusu)[\W_]*')
INBOX_FILE_LIMIT = 5000  # notes counted per inbox folder; the report says when it stopped early

# Machine views and archives grow without being read into context: exempt from the word cap.
CAP_EXCLUDED_DIRS = {'daily', 'knowledge', 'receipts', 'raw', 'tasks'}
ARCHIVE_WORDS = _pattern(r'(?:arsiv|archive|archives|arsivler)')
SKILL_OR_INDEX = _pattern(r'(?i)(skill\.md|index\.md|indeks\.md)$')
# Matched against the folded words of a top-level name, so "📋 Templates" and "📦 900-Archive" are
# skipped too. Generic product names only: a personal vault layout never enters the code.
SORU_SKIP_DIRS = _pattern(r'(?:daily|knowledge|receipts|tasks|notes|nodes|node_modules|raw|tmp|out|output|bin|'
                            r'log|logs|scripts|tests|docs|templates?|sablon|sablonlar|attachments?|ekler|'
                            r'inbox|archives?|arsiv|arsivler)')
# Kasa-class folders (sensitive_excluded) hold personal or financial content that must never reach the
# session context through these channels: skipped at any depth, as in sync. boundary() names the
# top-level ones; doctor only counts the deeper ones, whose path can tell too much.

# Directories a walk must never descend into: they are code, not notes.
CODE_DIRS = {'node_modules', 'venv', '.venv', '__pycache__'}
WALK_LIMIT = 20000  # directories; a doctor report must stay bounded on any vault
SHALLOW_LIMIT = 2000  # direct children stat'ed per folder on the SessionStart path
DEFAULT_CAP = 500
# Outside the companion (projects/<proje>/Threads.md) they get archive advice instead of split advice.
HANDOFF_NAMES = {'threads.md', 'last-session.md'}  # casefolded: Threads.MD is the same handoff file
FRONT = _pattern(r'\A---\r?\n.*?^---[ \t]*(?:\r?\n|\Z)', re.S | re.M)
FRONT_LIMIT = 1024 * 1024  # characters; a header that has not closed by here is not read further
# Codex reports apply_patch edits as tool_input.command; the file names are in the patch headers.
PATCH_PATHS = _pattern(r'(?m)^\*\*\* (?:Add File|Update File|Move to): (.+?)\s*$')
# A name shown in a hook notice may come from a shared vault or an archive: a line break in it would
# start a new, label-shaped line in the agent's context. json.dumps escapes the quote, the backslash
# and the ASCII controls; this class adds the C1 controls, line and paragraph separators, bidirectional
# controls, lone surrogates and invisible characters that can hide text. ZWJ and ZWNJ stay: emoji and
# some scripts need them.
DISPLAY_NAME_LIMIT = 160
_DISPLAY_ESCAPE = _pattern(r'[\x7f-\x9f\xad\u061c\u180e\u200b\u200e\u200f\u2028\u2029\u202a-\u202e'
                             r'\u2060-\u2064\u2066-\u206f\ufeff\ufff9-\ufffb\ud800-\udfff\U000e0000-\U000e007f]')
# The touch log is one row per line for str.splitlines(): a path loses every break it honours.
_ROW_BREAKS = _pattern(r'[\t\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]')


def display_name(value, limit=DISPLAY_NAME_LIMIT):
    """A vault folder or file name as one quoted, inert line for a hook notice.

    Over `limit` characters the middle is elided, so the folder and the file name both stay."""
    text = value if isinstance(value, str) else str(value)
    if len(text) > limit:
        keep = max(1, (limit - 3) // 2)
        text = text[:keep] + '...' + text[-keep:]
    return _DISPLAY_ESCAPE.sub(_escape_code_point, json.dumps(text, ensure_ascii=False))


def _escape_code_point(match):
    code = ord(match[0])
    return '\\u%04x' % code if code <= 0xFFFF else '\\U%08x' % code


def _name_words(name):
    return re.findall(r'[^\W\d_]+', fold(name))


def _nfc(name):
    return unicodedata.normalize('NFC', str(name))


def _archive(name):
    return any(ARCHIVE_WORDS.fullmatch(word) for word in _name_words(name))


def _skip_top_folder(name, companions):
    return (name.startswith('.') or name in CODE_DIRS or _nfc(name) in companions or sensitive_excluded(name) or
            SORU_SKIP_DIRS.fullmatch(fold(name)) is not None or
            any(SORU_SKIP_DIRS.fullmatch(word) for word in _name_words(name)))


def _settings(value, defaults, name):
    """value over defaults without its schema; an unknown key is refused."""
    if not isinstance(value, dict) or value.get('schema', 1) != 1 or value.keys() - defaults.keys() - {'schema'}:
        raise ValueError(name + ' settings accept only ' + ', '.join(sorted(defaults)))
    return {key: value.get(key, default) for key, default in defaults.items()}


def check_settings(value):
    """Validated hygiene settings; unknown keys, wrong types and out-of-range caps are refused."""
    result = _settings(value, SETTINGS_DEFAULTS, 'hygiene')
    for key in ('word_cap_warning', 'folder_questions', 'promotion'):
        if type(result[key]) is not bool:
            raise ValueError(f'hygiene {key} must be on or off')
    low, high = MAX_WORDS_RANGE
    if type(result['max_words']) is not int or not low <= result['max_words'] <= high:
        raise ValueError(f'max_words must be an integer between {low} and {high}')
    return result


def check_inbox_settings(value):
    """Validated inbox report settings; unknown keys, wrong types and out-of-range thresholds are refused."""
    result = _settings(value, INBOX_DEFAULTS, 'inbox report')
    if type(result['enabled']) is not bool:
        raise ValueError('inbox report must be on or off')
    folders = result['folders']
    if (not isinstance(folders, list) or len(folders) > INBOX_MAX_FOLDERS or
            any(not isinstance(name, str) for name in folders)):
        raise ValueError(f'inbox folders must be a list of at most {INBOX_MAX_FOLDERS} top-level folder names')
    for name in folders:
        if (not name.strip() or name != name.strip() or len(name) > 255 or '/' in name or '\\' in name or
                name.startswith('.') or sensitive_excluded(name)):
            raise ValueError('inbox folder must be one visible top-level folder name, not a kasa-class folder: ' +
                             repr(name))
    if len({fold(name) for name in folders}) != len(folders):
        raise ValueError('inbox folders repeat a name')
    result['folders'] = list(folders)
    for key, (low, high) in INBOX_RANGES.items():
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise ValueError(f'inbox {key} must be an integer between {low} and {high}')
    return result


def _read_checked(path, defaults, check):
    """(settings, valid): a missing file is the defaults; a damaged one too, reported and never rewritten."""
    if not path.exists() and not path.is_symlink():
        return dict(defaults), True
    try:
        if path.is_symlink():
            raise ValueError('symlink')
        return check(json.loads(path.read_text(encoding='utf-8-sig'))), True
    except (ValueError, OSError):
        return dict(defaults), False


def _save_checked(path, read, check, changes):
    current, valid = read(path.parent)
    if not valid:
        raise ValueError(path.name + ' in the runtime state is invalid; fix or remove it first')
    result = check(dict(current, **changes))
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, (json.dumps(dict(schema=1, **result), ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
    return result


def read_inbox_settings(state):
    return _read_checked(Path(state) / INBOX_SETTINGS_FILE, INBOX_DEFAULTS, check_inbox_settings)


def save_inbox_settings(state, changes):
    return _save_checked(Path(state) / INBOX_SETTINGS_FILE, read_inbox_settings, check_inbox_settings, changes)


def read_settings(state):
    """(settings, valid). Machine-local beside the runtime state, never in .beyin-preferences.json."""
    return _read_checked(Path(state) / SETTINGS_FILE, SETTINGS_DEFAULTS, check_settings)


def save_settings(state, changes):
    return _save_checked(Path(state) / SETTINGS_FILE, read_settings, check_settings, changes)


def _index_excluded(state, vault):
    """Predicate for vault-relative paths in a folder the user keeps out of the index (state/index.json, index-root.json).

    Without a state, a list or a valid file nothing is skipped.
    """
    if state is not None:
        try:
            from beyin_v3_index import exclusions, path_excluded, root_keys
            keys, report = exclusions(state, vault)
            rkeys = root_keys(report)
            return lambda source: path_excluded(source, keys, rkeys)
        except Exception:  # a report or a hook signal never fails on this setting
            pass
    return lambda source: False


def companion_names(vault, state=None):
    """Top-level folder names (NFC) that hold companion memory and stay fully exempt.

    The companion-bootstrap marker names the directory; without one, the template default and the name
    rule of the bootstrap (ending in 'companion' or 'echo') count.
    """
    from beyin_v3_companion import enabled
    if not enabled(vault):
        return set()
    names = {DEFAULT_COMPANION}
    try:
        marker = Path(state) / 'companion-bootstrap.json' if state else None
        if marker and marker.is_file():
            directory = json.loads(marker.read_text(encoding='utf-8')).get('directory')
            if isinstance(directory, str) and directory.strip():
                return {_nfc(directory.strip().replace('\\', '/').strip('/'))}
        for entry in Path(vault).iterdir():
            if entry.is_dir() and entry.name.casefold().endswith(('companion', 'echo')):
                names.add(entry.name)
    except (OSError, ValueError, AttributeError):
        pass
    return {_nfc(name) for name in names}


def _words(text):
    """Whitespace word count without the frontmatter block."""
    return len(FRONT.sub('', text.lstrip('\ufeff'), count=1).split())


def _front_lines(text):
    """The lines between the --- marks; None without a closed frontmatter block."""
    lines = text.splitlines()
    if lines and lines[0].lstrip('\ufeff').strip() == '---':
        for end in range(1, len(lines)):
            if lines[end].strip() == '---':
                return lines[1:end]
    return None


def read_head(path, encoding='utf-8-sig', size=4096):
    """The first `size` characters of a note, extended past its closing `---` when the frontmatter is longer.

    A body is never read whole: without frontmatter only `size` characters are read, and an
    unterminated header stops within twice FRONT_LIMIT.
    """
    with path.open(encoding=encoding, errors='replace') as handle:
        head = handle.read(size)
        if (head.splitlines() or [''])[0].lstrip('\ufeff').strip().startswith('---'):  # as _front_lines reads it
            while _front_lines(head) is None and len(head) < FRONT_LIMIT:
                chunk = handle.read(len(head))  # doubling keeps the repeated header check linear
                if not chunk:
                    return head
                head += chunk
            head += handle.read(size)  # the heading below the header may be the title
    return head


def _front_values(text, keys):
    """Folded frontmatter string values for keys, from JSON (what V3 writes) or flat YAML."""
    lines = _front_lines(text) or []
    header = '\n'.join(lines).strip()
    if header.startswith('{'):
        try:
            data = json.loads(header)
        except (ValueError, RecursionError):  # nested too deep: must not take the whole report down
            return {}
        return {key: fold(data[key]).strip() for key in keys if isinstance(data, dict) and isinstance(data.get(key), str)}
    found = {}
    for line in lines:
        match = re.fullmatch(r'([^\W\d][\w-]*):[ \t]*(.*)', line.rstrip())
        if match and match[1] in keys and match[1] not in found:
            value = flat_front_value(match[2])
            if value is not None:
                found[match[1]] = fold(value).strip()
    return found


def untitled(stem):
    """Obsidian's name for a new note. `Adsız 2` counts notes nobody named yet, not copies of `Adsız`."""
    return fold(stem) in ('adsiz', 'untitled')


def flat_front_value(value):
    """A one-line YAML value as text, read as sync reads it; None when sync would reject it.

    `title: C# notes` keeps its `#`: a comment needs whitespace before it.
    """
    from beyin_v3_sync import _parse_yaml_value
    if not value.strip():
        return ''
    try:
        parsed = _parse_yaml_value(value)
    except (ValueError, RecursionError):
        return None
    if isinstance(parsed, str):
        return parsed
    if parsed is None or isinstance(parsed, (list, dict)):
        return None
    # Numbers and booleans keep their written text: `trusted: false` stays 'false'.
    return re.split(r'(?:^|\s)#', value, maxsplit=1)[0].strip()


def private_note(text):
    """True for a note doctor counts without its name: private, or a header that cannot say so."""
    from beyin_v3_sync import parse
    try:
        front, _ = parse(text)
    except (TypeError, ValueError, RecursionError):
        return True
    return _private(front)


def _private(front):
    from beyin_v3 import effective_visibility
    return effective_visibility(front) not in ('public', 'internal')


def _grows_by_design(relative, text):
    """An archive or a closed record by its frontmatter, or a map `moc` writes: the word cap must not bite it."""
    from beyin_v3 import CLOSED_TASK_STATUSES, RETIRED_STATUSES, _status_word
    from beyin_v3_lint import is_moc
    values = _front_values(text, ('type', 'durum', 'status'))
    # Either field, in the words the core retires a note or closes a task with.
    words = {_status_word({'status': values[key]}) for key in ('durum', 'status') if values.get(key)}
    return values.get('type') == 'gecmis' or bool(words & (RETIRED_STATUSES | CLOSED_TASK_STATUSES)) or is_moc(
        relative, text)


def _excluded(relative, companions):
    from beyin_v3_source_paths import scan_skips_file, stamped_copy  # AGENTS.md and the like are no notes
    *folders, name = _nfc(relative).replace('\\', '/').split('/')
    return (scan_skips_file(name) or stamped_copy(name) or name in companions or
            SKILL_OR_INDEX.search(name) or
            any(part in CAP_EXCLUDED_DIRS or part in companions or _archive(part) or
                SKILL_OR_INDEX.search(part) or part in CODE_DIRS or part.startswith('.') or
                sensitive_excluded(part) for part in folders))


def _shallow_newest(folder, cutoff):
    """(newest mtime among the folder itself and its direct children, 0 when unreadable; whether it is empty).

    Deliberately shallow, for the SessionStart path: no rglob, stops at the first entry newer than the
    cutoff and after SHALLOW_LIMIT children, so a huge attachment folder cannot stall a hook. A folder
    newer than the cutoff is never called empty.
    """
    try:
        newest = folder.stat().st_mtime
        if newest > cutoff:
            return newest, False
        empty = True
        with os.scandir(folder) as entries:
            for entry in islice(entries, SHALLOW_LIMIT):
                empty = False
                newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                if newest > cutoff:
                    break
        return newest, empty
    except OSError:
        return 0, False


def edited_paths(payload, limit=5, include_deleted=False):
    """Vault candidates from one PostToolUse payload: Claude file_path/path, Codex apply_patch headers.

    The patch headers are relative to the session cwd. At most `limit` paths when bounded, in order.
    Deleted paths are opt-in: they prove an edit, but not a surviving knowledge note.
    """
    tool_input = payload.get('tool_input')
    if not isinstance(tool_input, dict):
        return []
    found = [value for value in (tool_input.get('file_path'), tool_input.get('path'), tool_input.get('notebook_path'))
             if isinstance(value, str) and value.strip()]
    command = tool_input.get('command')
    if isinstance(command, str) and '*** Begin Patch' in command:
        found += PATCH_PATHS.findall(command)
        if include_deleted:
            found += re.findall(r'(?m)^\*\*\* Delete File: (.+?)\s*$', command)
    cwd = payload.get('cwd')
    base = Path(cwd) if isinstance(cwd, str) and Path(cwd).is_absolute() else Path()
    paths = [base / value.strip() for value in found]  # an absolute value stays as it is
    return list(dict.fromkeys(path for path in paths if path.is_absolute()))[:limit]


def _vault_relative(vault, path):
    try:
        return Path(path).resolve().relative_to(Path(vault).resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _in_captured_files(vault, relative):
    import beyin_v3_sync
    # An older one beside this file (interrupted update, rollback) does not have it.
    captured = getattr(beyin_v3_sync, '_captured_files', None)
    if not captured:
        return False
    root = Path(vault).resolve()
    return any(captured(str(root / parent)) for parent in Path(relative).parents[:-1])


def file_over_cap(vault, path, cap=DEFAULT_CAP, state=None):
    """(words, over) for one Markdown file, or None when this file is not measured."""
    path = Path(path)
    if path.is_symlink() or path.suffix.lower() != '.md':  # a link has no body of its own to cap
        return None
    relative = _vault_relative(vault, path)
    from beyin_v3_companion import enabled
    if path.name.casefold() in HANDOFF_NAMES and not enabled(vault):
        return None
    if (relative is None or _excluded(relative, companion_names(vault, state))
            or _index_excluded(state, vault)(relative) or _in_captured_files(vault, relative)):
        return None
    try:
        text = note_text(path.read_bytes())
    except (OSError, ValueError):
        return None
    if _grows_by_design(relative, text):
        return None
    words = _words(text)
    return words, words > cap


def cap_scan(vault, cap=DEFAULT_CAP, limit=20, state=None):
    """Over-cap user notes across the vault. Informational; the doctor runs it only when opted in.

    Doctor output reaches agents, so a private note is counted (`over_private_count`), never named.
    """
    vault = Path(vault).resolve()
    from beyin_v3_companion import enabled
    import beyin_v3_sync
    # An older one beside this file (interrupted update, rollback) does not have it.
    captured = getattr(beyin_v3_sync, '_captured_files', lambda directory: False)
    skip_handoffs = not enabled(vault)
    companions = companion_names(vault, state)
    skipped = _index_excluded(state, vault)
    over, private, checked, truncated = [], 0, 0, False
    for visited, (directory, folders, files) in enumerate(os.walk(vault), 1):
        if visited > WALK_LIMIT:
            truncated = True
            break
        top = directory == str(vault)
        if not top and ('.git' in folders or '.git' in files or captured(directory)):
            folders[:] = []  # a nested repository is code, and a file captured by Yakala is as private as its card
            continue
        inside = '' if top else Path(directory).relative_to(vault).as_posix() + '/'
        folders[:] = [name for name in folders if not name.startswith('.') and name not in CAP_EXCLUDED_DIRS
                      and name not in CODE_DIRS and _nfc(name) not in companions and not _archive(name)
                      and not sensitive_excluded(name) and not skipped(inside + name + '/')]
        for name in files:
            path = Path(directory) / name
            relative = path.relative_to(vault).as_posix()
            if ((skip_handoffs and name.casefold() in HANDOFF_NAMES) or _excluded(relative, companions) or
                    path.is_symlink()):
                continue
            try:
                text = note_text(path.read_bytes())
            except (OSError, ValueError):
                continue
            if _grows_by_design(relative, text):
                continue
            checked += 1
            words = _words(text)
            if words > cap and private_note(text):
                private += 1
            elif words > cap:
                over.append({'file': relative, 'words': words})
    over.sort(key=lambda entry: (-entry['words'], entry['file']))
    return {'cap': cap, 'checked': checked, 'over_count': len(over) + private, 'over': over[:limit],
            **({'over_private_count': private} if private else {}), 'truncated': len(over) > limit or truncated}


def hook_cap_warning(vault, payload, cap=DEFAULT_CAP, harness=None, state=None):
    """PostToolUse warning lines for the just-written notes that cross the cap: a signal, not an action.

    Only for harnesses whose adapter is proven to deliver it; the others stay silent.
    """
    if (harness not in (None, 'claude', 'codex', 'pi', 'antigravity')
            or payload.get('hook_event_name') != 'PostToolUse'):
        return ''
    lines = []
    for path in edited_paths(payload):
        words, over = file_over_cap(vault, path, cap, state=state) or (0, False)
        if not over:
            continue
        relative = _vault_relative(vault, path) or str(path)
        if Path(relative).name.casefold() in HANDOFF_NAMES:
            # A handoff file (project Threads.md) grows by closed topics, not by a second subject.
            lines.append('Buyuk devir dosyasi: %s %d kelime - %d kelime tavan uzerinde. Bolme: kapanan ve '
                         'eski bolumleri ayni klasordeki Arsiv/ altina kelimesi kelimesine tasi, acik konular '
                         'yerinde kalsin.\n' % (display_name(relative), words, words - cap))
            continue
        advice = ('dosya tek soruyu cevapliyorsa birak; birden fazla soruyu cevapliyorsa '
                  'alt dosyaya bol ve notlar arasina [[wikilink]] ile bagla.')
        rel_lower = relative.lower()
        if rel_lower.startswith(('tasks/', 'gorevler/')):
            advice = ('gorev notu cok uzun; aciklama kisaltip [[wikilink]] ile detay notuna bagla, '
                      'veya gorevi alt gorevlere bol.')
        elif rel_lower.startswith(('receipts/', 'makbuz/')):
            advice = ('makbuz ozeti cok uzun; ozeti kisaltip detaylari iliskili notlara [[wikilink]] ile bagla. '
                      'Makbuz sadece ozet tutar, detay kaynakta kalir.')
        elif rel_lower.startswith(('daily/', 'gunluk/')):
            advice = 'gunluk kayit cok uzun; o gun icin ozet tut, detaylari konu notlarina [[wikilink]] ile bagla.'
        lines.append('Buyuk not: %s %d kelime - %d kelime tavan uzerinde. Bolum SINYALI, emir degil: '
                     '%s\n' % (display_name(relative), words, words - cap, advice))
    return ''.join(lines)


def _user_folders(vault, companions, skipped):
    """Names of the top-level folders a report here may show; none when the vault cannot be listed."""
    try:
        return sorted(entry.name for entry in vault.iterdir()
                      if entry.is_dir() and not entry.is_symlink() and not _skip_top_folder(entry.name, companions)
                      and not skipped(entry.name + '/'))
    except OSError:
        return []


def folder_questions(vault, state, cooldown_days=14, limit=3):
    """Questions for top-level user folders that stayed empty or silent.

    A per-folder marker under the runtime state keeps one ask per quiet period; it is removed when the
    folder warms. Hook path only: this writes markers, so the doctor must never call it.
    """
    vault = Path(vault).resolve()
    state = Path(state).resolve()
    if state == vault or vault in state.parents:
        return []
    now = time.time()
    cutoff = now - cooldown_days * 86400
    questions = []
    for name in _user_folders(vault, companion_names(vault, state), _index_excluded(state, vault)):
        newest, empty = _shallow_newest(vault / name, cutoff)
        stamp = state / 'soruldu' / (name + '.stamp')
        if not newest:
            continue
        if newest > cutoff:
            with suppress(OSError):
                stamp.unlink(missing_ok=True)
            continue
        try:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.touch(exist_ok=False)
        except OSError:
            continue  # already asked in this quiet period: silence until the folder warms
        questions.append('%s klasoru %d gundur %s. Kullaniciya sor: bu alanda yazmaya '
                         'deger bir not var mi? Varsa o klasor altina kaynakli not yaz; yoksa sadece soruyu '
                         'ilet, kendin bos icerik uretme.' % (display_name(name + '/'), int((now - newest) // 86400),
                                                              'bos' if empty else 'dokunulmadi'))
        if len(questions) >= limit:
            break
    return questions


def touch_log(state, vault, payload):
    """Append touched-path lines for the promotion report; about 2000 lines, then the oldest half goes.

    Companion, kasa-class, archive and machine folders and those kept out of the index are never logged.
    """
    if payload.get('hook_event_name') != 'PostToolUse':
        return
    vault, state = Path(vault).resolve(), Path(state).resolve()
    if state == vault or vault in state.parents:
        return
    companions, skipped = companion_names(vault, state), _index_excluded(state, vault)
    rows = []
    for path in edited_paths(payload, limit=None):
        relative = _vault_relative(vault, path)
        if (relative is None or '/' not in relative or _excluded(relative, companions)
                or skipped(relative) or _in_captured_files(vault, relative)):
            continue  # a root-level file has no folder to promote
        rows.append('%d\t%s\n' % (int(time.time()), _ROW_BREAKS.sub(' ', relative)))
    if not rows:
        return
    log = state / 'touch-log.tsv'
    with suppress(OSError):
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open('a', encoding='utf-8') as out:
            out.write(''.join(rows))
        if log.stat().st_size > 2000 * 90:
            lines = log.read_text(encoding='utf-8').splitlines(True)
            write_file(log, ''.join(lines[len(lines) // 2:]).encode('utf-8'), durable=False)


def promotion(vault, state, days=30, limit=8):
    """Reads only: hot = most touched folders, cold = user folders with no touch in the window."""
    vault, state = Path(vault).resolve(), Path(state).resolve()
    companions, skipped = companion_names(vault, state), _index_excluded(state, vault)
    now = time.time()
    cutoff = now - days * 86400
    counts = {}
    log = state / 'touch-log.tsv'
    if log.is_file() and not log.is_symlink():
        with suppress(OSError, ValueError):
            for line in log.read_text(encoding='utf-8').splitlines():
                parts = line.split('\t')
                if len(parts) < 2 or not parts[0].isdigit() or '/' not in parts[1]:
                    continue
                top = parts[1].split('/')[0]
                if int(parts[0]) >= cutoff and not _skip_top_folder(top, companions) and not skipped(parts[1]):
                    counts[top] = counts.get(top, 0) + 1
    hot = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    cold = []
    for name in _user_folders(vault, companions, skipped):
        newest = 0 if name in counts else _shallow_newest(vault / name, cutoff)[0]
        if newest and newest < cutoff:
            cold.append({'folder': name, 'days_quiet': int((now - newest) // 86400)})
    cold.sort(key=lambda entry: (-entry['days_quiet'], entry['folder']))
    return {'window_days': days, 'hot': [{'folder': name, 'touches': count} for name, count in hot],
            'cold': cold[:limit], 'truncated': len(cold) > limit}


def _only_entry_bytecode(cache):
    """Recognize a nonempty root cache containing only CPython bytecode for beyin.py."""
    try:
        info = cache.lstat()
        if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
            return False
        with os.scandir(cache) as entries:
            found = [re.fullmatch(r'beyin\.cpython-[0-9]+(?:\.opt-[A-Za-z0-9]+)?\.pyc', entry.name)
                     and entry.is_file(follow_symlinks=False) for entry in entries]
        return bool(found) and all(found)
    except OSError:
        return False


def boundary(vault):
    """Code, second repositories, Obsidian roots and leftovers where they do not belong; for the doctor.

    Reads only paths. The kasa check names the sensitive folders the scans already exclude. Sync, which
    knows the private notes, looks for sync copies ("Plan 2.md").
    """
    vault = Path(vault).resolve()
    top = sorted(vault.iterdir(), key=lambda entry: entry.name)
    kasa = [entry.name for entry in top
            if entry.is_dir() and not entry.is_symlink() and not entry.name.startswith('.')
            and sensitive_excluded(entry.name)]
    code, nested, leftovers = [], [], []
    report = {'status': 'ok', 'findings': [], 'sensitive_excluded': kasa, 'code_dirs': code,
              'nested_repositories': nested, 'backup_artifacts': leftovers, 'walk_truncated': False}
    if kasa:
        report['findings'].append('kasa_excluded: ' + ', '.join(kasa) +
                                  '; sync and automatic context skip these folders. Use'
                                  ' visibility: private for additional protection when moving notes.')
    if (vault.parent / '.obsidian').is_dir():
        report['findings'].append('parent_obsidian_index: parent directory also holds a .obsidian vault root; '
                                  'Obsidian could open the parent and treat this folder as a subfolder.')
    if not (vault / '.obsidian').is_dir():
        report['findings'].append('no_root_obsidian: vault root has no .obsidian; open this exact folder in Obsidian, '
                                  'not a parent.')
    for visited, (directory, folders, files) in enumerate(os.walk(vault), 1):
        relative_dir = Path(directory).relative_to(vault).as_posix()
        if visited > WALK_LIMIT:
            report['walk_truncated'] = True
            break
        if relative_dir != '.' and ('.git' in folders or '.git' in files):
            # A .git file is a worktree or submodule link: still a second repository here.
            # Its tree belongs to that repository, so the walk stops at its root.
            nested.append(relative_dir)
            folders[:] = []
            continue
        for name in CODE_DIRS.intersection(folders):
            if not (relative_dir == '.' and name == '__pycache__' and 'beyin.py' in files
                    and _only_entry_bytecode(vault / name)):
                code.append(name if relative_dir == '.' else relative_dir + '/' + name)
        # A code tree is the finding itself: walking a node_modules would only cost the doctor time.
        folders[:] = [name for name in folders if not name.startswith('.') and name not in CODE_DIRS
                      and not sensitive_excluded(name) and relative_dir.count('/') < 6]
    code.sort()
    nested.sort()
    if code:
        report['findings'].append('code_inside_vault: ' + ', '.join(code[:5]) +
                                  '; keep the code repo outside the memory vault.')
    if nested:
        report['findings'].append('nested_git_repository: ' + ', '.join(nested[:3]) +
                                  '; a subfolder is its own git repository inside the vault.')
    leftovers += [entry.name for entry in top if entry.name.endswith(('.bak', '.orig', '.yedek'))
                  and entry.is_file() and not entry.is_symlink()]
    if leftovers:
        report['findings'].append('backup_artifacts: ' + ', '.join(leftovers[:5]) +
                                  '; editor copies may carry a private copy.')
    if report['findings']:
        report['status'] = 'attention'  # information only; doctor status is raised by sync, not here
    return report


def _windows_turkish(error):
    text = error.object[error.start:error.end].decode('cp1254', 'replace')
    # Only a Turkish letter or a no-break space is read; any other stray byte must not become part of the word beside it.
    return ''.join(char if char in 'çğıöşüÇĞİÖŞÜ\xa0' else '\ufffd' for char in text), error.end


codecs.register_error('beyin-cp1254', _windows_turkish)


def note_text(raw):
    """The words of a note that may not be UTF-8, to ask what its header says: UTF-16 by its mark, and
    Windows Turkish for only the bytes that are not UTF-8. Never the text to write back."""
    if raw[:2] in (b'\xff\xfe', b'\xfe\xff'):
        text = raw.decode('utf-16', 'replace')
    else:
        text = raw.decode('utf-8-sig', 'beyin-cp1254')
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _markdown_files(folder, onerror=None):
    """The visible notes below folder, sorted; no link is followed, no archive or kasa-class folder and no `dosyalar/`
    of Yakala entered."""
    import beyin_v3_sync
    captured = getattr(beyin_v3_sync, '_captured_files', lambda directory: False)  # as in cap_scan
    for directory, folders, files in os.walk(folder, onerror=onerror):
        folders[:] = sorted(name for name in folders if not name.startswith('.') and not sensitive_excluded(name)
                            and not _archive(name) and not captured(os.path.join(directory, name)))
        for name in sorted(files):
            path = Path(directory) / name
            if name.lower().endswith('.md') and not name.startswith('.') and not path.is_symlink():
                yield path


def closed_tasks(vault, days=30, limit=20, now=None, state=None):
    """Tasks under tasks/ whose frontmatter says closed and whose file is `days` old; the oldest first.

    A report, not a move. A private task is counted (`closed_private_count`), never named.
    """
    from beyin_v3 import CLOSED_TASK_STATUSES, _status_word
    from beyin_v3_source_paths import stamped_copy
    from beyin_v3_sync import parse
    vault = Path(vault).resolve()
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    closed, private = [], 0
    folder = vault / 'tasks'
    if not folder.is_dir() or folder.is_symlink():
        return {'closed_count': 0, 'closed': [], 'truncated': False, 'days': days}
    skipped = _index_excluded(state, vault)
    for path in _markdown_files(folder):
        source = path.relative_to(vault).as_posix()
        if skipped(source) or stamped_copy(path.name):
            continue
        try:
            modified = path.stat().st_mtime
            if modified > cutoff:
                continue
            front, _ = parse(note_text(path.read_bytes()))
        except (OSError, TypeError, ValueError, RecursionError):
            continue
        if _status_word(dict(front, kind='task')) not in CLOSED_TASK_STATUSES:
            continue
        if _private(front):
            private += 1
        else:
            closed.append({'source': source, 'days_old': int((now - modified) // 86400)})
    closed.sort(key=lambda entry: (-entry['days_old'], entry['source']))
    return {'closed_count': len(closed) + private, 'closed': closed[:limit],
            **({'closed_private_count': private} if private else {}), 'truncated': len(closed) > limit, 'days': days}


def _inbox_folder(name, configured):
    if configured is not None:
        return fold(name) in configured
    words = _name_words(name)
    return any(INBOX_WORDS.fullmatch(word) for word in words) or any(
        pair == ('gelen', 'kutusu') or pair == ('gelen', 'kutum') for pair in zip(words, words[1:]))


def _capture_time(path):
    """When a note was captured: its own `created` date, which survives a clone or a restore, else the
    file mtime. None for a processed yakala card, a record of its agent or an index note, which do not wait.

    A read error propagates to the folder report: whether the card still waits is then unknown.
    """
    if INDEX_NOTE.fullmatch(fold(path.stem)):
        return None
    modified = path.stat().st_mtime
    values = _front_values(read_head(path), ('created', 'tur', 'durum', 'yakalandi', 'type', 'kind'))
    if values.get('type') == 'index' or values.get('kind') == 'index' or values.get('tur') in (
            'indeks', 'yakala-ajan-gunlugu', 'yakala-ajan-sonucu'):
        return None
    if values.get('tur') == 'yakala' and values.get('durum') == 'islendi':
        return None
    created = values.get('created') or (values.get('yakalandi', '') if values.get('tur') == 'yakala' else '')
    match = re.match(r'(\d{4})-(\d{2})-(\d{2})', iso_date_text(created) or '')  # 01.11.2026 too, as sync reads it
    if not match:
        return modified
    try:
        return min(modified, datetime(int(match[1]), int(match[2]), int(match[3])).timestamp())
    except (OverflowError, ValueError, OSError):  # an impossible date (2026-13-40) is malformed, not normalized
        return modified


def inbox_report(vault, state=None, max_items=10, max_days=7, now=None, folders=None, *, include_note=None):
    """How much capture is waiting in top-level inbox folders - a report, not a processing run.

    `folders` is the user's list; without it the generic words in INBOX_WORDS decide. A folder over
    either threshold is marked `attention`. One that could not be read, or a named one that is
    missing, is listed with an error, never reported as empty.
    """
    vault = Path(vault).resolve()
    now = time.time() if now is None else now
    companions = companion_names(vault, state)
    configured = {fold(name): name for name in folders} if folders else None
    rows = []
    try:
        entries = sorted(vault.iterdir())
    except OSError as exc:
        return {'folders': [], 'attention': False, 'error': type(exc).__name__,
                'max_items': max_items, 'max_days': max_days}
    found = set()
    for entry in entries:
        name = entry.name
        if (not entry.is_dir() or entry.is_symlink() or name.startswith('.') or _nfc(name) in companions or
                sensitive_excluded(name) or not _inbox_folder(name, configured)):
            continue
        found.add(fold(name))
        captured, partial, error = [], False, None

        def unreadable(exc):
            nonlocal error
            error = error or type(exc).__name__

        for path in _markdown_files(entry, unreadable):
            if len(captured) >= INBOX_FILE_LIMIT:
                partial = True
                break
            try:
                if include_note is not None and not include_note(path):
                    continue
                modified = _capture_time(path)
            except OSError as exc:
                unreadable(exc)
                continue
            if modified is not None:
                captured.append(modified)
        oldest_days = max(0, int((now - min(captured)) // 86400)) if captured else None
        row = {'folder': name, 'notes': len(captured), 'oldest_days': oldest_days,
               'attention': len(captured) >= max_items or (oldest_days is not None and oldest_days >= max_days)}
        if partial:
            row['truncated'] = True
        if error:
            row['error'] = error
        rows.append(row)
    for key, name in (configured or {}).items():
        if key not in found:
            rows.append({'folder': name, 'notes': 0, 'oldest_days': None, 'attention': False, 'error': 'not_found'})
    return {'folders': rows, 'attention': any(row['attention'] or 'error' in row for row in rows),
            'max_items': max_items, 'max_days': max_days}
