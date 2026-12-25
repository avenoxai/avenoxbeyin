"""User-owned component exclusions for local install and update. No models."""
import json
import os
from pathlib import Path
import stat
import tempfile
import time

# Never add a name here without a rollback plan: the vault-local .beyin-exclusions.json is read by
# every installed version (rollback, another device on the same vault), and released 3.12.0 and
# older reject an unknown name, so their update stops until the user edits the file. The Pi
# extension is therefore excludable only through the existing `adapters` group (#385).
EXCLUDABLE_COMPONENTS = (
    'agents_block', 'adapters', 'adapters/hermes', 'adapters/kiro', 'adapters/omp', 'adapters/opencode',
    'harnesses/antigravity', 'launchers', 'skills', 'skills/beyin',
    'skills/beyin-doktor', 'skills/beyin-guncelle'
)


def validate_exclusions(items):
    if not isinstance(items, (list, tuple, set)) or not all(isinstance(x, str) for x in items):
        raise ValueError('excluded_components must be a list of strings')
    normalized = [x.replace('\\', '/') for x in items]
    unknown = sorted(set(normalized) - set(EXCLUDABLE_COMPONENTS))
    if unknown:
        raise ValueError('Unknown or core component ' + ', '.join(unknown) +
                         '; excludable: ' + ', '.join(EXCLUDABLE_COMPONENTS))
    return sorted(set(normalized))


def exclusions_path(vault):
    path = Path(vault) / '.beyin-exclusions.json'
    if path.is_symlink():
        raise ValueError('Exclusions must be a regular vault-local file')
    return path


def _regular_bytes(path):
    """Bytes of a regular file; a pipe, socket or device raises ValueError instead of blocking the reader.

    The rule of beyin_v3_preferences.read_settings_bytes. The installer loads this module by file
    path, without the engine folder on sys.path, so it cannot import that one.
    """
    message = path.name + ' must be a regular vault-local file'
    mode = os.stat(path).st_mode
    if stat.S_ISDIR(mode):
        return path.read_bytes()  # raises the OS error a folder always gave (IsADirectoryError)
    if not stat.S_ISREG(mode):
        raise ValueError(message)
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0))
    with open(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(message)
        return stream.read()


def read_exclusions(vault):
    path = exclusions_path(vault)
    if not path.exists():
        return []
    try:
        # Decode first so a truncated BOM still raises UnicodeDecodeError.
        text = _regular_bytes(path).decode('utf-8')
        data = json.loads(text.removeprefix('\ufeff'))
    except json.JSONDecodeError as exc:
        raise json.JSONDecodeError(path.name + ' is not valid JSON: ' + exc.msg, exc.doc, exc.pos) from None
    except RecursionError:  # past the decoder's nesting limit: malformed too (beyin_v3.load_json)
        raise json.JSONDecodeError(path.name + ' is not valid JSON: nested too deeply', '', 0) from None
    except UnicodeDecodeError as exc:
        raise UnicodeDecodeError(exc.encoding, exc.object, exc.start, exc.end,
                                 exc.reason + ' (' + path.name + ' is not UTF-8)') from None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if set(data) - {'excluded_components'}:
            raise ValueError('Unsupported exclusions keys ' + ', '.join(sorted(set(data) - {'excluded_components'})))
        items = data.get('excluded_components', [])
    else:
        raise ValueError('Invalid exclusions file format; expected list or dict')
    return validate_exclusions(items)


def _read_only(path):
    """True when the Windows read-only attribute is set on path; False elsewhere."""
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _safe_replace(source, destination):
    """os.replace, retried briefly only for a Windows sharing violation."""
    attempts = 5 if os.name == 'nt' else 1
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if (attempt == attempts - 1 or getattr(exc, 'winerror', None) not in (5, 32, 33)
                    or _read_only(destination)):
                raise
            time.sleep(0.015 * (2 ** attempt))


def save_exclusions(vault, items):
    path = exclusions_path(vault)
    valid = validate_exclusions(items)
    path.parent.mkdir(parents=True, exist_ok=True)
    content = (json.dumps({'excluded_components': valid}, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    fd, temporary = tempfile.mkstemp(prefix='.beyin-exclusions-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        _safe_replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return valid
