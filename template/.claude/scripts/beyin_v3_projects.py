"""Folder-based project scope management (.beyin-projects.json) for explicit-project gates. No models."""
from functools import cache
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import unicodedata

from beyin_v3 import _scope_folder_exists, _scope_key, _scope_path  # every release has them there
try:
    from beyin_v3_preferences import read_settings_bytes
except ImportError:  # a 3.25.1 beyin_v3_preferences.py beside this file (interrupted update, rollback)
    def read_settings_bytes(path):
        return Path(path).read_bytes()
try:
    from beyin_v3_files import names_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

    def names_file(_name):
        return lambda read: read

PROJECT_SCOPES_FILE = ".beyin-projects.json"


def _scope_entry_label(value):
    """A bounded, quoted spelling of one configured entry for warnings."""
    text = value if isinstance(value, str) else repr(value)
    return repr(text[:120] + ("..." if len(text) > 120 else ""))


def _skipped_scope_targets(vault_root, value):
    """Scope keys of the vault folders a skipped entry may have meant; empty outside the vault.

    "" stands for the whole vault. A key only ever blocks records for every project
    and never grants a scope, so a generous guess cannot widen anything.
    """
    if not isinstance(value, str):
        return set()
    raw = unicodedata.normalize("NFC", value.replace("\\", "/")).strip()
    root = Path(vault_root)
    joined = raw if raw.startswith("/") or re.match(r"[A-Za-z]:", raw) else str(root).replace("\\", "/") + "/" + raw
    targets = [joined]
    # Follow links read-only, such as /var -> /private/var. Only an absolute path of this OS:
    # never a network share, nor a drive or root-relative path resolved against the process cwd.
    if os.path.isabs(joined) and not joined.startswith("//"):
        try:
            targets.append(os.path.realpath(joined))
        except (OSError, RuntimeError, ValueError):
            pass
    bases = [root]
    try:
        bases.append(root.resolve())
    except (OSError, RuntimeError, ValueError):
        pass
    keys = set()
    for base in bases:
        base = posixpath.normpath(_scope_key(str(base))).rstrip("/")
        for target in targets:
            target = posixpath.normpath(_scope_key(target))
            if target == base:
                keys.add("")
            elif target.startswith(base + "/"):
                keys.add(target[len(base) + 1:])
    return keys


@cache  # every step of a command reads the file again; one line says it
def _scope_warning(message):
    try:
        sys.stderr.write("Warning: " + message + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _classify_scope_entries(vault_root, folders, warn):
    """Split configured entries into usable mappings and skipped ones, without raising.

    A skipped entry (escaping or absolute path, empty project, folder assigned twice) blocks
    the vault folder it may name for every project; nothing it names becomes shared.
    """
    mapped, spelled, blocked = {}, {}, set()
    invalid, duplicate, missing = [], [], []

    def skip(raw, reason, targets):
        if warn:
            _scope_warning(f"skipped project scope entry {_scope_entry_label(raw)} in {PROJECT_SCOPES_FILE}: {reason}")
        blocked.update(targets)

    for raw, project in folders.items():
        try:
            folder = _scope_path(raw)
        except ValueError as exc:
            invalid.append(f"{raw}: {exc}")
            skip(raw, exc, _skipped_scope_targets(vault_root, raw))
            continue
        key = _scope_key(folder)
        if not isinstance(project, str) or not project.strip():
            invalid.append(f"{raw}: invalid project name")
            skip(raw, "project scope names must be non-empty strings", {key})
            continue
        if not _scope_folder_exists(vault_root, folder):
            missing.append(folder)
            if warn:
                _scope_warning(f"project scope folder not found in the vault: {folder}")
            # Retain the mapping so stale --no-sync rows never become shared notes.
        if mapped.get(key, project) != project:
            duplicate.append(f"{folder} (assigned to {mapped[key]} and {project})")
            skip(raw, "project scope folder is assigned twice", {key})
        mapped[key] = project
        spelled.setdefault(key, folder)
    for key in blocked:
        mapped.pop(key, None)
    return {"mapped": mapped, "spelled": spelled, "blocked": blocked,
            "invalid_entries": invalid, "duplicate_folders": duplicate, "missing_folders": missing}


@names_file(PROJECT_SCOPES_FILE)
def read_project_scopes(vault_root):
    """None when the vault has no scope file: every gate keeps its exact-field behavior.

    folders maps a vault-relative folder to a project; a record's own non-empty project
    field wins. shared_unscoped lets a project query also see records no folder or field
    assigns to any project. A missing folder only warns. An invalid entry is skipped with a
    warning: the folder it may name is blocked for every project and shared_unscoped stays
    off until it is fixed. A malformed file fails closed.
    """
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    if path.is_symlink():
        raise ValueError("project scopes must be a regular vault-local file")
    if not path.exists():
        return None
    try:
        data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
    except (ValueError, OSError, RecursionError) as exc:  # RecursionError: nested too deeply
        raise ValueError("invalid project scopes file; expected JSON in .beyin-projects.json") from exc
    if not isinstance(data, dict) or set(data) - {"folders", "shared_unscoped"}:
        raise ValueError("project scopes accept only folders and shared_unscoped: .beyin-projects.json")
    folders = data.get("folders", {})
    shared = data.get("shared_unscoped", False)
    if not isinstance(folders, dict) or not isinstance(shared, bool):
        raise ValueError("folders must be an object and shared_unscoped a boolean: .beyin-projects.json")
    entries = _classify_scope_entries(vault_root, folders, warn=True)
    skipped = bool(entries["invalid_entries"] or entries["duplicate_folders"])
    if skipped and shared:
        _scope_warning(f"shared_unscoped stays off until the skipped {PROJECT_SCOPES_FILE} entries are fixed")
    # Longest folder first, so a nested folder can belong to a different project.
    return {
        "folders": sorted(entries["mapped"].items(), key=lambda item: -len(item[0])),
        "shared_unscoped": shared and not skipped,
        "blocked": sorted(entries["blocked"], key=len, reverse=True),
        "missing_folders": entries["missing_folders"],
    }


def check_project_scopes(vault_root):
    """Inspect .beyin-projects.json for doctor. Reads only local file and vault directory names."""
    def refused(error, warning):
        return {"status": "error", "error": error, "folders": {}, "shared_unscoped": False,
                "missing_folders": [], "duplicate_folders": [], "invalid_entries": [], "warnings": [warning]}

    path = Path(vault_root) / PROJECT_SCOPES_FILE
    if path.is_symlink():
        return refused("project scopes must be a regular vault-local file", "symlink_not_allowed")
    if not path.exists():
        return {"status": "absent", "folders": {}, "shared_unscoped": False,
                "missing_folders": [], "duplicate_folders": [], "invalid_entries": [], "warnings": []}
    try:
        data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
    except RecursionError:  # nested too deeply: malformed like any other
        return refused("invalid JSON: JSONDecodeError", "invalid_json")
    except Exception as exc:
        if type(exc) is ValueError:  # a pipe, device or folder under this name: named, never waited on
            return refused(str(exc), "not_a_regular_file")
        return refused(f"invalid JSON: {type(exc).__name__}", "invalid_json")
    if not isinstance(data, dict):
        return refused("expected JSON object", "not_an_object")
    unknown_keys = sorted(set(data) - {"folders", "shared_unscoped"})
    if unknown_keys:
        return refused("unsupported keys: " + ", ".join(unknown_keys), "unsupported_keys")
    folders = data.get("folders", {})
    shared = data.get("shared_unscoped", False)
    if not isinstance(folders, dict) or not isinstance(shared, bool):
        return refused("folders must be an object and shared_unscoped a boolean", "invalid_types")

    entries = _classify_scope_entries(vault_root, folders, warn=False)
    missing_folders = entries["missing_folders"]
    duplicate_folders = entries["duplicate_folders"]
    invalid_entries = entries["invalid_entries"]
    missing_keys = {_scope_key(folder) for folder in missing_folders}
    valid_folders = {entries["spelled"][key]: project for key, project in entries["mapped"].items()
                     if key not in missing_keys}

    warnings = []
    if missing_folders:
        warnings.append(f"missing_folders: {len(missing_folders)}")
    if duplicate_folders:
        warnings.append(f"duplicate_folders: {len(duplicate_folders)}")
    if invalid_entries:
        warnings.append(f"invalid_entries: {len(invalid_entries)}")

    skipped = bool(duplicate_folders or invalid_entries)
    status = "error" if skipped else ("warning" if missing_folders else "ok")
    return {
        "status": status,
        "folders": valid_folders,
        "shared_unscoped": shared,
        # What explicit project reads actually apply while skipped entries remain.
        "shared_unscoped_effective": shared and not skipped,
        "blocked_folders": sorted(key or "." for key in entries["blocked"]),
        "missing_folders": missing_folders,
        "duplicate_folders": duplicate_folders,
        "invalid_entries": invalid_entries,
        "warnings": warnings,
    }


def _save_project_scopes(vault_root, data):
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    content = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_file(path, content, keep_edits=True)


def manage(vault_root, action, folder=None, project=None, shared_unscoped=None):
    # Only real edits take the writer lock, which creates .beyin-note-write/ in the vault.
    # _manage answers or refuses everything else before any write.
    if action not in ('add', 'remove', 'prune') or (shared_unscoped is not None and action != 'add'):
        return _manage(vault_root, action, folder, project, shared_unscoped)
    from types import SimpleNamespace
    from beyin_v3_notes import locked
    with locked(SimpleNamespace(root=Path(vault_root).resolve())):
        return _manage(vault_root, action, folder, project, shared_unscoped)


def _entry_problem(folder, project):
    """Why the scope reader skips this configured entry, or None when it uses it."""
    try:
        _scope_path(folder)
    except ValueError as exc:
        return str(exc)
    if not isinstance(project, str) or not project.strip():
        return "project scope names must be non-empty strings"
    return None


@names_file(PROJECT_SCOPES_FILE)
def _editable_scopes(vault_root, action):
    """The scope file for an edit, None when absent. Refuses a malformed one: it is never replaced."""
    path = vault_root / PROJECT_SCOPES_FILE
    if path.is_symlink():
        raise ValueError('project scopes must be a regular vault-local file')
    if not path.exists():
        return None
    try:
        data = json.loads(read_settings_bytes(path).decode('utf-8-sig'))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f'invalid project scopes file; expected JSON in {PROJECT_SCOPES_FILE} '
                         f'({exc}); preserve and repair it first') from None
    if (not isinstance(data, dict) or set(data) - {'folders', 'shared_unscoped'} or
            not isinstance(data.get('folders', {}), dict) or
            not isinstance(data.get('shared_unscoped', False), bool)):
        raise ValueError(f'invalid project scopes configuration in {PROJECT_SCOPES_FILE}; preserve and repair it first')
    if action != "prune":  # prune is the repair: it removes the entries refused here
        for folder, project in data.get('folders', {}).items():
            problem = _entry_problem(folder, project)
            if problem is not None:
                raise ValueError(f"{problem}: {_scope_entry_label(folder)} in {PROJECT_SCOPES_FILE}; "
                                 "fix it or run project-scope prune")
    return data


def _manage(vault_root, action, folder=None, project=None, shared_unscoped=None):
    """CLI handler for beyin.py project-scope list|add|remove|prune."""
    if shared_unscoped is not None and action != "add":
        raise ValueError("--shared-unscoped is only supported with project-scope add; "
                         "use project-scope add --folder <existing-folder> --project <project> "
                         "--shared-unscoped on|off")
    vault_root = Path(vault_root)

    if action == "list":
        report = check_project_scopes(vault_root)
        report["action"] = "list"
        return report

    data = _editable_scopes(vault_root, action)

    if action == "add":
        if not folder or not isinstance(project, str) or not project.strip():
            raise ValueError("project-scope add requires both --folder and --project")
        folder_norm = _scope_path(folder)
        if not _scope_folder_exists(vault_root, folder_norm):
            raise ValueError("project scope folder not found in the vault: " + folder_norm)
        # Read again: an editor may have saved while the folder was looked up.
        data = _editable_scopes(vault_root, action) or {}
        folders = data.setdefault("folders", {})
        # An explicit add reassigns this folder's existing normalized spelling.
        # Normalize the stored entry too: "a/" and "a" are one folder to the reader.
        for existing in list(folders):
            if _scope_key(_scope_path(existing)) == _scope_key(folder_norm):
                del folders[existing]
        folders[folder_norm] = project.strip()
        if shared_unscoped is not None:
            data["shared_unscoped"] = (shared_unscoped == "on")
        data.setdefault("shared_unscoped", False)
        _save_project_scopes(vault_root, data)
        return {"status": "saved", "action": "add", "folder": folder_norm, "project": project.strip(),
                "folders": folders, "shared_unscoped": data["shared_unscoped"]}

    if action == "remove":
        if not folder:
            raise ValueError("project-scope remove requires --folder")
        folder_norm = _scope_path(folder)
        if data is None:
            raise ValueError(f"{PROJECT_SCOPES_FILE} does not exist")
        folders = data.get("folders", {})
        target_key = _scope_key(folder_norm)
        matched = [f for f in folders if _scope_key(_scope_path(f)) == target_key]
        if not matched:
            raise ValueError(f"folder not found in project scopes: {folder_norm}")
        for stored in matched:
            del folders[stored]
        _save_project_scopes(vault_root, data)
        return {"status": "saved", "action": "remove", "folder": matched[0],
                "folders": folders, "shared_unscoped": data.get("shared_unscoped", False)}

    if action == "prune":
        if data is None:
            return {"status": "ok", "action": "prune", "pruned": [], "message": f"{PROJECT_SCOPES_FILE} absent", "folders": {}}
        folders = data.get("folders", {})
        # A missing folder and an entry the scope reader skips go; every other entry stays as written.
        pruned, invalid, missing = [], [], []
        for raw_folder, configured_project in list(folders.items()):
            problem = _entry_problem(raw_folder, configured_project)
            if problem is None and _scope_folder_exists(vault_root, _scope_path(raw_folder)):
                continue
            pruned.append(raw_folder)
            if problem is None:
                missing.append(raw_folder)
            else:
                invalid.append(f"{_scope_entry_label(raw_folder)}: {problem}")
            del folders[raw_folder]
        if pruned:
            _save_project_scopes(vault_root, data)
            return {"status": "saved", "action": "prune", "pruned": pruned, "pruned_invalid": invalid,
                    "pruned_missing": missing, "folders": folders,
                    "shared_unscoped": data.get("shared_unscoped", False)}
        return {"status": "ok", "action": "prune", "pruned": [], "message": "no missing folders to prune",
                "folders": folders, "shared_unscoped": data.get("shared_unscoped", False)}

    raise ValueError("unknown project-scope action: " + str(action))


def is_project_parent_folder(name, vault_root=None) -> bool:
    """'Projeler', '🚀 Projeler', '01 Projects' and names ending in '-Projects' or '-Projeler' (the
    official template's '🏰 300-Projects'). An emoji and a number before the word say nothing."""
    if not isinstance(name, str):
        return False
    lower = name.lower()
    return (lower.endswith(('-projects', '-projeler', '_projects', '_projeler'))
            or not name.startswith('.') and re.sub(r'^[\W\d_]+', '', lower) in ('projects', 'projeler'))


def candidate_project_folders(vault_root=None) -> list[str]:
    """Project parent folders for rule discovery: the standard names, then what the vault root holds."""
    names = ['projects', 'Projeler', 'projeler', 'Projects', '🏰 300-Projects', '300-Projects']
    if vault_root is not None:
        try:
            root = Path(vault_root)
            if root.is_dir():
                for entry in sorted(root.iterdir()):
                    if entry.is_dir() and not entry.is_symlink() and is_project_parent_folder(entry.name):
                        names.append(entry.name)
        except OSError:
            pass
    return list(dict.fromkeys(names))


def _vault_spelling(parent, name):
    """The vault's own name of the project folder that `name` opens in `parent`.

    A volume that ignores letter case or Unicode form opens Magaza for magaza too, but notes carry
    the vault's spelling and a project is matched by its exact name.
    """
    try:
        with os.scandir(parent) as entries:
            names = [entry.name for entry in entries]
    except OSError:
        return name
    key = _scope_key(name)
    return name if name in names else next((entry for entry in names if _scope_key(entry) == key), name)


def resolve_active_project(vault, cwd):
    """The project of the working directory: by .beyin-projects.json, then by the project folders.

    A repository outside the vault is matched by its folder names. None when unscoped or ambiguous.
    """
    if vault is None or cwd is None:
        return None
    try:
        vault_root = Path(vault).resolve(strict=True)
        current = Path(cwd).resolve(strict=True)
    except (RuntimeError, OSError, TypeError, ValueError):
        # Handle symlink loops, deleted directories, or permission issues gracefully
        return None

    try:
        scopes = read_project_scopes(vault_root)
    except ValueError:
        scopes = None

    if not current.is_relative_to(vault_root):
        # The folder and up to three above it, never the root; every source at each depth before going outward.
        for cand in [current.name, *(parent.name for parent in current.parents[:-1][:3])]:
            cand_key = _scope_key(cand)
            mapped = {project for folder, project in (scopes or {}).get("folders", [])
                      if cand_key in (_scope_key(project), _scope_key(folder.split("/")[-1]))}
            if mapped:
                return next(iter(mapped)) if len(mapped) == 1 else None
            for folder in candidate_project_folders(vault_root):
                target = vault_root / folder / cand
                if target.is_dir() and not target.is_symlink():
                    return _vault_spelling(target.parent, cand)
        return None

    rel_path = current.relative_to(vault_root).as_posix()
    if scopes:
        target = _scope_key(rel_path)
        # A folder named only by a skipped entry never takes its parent's project.
        blocked = max((len(key) for key in scopes["blocked"]
                       if key in ("", target) or target.startswith(key + "/")), default=-1)
        for folder, project in scopes["folders"]:
            if target == folder or target.startswith(folder + "/"):
                if len(folder) > blocked:
                    return project
                break

    parts = rel_path.split("/")
    if len(parts) >= 2 and is_project_parent_folder(parts[0]):
        return parts[1]
    return None


def _project_rule_triggers(store, query):
    """Read opted-in triggers only from current, agent-visible Markdown rule records."""
    from beyin_v3 import _status_allowed
    allowed = None
    superseded = None
    with store._connect() as db:
        rows = db.execute("""
            SELECT m.source, r.payload FROM markdown_sources m JOIN records r ON r.id=m.id
            WHERE m.source LIKE '%/Kurallar.md' AND instr(r.payload, '"tetikler"') > 0
        """).fetchall()
    matched = set()
    for source, payload in rows:
        path = Path(source)
        folder = _scope_key(path.parent.as_posix())
        if path.name != 'Kurallar.md':
            continue
        record = json.loads(payload)
        if not _status_allowed(record, None):
            continue
        triggers = record.get('tetikler')
        if not isinstance(triggers, list) or not any(
            isinstance(term, str) and _query_mentions(_scope_key(term.strip()), query) for term in triggers
        ):
            continue
        if allowed is None:
            from beyin_v3_recap import source_filter  # only a vault with rule triggers needs it
            allowed = source_filter(store.vault_root, store.state_dir)
        if allowed(source):
            if superseded is None:
                superseded = store._superseded_ids()
            if record['id'] in superseded:
                continue
            snapshot = store.source_snapshot([path.name], source_directory=path.parent.as_posix(),
                                             budget_chars=2048)
            if any(item['source'] == source for item in snapshot['records']):
                matched.add(folder)
    return matched


def _query_mentions(key, query):
    # casefold() keeps İ as i + U+0307 and ı apart from i: "izmir", "İZMİR" and "İzmir" name one project.
    key, query = (text.replace('i\u0307', 'i').replace('ı', 'i') for text in (key, query))
    return len(key) >= 3 and re.search(r'(?<![\w\-])' + re.escape(key) + r'(?![\w\-])', query)


def _query_trigger_folders(store, q_folded):
    if store is None:
        return set()
    import sqlite3
    try:
        return _project_rule_triggers(store, q_folded)
    except (ValueError, OSError, sqlite3.Error):
        return set()  # An unavailable index cannot disable explicit project-name matching.


def _collect_known_projects(vault_root):
    try:
        scopes = read_project_scopes(vault_root)
    except ValueError:
        scopes = None

    known = {}
    folders = {}
    for folder, proj in scopes["folders"] if scopes else ():
        folders[_scope_key(folder)] = proj
        for name in (proj, folder.split("/")[-1]):
            known.setdefault(_scope_key(name), set()).add(proj)

    for folder in candidate_project_folders(vault_root):
        p_dir = vault_root / folder
        if p_dir.is_dir():
            try:
                for cand in p_dir.iterdir():
                    if cand.is_dir() and not cand.is_symlink():
                        rel, key = _scope_key(cand.relative_to(vault_root).as_posix()), _scope_key(cand.name)
                        if rel not in folders:
                            folders[rel] = cand.name
                            names = known.setdefault(key, set())
                            if key not in map(_scope_key, names):
                                names.add(cand.name)
            except OSError:
                pass
    return known, folders


def _query_matches(vault, query, store, require_trigger=False):
    """(projects whose rule trigger the query holds, projects it names)."""
    nothing = set(), set()
    if not vault or not isinstance(query, str) or not query.strip():
        return nothing
    try:
        vault_root = Path(vault).resolve(strict=True)
    except (RuntimeError, OSError, TypeError, ValueError):
        return nothing

    q_folded = _scope_key(query)
    trigger_folders = _query_trigger_folders(store, q_folded)
    if require_trigger and not trigger_folders:
        return nothing  # most prompts: the project folders are not even listed
    known, folders = _collect_known_projects(vault_root)
    triggers = {folders[folder] for folder in trigger_folders if folder in folders}
    named = {project for key, projects in known.items() if _query_mentions(key, q_folded) for project in projects}
    return triggers, named


def resolve_project_from_query(vault, query, *, store=None, require_trigger=False):
    """The one known project the query names or triggers; None when there is none or more than one."""
    triggers, named = _query_matches(vault, query, store, require_trigger)
    matches = triggers | named
    if len(matches) == 1 and (triggers or not require_trigger):
        return next(iter(matches))
    return None


def diagnose_project_query(vault, query, *, store=None):
    """Read-only breakdown of resolve_project_from_query for one query.

    'mention' is the default lookup (project name or trigger), 'trigger' the require_trigger one.
    Which of them a prompt uses, and the working-directory check, is the caller's decision."""
    triggers, named = _query_matches(vault, query, store)
    matches = triggers | named
    if not matches:
        return {kind: {'status': 'no_match', 'project': None} for kind in ('mention', 'trigger')}
    if len(matches) == 1:
        via = 'name' if not triggers else 'name_and_trigger' if named else 'trigger'
        mention = {'status': 'matched', 'project': next(iter(matches)), 'matched_via': via}
    else:
        mention = {'status': 'ambiguous', 'project': None, 'conflict_count': len(matches)}
    trigger = (dict(mention) if triggers else
               {'status': 'not_triggered', 'project': None, 'name_matched_count': len(named)})
    return {'mention': mention, 'trigger': trigger}
