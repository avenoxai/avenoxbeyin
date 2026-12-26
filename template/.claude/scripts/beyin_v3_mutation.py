"""Offline mutation queue and multi-device local-first synchronization support (#205).

Provides anonymous device/machine identity, append-only offline mutation queue
(state/mutation-queue.jsonl), idempotent replay against local sync engine, and
conflict isolation adhering to .sync-conflict-*.md file-sync semantics.
Standard library only; zero external dependencies.

Opt-in and machine-local: the switch lives in <state>/mutation-queue-settings.json,
never in .beyin-preferences.json (an older release rejects unknown preference fields,
so a rollback would break). While it is off, enqueue and replay refuse and nothing is
written; doctor reports only {"enabled": false}.

Crash consistency: every replayed mutation is acknowledged in the queue right after it
is applied. A process that dies between the apply and its acknowledgement leaves the
record pending; the next replay first checks whether the target already reflects the
mutation and then acknowledges it as applied (reconciled) instead of writing twice or
reporting a false conflict.

Vault binding: enqueue applies the runtime binding check ordinary writes get from
MemoryStore, so a runtime bound to another vault is refused. Each record keeps a digest
of that binding (never the path), and replay refuses a record bound to another vault.
Records written before this field replay as before, against the runtime's own vault.
"""
from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
import datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import time
import unicodedata
import uuid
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


def read_settings(state):
    """(settings, valid). A missing file means off; a damaged one reads as off and is never rewritten."""
    path = Path(state) / SETTINGS_FILE
    try:
        from beyin_v3_notes import _unlinked
        _unlinked(path)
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
    Path(state).mkdir(parents=True, exist_ok=True)
    atomic(Path(state) / SETTINGS_FILE, json.dumps({"schema": 1, "enabled": bool(enabled)}) + "\n")
    return status(state)


def _require_enabled(state):
    settings, valid = read_settings(state)
    if not valid:
        raise ValueError(SETTINGS_FILE + " in the runtime state is invalid; the queue stays off until it is fixed")
    if not settings["enabled"]:
        raise ValueError(OFF_MESSAGE)


def _read_device(path):
    try:
        from beyin_v3_notes import read_json
        data = read_json(path)
    except (OSError, ValueError):
        return None
    dev = data.get("device") if isinstance(data, dict) else None
    return dev if isinstance(dev, str) and _DEVICE_ID.fullmatch(dev) else None


def get_machine_id(state: str | Path, *, create=True) -> str | None:
    """Return persistent, anonymous 32-hex machine identifier.

    Random (uuid4); never derived from user, host or path names. It is kept only in the
    machine-local state, which must stay outside the vault, and never written into a
    vault file. Order: the queue's own device.json, then the opt-in presence identity
    (pinned into device.json so it stays stable), then a new one. Writers call this
    while holding the queue lock; doctor passes create=False and never writes.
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
    state_dir.mkdir(parents=True, exist_ok=True)
    atomic(device_file, json.dumps({"schema": 1, "device": dev}) + "\n")
    return dev


def _queue_path(state: str | Path) -> Path:
    from beyin_v3_notes import _unlinked
    path = Path(state) / MUTATION_QUEUE_FILE
    _unlinked(path)
    return path


@contextmanager
def _queue_lock(state):
    # Reuse the cross-platform, process-aware cooperative writer lock in local state.
    from beyin_v3_notes import locked
    root = Path(state).resolve()
    root.mkdir(parents=True, exist_ok=True)
    with locked(SimpleNamespace(root=root)):
        yield


def _check_payload(action, source, payload):
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid mutation action: {action}; must be one of {VALID_ACTIONS}")
    if not isinstance(source, str) or not source.strip():
        raise ValueError("source must be a non-empty string path")
    if Path(source).is_absolute() or ".." in Path(source).parts or "\\" in source or ":" in source:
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


def _bound_vault(state, vault):
    """The state/vault binding check of an ordinary write (MemoryStore): a runtime bound to
    another vault is refused, an unbound one is bound to this vault."""
    from beyin_v3_sync import MemoryStore
    return _vault_binding(MemoryStore(state, vault).vault_root)


def enqueue_mutation(state, action, source, payload, vault=None, mutation_id=None):
    _require_enabled(state)
    _check_payload(action, source, payload)
    if mutation_id is not None and (not isinstance(mutation_id, str) or not _CLIENT_ID.fullmatch(mutation_id)):
        raise ValueError("mutation_id must be 8-64 letters, digits, '_' or '-'")
    # The CLI always passes its vault; a library call without one records no binding.
    binding = None if vault is None else _bound_vault(state, vault)
    with _queue_lock(state):
        privacy = None
        if vault is not None:
            # First-use initializers can both observe no binding; only the committed
            # owner may enqueue after they contend for the queue lock.
            from beyin_v3_sync import MemoryStore
            MemoryStore(state, vault, read_only=True)
            privacy = _target_privacy(vault, action, source)
        return _enqueue_mutation(state, action, source, payload, binding, mutation_id, privacy)


# Field values that keep a note out of remote or background use (beyin_v3_jev.remote_allowed,
# the Yakala agent's note gate). Anything else in these fields narrows, so it is kept.
_OPEN_SENSITIVITY = ("public", "internal", "normal")
# blocked: refused by the agent gate; untrusted: labelled untrusted by it.
_MARKED_SOURCE_TRUST = ("blocked", "engellendi", "yasak", "untrusted", "guvenilmeyen")
_POLICY_FIELDS = ("remote_allowed", "sensitivity", "kaynak_guveni")


# Turkish letters folded to ASCII, as the Yakala agent folds trust words.
_TR_FOLD = str.maketrans({"\u015f": "s", "\u011f": "g", "\u00fc": "u", "\u00f6": "o", "\u00e7": "c", "\u0131": "i",
                          "\u00e2": "a", "\u00ee": "i", "\u00fb": "u"})


def _fold_policy(value):
    """Case and Turkish letters folded, a superset of the agent gate's key and value folding."""
    return unicodedata.normalize("NFKC", value).strip().casefold().replace("\u0307", "").translate(_TR_FOLD)


def _privacy_marks(metadata):
    """The restrictive privacy fields of note metadata, in canonical form.

    A conflict copy carries the note's text but not its frontmatter, so these are the fields
    it must not lose: private (in any spelling), untrusted, remote_allowed not true, and a
    restricting sensitivity or kaynak_guveni value. Keys and values are read in every case
    spelling the Yakala agent gate folds (`Remote_Allowed`, a dotted capital I); a value the gate
    refuses as ambiguous (missing, a list or a map) counts as restricting.
    """
    marks = {}
    if not isinstance(metadata, dict):
        return marks
    from beyin_v3 import effective_visibility, normalize_privacy_metadata
    normalized, _, conflict = normalize_privacy_metadata(metadata)
    if conflict or effective_visibility(normalized) not in ("public", "internal"):
        marks["visibility"] = "private"
    try:
        from beyin_v3 import _untrusted
    except ImportError:  # an older beyin_v3 next to this module during an interrupted update
        def _untrusted(record):
            return record.get("trusted") is False or str(record.get("trust", "")).strip().casefold() == "untrusted"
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
    from beyin_v3_notes import _bytes, _unlinked
    from beyin_v3_sync import parse
    root = Path(vault).resolve()
    path = root.joinpath(*PurePosixPath(source).parts)  # _check_payload: relative, no '..'
    try:
        cursor = path
        while cursor != root and cursor != cursor.parent:
            _unlinked(cursor)
            cursor = cursor.parent
        raw = _bytes(path)
        return None if raw is None else _privacy_marks(parse(raw.decode("utf-8"))[0])
    except (OSError, ValueError):
        return None


def _keep_privacy(metadata, sources, *, unknown):
    """metadata narrowed by the most restrictive privacy marks of sources.

    unknown: neither the note nor its queue record says how private it was, so the copy
    fails closed. A conflict copy is a review artifact; private costs nothing there.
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


def _enqueue_mutation(
    state: str | Path,
    action: str,
    source: str,
    payload: dict,
    binding: str | None = None,
    client_id: str | None = None,
    privacy: dict | None = None,
) -> dict:
    """Enqueue an offline mutation to state/mutation-queue.jsonl."""
    state_dir = Path(state)
    state_dir.mkdir(parents=True, exist_ok=True)
    if client_id is not None:
        # A caller-chosen id makes a resend of the same mutation a no-op.
        for item in list_mutations(state_dir):
            if item["mutation_id"] == client_id:
                if ((item.get("action"), item.get("source"), item.get("payload")) != (action, source, payload) or
                        (binding is not None and item.get("vault_binding", binding) != binding)):
                    raise ValueError("mutation_id already used for a different mutation")
                return dict(item, duplicate=True)
        for item in _read_tombstones(state_dir):
            if item["mutation_id"] == client_id:
                if ((item.get("action"), item.get("source"), item.get("payload_sha256")) !=
                        (action, source, _payload_digest(payload)) or
                        (binding is not None and item.get("vault_binding", binding) != binding)):
                    raise ValueError("mutation_id already used for a different mutation")
                return dict(item, duplicate=True)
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

    queue_file = _queue_path(state_dir)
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
    """List queued mutations, optionally filtered by status."""
    if status is not None and status not in VALID_STATUSES:
        raise ValueError(f"invalid status filter: {status}; must be one of {VALID_STATUSES}")

    queue_file = _queue_path(state)
    if not queue_file.is_file():
        return []

    mutations = []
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
            if status is None or item.get('status') == status:
                mutations.append(item)
    return mutations


def _payload_digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _tombstone_path(state):
    from beyin_v3_notes import _unlinked
    path = Path(state) / TOMBSTONE_FILE
    _unlinked(path)
    return path


@names_file(TOMBSTONE_FILE)
def _read_tombstones(state):
    from beyin_v3_notes import read_json
    path = _tombstone_path(state)
    if not path.is_file():
        return []
    try:
        items = read_json(path)
    except ValueError as exc:
        raise ValueError("invalid " + TOMBSTONE_FILE + "; preserve and repair it") from exc
    if not isinstance(items, list) or not all(isinstance(i, dict) and isinstance(i.get("mutation_id"), str)
                                              for i in items):
        raise ValueError("invalid " + TOMBSTONE_FILE + "; preserve and repair it")
    return items


def _save_all_mutations(state: str | Path, mutations: list[dict]) -> None:
    """Atomically rewrite mutation-queue.jsonl with updated statuses."""
    state_dir = Path(state)
    state_dir.mkdir(parents=True, exist_ok=True)
    queue_file = _queue_path(state_dir)

    write_file(queue_file, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in mutations).encode("utf-8"))


def _ack(state_dir, mutation):
    """Persist one mutation's outcome before the next one runs (crash window: one mutation)."""
    latest = list_mutations(state_dir)
    _save_all_mutations(state_dir, [mutation if item['mutation_id'] == mutation['mutation_id'] else item
                                    for item in latest])


def _compact(result):
    return {key: result[key] for key in _RESULT_FIELDS if key in result} if isinstance(result, dict) else {}


def isolate_conflict(vault: str | Path, mutation: dict, sync_engine=None) -> str:
    """Create a conflict copy matching the file-sync conflict pattern:

    .*\\.sync-conflict-\\d{8}(?:-\\d{6})?-[0-9A-Za-z]+\\.md
    """
    from beyin_v3_sync import _hash, render, parse
    from beyin_v3_notes import source_path, locked
    engine = sync_engine
    if engine is None:
        raise ValueError('conflict isolation requires the validated replay engine')
    source = mutation['source']
    if source.startswith('tasks/'):
        from beyin_v3_notes import _unlinked
        original = engine._path(source)
        cursor = original
        while cursor != engine.root:
            _unlinked(cursor)
            cursor = cursor.parent
    else:
        original = source_path(engine, source)
    payload = mutation.get('payload', {})
    text, _ = engine._protect(payload.get('text', ''))
    from beyin_v3_notes import _bytes
    raw = _bytes(original)  # a regular file only: a pipe here would hang the queue lock
    current = parse(raw.decode('utf-8'))[0] if raw is not None else None
    recorded = mutation.get('target_privacy')
    recorded = recorded if isinstance(recorded, dict) else None
    requested = payload.get('metadata') or {}
    metadata = dict(current or {})
    metadata.update(requested)
    # The text keeps the privacy of the note it was queued for, even if that note moved away.
    metadata = _keep_privacy(metadata, [item for item in (current, recorded, requested) if item is not None],
                             unknown=current is None and recorded is None)
    metadata, _ = engine._protect_metadata(metadata)
    content = render(metadata, text.rstrip('\n') + '\n')
    # The queue file is local state, not trusted input: check the copy history before any file I/O.
    history = mutation.get('conflict_paths')
    if history is None:
        history = [mutation['conflict_path']] if mutation.get('conflict_path') is not None else []
    folder = PurePosixPath(original.relative_to(engine.root).as_posix()).parent
    stamped = re.compile(re.escape(original.stem) + r'\.sync-conflict-\d{8}-\d{6}-[0-9a-f]{8}\.md')
    if not isinstance(history, list) or not all(
            isinstance(item, str) and PurePosixPath(item).parent == folder and stamped.fullmatch(PurePosixPath(item).name)
            for item in history):
        raise ValueError('invalid conflict copy history; preserve and repair the queue record')
    from beyin_v3_notes import _unlinked
    for previous in reversed(history):
        # A retry that would copy the same bytes again reuses that earlier copy.
        copy = cursor = engine._path(previous)
        while cursor != engine.root:
            _unlinked(cursor)
            cursor = cursor.parent
        try:
            expected = content.encode('utf-8')
            if copy.is_file() and copy.stat().st_size == len(expected):
                with copy.open('rb') as stream:
                    if stream.read(len(expected) + 1) == expected:
                        return previous
        except FileNotFoundError:
            continue  # the person deleted that copy
    stamp = datetime.datetime.now(datetime.timezone.utc).astimezone().strftime('%Y%m%d-%H%M%S')
    # An exclusive create plus a fresh suffix prevents same-second overwrites.
    from beyin_v3_note_metadata import create_note
    with locked(engine):
        for _ in range(10):
            relative = original.relative_to(engine.root).with_name(
                f'{original.stem}.sync-conflict-{stamp}-{uuid.uuid4().hex[:8]}.md').as_posix()
            target = engine._path(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            target = engine._path(relative)
            from beyin_v3_notes import _unlinked
            cursor = target
            while cursor != engine.root:
                _unlinked(cursor)
                cursor = cursor.parent
            try:
                create_note(target, content)
                if engine.writes is not None:
                    engine.writes.append((relative, None, _hash(content), False))
                return relative
            except FileExistsError:
                continue
    raise ValueError('could not allocate a unique conflict copy')


def _conflict_copy(mutation, relative):
    """conflict_path names the newest copy; conflict_paths lists every copy the record made."""
    paths = mutation.get('conflict_paths') or ([mutation['conflict_path']] if mutation.get('conflict_path') else [])
    if relative not in paths:
        paths.append(relative)
    mutation.update(status='conflict', conflict_path=relative, conflict_paths=paths)


def _created_note(engine, payload, stored=b''):
    """The bytes SyncEngine.note_create writes for this payload, or None if it would refuse it.

    The command dates a note that names no day, so the day in the stored note is no difference."""
    from beyin_v3_sync import _names_a_day, parse, render
    from beyin_v3_notes import evidence_refs
    metadata = dict(payload.get('metadata') or {})
    # As note_create: the retry key never reaches frontmatter and evidence is stored canonically.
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
    # As note_create: `Visibility: Private` or `private: true` is written as `visibility: private`.
    from beyin_v3 import normalize_privacy_metadata
    metadata, _, conflict = normalize_privacy_metadata(metadata)
    if conflict:
        return None
    if not _names_a_day(metadata):
        try:
            metadata.update({key: value for key, value in parse(stored.decode('utf-8'))[0].items() if key == 'created_at'})
        except ValueError:
            pass  # unreadable bytes are not this note
    text, _ = engine._protect(payload.get('text', ''))
    metadata, _ = engine._protect_metadata(metadata)
    return render(metadata, text + '\n').encode('utf-8')


def _note_newline(raw, body):
    # A single unterminated line, like an empty body, leaves only the header to tell us.
    sample = body if '\n' in body else raw
    return '\r\n' if '\r\n' in sample else '\n'


def _kept_frontmatter(engine, raw, payload):
    """An update that carries no metadata changes the body only: the note's own frontmatter stays as
    written (comments, quoting, order, line ends) and a plain note gets no `{}` block. None: not such."""
    from beyin_v3_sync import parse
    body = parse(raw)[1]
    header = raw[:len(raw) - len(body)]
    newline = _note_newline(raw, body)
    text = engine._protect(payload.get('text', ''))[0].replace('\r\n', '\n').rstrip('\n') + '\n'
    # The reader takes `---` behind a BOM for frontmatter too: such a text must stay text.
    if payload.get('metadata') or not header and re.match(r'[\ufeff\s]*---', text):
        return None
    return header + ('' if not header or header.endswith('\n') else newline) + text.replace('\n', newline)


def _updated_note(engine, raw, payload):
    """The content a note_update produces from the current source text `raw`."""
    kept = _kept_frontmatter(engine, raw, payload)
    if kept is not None:
        return kept
    from beyin_v3_sync import parse, rewrite_header
    meta, body = parse(raw)
    # Only what this update brings is masked. A secret the person wrote into the note stays theirs:
    # note_edit refuses the result, as it does for a direct edit, instead of rewriting their field.
    fields, _ = engine._protect_metadata(payload.get('metadata') or {})
    meta.update(fields)
    text, _ = engine._protect(payload.get('text', ''))
    newline = _note_newline(raw, body)
    text = (text.replace('\r\n', '\n').rstrip('\n') + '\n').replace('\n', newline)
    header = rewrite_header(raw, body, meta)
    return header + (newline if header and not header.endswith('\n') else '') + text


def _refuse_kept_secret(engine, content, payload):
    """Refuse an update that would write a secret in a field of the person back to the note.

    note_edit reads the note as text, where a list under `parola` or a recovery phrase with one word
    per key shows no secret. Fields the update brings are masked already and are no reason to refuse."""
    from beyin_v3_sync import parse
    metadata, _ = parse(content)
    protected, count = engine._protect_metadata(metadata)
    kept = metadata.keys() - (payload.get('metadata') or {}).keys()
    if count and any(protected[field] != metadata[field] for field in kept):
        raise ValueError('secret_filter rejected note-edit content; remove secrets before retrying')


def _stored_task_fields(engine, fields):
    """Task fields as task_create and update_task store them, or None if they refuse them."""
    fields = dict(fields or {})
    if isinstance(fields.get('visibility'), str):  # as task_create and update_task store it
        from beyin_v3 import VALID_VISIBILITIES, _fold_privacy_token
        if _fold_privacy_token(fields['visibility']) in VALID_VISIBILITIES:
            fields['visibility'] = _fold_privacy_token(fields['visibility'])
    fields, _ = engine._protect_metadata(fields)
    fields = dict(fields)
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


def replay_mutations(vault, state, sync_engine=None, *, on_write=None):
    _require_enabled(state)
    if not _queue_path(state).is_file():
        return {'status': 'succeeded', 'total': 0, 'replayed': 0, 'applied': 0,
                'conflicts': 0, 'failed': 0, 'mutations': []}
    with _queue_lock(state):
        return _replay_mutations(vault, state, sync_engine, on_write=on_write)


def _replay_mutations(vault: str | Path, state: str | Path, sync_engine=None, *, on_write=None) -> dict:
    """Replay pending mutations against vault and sync engine.

    Idempotent: matching content is marked applied without modification.
    Conflicts: isolated via .sync-conflict-*.md copies without overwriting original.
    """
    vpath = Path(vault)
    state_dir = Path(state)
    all_mutations = list_mutations(state_dir)
    pending = [m for m in all_mutations if m.get("status") == "pending"]

    if not pending:
        return {
            "status": "succeeded",
            "total": len(all_mutations),
            "replayed": 0,
            "applied": 0,
            "conflicts": 0,
            "failed": 0,
            "mutations": [],
        }

    if sync_engine is None:
        import beyin_v3_sync
        sync_engine = beyin_v3_sync.SyncEngine(vpath, state_dir)

    total = len(all_mutations)
    if on_write is None:
        return _apply_pending(vpath, state_dir, sync_engine, pending, total)
    # Writers report the bytes they replaced, even if later verification or queue acknowledgement
    # fails. The receipt window follows just this attempt; its rows never enter the session log.
    previous = sync_engine.writes
    observed = previous if previous is not None else []
    first = len(observed)
    sync_engine.writes = observed
    try:
        return _apply_pending(vpath, state_dir, sync_engine, pending, total)
    finally:
        sync_engine.writes = previous
        if any(before != after for _, before, after, _ in observed[first:]):
            on_write()


def _present_bytes(path):
    """A target that is_file() reported: its bytes if it is still a regular file, else an error."""
    from beyin_v3_notes import _bytes
    raw = _bytes(path)  # a pipe swapped in would hang the queue lock
    if raw is None:
        raise FileNotFoundError("queued target disappeared during replay")
    return raw


def _apply_pending(vpath, state_dir, sync_engine, pending, total):
    from beyin_v3_notes import source_path, NoteConflict
    from beyin_v3_sync import parse, ReceiptConflict, RevisionConflict, SyncEngine
    binding = _vault_binding(sync_engine.root)

    applied_count = 0
    conflict_count = 0
    failed_count = 0
    processed = []

    for mut in pending:
        try:
            # A record that names its vault replays only there; older records name none.
            if "vault_binding" in mut and mut["vault_binding"] != binding:
                raise ValueError("queued mutation belongs to another vault")
            action = mut["action"]
            source = mut["source"]
            payload = mut.get("payload", {})
            # Revalidate: the queue file is local state, but it is not trusted input.
            _check_payload(action, source, payload)
            target_path = sync_engine._path(source)
            if action in ('note_create', 'note_update'):
                target_path = source_path(sync_engine, source)
            if action == "note_create":
                if target_path.is_file():
                    # A source that disappeared after is_file() must fail even if the payload cannot match.
                    stored_bytes = _present_bytes(target_path)
                    expected_bytes = _created_note(sync_engine, payload, stored_bytes)
                    if (expected_bytes is not None and
                            stored_bytes.replace(b"\r\n", b"\n") == expected_bytes.replace(b"\r\n", b"\n")):
                        mut["status"] = "applied"
                        mut["idempotent"] = True
                        applied_count += 1
                    else:
                        _conflict_copy(mut, isolate_conflict(vpath, mut, sync_engine))
                        conflict_count += 1
                else:
                    res = sync_engine.note_create(source, payload.get("text", ""), payload.get("metadata"))
                    mut["status"] = "applied"
                    mut["result"] = _compact(res)
                    applied_count += 1

            elif action == "note_update":
                expected = payload['expected_hash']
                snapshot = sync_engine.note_read(source)
                raw = snapshot['content']
                reflected = False
                if raw is not None and snapshot['sha256'] != expected:
                    try:
                        reflected = _updated_note(sync_engine, raw, payload) == raw
                    except ValueError:
                        reflected = False
                if reflected:
                    mut.update(status='applied', idempotent=True, reconciled=True)
                    applied_count += 1
                elif raw is None or snapshot['sha256'] != expected:
                    _conflict_copy(mut, isolate_conflict(vpath, mut, sync_engine))
                    conflict_count += 1
                else:
                    desired = _updated_note(sync_engine, raw, payload)
                    if desired != raw:
                        _refuse_kept_secret(sync_engine, desired, payload)
                    try:
                        res = sync_engine.note_edit({'source': source, 'expected_sha256': expected,
                            'edits': [{'old': raw, 'new': desired}]})
                        mut.update(status='applied', result=_compact(res))
                        applied_count += 1
                    except NoteConflict as exc:
                        if getattr(exc, 'write_occurred', False):
                            raise  # written but unverified: never pile a conflict copy on top
                        _conflict_copy(mut, isolate_conflict(vpath, mut, sync_engine))
                        mut['error'] = str(exc)
                        conflict_count += 1

            elif action == "task_create":
                if target_path.is_file():
                    stored_meta, stored_text = parse(_present_bytes(target_path).decode('utf-8'))
                    meta = _stored_task_fields(sync_engine, payload.get('metadata'))
                    text, _ = sync_engine._protect(payload.get('text', ''))
                    if (meta is not None and meta.get('id') and stored_meta.get('kind') == 'task' and
                            stored_meta.get('revision') == 1 and
                            all(stored_meta.get(k) == v for k, v in meta.items()) and
                            stored_text.replace('\r\n', '\n') == (text + '\n').replace('\r\n', '\n')):
                        mut.update(status='applied', idempotent=True)
                        applied_count += 1
                    else:
                        _conflict_copy(mut, isolate_conflict(vpath, mut, sync_engine))
                        conflict_count += 1
                else:
                    res = sync_engine.task_create(source, payload.get("text", ""), payload.get("metadata"))
                    mut["status"] = "applied"
                    mut["result"] = _compact(res)
                    applied_count += 1

            elif action == "task_update":
                try:
                    res = sync_engine.update_task(
                        payload["id"],
                        payload["expected_revision"],
                        payload["changes"],
                    )
                    mut["status"] = "applied"
                    mut["result"] = _compact(res)
                    applied_count += 1
                except RevisionConflict as task_exc:
                    # A task_update has no conflict copy; the record stays for review.
                    if _task_reflects(sync_engine, payload):
                        mut.update(status='applied', idempotent=True, reconciled=True)
                        applied_count += 1
                    else:
                        mut["status"] = "conflict"
                        mut["error"] = str(task_exc)
                        conflict_count += 1

            elif action == "receipt":
                try:
                    res = sync_engine.receipt(
                        payload["event_id"],
                        payload["summary"],
                        payload["refs"],
                        payload.get("harness", "manual"),
                        session=payload.get("session"),
                        links=payload.get("links"),
                    )
                    mut["status"] = "applied"
                    mut["result"] = _compact(res)
                    applied_count += 1
                except ReceiptConflict as receipt_exc:
                    mut["status"] = "conflict"
                    mut["error"] = str(receipt_exc)
                    conflict_count += 1

        except Exception as exc:
            mut["status"] = "failed"
            mut["error"] = f"{type(exc).__name__}: {str(exc)}"[:240]
            failed_count += 1

        mut["applied_at"] = time.time()
        _ack(state_dir, mut)
        processed.append(mut)

    result = {
        "status": "succeeded",
        "total": total,
        "replayed": len(processed),
        "applied": applied_count,
        "conflicts": conflict_count,
        "failed": failed_count,
        "mutations": processed,
    }
    if applied_count > 0:
        try:
            SyncEngine._write_diagnostics(result, sync_engine.sync())
        except Exception as exc:
            # The writes were acknowledged already. Report index failure without retrying
            # those writes or retaining whole-vault diagnostics in the mutation queue.
            result['source_sync'] = {
                'status': 'error', 'error': type(exc).__name__,
                'hint': 'Applied mutations remain applied; run beyin.py sync to diagnose and refresh the source index.',
            }
    return result


def clear_applied(state: str | Path) -> dict:
    if not _queue_path(state).is_file():
        return {"status": "succeeded", "pruned": 0, "remaining": 0}
    with _queue_lock(state):
        return _clear_applied(state)


def _clear_applied(state: str | Path) -> dict:
    """Remove applied and dismissed mutations, leaving pending, conflict and failed entries."""
    state_dir = Path(state)
    all_mutations = list_mutations(state_dir)
    remaining = [m for m in all_mutations if m.get("status") not in ("applied", "dismissed")]
    pruned = len(all_mutations) - len(remaining)
    if pruned:
        _add_tombstones(state_dir, [m for m in all_mutations if m.get("status") in ("applied", "dismissed")])
        _save_all_mutations(state_dir, remaining)
    return {"status": "succeeded", "pruned": pruned, "remaining": len(remaining)}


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
    atomic(_tombstone_path(state_dir), json.dumps(kept, ensure_ascii=False) + "\n")


def _carries_receipt(mutation, digest):
    payload = mutation.get("payload")
    ident = payload.get("event_id") if isinstance(payload, dict) else None
    return (mutation.get("action") == "receipt" and isinstance(ident, str) and
            hashlib.sha256(ident.encode("utf-8")).hexdigest() == digest)


def receipt_records(state, digest):
    """Read-only count of queue records carrying the receipt with this filename hash."""
    if not _queue_path(state).is_file():
        return 0
    return sum(_carries_receipt(m, digest) for m in list_mutations(state))


def forget_receipt(state, digest):
    """receipt-forget: drop every queue record carrying this receipt, in any status.

    Applied ones keep their own status in the tombstone, the rest are dismissed (the
    forgotten marker refuses them anyway), so a resend of the same id stays a no-op.
    """
    if not _queue_path(state).is_file():
        return 0
    with _queue_lock(state):
        mutations = list_mutations(state)
        matched = [m for m in mutations if _carries_receipt(m, digest)]
        if matched:
            _add_tombstones(state, [m if m.get("status") == "applied" else dict(m, status="dismissed")
                                    for m in matched])
            _save_all_mutations(state, [m for m in mutations if not _carries_receipt(m, digest)])
        return len(matched)


def resolve(state, mutation_id, retry=False):
    """Retry (back to pending) or dismiss one reviewed conflict/failed mutation."""
    if not _queue_path(state).is_file():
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
        queue_file = _queue_path(state)
        result["queue_exists"] = queue_file.is_file()
        all_mutations = list_mutations(state) if result["queue_exists"] else []
        _read_tombstones(state)
    except ValueError as exc:
        result.update(status="invalid", error=str(exc)[:240])
        return result
    for name in ("pending", "conflict", "applied", "failed", "dismissed"):
        result[name + "_count"] = sum(1 for m in all_mutations if m.get("status") == name)
    result["status"] = ("needs_attention" if result["conflict_count"] or result["failed_count"] or not valid
                        else "pending" if result["pending_count"] else "ok")
    return result


def doctor(state: str | Path) -> dict:
    """Read-only diagnostic for doctor: only the switch while the queue is off and absent."""
    settings, valid = read_settings(state)
    try:
        exists = _queue_path(state).is_file()
    except ValueError:
        exists = True  # a linked queue file is reported as invalid below
    if valid and not settings["enabled"] and not exists:
        return {"enabled": False}
    return status(state)
