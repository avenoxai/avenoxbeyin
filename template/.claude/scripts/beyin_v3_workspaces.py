"""Workspace registry and provisioning.

Workspace metadata lives in ``.beyin-workspaces.json``. The folder bindings live only in the
``folders`` map of ``.beyin-projects.json``, and a workspace's sources are always derived from it:
a ``project-scope add/remove``, also by an older release, can never leave a stale binding here.
"""
from contextlib import nullcontext, suppress
from datetime import datetime, timezone
from functools import partial
import json
import os
from pathlib import Path
import re
import unicodedata
import uuid

from beyin_v3 import _scope_folder_exists, _scope_key, _scope_path, sensitive_excluded
import beyin_v3_projects as projects
try:
    from beyin_v3 import load_json
except ImportError:  # a 3.25.0 beyin_v3.py beside this file (interrupted update, rollback)
    def load_json(text, **kwargs):
        try:
            return json.loads(text, **kwargs)
        except RecursionError:
            raise json.JSONDecodeError('JSON nested too deeply', '', 0) from None
try:
    from beyin_v3_files import names_file, remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path, **_):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

    def names_file(_name):
        return lambda read: read

WORKSPACES_FILE = ".beyin-workspaces.json"
REGISTRY_SCHEMA_VERSION = 1

WORKSPACE_KINDS = ("software", "learning", "career", "research", "personal", "general", "custom")
# A record left by an interrupted or failed provisioning; `workspace provision <id>` resumes it.
RESUMABLE_PROVISION_STATES = ("pending", "failed")


class WorkspaceProvisionError(RuntimeError):
    """Provisioning failed; ``workspace_reconciliation`` reports what the rollback left behind."""

    def __init__(self, message, reconciliation):
        super().__init__(message)
        self.workspace_reconciliation = reconciliation


def _now():
    return datetime.now(timezone.utc).isoformat()


def _source_key(value):
    return _scope_key(_scope_path(value))


def _locked(vault_root):
    from beyin_v3_notes import vault_locked  # only a write needs it; the prompt hook reads
    return vault_locked(vault_root)


def _required_id(workspace_id, *, new=False, kind="general"):
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("workspace ID must be a non-empty string" if new else "workspace ID required")
    workspace_id = workspace_id.strip()
    if new and not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", workspace_id):
        raise ValueError("workspace ID must be 1-64 characters alphanumeric, hyphen or underscore")
    if new and kind not in WORKSPACE_KINDS:
        raise ValueError(f"invalid workspace kind: {kind}. Expected one of: {', '.join(WORKSPACE_KINDS)}")
    return workspace_id


@names_file(WORKSPACES_FILE)
def _read_registry(vault_root):
    """(registry, present). Fails closed on a symlink, invalid JSON or wrong field types."""
    path = Path(vault_root) / WORKSPACES_FILE
    if path.is_symlink():
        raise ValueError("workspace registry must be a regular vault-local file")
    if not path.exists():
        return {"schema_version": REGISTRY_SCHEMA_VERSION, "workspaces": {}}, False
    try:
        raw = projects.read_settings_bytes(path)  # a pipe or device here raises ValueError, never waits
    except OSError as exc:
        raise ValueError(f"invalid workspace registry {WORKSPACES_FILE}; expected JSON") from exc
    try:
        data = load_json(raw.decode("utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"invalid workspace registry {WORKSPACES_FILE}; expected JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("workspaces"), dict):
        raise ValueError(f"{WORKSPACES_FILE} must be an object with a workspaces object")
    version = data.get("schema_version")
    if type(version) is not int or version < 1:
        raise ValueError(f"{WORKSPACES_FILE} schema_version must be a positive integer")
    for workspace_id, entry in data["workspaces"].items():
        if not isinstance(entry, dict):
            raise ValueError(f"workspace registry entry must be an object: {workspace_id}")
        for field in ("name", "kind", "lifecycle", "rules_file", "memory_policy"):
            if field in entry and not isinstance(entry[field], str):
                raise ValueError(f"workspace {workspace_id}: {field} must be a string")
        roots = entry.get("note_roots", [])
        if not isinstance(roots, list) or not all(isinstance(root, str) for root in roots):
            raise ValueError(f"workspace {workspace_id}: note_roots must be a list of strings")
        if not isinstance(entry.get("provision", {}), dict):
            raise ValueError(f"workspace {workspace_id}: provision must be an object")
    return data, True


def _writable_registry(vault_root):
    registry, _ = _read_registry(vault_root)
    if registry["schema_version"] > REGISTRY_SCHEMA_VERSION:
        raise ValueError(f"{WORKSPACES_FILE} was written by a newer Beyin release; update before changing workspaces")
    return registry


def _save_registry(vault_root, registry):
    path = Path(vault_root) / WORKSPACES_FILE
    if path.is_symlink():
        raise ValueError("workspace registry must be a regular vault-local file")
    content = (json.dumps(registry, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_file(path, content, keep_edits=True)


def _read_scopes(vault_root, *, write=False):
    """(the raw scope file, {project: its folders}) after the runtime's own fail-closed validation.

    The groups hold only the entries the scope reader uses; it already warned about each skipped one.
    With write=True a skipped entry is an error that names it: never edit past one."""
    if projects.read_project_scopes(vault_root) is None:
        return {"folders": {}}, {}
    path = Path(vault_root) / projects.PROJECT_SCOPES_FILE
    try:
        data = load_json(projects.read_settings_bytes(path).decode("utf-8-sig"))
    except (ValueError, OSError) as exc:
        raise ValueError("invalid project scopes file; expected JSON in .beyin-projects.json") from exc
    if (not isinstance(data, dict) or set(data) - {"folders", "shared_unscoped"}
            or not isinstance(data.get("folders", {}), dict)
            or not isinstance(data.get("shared_unscoped", False), bool)):
        raise ValueError("project scopes changed while reading; retry")

    entries, seen, blocked = [], {}, set()
    for folder, project in data.setdefault("folders", {}).items():
        try:
            source = _scope_path(folder)
            if not isinstance(project, str) or not project.strip():
                raise ValueError("project scope names must be non-empty strings")
            key = _scope_key(source)
            if seen.setdefault(key, project) != project:
                blocked.add(key)
                raise ValueError(f"folder assigned to multiple projects: {source}")
            entries.append((key, source, project))
        except ValueError as exc:
            if write:
                label = projects._scope_entry_label(folder)
                raise ValueError(f"{exc}: {label} in {projects.PROJECT_SCOPES_FILE}; "
                                 "fix it or run project-scope prune") from None
    sources = {}
    for key, source, project in entries:
        if key not in blocked:
            sources.setdefault(project, []).append(source)
    return data, sources


def _owner(folders, folder, required=None):
    """(stored spelling, project) of the binding for this folder, or (None, None)."""
    key = _source_key(folder)
    matches = [(name, owner) for name, owner in folders.items() if _source_key(name) == key]
    if not matches:
        return None, None
    owners = {owner for _, owner in matches}
    if required is not None:
        for _, owner in matches:
            if owner != required:
                raise ValueError(f"source folder {folder} is already assigned to workspace {owner}")
    if len(owners) > 1:
        raise ValueError(f"source folder {folder} is assigned to multiple workspaces")
    return matches[0]


def _edit_bindings(vault_root, workspace_id, sources, *, remove):
    """Bind or unbind folders in .beyin-projects.json; returns the folders this call changed.

    Only a binding that still names this workspace is removed; a folder another `project-scope add`
    reassigned keeps its new owner."""
    data, _ = _read_scopes(vault_root, write=True)
    folders = data["folders"]
    changed = []
    for folder in sources:
        _, owner = _owner(folders, folder, required=None if remove else workspace_id)
        if remove:
            if owner != workspace_id:
                continue
            key = _source_key(folder)
            matched = [name for name, current in folders.items() if _source_key(name) == key]
            for name in matched:
                del folders[name]
        elif owner == workspace_id:
            continue
        else:
            folders[folder] = workspace_id
        changed.append(folder)
    if changed:
        if not remove:
            data.setdefault("shared_unscoped", False)
        projects._save_project_scopes(vault_root, data)
    return changed


_bind = partial(_edit_bindings, remove=False)
_unbind = partial(_edit_bindings, remove=True)


def _project_parent(vault_root):
    """The vault's own project folder ('🏰 300-Projects' in the official template), else projects."""
    try:
        with os.scandir(vault_root) as entries:
            folders = {_scope_key(entry.name): entry.name for entry in entries
                       if entry.is_dir(follow_symlinks=False)}
    except OSError:
        return "projects"
    for name in projects.candidate_project_folders(vault_root):
        if _scope_key(name) in folders:
            return folders[_scope_key(name)]
    return "projects"


def _entry(project, vault_root, rules_file=None, *, parent=None):
    if not isinstance(rules_file, str) or not rules_file.strip():
        rules_file = f"{parent or _project_parent(vault_root)}/{project}/Kurallar.md"
    return {
        "id": project,
        "name": project,
        "kind": "general",
        "lifecycle": "active",
        "rules_file": rules_file,
        "note_roots": [f"notes/{project}"],
        "memory_policy": "selective",
    }


def _view(workspace_id, entry, sources, registered):
    view = dict(entry)
    view["id"] = workspace_id
    view.setdefault("name", workspace_id)
    view.setdefault("kind", "general")
    view.setdefault("lifecycle", "active")
    view.setdefault("note_roots", [])
    view["sources"] = sources.get(workspace_id, [])
    view["registered"] = registered
    if isinstance(view.get("provision"), dict):
        view["provision"] = {key: value for key, value in view["provision"].items() if key not in ("token", "plan")}
    return view


def read_workspaces(vault_root):
    """Registered workspaces plus every project the scope file names without a registry entry."""
    registry, _ = _read_registry(vault_root)
    _, sources = _read_scopes(vault_root)
    result = {workspace_id: _view(workspace_id, entry, sources, True)
              for workspace_id, entry in registry["workspaces"].items()}
    parent = None
    for project in sources:
        if project not in result:
            parent = parent or _project_parent(vault_root)
            result[project] = _view(project, _entry(project, vault_root, parent=parent), sources, False)
    return result


def _spellings(text):
    """The key as casefold() reads it (I is i) and as Turkish does (I is ı, İ is i).

    Typed lowercase, ı and i stay two letters: "bu tip hata" does not name the workspace "Tıp"."""
    text = unicodedata.normalize("NFC", text).replace("\u2010", "-").replace("\u2011", "-")  # as in _query_mentions
    return _scope_key(text), _scope_key(text.replace("I", "ı"))


def matching_workspace_ids(vault_root, query):
    """Active workspace IDs explicitly named in a natural-language query. A match never grants record
    access; the caller decides what zero or several matches mean."""
    if not isinstance(query, str) or not query.strip():
        return []
    queries = _spellings(query)
    matches, exact, similar = set(), set(), []
    for workspace_id, workspace in read_workspaces(vault_root).items():
        if workspace.get("lifecycle") != "active":
            continue
        for name in (workspace_id, workspace["name"]):
            spellings = _spellings(name.strip())
            key = spellings[0]
            if not key:
                continue
            plain = key.replace("ı", "i")
            patterns = [re.compile(r"(?<![\w-])" + re.escape(s) + r"(?![\w-])") for s in spellings]
            if patterns[0].search(queries[0]):
                matches.add(workspace_id)
                exact.add(plain)
            elif any(pattern.search(text) for pattern in patterns for text in queries):
                similar.append((workspace_id, plain))
    # "kır" written exactly names that workspace, not its twin "kir" as well.
    matches.update(workspace_id for workspace_id, plain in similar if plain not in exact)
    return sorted(matches)


def _workspace_view(vault_root, workspace_id):
    view = read_workspaces(vault_root).get(workspace_id)
    # A legacy project whose last folder was just disconnected has no record left.
    if view is None:
        return _view(workspace_id, _entry(workspace_id, vault_root), {}, False)
    return view


def list_workspaces(vault_root, include_archived=False, kind=None):
    return [ws for _, ws in sorted(read_workspaces(vault_root).items())
            if (include_archived or ws["lifecycle"] != "archived") and (not kind or ws["kind"] == kind)]


def inspect_workspace(vault_root, workspace_id):
    workspace_id = _required_id(workspace_id)
    ws = read_workspaces(vault_root).get(workspace_id)
    if ws is None:
        raise ValueError(f"workspace not found: {workspace_id}")
    ws["sources_detail"] = [{"folder": src, "exists": _scope_folder_exists(vault_root, src)}
                            for src in ws["sources"]]
    try:
        ws["rules_exist"] = (Path(vault_root) / _scope_path(ws.get("rules_file"))).is_file()
    except ValueError:
        ws["rules_exist"] = False
    return ws


def create_workspace(vault_root, workspace_id, name=None, kind="general", sources=None, rules_file=None, note_roots=None):
    """Register a new workspace and bind its initial source folders."""
    with _locked(vault_root):
        workspace_id = _required_id(workspace_id, new=True, kind=kind)
        registry = _writable_registry(vault_root)
        scopes, existing = _read_scopes(vault_root, write=True)
        if workspace_id in registry["workspaces"] or workspace_id in existing:
            raise ValueError(f"workspace already exists: {workspace_id}")
        if isinstance(sources, str):
            sources = [sources]
        validated = []
        for source in sources or ():
            folder = _workspace_path(vault_root, source, existing=True)
            _owner(scopes["folders"], folder, required=workspace_id)
            validated.append(folder)

        now = _now()
        entry = _entry(workspace_id, vault_root, rules_file)
        entry.update(kind=kind, created_at=now, updated_at=now)
        if isinstance(name, str) and name.strip():
            entry["name"] = name.strip()
        if isinstance(note_roots, list):
            entry["note_roots"] = list(note_roots)
        registry["workspaces"][workspace_id] = entry
        added = _bind(vault_root, workspace_id, validated) if validated else []
        try:
            _save_registry(vault_root, registry)
        except Exception:
            if added:
                _unbind(vault_root, workspace_id, added)
            raise
        return _workspace_view(vault_root, workspace_id)


def _change_source(vault_root, workspace_id, folder, *, remove=False):
    with _locked(vault_root):
        workspace_id = _required_id(workspace_id)
        if not folder:
            raise ValueError("source folder required")
        source = _scope_path(folder) if remove else _workspace_path(vault_root, folder, existing=True)
        if workspace_id not in read_workspaces(vault_root):
            raise ValueError(f"workspace not found: {workspace_id}")
        changed = _edit_bindings(vault_root, workspace_id, [source], remove=remove)
        if remove and not changed:
            raise ValueError(f"source folder {source} is not connected to workspace {workspace_id}")
        return _workspace_view(vault_root, workspace_id)


def connect_source(vault_root, workspace_id, folder):
    """Connect an existing vault-relative folder to a workspace."""
    return _change_source(vault_root, workspace_id, folder)


def disconnect_source(vault_root, workspace_id, folder):
    """Disconnect a source folder from a workspace. Never deletes the folder from disk."""
    return _change_source(vault_root, workspace_id, folder, remove=True)


def _set_lifecycle(vault_root, workspace_id, lifecycle):
    with _locked(vault_root):
        workspace_id = _required_id(workspace_id)
        registry = _writable_registry(vault_root)
        _, sources = _read_scopes(vault_root)
        entry = registry["workspaces"].get(workspace_id)
        now = _now()
        if entry is None:
            if workspace_id not in sources:
                raise ValueError(f"workspace not found: {workspace_id}")
            # A legacy project gets a registry record the first time its metadata changes.
            entry = _entry(workspace_id, vault_root)
            entry["created_at"] = now
        entry["lifecycle"] = lifecycle
        entry["updated_at"] = now
        registry["workspaces"][workspace_id] = entry
        _save_registry(vault_root, registry)
        return _view(workspace_id, entry, sources, True)


def archive_workspace(vault_root, workspace_id):
    """Mark a workspace as archived; its sources, scope bindings and files stay intact."""
    return _set_lifecycle(vault_root, workspace_id, "archived")


def unarchive_workspace(vault_root, workspace_id):
    return _set_lifecycle(vault_root, workspace_id, "active")


def _workspace_path(vault_root, relative, planned=None, *, existing=False):
    """Use the unique on-disk spelling for each component of a case-folded binding."""
    planned = {} if planned is None else planned
    current = Path(vault_root)
    parts = []
    for requested in Path(_scope_path(relative)).parts:
        key = _scope_key(requested)
        try:
            with os.scandir(current) as entries:
                matches = [entry.name for entry in entries if _scope_key(entry.name) == key]
        except FileNotFoundError:
            matches = []
        if len(matches) > 1:
            raise ValueError(f"ambiguous workspace path: {relative}")
        prefix = (current, key)
        name = matches[0] if matches else planned.get(prefix, requested)
        planned[prefix] = name
        current = current / name
        if current.is_symlink():
            raise ValueError("workspace paths must remain inside the vault without symbolic links")
        parts.append(name)
    folder = "/".join(parts)
    if existing and not _scope_folder_exists(vault_root, folder):
        raise ValueError(f"source folder not found in vault: {folder}")
    return folder


def plan_workspace(vault_root, workspace_id, kind="general", name=None, description=None, sources=None, rules=None,
                   *, resume=False, project_parent=None):
    """What provisioning would create and bind; writes nothing."""
    workspace_id = _required_id(workspace_id, new=True, kind=kind)

    if not resume and workspace_id in read_workspaces(vault_root):
        raise ValueError(f"workspace already exists: {workspace_id}")

    display_name = name.strip() if isinstance(name, str) and name.strip() else workspace_id.replace("-", " ").title()
    desc = description.strip() if isinstance(description, str) and description.strip() else f"{display_name} çalışma alanı"

    parent = _scope_path(project_parent) if project_parent is not None else _project_parent(vault_root)
    planned = {}
    default_project_dir = _workspace_path(vault_root, f"{parent}/{workspace_id}", planned)
    default_note_dir = _workspace_path(vault_root, f"notes/{workspace_id}", planned)
    if not resume and sensitive_excluded(workspace_id):  # sync would never read a note in these folders
        raise ValueError(f"workspace ID {workspace_id} names a sensitive directory excluded from the memory index: "
                         f"nothing in {default_project_dir} or {default_note_dir} would be searched. "
                         "Choose another ID; --name can keep the word")

    if isinstance(sources, str):
        sources = [s.strip() for s in sources.split(",") if s.strip()]
    source_list = (list(dict.fromkeys(_workspace_path(vault_root, s, planned) for s in sources or []))
                   or [default_project_dir])
    directories = [default_project_dir, default_note_dir] + source_list

    rules_file_path = _workspace_path(vault_root, f"{default_project_dir}/Kurallar.md", planned)
    rules_body = rules.strip() if isinstance(rules, str) and rules.strip() else "- Bu çalışma alanına ait kararlar ve tercihler yerinde tutulur.\n- Genel vault kuralları geçerlidir."

    rules_content = f"""# {display_name} — Kurallar

{desc}

## Kapsam ve Çalışma İlkeleri
- **Alan Türü:** {kind}
- **Kaynak Klasörleri:** {', '.join(source_list)}
- **Hafıza Politikası:** selective

## Özel Kurallar
{rules_body}
"""

    # The marker pair marks the only block `beyin.py moc` may later regenerate.
    from beyin_v3_lint import MOC_END_MARKER, MOC_START_MARKER
    moc_file_path = _workspace_path(vault_root, f"{default_project_dir}/MOC.md", planned)
    moc_content = f"""# {display_name} — Map of Content (MOC)

{desc}

## Belgeler ve Notlar
- [[{rules_file_path[:-3]}|Çalışma Alanı Kuralları]]

{MOC_START_MARKER}
{MOC_END_MARKER}
"""

    files_to_create = [
        {"path": rules_file_path, "content": rules_content, "purpose": "rules"},
        {"path": moc_file_path, "content": moc_content, "purpose": "navigation"},
    ]

    # Rules can contain user text. Keep them scoped even with --source elsewhere.
    bindings = {}
    for folder in source_list + [default_project_dir, default_note_dir]:
        bindings.setdefault(_source_key(folder), folder)

    scopes, _ = _read_scopes(vault_root, write=True)
    for folder in bindings.values():
        _owner(scopes["folders"], folder, required=workspace_id)

    return {
        "workspace_id": workspace_id,
        "name": display_name,
        "kind": kind,
        "description": desc,
        "sources": source_list,
        "rules_file": rules_file_path,
        "note_roots": [default_note_dir],
        "memory_policy": "selective",
        "directories": list(dict.fromkeys(map(_scope_path, directories))),
        "files": files_to_create,
        "bindings": list(bindings.values()),
    }


def _outside_scope(root, workspace_id, files):
    """Files retrieval would not keep inside this workspace (beyin_v3.record_scope)."""
    from beyin_v3 import record_scope
    from beyin_v3_sync import parse
    scopes = projects.read_project_scopes(root) or {"folders": [], "shared_unscoped": False}
    outside = []
    for relative in files:
        try:
            metadata, _ = parse((root / relative).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            metadata = {"project": None}
        if record_scope({"project": metadata.get("project"), "source": relative}, scopes) != workspace_id:
            outside.append(relative)
    return outside


def _make_dirs(path, created):
    missing = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        with suppress(FileExistsError):
            directory.mkdir()
            created.append(directory)


def _finish_provision(vault_root, workspace_id, token):
    registry = _writable_registry(vault_root)
    entry = registry["workspaces"].get(workspace_id)
    if not isinstance(entry, dict) or (entry.get("provision") or {}).get("token") != token:
        raise RuntimeError("workspace registry entry changed during provisioning")
    entry["provision"] = {"status": "complete", "completed_at": _now()}
    _save_registry(vault_root, registry)


def _compensate(root, workspace_id, token, resumed, created_dirs, created_files, bound, error):
    """Undo this attempt's own changes only; report anything left behind explicitly."""
    report = {
        "workspace_id": workspace_id,
        "rollback": "complete",
        "removed_files": [],
        "preserved_files": [],
        "removed_directories": [],
        "kept_directories": [],
        "unbound_folders": [],
        "kept_bindings": [],
        "registry": "removed",
        "errors": [],
    }

    def relative(path):
        return path.relative_to(root).as_posix()

    for item in reversed(created_files):
        path = item["path"]
        try:
            if path.is_symlink() or not path.is_file():
                continue
            current = path.read_bytes()
            if current == item["content"]:  # only the bytes this attempt wrote are ours
                def ours():
                    if path.read_bytes() != current:
                        raise OSError("changed meanwhile")
                remove_file(path, recheck=ours)
                report["removed_files"].append(relative(path))
            else:
                report["preserved_files"].append(relative(path))
        except OSError as exc:
            report["errors"].append(f"{relative(path)}: {type(exc).__name__}")
    for path in reversed(created_dirs):
        if not path.is_dir() or path.is_symlink():
            continue
        try:
            path.rmdir()
            report["removed_directories"].append(relative(path))
        except OSError:
            report["kept_directories"].append(relative(path))
    try:
        report["unbound_folders"] = _unbind(root, workspace_id, bound)
    except Exception as exc:
        report["errors"].append(f"{projects.PROJECT_SCOPES_FILE}: {type(exc).__name__}")
    try:
        folders = _read_scopes(root)[0]["folders"]
        report["kept_bindings"] = [folder for folder in bound if _owner(folders, folder)[1] == workspace_id]
    except Exception as exc:
        report["kept_bindings"] = list(bound)
        report["errors"].append(f"{projects.PROJECT_SCOPES_FILE}: {type(exc).__name__}")

    try:
        registry = _writable_registry(root)
        entry = registry["workspaces"].get(workspace_id)
        if entry is None:
            report["registry"] = "absent"
        elif (entry.get("provision") or {}).get("token") != token:
            # Someone else changed this record meanwhile; never overwrite their edit.
            report["registry"] = "kept"
            report["errors"].append(f"{WORKSPACES_FILE}: record changed during provisioning")
        elif resumed or report["errors"] or report["kept_bindings"]:
            # Leftovers stay attached to a visible, resumable record instead of an anonymous binding.
            entry["provision"] = {"status": "failed", "failed_at": _now(), "error": str(error)[:300],
                                  "plan": entry["provision"]["plan"]}
            _save_registry(root, registry)
            report["registry"] = "kept_failed"
        else:
            del registry["workspaces"][workspace_id]
            _save_registry(root, registry)
    except Exception as exc:
        report["registry"] = "kept"
        report["errors"].append(f"{WORKSPACES_FILE}: {type(exc).__name__}")

    if report["errors"] or report["kept_bindings"] or report["registry"] == "kept":
        report["rollback"] = "incomplete"
    if report["registry"] in ("kept", "kept_failed"):
        report["recovery"] = [f"beyin.py workspace inspect {workspace_id}",
                              f"beyin.py workspace provision {workspace_id}"]
    return report


def provision_workspace(vault_root, workspace_id, kind=None, name=None, description=None, sources=None, rules=None, dry_run=False):
    """Create a workspace's folders, templates and bindings, verify them, or undo this attempt.

    A registry record marked ``provision.status: pending`` is written before the first file, so an
    interrupted run stays visible. On failure only this attempt's own changes are undone. Anything left
    behind is reported in ``workspace_reconciliation`` and the record stays ``failed``. The planner
    inputs are saved in the record, so the ID alone resumes the original request.
    """
    with nullcontext() if dry_run else _locked(vault_root):
        vault_root = Path(vault_root)
        workspace_id = _required_id(workspace_id, new=True)
        previous = _read_registry(vault_root)[0]["workspaces"].get(workspace_id)
        resume = (isinstance(previous, dict)
                  and (previous.get("provision") or {}).get("status") in RESUMABLE_PROVISION_STATES)
        requested = dict(kind=kind, name=name, description=description, sources=sources, rules=rules)
        if resume:
            # Only planner inputs are saved, never output paths or content: the plan is rebuilt
            # through the validation of a fresh request, including containment below.
            saved = previous["provision"].get("plan")
            fields = {"kind", "name", "description", "sources", "rules", "project_parent"}
            if (not isinstance(saved, dict) or set(saved) != fields
                    or not all(isinstance(saved[key], str) for key in fields - {"sources", "rules"})
                    or (saved["rules"] is not None and not isinstance(saved["rules"], str))
                    or not isinstance(saved["sources"], list) or not saved["sources"]
                    or not all(isinstance(source, str) for source in saved["sources"])):
                raise ValueError("workspace provision cannot resume without a valid saved plan; inspect the workspace registry")
            plan = plan_workspace(vault_root, workspace_id, **saved, resume=True)
            changes = {key: value for key, value in requested.items() if value is not None}
            if changes and plan_workspace(vault_root, workspace_id, **(saved | changes), resume=True) != plan:
                raise ValueError("workspace provision options conflict with the saved plan; resume with the workspace ID only")
        else:
            if kind is None:
                requested["kind"] = "general"
            plan = plan_workspace(vault_root, workspace_id, **requested)
            saved = {key: plan[key] for key in ("kind", "name", "description", "sources")}
            saved["rules"] = rules if isinstance(rules, str) else None
            saved["project_parent"] = Path(plan["rules_file"]).parent.parent.as_posix()
        if dry_run:
            result = {"status": "dry_run", "action": "provision", "plan": plan}
            if resume:
                result["resume"] = True
            return result

        root = vault_root.resolve()

        def checked_path(relative):
            if _workspace_path(root, relative) != relative:
                raise ValueError(f"workspace path spelling changed: {relative}")
            path = root / relative
            if not path.resolve().is_relative_to(root):
                raise ValueError("workspace output must remain inside the vault")
            return path

        # Validate the complete plan before the first directory, file or record is written.
        for relative in plan['directories'] + [item['path'] for item in plan['files']]:
            checked_path(relative)
        bind_sources = plan["bindings"]
        registry = _writable_registry(root)
        token = uuid.uuid4().hex
        now = _now()
        entry = dict(previous) if resume else {"id": workspace_id, "lifecycle": "active", "created_at": now}
        entry["id"] = workspace_id
        for field in ("name", "kind", "rules_file", "note_roots", "memory_policy"):
            entry[field] = plan[field]
        entry["updated_at"] = now
        entry["provision"] = {"status": "pending", "token": token, "started_at": now, "plan": saved}
        registry["workspaces"][workspace_id] = entry
        _save_registry(root, registry)

        created_dirs = []
        created_files = []
        bound = []
        try:
            for d in plan["directories"]:
                _make_dirs(checked_path(d), created_dirs)

            from beyin_v3_note_metadata import create_note
            # Template files: exclusive create, an existing or concurrently created user file is kept.
            written_files = []
            for fspec in plan["files"]:
                file_path = checked_path(fspec["path"])
                _make_dirs(file_path.parent, created_dirs)
                content = fspec["content"].encode("utf-8")
                try:
                    create_note(file_path, fspec["content"])
                    created_files.append({"path": file_path, "content": content})
                except FileExistsError:
                    written_files.append({"path": fspec["path"], "status": "preserved"})
                else:
                    written_files.append({"path": fspec["path"], "status": "created"})

            bound = _bind(root, workspace_id, bind_sources)

            verification = inspect_workspace(root, workspace_id)
            if not verification.get("rules_exist"):
                raise RuntimeError(f"verification failed: rules file missing at {plan['rules_file']}")
            for template in plan["files"]:
                if not checked_path(template["path"]).is_file():
                    raise RuntimeError(f"verification failed: expected a template file at {template['path']}")
            if not all(s.get("exists") for s in verification.get("sources_detail", [])):
                raise RuntimeError("verification failed: one or more source folders not found after creation")
            bound_keys = {_source_key(source) for source in verification.get("sources", [])}
            unbound = [folder for folder in bind_sources if _source_key(folder) not in bound_keys]
            if unbound:
                raise RuntimeError("verification failed: source folders not bound: " + ", ".join(unbound))
            outside = _outside_scope(root, workspace_id, [item["path"] for item in plan["files"]])
            if outside:
                raise RuntimeError("verification failed: workspace files outside the workspace scope: "
                                   + ", ".join(outside))

            _finish_provision(root, workspace_id, token)
            result = {
                "status": "provisioned",
                "action": "provision",
                "workspace": _workspace_view(root, workspace_id),
                "created_directories": [p.relative_to(root).as_posix() for p in created_dirs],
                "files": written_files,
                "verified": True,
            }
            if resume:
                result["resumed"] = True
            return result

        except Exception as exc:
            report = _compensate(root, workspace_id, token, resume, created_dirs, created_files, bound, exc)
            if report["rollback"] == "complete" and report["registry"] in ("removed", "absent"):
                message = f"workspace provision failed and was rolled back: {exc}"
            else:
                message = (f"workspace provision failed: {exc}; rollback {report['rollback']}, workspace record "
                           f"{report['registry']}. Inspect with: beyin.py workspace inspect {workspace_id}; "
                           f"resume with: beyin.py workspace provision {workspace_id}")
            raise WorkspaceProvisionError(message, report) from exc


def manage(vault_root, action, workspace_id=None, name=None, kind=None, description=None,
           rules=None, source=None, dry_run=False, include_archived=False):
    """Dispatcher for beyin.py workspace actions."""
    vault_root = Path(vault_root)
    if source and action in ("list", "inspect", "archive", "unarchive"):
        raise ValueError(f"workspace {action} does not take --source")
    if action == "list":
        workspaces = list_workspaces(vault_root, include_archived=include_archived, kind=kind)
        return {"status": "ok", "action": "list", "workspaces": workspaces, "count": len(workspaces)}
    if action not in ("inspect", "create", "connect", "disconnect", "archive", "unarchive", "plan", "provision"):
        raise ValueError(f"unknown workspace action: {action}")
    if dry_run and action not in ("inspect", "plan", "provision"):
        raise ValueError(f"workspace {action} does not support --dry-run; use workspace plan to preview provisioning")
    needs_source = action in ("connect", "disconnect")
    if not workspace_id or needs_source and not source:
        raise ValueError(f"workspace {action} requires workspace ID" + (" and --source" if needs_source else ""))

    sources = [source] if isinstance(source, str) else source  # an older beyin.py gives one folder
    if needs_source:
        if len(sources) != 1:
            raise ValueError(f"workspace {action} takes one --source; run it once for each folder")
        source = sources[0]
    if action == "inspect":
        return inspect_workspace(vault_root, workspace_id)
    if action == "plan":
        plan = plan_workspace(vault_root, workspace_id, kind=kind or "general", name=name,
                              description=description, sources=sources, rules=rules)
        return {"status": "ok", "action": "plan", "plan": plan}
    if action == "provision":
        return provision_workspace(vault_root, workspace_id, kind=kind, name=name, description=description,
                                   sources=sources, rules=rules, dry_run=dry_run)
    if action == "create":
        status = "created"
        workspace = create_workspace(vault_root, workspace_id, name=name, kind=kind or "general", sources=sources)
    elif action == "connect":
        status, workspace = "connected", connect_source(vault_root, workspace_id, source)
    elif action == "disconnect":
        status, workspace = "disconnected", disconnect_source(vault_root, workspace_id, source)
    elif action == "archive":
        status, workspace = "archived", archive_workspace(vault_root, workspace_id)
    else:
        status, workspace = "unarchived", unarchive_workspace(vault_root, workspace_id)
    result = {"status": status, "action": action, "workspace": workspace}
    if needs_source:
        result["source"] = source
    return result
