"""Folder-based project scope management (.beyin-projects.json) for explicit-project gates. No models."""
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import unicodedata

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


def _scope_path(value):
    if not isinstance(value, str):
        raise ValueError("project scope folder must be a string")
    folder = unicodedata.normalize("NFC", value.replace("\\", "/")).strip().strip("/")
    parts = folder.split("/")
    if not folder or value.strip().startswith(("/", "\\")) or re.match(r"[A-Za-z]:", folder) or ".." in parts or "." in parts:
        raise ValueError("project scope folder must be vault-relative")
    return folder


def _scope_key(value):
    return unicodedata.normalize("NFC", value.replace("\\", "/")).casefold()


def _scope_folder_exists(vault_root, folder):
    """Every configured folder must name a real vault folder under the matching rule.

    A mistyped or renamed folder would otherwise match nothing, and with shared_unscoped
    its notes would silently join every other project's scope.
    """
    current = Path(vault_root)
    for part in folder.split("/"):
        key = _scope_key(part)
        try:
            with os.scandir(current) as entries:
                match = next((entry.name for entry in entries if entry.is_dir() and _scope_key(entry.name) == key), None)
        except OSError:
            return False
        if match is None:
            return False
        current = current / match
    return True


def _scope_entry_label(value):
    """A bounded, quoted spelling of one configured entry for warnings."""
    text = value if isinstance(value, str) else repr(value)
    return repr(text[:120] + ("..." if len(text) > 120 else ""))


def _skipped_scope_targets(vault_root, value):
    """Scope keys of the vault folders a skipped entry may have meant; empty outside the vault.

    "" stands for the whole vault. A key only ever blocks records for every project (#419)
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


def _scope_warning(message):
    try:
        sys.stderr.write("Warning: " + message + "\n")
        sys.stderr.flush()
    except Exception:
        pass


def _classify_scope_entries(vault_root, folders, warn):
    """Split configured entries into usable mappings and skipped ones, without raising (#419).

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
    assigns to any project. Another project's records never enter a project's scope.
    Missing folders are skipped with a warning so unrelated projects remain fully functional.
    An invalid entry is skipped with a warning (#419): the folder it may name is blocked for
    every project and shared_unscoped stays off until it is fixed. A malformed file still
    fails closed.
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
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    if not path.exists() and not path.is_symlink():
        return {"status": "absent", "folders": {}, "shared_unscoped": False,
                "missing_folders": [], "duplicate_folders": [], "invalid_entries": [], "warnings": []}
    if path.is_symlink():
        return {"status": "error", "error": "project scopes must be a regular vault-local file",
                "folders": {}, "shared_unscoped": False, "missing_folders": [],
                "duplicate_folders": [], "invalid_entries": [], "warnings": ["symlink_not_allowed"]}
    try:
        from beyin_v3 import load_json  # nested too deeply reads as the same JSONDecodeError
    except ImportError:  # a 3.25.0 beyin_v3.py beside this file: the handler below takes any error
        load_json = json.loads
    try:
        data = load_json(read_settings_bytes(path).decode("utf-8-sig"))
    except Exception as exc:
        if type(exc) is ValueError:  # a pipe, device or folder under this name: named, never waited on
            return {"status": "error", "error": str(exc),
                    "folders": {}, "shared_unscoped": False, "missing_folders": [],
                    "duplicate_folders": [], "invalid_entries": [], "warnings": ["not_a_regular_file"]}
        return {"status": "error", "error": f"invalid JSON: {type(exc).__name__}",
                "folders": {}, "shared_unscoped": False, "missing_folders": [],
                "duplicate_folders": [], "invalid_entries": [], "warnings": ["invalid_json"]}
    if not isinstance(data, dict):
        return {"status": "error", "error": "expected JSON object",
                "folders": {}, "shared_unscoped": False, "missing_folders": [],
                "duplicate_folders": [], "invalid_entries": [], "warnings": ["not_an_object"]}
    unknown_keys = sorted(set(data) - {"folders", "shared_unscoped"})
    if unknown_keys:
        return {"status": "error", "error": "unsupported keys: " + ", ".join(unknown_keys),
                "folders": {}, "shared_unscoped": False, "missing_folders": [],
                "duplicate_folders": [], "invalid_entries": [], "warnings": ["unsupported_keys"]}
    folders = data.get("folders", {})
    shared = data.get("shared_unscoped", False)
    if not isinstance(folders, dict) or not isinstance(shared, bool):
        return {"status": "error", "error": "folders must be an object and shared_unscoped a boolean",
                "folders": {}, "shared_unscoped": False, "missing_folders": [],
                "duplicate_folders": [], "invalid_entries": [], "warnings": ["invalid_types"]}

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
        # What explicit project reads actually apply while skipped entries remain (#419).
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
    # Listing, an unknown action and --shared-unscoped outside add (#607) are refused or
    # answered by _manage before any write, so they must leave the vault untouched.
    if action not in ('add', 'remove', 'prune') or (shared_unscoped is not None and action != 'add'):
        return _manage(vault_root, action, folder, project, shared_unscoped)
    from types import SimpleNamespace
    from beyin_v3_notes import locked
    with locked(SimpleNamespace(root=Path(vault_root).resolve())):
        return _manage(vault_root, action, folder, project, shared_unscoped)


@names_file(PROJECT_SCOPES_FILE)
def _check_before_edit(vault_root, action):
    """Never replace malformed user configuration with an empty object."""
    path = vault_root / PROJECT_SCOPES_FILE
    if path.is_symlink():
        raise ValueError('project scopes must be a regular vault-local file')
    if path.exists():
        # Never replace malformed user configuration with an empty object.
        try:
            data = json.loads(read_settings_bytes(path).decode('utf-8-sig'))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f'invalid project scopes file; expected JSON in {PROJECT_SCOPES_FILE} '
                             f'({exc}); preserve and repair it first') from None
        if (not isinstance(data, dict) or set(data) - {'folders', 'shared_unscoped'} or
                not isinstance(data.get('folders', {}), dict) or
                not isinstance(data.get('shared_unscoped', False), bool)):
            raise ValueError(f'invalid project scopes configuration in {PROJECT_SCOPES_FILE}; preserve and repair it first')
        # prune is the repair: it removes the entries these checks refuse (#419).
        for configured_folder, configured_project in (data.get('folders', {}).items() if action != "prune" else ()):
            try:
                _scope_path(configured_folder)
            except ValueError as exc:
                # Name the entry; prune or a manual edit repairs it (#419).
                raise ValueError(f"{exc}: {_scope_entry_label(configured_folder)} in {PROJECT_SCOPES_FILE}; "
                                 "fix it or run project-scope prune") from None
            if not isinstance(configured_project, str) or not configured_project.strip():
                raise ValueError(f"project scope names must be non-empty strings: "
                                 f"{_scope_entry_label(configured_folder)} in {PROJECT_SCOPES_FILE}; "
                                 "fix it or run project-scope prune")


def _manage(vault_root, action, folder=None, project=None, shared_unscoped=None):
    """CLI handler for beyin.py project-scope list|add|remove|prune."""
    if shared_unscoped is not None and action != "add":
        raise ValueError("--shared-unscoped is only supported with project-scope add; "
                         "use project-scope add --folder <existing-folder> --project <project> "
                         "--shared-unscoped on|off")
    vault_root = Path(vault_root)
    path = vault_root / PROJECT_SCOPES_FILE

    if action == "list":
        report = check_project_scopes(vault_root)
        report["action"] = "list"
        return report

    _check_before_edit(vault_root, action)

    if action == "add":
        if not folder or not isinstance(project, str) or not project.strip():
            raise ValueError("project-scope add requires both --folder and --project")
        folder_norm = _scope_path(folder)
        if not _scope_folder_exists(vault_root, folder_norm):
            raise ValueError("project scope folder not found in the vault: " + folder_norm)
        data = {}
        if path.exists():
            try:
                data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
            except Exception as exc:
                raise ValueError(f"existing {PROJECT_SCOPES_FILE} is invalid JSON: {exc}") from exc
            if not isinstance(data, dict):
                data = {}
        folders = data.get("folders", {})
        if not isinstance(folders, dict):
            folders = {}
        # An explicit add reassigns this folder's existing normalized spelling.
        # Normalize the stored entry too: "a/" and "a" are one folder to the reader.
        for existing in list(folders):
            if _scope_key(_scope_path(existing)) == _scope_key(folder_norm):
                del folders[existing]
        folders[folder_norm] = project.strip()
        data["folders"] = folders
        if shared_unscoped is not None:
            data["shared_unscoped"] = (shared_unscoped == "on")
        elif "shared_unscoped" not in data:
            data["shared_unscoped"] = False
        _save_project_scopes(vault_root, data)
        return {"status": "saved", "action": "add", "folder": folder_norm, "project": project.strip(),
                "folders": folders, "shared_unscoped": data["shared_unscoped"]}

    if action == "remove":
        if not folder:
            raise ValueError("project-scope remove requires --folder")
        folder_norm = _scope_path(folder)
        if not path.exists():
            raise ValueError(f"{PROJECT_SCOPES_FILE} does not exist")
        try:
            data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
        except Exception as exc:
            raise ValueError(f"existing {PROJECT_SCOPES_FILE} is invalid JSON: {exc}") from exc
        folders = data.get("folders", {})
        if not isinstance(folders, dict):
            raise ValueError(f"{PROJECT_SCOPES_FILE} folders must be an object")

        target_key = _scope_key(folder_norm)
        matched = [f for f in folders if _scope_key(_scope_path(f)) == target_key]
        if not matched:
            raise ValueError(f"folder not found in project scopes: {folder_norm}")
        matched_folder = matched[0]
        for stored in matched:
            del folders[stored]
        data["folders"] = folders
        _save_project_scopes(vault_root, data)
        return {"status": "saved", "action": "remove", "folder": matched_folder,
                "folders": folders, "shared_unscoped": data.get("shared_unscoped", False)}

    if action == "prune":
        if not path.exists():
            return {"status": "ok", "action": "prune", "pruned": [], "message": f"{PROJECT_SCOPES_FILE} absent", "folders": {}}
        try:
            data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
        except Exception as exc:
            raise ValueError(f"existing {PROJECT_SCOPES_FILE} is invalid JSON: {exc}") from exc
        folders = data.get("folders", {})
        if not isinstance(folders, dict):
            raise ValueError(f"{PROJECT_SCOPES_FILE} folders must be an object")
        # A missing folder, and an entry the scope reader skips as invalid (#419): a path that is
        # not vault-relative, or an empty or non-string project. Every other entry stays as written.
        pruned, invalid, missing = [], [], []
        for raw_folder, configured_project in list(folders.items()):
            try:
                norm = _scope_path(raw_folder)
            except ValueError as exc:
                reason = str(exc)
            else:
                if not isinstance(configured_project, str) or not configured_project.strip():
                    reason = "project scope names must be non-empty strings"
                elif not _scope_folder_exists(vault_root, norm):
                    reason = None
                else:
                    continue
            pruned.append(raw_folder)
            if reason:
                invalid.append(f"{_scope_entry_label(raw_folder)}: {reason}")
            else:
                missing.append(raw_folder)
            del folders[raw_folder]
        if pruned:
            data["folders"] = folders
            _save_project_scopes(vault_root, data)
            return {"status": "saved", "action": "prune", "pruned": pruned, "pruned_invalid": invalid,
                    "pruned_missing": missing, "folders": folders,
                    "shared_unscoped": data.get("shared_unscoped", False)}
        return {"status": "ok", "action": "prune", "pruned": [], "message": "no missing folders to prune",
                "folders": folders, "shared_unscoped": data.get("shared_unscoped", False)}

    raise ValueError("unknown project-scope action: " + str(action))





def _names_projects(name) -> bool:
    """'Projeler', '🚀 Projeler', '01 Projects' and names ending in '-Projects' or '-Projeler' (the
    official template's '🏰 300-Projects'). An emoji and a number before the word say nothing."""
    lower = name.lower()
    return (lower.endswith(('-projects', '-projeler', '_projects', '_projeler'))
            or not name.startswith('.') and re.sub(r'^[\W\d_]+', '', lower) in ('projects', 'projeler'))


def candidate_project_folders(vault_root=None) -> list[str]:
    """Candidate project parent folders for rule discovery and project resolution (#467).
    Prioritizes standard conventions and discovers root directories by _names_projects.
    """
    seen = set()
    result = []

    def add(name: str):
        if name and name not in seen:
            seen.add(name)
            result.append(name)

    for folder in ('projects', 'Projeler', 'projeler', 'Projects', '🏰 300-Projects', '300-Projects'):
        add(folder)

    if vault_root is not None:
        try:
            root = Path(vault_root)
            if root.is_dir():
                for entry in sorted(root.iterdir()):
                    if entry.is_dir() and not entry.is_symlink():
                        if _names_projects(entry.name):
                            add(entry.name)
        except OSError:
            pass

    return result


def is_project_parent_folder(name: str, vault_root=None) -> bool:
    if not isinstance(name, str) or not name:
        return False
    if name in candidate_project_folders(vault_root):
        return True
    return _names_projects(name)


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
    """Resolve the active project name from the current working directory.
    Matches .beyin-projects.json rules and standard/discovered project folders.
    Also handles sibling/external repositories outside the vault.
    Returns None if unscoped or ambiguous.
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
        cand_names = [current.name]
        for p in current.parents:
            if p == p.parent:
                break
            cand_names.append(p.name)
            if len(cand_names) >= 4:
                break
        # Consider all discovery sources at each depth before walking outward.
        for cand in cand_names:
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

    try:
        rel_path = current.relative_to(vault_root).as_posix()
    except (ValueError, TypeError):
        return None

    if scopes and "folders" in scopes:
        target = _scope_key(rel_path)
        # A folder named only by a skipped entry never takes its parent's project (#419).
        blocked = max((len(key) for key in scopes.get("blocked", ())
                       if key in ("", target) or target.startswith(key + "/")), default=-1)
        for folder, project in scopes.get("folders", []):
            if target == folder or target.startswith(folder + "/"):
                if len(folder) > blocked:
                    return project
                break

    parts = rel_path.split("/")
    if len(parts) >= 2 and is_project_parent_folder(parts[0], vault_root):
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
    if scopes and "folders" in scopes:
        for folder, proj in scopes.get("folders", []):
            folders[_scope_key(folder)] = proj
            known.setdefault(_scope_key(proj), set()).add(proj)
            base = folder.split("/")[-1]
            if base:
                known.setdefault(_scope_key(base), set()).add(proj)

    for folder in candidate_project_folders(vault_root):
        p_dir = vault_root / folder
        if p_dir.is_dir():
            try:
                for cand in p_dir.iterdir():
                    if cand.is_dir() and not cand.is_symlink():
                        rel_key = _scope_key(cand.relative_to(vault_root).as_posix())
                        if rel_key not in folders:
                            folders[rel_key] = cand.name
                            known.setdefault(_scope_key(cand.name), set()).add(cand.name)
            except OSError:
                pass
    return known, folders


def resolve_project_from_query(vault, query, *, store=None, require_trigger=False):
    """Detect if the query explicitly mentions a known project scope from the vault.
    Returns the canonical project name if exactly one known project is mentioned,
    or None if ambiguous (multiple mentioned) or none mentioned.
    """
    if not vault or not query or not isinstance(query, str) or not query.strip():
        return None
    try:
        vault_root = Path(vault).resolve(strict=True)
    except (RuntimeError, OSError, TypeError, ValueError):
        return None

    q_folded = _scope_key(query)
    trigger_folders = _query_trigger_folders(store, q_folded)
    if require_trigger and not trigger_folders:
        return None

    known, folders = _collect_known_projects(vault_root)
    if not known:
        return None

    triggers = {folders[folder] for folder in trigger_folders if folder in folders}
    matches = set(triggers)
    for key, canon in known.items():
        if _query_mentions(key, q_folded):
            matches.update(canon)
    if len(matches) == 1 and (triggers or not require_trigger):
        return next(iter(matches))
    return None


def diagnose_project_query(vault, query, *, store=None):
    """Read-only breakdown of resolve_project_from_query for one query (#1489).

    'mention' is the default lookup (project name or trigger), 'trigger' the require_trigger one.
    Which of them a prompt uses, and the working-directory check, is the caller's decision."""
    empty = {'status': 'no_match', 'project': None}
    if not vault or not query or not isinstance(query, str) or not query.strip():
        return {'mention': dict(empty), 'trigger': dict(empty)}
    try:
        vault_root = Path(vault).resolve(strict=True)
    except (RuntimeError, OSError, TypeError, ValueError):
        return {'mention': dict(empty), 'trigger': dict(empty)}

    q_folded = _scope_key(query)
    trigger_folders = _query_trigger_folders(store, q_folded)
    known, folders = _collect_known_projects(vault_root)
    if not known:
        return {'mention': dict(empty), 'trigger': dict(empty)}

    triggers = {folders[folder] for folder in trigger_folders if folder in folders}
    name_matches = set()
    for key, canon in known.items():
        if _query_mentions(key, q_folded):
            name_matches.update(canon)
    all_matches = triggers | name_matches

    if not all_matches:
        return {'mention': dict(empty), 'trigger': dict(empty)}

    if len(all_matches) == 1:
        proj = next(iter(all_matches))
        via = ('name_and_trigger' if proj in name_matches and proj in triggers
               else 'trigger' if proj in triggers else 'name')
        mention = {'status': 'matched', 'project': proj, 'matched_via': via}
    else:
        mention = {'status': 'ambiguous', 'project': None, 'conflict_count': len(all_matches)}

    if not triggers:
        trigger = {'status': 'not_triggered', 'project': None, 'name_matched_count': len(name_matches)}
    elif len(all_matches) == 1:
        proj = next(iter(all_matches))
        via = 'name_and_trigger' if proj in name_matches and proj in triggers else 'trigger'
        trigger = {'status': 'matched', 'project': proj, 'matched_via': via}
    else:
        trigger = {'status': 'ambiguous', 'project': None, 'conflict_count': len(all_matches)}

    return {'mention': mention, 'trigger': trigger}
