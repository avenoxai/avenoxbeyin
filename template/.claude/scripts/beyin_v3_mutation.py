"""Offline mutation queue (<state>/mutation-queue.jsonl): writes kept for later, replayed through the
sync engine, a conflict set aside as a .sync-conflict-*.md copy. Standard library only.

Opt-in and machine-local: the switch lives in the state folder, never in .beyin-preferences.json
(an older release rejects unknown preference fields, so a rollback would break). While it is off,
enqueue and replay refuse and nothing is written.

Every replayed mutation is acknowledged in the queue right after it is applied. A process that dies
in between leaves the record pending; the next replay first checks whether the target already
reflects the mutation, instead of writing twice or reporting a false conflict.

Each record keeps a digest of the vault it was queued for (never the path), and replay refuses it in
another vault. Records written before this field replay against the runtime's own vault.
"""
from __future__ import annotations

from collections import Counter
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import time
import unicodedata
import uuid

from beyin_v3_notes import NoteConflict, _bytes, _unlinked, evidence_refs, source_path, vault_locked
try:
    from beyin_v3_files import about, names_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from contextlib import nullcontext as about

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

    def names_file(_name):
        return lambda read: read

MUTATION_QUEUE_FILE = "mutation-queue.jsonl"
# The ids --clear-applied prunes, so a resend of a pruned mutation stays a no-op. Bounded: past
# TOMBSTONE_MAX_RECORDS the oldest are forgotten, and a resend that late is queued again.
TOMBSTONE_FILE = "mutation-tombstones.json"
TOMBSTONE_MAX_RECORDS = 1024
SETTINGS_FILE = "mutation-queue-settings.json"
DEVICE_FILE = "device.json"
PRESENCE_DEVICE_FILE = "parallel-presence-device.json"
VALID_ACTIONS = ("note_create", "note_update", "task_create", "task_update", "receipt")
VALID_STATUSES = ("pending", "applied", "conflict", "failed", "dismissed")
OFF_MESSAGE = "mutation queue is off on this machine; enable it with: beyin.py mutation-queue --enable"
_FULL_HASH = re.compile(r"[0-9a-f]{64}")
_DEVICE_ID = re.compile(r"[0-9a-f]{32}")
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
# Engine results carry whole-vault sync warnings and task bodies; the queue keeps a bounded summary.
_RESULT_FIELDS = ("status", "id", "event_id", "source", "revision", "sha256", "source_sha256", "backup",
                  "secrets_redacted")


def _unlinked_below(path, root):
    """_unlinked for path and every folder between it and root."""
    while path != root and path != path.parent:
        _unlinked(path)
        path = path.parent


def read_settings(state):
    """(settings, valid). A missing file means off; a damaged one reads as off and is never rewritten."""
    try:
        path = _state_file(state, SETTINGS_FILE)
        if not path.exists():
            return {"enabled": False}, True
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if (not isinstance(value, dict) or set(value) - {"schema", "enabled"} or
                value.get("schema", 1) != 1 or type(value.get("enabled")) is not bool):
            raise ValueError("invalid mutation queue settings")
        return {"enabled": value["enabled"]}, True
    except (ValueError, OSError):
        return {"enabled": False}, False


def set_enabled(state, enabled):
    _, valid = read_settings(state)
    if not valid:
        raise ValueError(SETTINGS_FILE + " in the runtime state is invalid; fix or remove it first")
    from beyin_v3_sync import atomic
    atomic(Path(state) / SETTINGS_FILE, json.dumps({"schema": 1, "enabled": bool(enabled)}) + "\n")
    return status(state)


def _require_enabled(state):
    settings, valid = read_settings(state)
    if not valid:
        raise ValueError(SETTINGS_FILE + " in the runtime state is invalid; the queue stays off until it is fixed")
    if not settings["enabled"]:
        raise ValueError(OFF_MESSAGE)


def _read_device(path):
    from beyin_v3_notes import read_json
    try:
        data = read_json(path)
    except (OSError, ValueError):
        return None
    dev = data.get("device") if isinstance(data, dict) else None
    return dev if isinstance(dev, str) and _DEVICE_ID.fullmatch(dev) else None


def get_machine_id(state: str | Path, *, create=True) -> str | None:
    """The persistent, anonymous 32-hex id of this machine.

    Random; never derived from user, host or path names, and never written into a vault file. Order: the
    queue's own device.json, then the opt-in presence identity (pinned into device.json so it stays
    stable), then a new one. Writers hold the queue lock; doctor passes create=False and never writes.
    """
    state_dir = Path(state)
    device_file = state_dir / DEVICE_FILE
    dev = _read_device(device_file)
    if dev:
        return dev
    presence = _read_device(state_dir / PRESENCE_DEVICE_FILE)
    if not create:
        return presence
    dev = presence or uuid.uuid4().hex
    from beyin_v3_sync import atomic
    atomic(device_file, json.dumps({"schema": 1, "device": dev}) + "\n")
    return dev


def _state_file(state, name=MUTATION_QUEUE_FILE):
    path = Path(state) / name
    _unlinked(path)
    return path


def _queue_lock(state):
    root = Path(state).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return vault_locked(root)


def _check_payload(action, source, payload):
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid mutation action: {action}; must be one of {VALID_ACTIONS}")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string path")
    # A leading slash is no absolute path for Path() on Windows, where it starts at the drive.
    if source.startswith("/") or ".." in PurePosixPath(source).parts or "\\" in source or ":" in source:
        raise ValueError("relative vault source required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be a dictionary")
    metadata = payload.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError("payload metadata must be an object")
    if action in ("note_create", "task_create") and (not isinstance(payload.get("text"), str) or
                                                     not payload["text"].strip()):
        raise ValueError(action + " requires nonempty text")
    if action == "task_create" and not isinstance(metadata, dict):
        raise ValueError("task_create requires metadata")
    if action == "note_update":
        if not isinstance(payload.get("text"), str):
            raise ValueError("note_update requires text")
        if not isinstance(payload.get("expected_hash"), str) or not _FULL_HASH.fullmatch(payload["expected_hash"]):
            raise ValueError("note_update requires a full SHA-256 expected_hash")
    if action == "task_update":
        revision = payload.get("expected_revision")
        if not isinstance(payload.get("id"), str) or not payload["id"].strip():
            raise ValueError("task_update requires a task id")
        if type(revision) is not int or revision < 1:
            raise ValueError("task_update requires an integer expected_revision")
        if not isinstance(payload.get("changes"), dict) or not payload["changes"]:
            raise ValueError("task_update requires nonempty changes")
    if action == "receipt":
        refs = payload.get("refs")
        if not all(isinstance(payload.get(key), str) and payload[key].strip() for key in ("event_id", "summary")):
            raise ValueError("receipt requires event_id and summary")
        if not isinstance(refs, list) or not refs or not all(isinstance(ref, str) and ref for ref in refs):
            raise ValueError("receipt requires refs")


def _vault_binding(root):
    """Digest of a runtime's resolved vault root; the queue never stores the path itself."""
    return hashlib.sha256(str(root).encode("utf-8")).hexdigest()


def enqueue_mutation(state, action, source, payload, vault=None, mutation_id=None):
    _require_enabled(state)
    _check_payload(action, source, payload)
    if mutation_id is not None and (not isinstance(mutation_id, str) or not _CLIENT_ID.fullmatch(mutation_id)):
        raise ValueError("mutation_id must be 8-64 letters, digits, '_' or '-'")
    # The CLI always passes its vault; a library call without one records no binding.
    binding = privacy = None
    if vault is not None:
        # As for any write: a runtime bound to another vault is refused, an unbound one is bound here.
        from beyin_v3_sync import MemoryStore
        binding = _vault_binding(MemoryStore(state, vault).vault_root)
    with _queue_lock(state):
        if vault is not None:
            # Two first uses can both see no binding; only the one that was committed may enqueue.
            MemoryStore(state, vault, read_only=True)
            privacy = _target_privacy(vault, action, source)
        return _enqueue_mutation(state, action, source, payload, binding, mutation_id, privacy)


# Field values that keep a note out of remote or background use (beyin_v3_jev.remote_allowed,
# the Yakala agent's note gate). Anything else in these fields narrows, so it is kept.
_OPEN_SENSITIVITY = ("public", "internal", "normal")
# blocked: refused by the agent gate; untrusted: labelled untrusted by it.
_MARKED_SOURCE_TRUST = ("blocked", "engellendi", "yasak", "untrusted", "guvenilmeyen")
_POLICY_FIELDS = ("remote_allowed", "sensitivity", "kaynak_guveni")


def _fold_policy(value):
    """Case and Turkish letters folded, a superset of the agent gate's key and value folding."""
    from beyin_v3 import _SENSITIVE_FOLD
    text = unicodedata.normalize("NFKC", value).strip().casefold()
    return text.replace("\u0307", "").translate(_SENSITIVE_FOLD)


def _privacy_marks(metadata):
    """The restrictive privacy fields of note metadata, in canonical form.

    A conflict copy carries the note's text but not its frontmatter, so these are the fields it must
    not lose. Keys and values are read in every spelling the Yakala agent gate folds; a value the
    gate refuses as ambiguous (missing, a list or a map) counts as restricting.
    """
    marks = {}
    if not isinstance(metadata, dict):
        return marks
    from beyin_v3 import _untrusted, effective_visibility, normalize_privacy_metadata
    normalized, _, conflict = normalize_privacy_metadata(metadata)
    if conflict or effective_visibility(normalized) not in ("public", "internal"):
        marks["visibility"] = "private"
    if _untrusted(metadata):
        marks["trust"] = "untrusted"
    for key, value in {**metadata, **normalized}.items():  # normalized knows `remote-allowed` too
        field = _fold_policy(key) if isinstance(key, str) else None
        if field not in _POLICY_FIELDS:
            continue
        scalar = isinstance(value, (str, int, float))  # bool is an int
        folded = _fold_policy(str(value)) if scalar else None
        if field == "remote_allowed":
            if value is not True:
                marks["remote_allowed"] = False
        elif field == "sensitivity":
            # Kept unless exactly open: beyin_v3_jev.remote_allowed compares it unfolded.
            if value not in _OPEN_SENSITIVITY and "sensitivity" not in marks:
                marks["sensitivity"] = value if isinstance(value, str) and value.strip() else "restricted"
        elif not scalar:  # the gate refuses an ambiguous kaynak_guveni
            marks["kaynak_guveni"] = "engellendi"
        elif folded in _MARKED_SOURCE_TRUST and marks.get("kaynak_guveni") not in _MARKED_SOURCE_TRUST[:3]:
            marks["kaynak_guveni"] = folded
    return marks


def _target_privacy(vault, action, source):
    """Privacy marks of the note a mutation may later copy, or None when it cannot be read."""
    if action not in ("note_create", "note_update", "task_create"):
        return None
    from beyin_v3_sync import parse
    root = Path(vault).resolve()
    path = root.joinpath(*PurePosixPath(source).parts)  # _check_payload: relative, no '..'
    try:
        _unlinked_below(path, root)
        raw = _bytes(path)
        return None if raw is None else _privacy_marks(parse(raw.decode("utf-8"))[0])
    except (OSError, ValueError):
        return None


def _keep_privacy(metadata, sources, *, unknown):
    """metadata narrowed by the most restrictive privacy marks of sources.

    unknown: neither the note nor its queue record says how private it was, so the copy fails closed.
    """
    marks = {}
    for item in sources:
        for key, value in _privacy_marks(item).items():
            if key == "kaynak_guveni" and value in _MARKED_SOURCE_TRUST[:3]:
                marks[key] = value  # blocked outranks untrusted
            else:
                marks.setdefault(key, value)
    if unknown:
        marks.setdefault("visibility", "private")
        marks.setdefault("remote_allowed", False)
    if not marks:
        return metadata
    if "visibility" in marks:
        from beyin_v3 import normalize_privacy_metadata
        metadata = normalize_privacy_metadata(metadata)[0]
    # One canonical key per marked field: a `Remote_Allowed: true` beside it must not read as a second answer.
    metadata = {key: value for key, value in metadata.items()
                if not (isinstance(key, str) and key not in marks and _fold_policy(key) in marks)}
    metadata.update(marks)
    return metadata


def _enqueue_mutation(state, action, source, payload, binding, client_id, privacy) -> dict:
    state_dir = Path(state)
    if client_id is not None:
        # A caller-chosen id makes a resend of the same mutation a no-op.
        known = next((m for m in list_mutations(state_dir) if m["mutation_id"] == client_id), None)
        if known is not None:
            same = known.get("payload") == payload
        else:
            known = next((m for m in _read_tombstones(state_dir) if m["mutation_id"] == client_id), None)
            same = known is not None and known.get("payload_sha256") == _payload_digest(payload)
        if known is not None:
            if (not same or (known.get("action"), known.get("source")) != (action, source) or
                    (binding is not None and known.get("vault_binding", binding) != binding)):
                raise ValueError("mutation_id already used for a different mutation")
            return dict(known, duplicate=True)
    machine_id = get_machine_id(state_dir)

    now = time.time()
    iso_time = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).isoformat()
    raw_hash_input = f"{machine_id}:{now}:{action}:{source}:{json.dumps(payload, sort_keys=True)}"
    mutation_id = client_id or hashlib.sha256(raw_hash_input.encode("utf-8")).hexdigest()[:24]

    mutation = {
        "schema": 1,
        "mutation_id": mutation_id,
        "machine_id": machine_id,
        "timestamp": now,
        "iso_time": iso_time,
        "action": action,
        "source": source,
        "payload": payload,
        "status": "pending",
        "applied_at": None,
        "error": None,
    }
    if binding is not None:
        mutation["vault_binding"] = binding
    if privacy is not None:
        # The target's privacy at enqueue, for a conflict copy made after the note moved.
        mutation["target_privacy"] = privacy

    queue_file = _state_file(state_dir)
    line = (json.dumps(mutation, ensure_ascii=False) + "\n").encode("utf-8")
    # Queued payloads hold note text: owner-only from the first append, like the rewritten file.
    fd = os.open(queue_file, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "a+b") as f:
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":
                line = b"\n" + line  # a hand repair or an interrupted write left no line end
        f.write(line)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass

    return mutation


def list_mutations(state: str | Path, status: str | None = None) -> list[dict]:
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"invalid status filter: {status}; must be one of {VALID_STATUSES}")

    queue_file = _state_file(state)
    if not queue_file.is_file():
        return []

    mutations = []
    first_line = {}
    with about(queue_file), open(queue_file, 'r', encoding='utf-8-sig') as f:
        for number, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise ValueError(f'invalid mutation queue line {number}; preserve and repair it') from exc
            if not isinstance(item, dict) or not isinstance(item.get('mutation_id'), str):
                raise ValueError(f'invalid mutation queue line {number}; preserve and repair it')
            # _ack replaces by id. A duplicate, even outside the status filter, would lose a row.
            previous = first_line.setdefault(item['mutation_id'], number)
            if previous != number:
                raise ValueError(f'duplicate mutation_id on queue lines {previous} and {number}; preserve and repair it')
            if status is None or item.get('status') == status:
                mutations.append(item)
    return mutations


def _payload_digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


@names_file(TOMBSTONE_FILE)
def _read_tombstones(state):
    path = _state_file(state, TOMBSTONE_FILE)
    if not path.is_file():
        return []
    from beyin_v3_notes import read_json
    try:
        items = read_json(path)
    except ValueError as exc:
        raise ValueError("invalid " + TOMBSTONE_FILE + "; preserve and repair it") from exc
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("mutation_id"), str)
                                              for i in items):
        raise ValueError("invalid " + TOMBSTONE_FILE + "; preserve and repair it")
    return items


def _save_all_mutations(state: str | Path, mutations: list[dict]) -> None:
    write_file(_state_file(state), "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in mutations).encode("utf-8"))


def _ack(state_dir, mutation):
    """Persist one mutation's outcome before the next one runs (crash window: one mutation)."""
    latest = list_mutations(state_dir)
    _save_all_mutations(state_dir, [mutation if item['mutation_id'] == mutation['mutation_id'] else item
                                    for item in latest])


def _compact(result):
    return {key: result[key] for key in _RESULT_FIELDS if key in result} if isinstance(result, dict) else {}


def isolate_conflict(vault, mutation: dict, engine) -> str:
    """Set the mutation's text aside beside its note, under a name file-sync tools use for conflicts."""
    from beyin_v3_sync import _hash, render, parse
    source = mutation['source']
    if source.startswith('tasks/'):  # source_path refuses the managed folders
        original = engine._path(source)
        _unlinked_below(original, engine.root)
    else:
        original = source_path(engine, source)
    payload = mutation.get('payload', {})
    text, _ = engine._protect(payload.get('text', ''))
    raw = _bytes(original)  # a regular file only: a pipe here would hang the queue lock
    try:
        current = parse(raw.decode('utf-8'))[0] if raw is not None else None
    except ValueError:  # nobody can say how private it is
        current = {'visibility': 'private', 'remote_allowed': False}
    recorded = mutation.get('target_privacy')
    recorded = recorded if isinstance(recorded, dict) else None
    requested = payload.get('metadata') or {}
    metadata = dict(current or {})
    metadata.update(requested)
    # The text keeps the privacy of the note it was queued for, even if that note moved away.
    metadata = _keep_privacy(metadata, (current, recorded, requested),
                             unknown=current is None and recorded is None)
    metadata, _ = engine._protect_metadata(metadata)
    content = render(metadata, text.rstrip('\n') + '\n')
    # The queue file is not trusted input: check the copy history before any file I/O.
    history = mutation.get('conflict_paths')
    if history is None:
        history = [mutation['conflict_path']] if mutation.get('conflict_path') is not None else []
    folder = PurePosixPath(original.relative_to(engine.root).as_posix()).parent
    stamped = re.compile(re.escape(original.stem) + r'\.sync-conflict-\d{8}-\d{6}-[0-9a-f]{8}\.md')
    if not isinstance(history, list) or not all(
            isinstance(item, str) and PurePosixPath(item).parent == folder and stamped.fullmatch(PurePosixPath(item).name)
            for item in history):
        raise ValueError('invalid conflict copy history; preserve and repair the queue record')
    # A replay that was killed before its acknowledgement left a copy that the record does not list.
    left = [str(folder / found.name) for found in original.parent.glob('*.sync-conflict-*') if stamped.fullmatch(found.name)]
    for previous in (*reversed(history), *left):
        # A retry that would copy the same bytes again reuses that earlier copy.
        copy = engine._path(previous)
        _unlinked_below(copy, engine.root)
        try:
            expected = content.encode('utf-8')
            if copy.is_file() and copy.stat().st_size == len(expected) and copy.read_bytes() == expected:
                return previous
        except FileNotFoundError:
            continue  # the person deleted that copy
    stamp = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime('%Y%m%d-%H%M%S')
    from beyin_v3_note_metadata import create_note
    with vault_locked(engine.root):
        for _ in range(10):
            relative = original.relative_to(engine.root).with_name(
                f'{original.stem}.sync-conflict-{stamp}-{uuid.uuid4().hex[:8]}.md').as_posix()
            target = engine._path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target = engine._path(relative)
            _unlinked_below(target, engine.root)
            try:
                create_note(target, content)
                if engine.writes is not None:
                    engine.writes.append((relative, None, _hash(content), False))
                return relative
            except FileExistsError:
                continue
    raise ValueError('could not allocate a unique conflict copy')


def _conflict_copy(mutation, engine):
    """conflict_path names the newest copy; conflict_paths lists every copy the record made."""
    relative = isolate_conflict(engine.root, mutation, engine)
    paths = mutation.get('conflict_paths') or ([mutation['conflict_path']] if mutation.get('conflict_path') else [])
    if relative not in paths:
        paths.append(relative)
    mutation.update(status='conflict', conflict_path=relative, conflict_paths=paths)


def _created_note(engine, payload):
    """The bytes SyncEngine.note_create writes for this payload, or None if it would refuse it."""
    from beyin_v3_sync import render
    metadata = dict(payload.get('metadata') or {})
    metadata.pop('idempotency_key', None)
    try:
        refs = evidence_refs(engine, metadata.pop('evidence_refs', None), existing=False)
    except ValueError:
        return None  # note_create refuses these refs, so an existing file is not this mutation's
    if refs:
        metadata['evidence_refs'] = refs
    for field in ('project', 'kind', 'status', 'updated_at'):
        if metadata.get(field) is None:
            metadata.pop(field, None)
    from beyin_v3 import normalize_privacy_metadata
    metadata, _, conflict = normalize_privacy_metadata(metadata)
    if conflict:
        return None
    text, _ = engine._protect(payload.get('text', ''))
    metadata, _ = engine._protect_metadata(metadata)
    return render(metadata, text + '\n').encode('utf-8')


def _updated_note(engine, raw, payload):
    """The content a note_update produces from the current source text `raw`.

    An update without metadata changes the body only: the note's own frontmatter stays as written
    (comments, quoting, order, line ends) and a plain note gets no `{}` block."""
    from beyin_v3_sync import parse, rewrite_header
    meta, body = parse(raw)
    header = raw[:len(raw) - len(body)]
    sample = body if '\n' in body else raw  # a single unterminated line leaves only the header to tell us
    newline = '\r\n' if '\r\n' in sample else '\n'
    text = engine._protect(payload.get('text', ''))[0].replace('\r\n', '\n').rstrip('\n') + '\n'
    # The reader takes `---` behind a BOM for frontmatter too: such a text must stay text.
    if payload.get('metadata') or not header and re.match(r'[\ufeff\s]*---', text):
        # Only what this update brings is masked. A secret the person wrote into the note stays theirs:
        # note_edit refuses the result, as it does for a direct edit, instead of rewriting their field.
        fields, _ = engine._protect_metadata(payload.get('metadata') or {})
        meta.update(fields)
        header = rewrite_header(raw, body, meta)
    return header + (newline if header and not header.endswith('\n') else '') + text.replace('\n', newline)


def _refuse_kept_secret(engine, raw, content, payload):
    """Refuse an update that would write a secret in a field of the person back to the note, or take one
    out of its text: a queued text is the whole body, so the mask would edit what the person wrote.

    note_edit reads the note as text, where a list under `parola` or a recovery phrase with one word
    per key shows no secret. Fields the update brings are masked already and are no reason to refuse."""
    from beyin_v3_sync import parse
    metadata, _ = parse(content)
    protected, count = engine._protect_metadata(metadata)
    kept = metadata.keys() - (payload.get('metadata') or {}).keys()
    hidden = lambda text: Counter(text.split()) - Counter(engine._protect(text)[0].split())
    if count and any(protected[field] != metadata[field] for field in kept) or hidden(payload['text']) & hidden(raw):
        raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')


def _stored_task_fields(engine, fields):
    """Task fields as task_create and update_task store them, or None if they refuse them."""
    fields = dict(fields or {})
    if isinstance(fields.get('visibility'), str):  # as task_create and update_task store it
        from beyin_v3 import VALID_VISIBILITIES, _fold_privacy_token
        visibility = _fold_privacy_token(fields['visibility'])
        if visibility in VALID_VISIBILITIES:
            fields['visibility'] = visibility
    fields, _ = engine._protect_metadata(fields)
    try:
        engine._canonical_refs(fields)  # evidence_refs as vault-relative POSIX paths
    except ValueError:
        return None
    return fields


def _task_reflects(engine, payload):
    """True when the task already carries this update: an interrupted replay applied it
    (or another writer made the same change) before the queue acknowledgement."""
    # sync() first completes an interrupted source write from the engine's journal.
    engine.sync()
    with engine.store._connect() as db:
        row = db.execute('SELECT payload FROM records WHERE id=?', (payload['id'],)).fetchone()
    if not row:
        return False
    record = json.loads(row[0])
    changes = _stored_task_fields(engine, payload.get('changes'))
    return (changes is not None and record.get('kind') == 'task' and type(record.get('revision')) is int and
            record['revision'] > payload['expected_revision'] and
            all(record.get(key) == value for key, value in changes.items()))


def _summary(total, processed):
    counts = Counter(item["status"] for item in processed)
    return {"status": "succeeded", "total": total, "replayed": len(processed), "applied": counts["applied"],
            "conflicts": counts["conflict"], "failed": counts["failed"], "mutations": processed}


def replay_mutations(vault, state, sync_engine=None, *, on_write=None):
    _require_enabled(state)
    if not _state_file(state).is_file():
        return _summary(0, [])
    state = Path(state)
    with _queue_lock(state):
        items = list_mutations(state)
        pending = [m for m in items if m.get("status") == "pending"]
        if not pending:
            return _summary(len(items), [])
        if sync_engine is None:
            from beyin_v3_sync import SyncEngine
            sync_engine = SyncEngine(Path(vault), state)
        if on_write is None:
            return _apply_pending(state, sync_engine, pending, len(items))

        # Writers report the bytes they replaced, even if a later step fails. These rows only tell whether
        # this attempt wrote; they never enter the session log.
        previous = sync_engine.writes
        observed = previous if previous is not None else []
        first = len(observed)
        sync_engine.writes = observed
        try:
            return _apply_pending(state, sync_engine, pending, len(items))
        finally:
            sync_engine.writes = previous
            if any(before != after for _, before, after, _ in observed[first:]):
                on_write()


def _present_bytes(path):
    """A target that is_file() reported: its bytes if it is still a regular file, else an error."""
    raw = _bytes(path)  # a pipe swapped in would hang the queue lock
    if raw is None:
        raise FileNotFoundError("queued target disappeared during replay")
    return raw


def _created(engine, action, path, payload):
    """Whether the file at path is what this create would store: an interrupted replay wrote it."""
    from beyin_v3_sync import parse
    if action == "note_create":
        expected = _created_note(engine, payload)
        # A source that disappeared after is_file() must fail even if the payload cannot match.
        stored = _present_bytes(path)
        return expected is not None and stored.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")
    fields, body = parse(_present_bytes(path).decode('utf-8'))
    meta = _stored_task_fields(engine, payload['metadata'])
    text, _ = engine._protect(payload['text'])
    return (meta is not None and meta.get('id') and fields.get('kind') == 'task' and fields.get('revision') == 1
            and all(fields.get(k) == v for k, v in meta.items())
            and body.replace('\r\n', '\n') == (text + '\n').replace('\r\n', '\n'))


def _apply(engine, mut):
    """Write one queued mutation and set its outcome; an error is raised, and the caller records it."""
    from beyin_v3_sync import ReceiptConflict, RevisionConflict, parse
    action, source, payload = mut['action'], mut['source'], mut.get('payload', {})
    _check_payload(action, source, payload)  # the queue file is not trusted input
    path = engine._path(source)
    if action in ('note_create', 'note_update'):
        path = source_path(engine, source)
    if action in ('note_create', 'note_update', 'task_create') and path.is_file():
        try:
            parse(_present_bytes(path).decode('utf-8'))
        except ValueError:  # a merge left its marks in the note
            return _conflict_copy(mut, engine)

    if action in ('note_create', 'task_create'):
        if path.is_file():
            if _created(engine, action, path, payload):
                mut.update(status='applied', idempotent=True)
            else:
                _conflict_copy(mut, engine)
            return
        create = engine.note_create if action == 'note_create' else engine.task_create
        result = create(source, payload['text'], payload.get('metadata'))
    elif action == 'note_update':
        expected = payload['expected_hash']
        snapshot = engine.note_read(source)
        raw = snapshot['content']
        if raw is None or snapshot['sha256'] != expected:
            try:
                if raw is not None and _updated_note(engine, raw, payload) == raw:
                    mut.update(status='applied', idempotent=True, reconciled=True)
                    return
            except ValueError:
                pass
            _conflict_copy(mut, engine)
            return
        desired = _updated_note(engine, raw, payload)
        if desired != raw:
            _refuse_kept_secret(engine, raw, desired, payload)
        try:
            result = engine.note_edit({'source': source, 'expected_sha256': expected,
                                       'edits': [{'old': raw, 'new': desired}]})
        except NoteConflict as exc:
            if getattr(exc, 'write_occurred', False):
                raise  # written but unverified: never pile a conflict copy on top
            _conflict_copy(mut, engine)
            mut['error'] = str(exc)
            return
    elif action == 'task_update':
        try:
            result = engine.update_task(payload['id'], payload['expected_revision'], payload['changes'])
        except RevisionConflict as exc:
            if _task_reflects(engine, payload):
                mut.update(status='applied', idempotent=True, reconciled=True)
            else:  # a task_update has no conflict copy; the record stays for review
                mut.update(status='conflict', error=str(exc))
            return
    else:  # receipt
        try:
            result = engine.receipt(payload['event_id'], payload['summary'], payload['refs'],
                                    payload.get('harness', 'manual'), session=payload.get('session'),
                                    links=payload.get('links'))
        except ReceiptConflict as exc:
            mut.update(status='conflict', error=str(exc))
            return
    mut.update(status='applied', result=_compact(result))


def _apply_pending(state_dir, sync_engine, pending, total):
    from beyin_v3_sync import SyncEngine
    binding = _vault_binding(sync_engine.root)
    for mut in pending:
        try:
            if mut.get("vault_binding", binding) != binding:
                raise ValueError("queued mutation belongs to another vault")
            _apply(sync_engine, mut)
        except Exception as exc:
            mut["status"] = "failed"
            mut["error"] = f"{type(exc).__name__}: {str(exc)}"[:240]

        mut["applied_at"] = time.time()
        _ack(state_dir, mut)

    result = _summary(total, pending)
    if result["applied"]:
        try:
            SyncEngine._write_diagnostics(result, sync_engine.sync())
        except Exception as exc:
            # The writes were acknowledged already: report the index failure, do not retry them.
            result['source_sync'] = {
                'status': 'error', 'error': type(exc).__name__,
                'hint': 'Applied mutations remain applied; run beyin.py sync to diagnose and refresh the source index.',
            }
    return result


def _prune(state, matches):
    """Drop the matching records; a tombstone keeps each id, so a resend stays a no-op.
    Returns (dropped, remaining)."""
    if not _state_file(state).is_file():
        return 0, 0
    with _queue_lock(state):
        done, remaining = [], []
        for item in list_mutations(state):
            if matches(item):
                if item.get("status") != "applied":
                    item["status"] = "dismissed"
                done.append(item)
            else:
                remaining.append(item)
        if done:
            _add_tombstones(state, done)
            _save_all_mutations(state, remaining)
        return len(done), len(remaining)


def clear_applied(state: str | Path) -> dict:
    """Remove applied and dismissed mutations, leaving pending, conflict and failed entries."""
    pruned, remaining = _prune(state, lambda item: item.get("status") in ("applied", "dismissed"))
    return {"status": "succeeded", "pruned": pruned, "remaining": remaining}


def _add_tombstones(state_dir, mutations):
    """Record pruned ids (payload digest only) before the queue rewrite drops their records."""
    from beyin_v3_sync import atomic
    # One entry per id, newest last: a clear retried after a failed queue rewrite adds no second copy.
    tombstones = {}
    for item in _read_tombstones(state_dir) + [
            {key: m[key] for key in ("mutation_id", "action", "source", "status", "vault_binding") if key in m}
            | {"payload_sha256": _payload_digest(m.get("payload"))}
            for m in mutations]:
        tombstones.pop(item["mutation_id"], None)
        tombstones[item["mutation_id"]] = item
    kept = list(tombstones.values())[-TOMBSTONE_MAX_RECORDS:]
    atomic(_state_file(state_dir, TOMBSTONE_FILE), json.dumps(kept, ensure_ascii=False) + "\n")


def _carries_receipt(mutation, digest):
    payload = mutation.get("payload")
    ident = payload.get("event_id") if isinstance(payload, dict) else None
    return (mutation.get("action") == "receipt" and isinstance(ident, str) and
            hashlib.sha256(ident.encode("utf-8")).hexdigest() == digest)


def receipt_records(state, digest):
    """Read-only count of queue records carrying the receipt with this filename hash."""
    return sum(_carries_receipt(m, digest) for m in list_mutations(state))


def forget_receipt(state, digest):
    """receipt-forget: drop every queue record carrying this receipt, in any status."""
    return _prune(state, lambda item: _carries_receipt(item, digest))[0]


def resolve(state, mutation_id, retry=False):
    """Retry (back to pending) or dismiss one reviewed conflict/failed mutation."""
    if not _state_file(state).is_file():
        raise ValueError("unknown mutation id")
    with _queue_lock(state):
        mutations = list_mutations(state)
        item = next((m for m in mutations if m["mutation_id"] == mutation_id), None)
        if item is None:
            raise ValueError("unknown mutation id")
        if item.get("status") not in ("conflict", "failed"):
            raise ValueError("only conflict or failed mutations can be retried or dismissed")
        item["status"] = "pending" if retry else "dismissed"
        item["resolved_at"] = time.time()
        if retry:
            item["error"] = None  # each conflict copy of an earlier attempt stays listed in conflict_paths
        _save_all_mutations(state, mutations)
        return {key: item.get(key) for key in ("mutation_id", "status", "action", "source", "conflict_path",
                                               "conflict_paths")}


def status(state: str | Path) -> dict:
    """Read-only status for the mutation-queue command and doctor; never creates anything."""
    settings, valid = read_settings(state)
    result = {"enabled": settings["enabled"], "valid": valid,
              "identity": get_machine_id(state, create=False) is not None,
              "queue_exists": False, "pending_count": 0, "conflict_count": 0,
              "applied_count": 0, "failed_count": 0, "dismissed_count": 0}
    try:
        queue_file = _state_file(state)
        result["queue_exists"] = queue_file.is_file()
        all_mutations = list_mutations(state) if result["queue_exists"] else []
        _read_tombstones(state)
    except ValueError as exc:
        result.update(status="invalid", error=str(exc)[:240])
        return result
    counts = Counter(m["status"] for m in all_mutations if isinstance(m.get("status"), str))
    for name in VALID_STATUSES:
        result[name + "_count"] = counts[name]
    result["status"] = ("needs_attention" if result["conflict_count"] or result["failed_count"] or not valid
                        else "pending" if result["pending_count"] else "ok")
    return result


def doctor(state: str | Path) -> dict:
    """Read-only diagnostic for doctor: only the switch while the queue is off and absent."""
    settings, valid = read_settings(state)
    try:
        exists = _state_file(state).is_file()
    except ValueError:
        exists = True  # a linked queue file is reported as invalid below
    if valid and not settings["enabled"] and not exists:
        return {"enabled": False}
    return status(state)
