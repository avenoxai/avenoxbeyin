"""Folder-based project scope management (.beyin-projects.json) for explicit-project gates. No models."""
from contextlib import suppress
from functools import cache
import json
import os
from pathlib import Path
import posixpath
import re
import sqlite3
import sys
import unicodedata

from beyin_v3 import PROJECT_SCOPES_FILE, _scope_folder_exists, _scope_key, _scope_path, record_scope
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


def _scope_entry_label(value):
    """A bounded, quoted spelling of one configured entry for warnings."""
    return repr(value[:120] + ("..." if len(value) > 120 else ""))


def _skipped_scope_targets(vault_root, value):
    """Block every plausible local target of an invalid entry. An empty key blocks the vault."""
    raw = unicodedata.normalize("NFC", value.replace("\\", "/")).strip()
    root = Path(vault_root)
    joined = raw if raw.startswith("/") or re.match(r"[A-Za-z]:", raw) else str(root).replace("\\", "/") + "/" + raw
    targets = [joined]
    # Include aliases such as /var -> /private/var, never network or drive-relative paths.
    bases = [root]
    if os.path.isabs(joined) and not joined.startswith("//"):
        with suppress(OSError, RuntimeError, ValueError):
            targets.append(os.path.realpath(joined))
    with suppress(OSError, RuntimeError, ValueError):
        bases.append(root.resolve())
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
    with suppress(Exception):
        sys.stderr.write("Warning: " + message + "\n")
        sys.stderr.flush()


def _schema_problem(data):
    if not isinstance(data, dict):
        return "expected JSON object", "not_an_object"
    unknown = sorted(set(data) - {"folders", "shared_unscoped"})
    if unknown:
        return "unsupported keys: " + ", ".join(unknown), "unsupported_keys"
    if not isinstance(data.get("folders", {}), dict) or not isinstance(data.get("shared_unscoped", False), bool):
        return "folders must be an object and shared_unscoped a boolean", "invalid_types"


def _load_scopes(vault_root, *, edit=False):
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    if path.is_symlink():
        raise ValueError("project scopes must be a regular vault-local file")
    if not path.exists():
        return None
    try:
        data = json.loads(read_settings_bytes(path).decode("utf-8-sig"))
    except (ValueError, OSError, RecursionError) as exc:
        message = f"invalid project scopes file; expected JSON in {PROJECT_SCOPES_FILE}"
        if not edit:
            raise ValueError(message) from exc
        if isinstance(exc, OSError):
            raise
        raise ValueError(f"{message} ({exc}); preserve and repair it first") from None
    problem = _schema_problem(data)
    if problem:
        if edit:
            raise ValueError(f"invalid project scopes configuration in {PROJECT_SCOPES_FILE}; preserve and repair it first")
        if problem[1] == "invalid_types":
            raise ValueError(f"{problem[0]}: {PROJECT_SCOPES_FILE}")
        raise ValueError(f"project scopes accept only folders and shared_unscoped: {PROJECT_SCOPES_FILE}")
    return data


def _scopes(vault_root, data, *, doctor):
    """Reads keep missing boundaries for stale index rows. Doctor lists existing folders only."""
    folders, shared = data.get("folders", {}), data.get("shared_unscoped", False)
    mapped, spelled, blocked = {}, {}, set()
    invalid, duplicate, missing = [], [], []

    def skip(raw, reason, targets):
        if not doctor:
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
            if not doctor:
                _scope_warning(f"project scope folder not found in the vault: {folder}")
        if mapped.get(key, project) != project:
            duplicate.append(f"{folder} (assigned to {mapped[key]} and {project})")
            skip(raw, "project scope folder is assigned twice", {key})
        mapped[key] = project
        spelled.setdefault(key, folder)
    for key in blocked:
        mapped.pop(key, None)
    skipped = bool(invalid or duplicate)
    if not doctor:
        if skipped and shared:
            _scope_warning(f"shared_unscoped stays off until the skipped {PROJECT_SCOPES_FILE} entries are fixed")
        return {
            "folders": sorted(mapped.items(), key=lambda item: -len(item[0])),
            "shared_unscoped": shared and not skipped,
            "blocked": sorted(blocked, key=len, reverse=True),
            "missing_folders": missing,
        }

    absent = set(map(_scope_key, missing))
    issues = {"missing_folders": missing, "duplicate_folders": duplicate, "invalid_entries": invalid}
    return {
        "status": "error" if skipped else ("warning" if missing else "ok"),
        "folders": {spelled[key]: project for key, project in mapped.items() if key not in absent},
        "shared_unscoped": shared,
        "shared_unscoped_effective": shared and not skipped,
        "blocked_folders": sorted(key or "." for key in blocked),
        **issues,
        "warnings": [f"{key}: {len(rows)}" for key, rows in issues.items() if rows],
    }


@names_file(PROJECT_SCOPES_FILE)
def read_project_scopes(vault_root):
    """None without a scope file: every gate keeps its exact-field behavior. A malformed file fails closed.
    The longest folder wins. Skipped entries block sharing until fixed."""
    data = _load_scopes(vault_root)
    return None if data is None else _scopes(vault_root, data, doctor=False)


def check_project_scopes(vault_root):
    """Inspect .beyin-projects.json for doctor without printing warnings."""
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
    except RecursionError:
        return refused("invalid JSON: JSONDecodeError", "invalid_json")
    except Exception as exc:
        if type(exc) is ValueError:
            return refused(str(exc), "not_a_regular_file")
        return refused(f"invalid JSON: {type(exc).__name__}", "invalid_json")
    problem = _schema_problem(data)
    return refused(*problem) if problem else _scopes(vault_root, data, doctor=True)


def _save_project_scopes(vault_root, data):
    path = Path(vault_root) / PROJECT_SCOPES_FILE
    content = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_file(path, content, keep_edits=True)


@names_file(PROJECT_SCOPES_FILE)
def _editable_scopes(vault, *, prune=False):
    """Keep original spellings for writing. Only prune can repair invalid entries."""
    data = _load_scopes(vault, edit=True)
    paths, invalid = {}, {}
    for raw, project in (data or {}).get("folders", {}).items():
        try:
            paths[raw] = _scope_path(raw)
            if not isinstance(project, str) or not project.strip():
                raise ValueError("project scope names must be non-empty strings")
        except ValueError as exc:
            if not prune:
                raise ValueError(f"{exc}: {_scope_entry_label(raw)} in {PROJECT_SCOPES_FILE}; "
                                 "fix it or run project-scope prune") from None
            invalid[raw] = str(exc)
    return data, paths, invalid


def _prune(vault, data, paths, invalid):
    if data is None:
        return {"status": "ok", "action": "prune", "pruned": [],
                "message": f"{PROJECT_SCOPES_FILE} absent", "folders": {}}
    folders = data.get("folders", {})
    pruned = [raw for raw in folders if raw in invalid or not _scope_folder_exists(vault, paths[raw])]
    shared = data.get("shared_unscoped", False)
    if not pruned:
        return {"status": "ok", "action": "prune", "pruned": [], "message": "no missing folders to prune",
                "folders": folders, "shared_unscoped": shared}
    for raw in pruned:
        del folders[raw]
    _save_project_scopes(vault, data)
    return {"status": "saved", "action": "prune", "pruned": pruned,
            "pruned_invalid": [f"{_scope_entry_label(raw)}: {why}" for raw, why in invalid.items()],
            "pruned_missing": [raw for raw in pruned if raw not in invalid],
            "folders": folders, "shared_unscoped": shared}


def manage(vault_root, action, folder=None, project=None, shared_unscoped=None):
    if action == "prune" and (folder is not None or project is not None):
        raise ValueError("project-scope prune tüm eşlemeleri denetler. --folder ve --project kullanılamaz. "
                         "Tek bir bağlantı için project-scope remove --folder <klasör> kullanın.")
    if shared_unscoped is not None and action != "add":
        raise ValueError("--shared-unscoped is only supported with project-scope add; "
                         "use project-scope add --folder <existing-folder> --project <project> "
                         "--shared-unscoped on|off")
    vault = Path(vault_root)
    if action == "list":
        return dict(check_project_scopes(vault), action="list")
    if action not in ("add", "remove", "prune"):
        _editable_scopes(vault)
        raise ValueError("unknown project-scope action: " + str(action))

    # Only a real edit takes the writer lock, which creates .beyin-note-write/ in the vault.
    from beyin_v3_notes import vault_locked
    with vault_locked(vault.resolve()):
        if action == "prune":
            return _prune(vault, *_editable_scopes(vault, prune=True))
        data, paths, _ = _editable_scopes(vault)
        if action == "add" and (not folder or not isinstance(project, str) or not project.strip()):
            raise ValueError("project-scope add requires both --folder and --project")
        if not folder:
            raise ValueError("project-scope remove requires --folder")
        folder = _scope_path(folder)
        if action == "add":
            if not _scope_folder_exists(vault, folder):
                raise ValueError("project scope folder not found in the vault: " + folder)
            # An editor may have saved during the directory lookup.
            data, paths, _ = _editable_scopes(vault)
            data = data or {}
            data.setdefault("folders", {})
        elif data is None:
            raise ValueError(f"{PROJECT_SCOPES_FILE} does not exist")

        # Both removal and reassignment retire every spelling of this folder.
        folders = data.get("folders", {})
        key = _scope_key(folder)
        matches = [raw for raw, path in paths.items() if _scope_key(path) == key]
        if action == "remove" and project is not None and any(folders[raw] != project.strip() for raw in matches):
            raise ValueError("Klasörün geçerli bağlantısı --project ile eşleşmiyor. "
                             "Bağlantıları project-scope list ile kontrol edin.")
        for raw in matches:
            del folders[raw]
        if action == "add":
            folders[folder] = project.strip()
            if shared_unscoped is not None:
                data["shared_unscoped"] = shared_unscoped == "on"
            data.setdefault("shared_unscoped", False)
            result = {"folder": folder, "project": folders[folder]}
        elif matches:
            result = {"folder": matches[0]}
        else:
            raise ValueError(f"folder not found in project scopes: {folder}")
        _save_project_scopes(vault, data)
        return {"status": "saved", "action": action, **result,
                "folders": folders, "shared_unscoped": data.get("shared_unscoped", False)}


def is_project_parent_folder(name, vault_root=None) -> bool:
    """Accept 'Projeler', '01 Projects', '🏰 300-Projects' and similar names."""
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
    """Exact names matter even on case-insensitive or Unicode-normalizing volumes."""
    try:
        names = os.listdir(parent)
    except OSError:
        return name
    key = _scope_key(name)
    return name if name in names else next((entry for entry in names if _scope_key(entry) == key), name)


def _optional_scopes(vault):
    with suppress(ValueError):
        return read_project_scopes(vault)


def resolve_active_project(vault, cwd):
    """Match a folder in the vault or up to four names of an external working directory."""
    try:
        vault_root = Path(vault).resolve(strict=True)
        current = Path(cwd).resolve(strict=True)
    except (RuntimeError, OSError, TypeError, ValueError):
        return None

    scopes = _optional_scopes(vault_root)
    if not current.is_relative_to(vault_root):
        parents = None
        for directory in (current, *current.parents)[:-1][:4]:
            cand = directory.name
            cand_key = _scope_key(cand)
            mapped = {project for folder, project in (scopes or {}).get("folders", [])
                      if cand_key in (_scope_key(project), _scope_key(folder.split("/")[-1]))}
            if mapped:
                return next(iter(mapped)) if len(mapped) == 1 else None
            if parents is None:
                parents = candidate_project_folders(vault_root)
            folded_cand = cand_key.replace("i\u0307", "i")
            for folder in parents:
                try:
                    with os.scandir(vault_root / folder) as listing:
                        matches = [entry.name for entry in listing
                                   if entry.is_dir(follow_symlinks=False)
                                   and _scope_key(entry.name).replace("i\u0307", "i") == folded_cand]
                except OSError:
                    continue
                if len(matches) == 1:
                    return matches[0]
                if len(matches) > 1:
                    exact = [name for name in matches if name == cand]
                    return exact[0] if len(exact) == 1 else None
        return None

    rel_path = current.relative_to(vault_root).as_posix()
    if scopes:
        # A trailing slash includes the working directory itself in the engine's scope check. A folder
        # named only by a skipped entry never takes its parent's project.
        project = record_scope({"source": rel_path + "/"}, scopes)
        if isinstance(project, str):
            return project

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
    # Text pasted from a chat answer may hold U+2010 or U+2011 for the hyphen of "Atlas-Web".
    key, query = (text.replace('i\u0307', 'i').replace('ı', 'i').replace('\u2010', '-').replace('\u2011', '-')
                  for text in (key, query))
    return len(key) >= 3 and re.search(r'(?<![\w\-])' + re.escape(key) + r'(?![\w\-])', query)


def _collect_known_projects(vault_root):
    scopes = _optional_scopes(vault_root)
    known = {}
    folders = {}
    for folder, proj in scopes["folders"] if scopes else ():
        folders[_scope_key(folder)] = proj
        for name in (proj, folder.split("/")[-1]):
            known.setdefault(_scope_key(name), set()).add(proj)

    for folder in candidate_project_folders(vault_root):
        p_dir = vault_root / folder
        with suppress(OSError):
            for cand in p_dir.iterdir():
                if not cand.is_dir() or cand.is_symlink():
                    continue
                rel = _scope_key(cand.relative_to(vault_root).as_posix())
                if rel not in folders:
                    folders[rel] = cand.name
                    key = _scope_key(cand.name)
                    names = known.setdefault(key, set())
                    if key not in map(_scope_key, names):
                        names.add(cand.name)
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
    trigger_folders = set()
    if store is not None:
        with suppress(ValueError, OSError, sqlite3.Error):  # without an index project names still match
            trigger_folders = _project_rule_triggers(store, q_folded)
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
    """Report both the mention and trigger-only interpretations of the same query."""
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
