"""Explicit optional advisor; local retrieval and source authority remain in V3."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import queue
import re
import stat
import threading
import time

try:
    from beyin_v3_files import names_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

    def names_file(_name):
        return lambda read: read
import beyin_v3_jev_client as client
from beyin_v3_secrets import redact
from beyin_v3 import (MemoryStore, PackedContext, _scope_folder_exists, _scope_key, _scope_path, _status_allowed,
                      effective_visibility, normalize_privacy_metadata, pack_context, pack_widened)


AUTO_CONTEXT_AUDIT_FILE = 'jev-auto-context-audit.json'
AUTO_CONTEXT_AUDIT_LOG = 'jev-auto-context.log'
AUTO_AUDIT_DEFAULTS = dict(enabled=False, include_scores=True, include_topical=True)


def _audit_config_path(state_dir):
    return Path(state_dir) / AUTO_CONTEXT_AUDIT_FILE


def _audit_log_path(state_dir):
    return Path(state_dir) / AUTO_CONTEXT_AUDIT_LOG


def load_audit_config(state_dir):
    path = _audit_config_path(state_dir)
    if not path.exists() or path.is_symlink():
        return dict(AUTO_AUDIT_DEFAULTS)
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            return dict(AUTO_AUDIT_DEFAULTS)
        result = dict(AUTO_AUDIT_DEFAULTS, **data)
        if type(result.get('enabled')) is not bool:
            result['enabled'] = False
        if type(result.get('include_scores')) is not bool:
            result['include_scores'] = True
        if type(result.get('include_topical')) is not bool:
            result['include_topical'] = True
        return result
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return dict(AUTO_AUDIT_DEFAULTS)


def save_audit_config(state_dir, config):
    path = _audit_config_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_file(path, json.dumps(config, ensure_ascii=False).encode('utf-8'), mode=0o600)


def _write_audit_log(state_dir, entry):
    """Write per-note audit entry to local log file (no prompt or note body)."""
    path = _audit_log_path(state_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, 'a+b') as handle:
            if hasattr(os, 'fchmod'):
                os.fchmod(handle.fileno(), 0o600)
            client.append_log_line(handle, entry, ensure_ascii=False)
    except OSError:
        pass


_EMBEDDED_JSON_DEPTH = 4


def _strings(value, depth=0):
    if isinstance(value, str):
        yield value
        # Card statements and source_context() are JSON text inside a string field. Their
        # escaped form hides a line-leading key, so the plain strings inside are scanned too.
        if depth < _EMBEDDED_JSON_DEPTH and value[:1] in ('{', '['):
            try:
                inner = json.loads(value)
            except (ValueError, RecursionError):
                return
            yield from _strings(inner, depth + 1)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item, depth)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item, depth)


def _safe(store, value):
    # Reject instead of silently judging redacted evidence. Never persist matches.
    # Scan raw strings too: JSON escapes a newline as \n, which hides a line-leading key.
    text = json.dumps(value, ensure_ascii=False) + '\n' + '\n'.join(_strings(value))
    _, count = redact(text, store.state_dir)
    from beyin_v3_secrets import recovery_phrase_paths  # a phrase split over values, one word each
    if count or recovery_phrase_paths(value):
        raise ValueError('advisor_sensitive_input')


def _holds_secret(store, record):
    """Sendability is decided on the whole indexed record, before any excerpt is cut.

    A card is a window of the note; a window edge can drop the part a pattern needs (a key's
    BEGIN line, the name before `=`), so the cut card alone can look clean. Any failure counts
    as a match: the record then stays local.
    """
    try:
        return bool(redact(_scan_text(record), store.state_dir)[1])
    except (ValueError, OSError, TypeError):
        return True


def _scan_text(record):
    """Every field of a record that a card can carry, as one plain text."""
    parts = [record.get('text')] + [record.get(k) for k in ('title', 'project', 'status', 'kind', 'updated_at')]
    return '\n'.join(str(p) for p in parts if p is not None)


def _fresh(store, records):
    try:
        for record in records:
            path = store.vault_root / store._source(record['source'])
            if hashlib.sha256(path.read_bytes()).hexdigest() != record['source_sha256']:
                return False
            for dependency in record.get('homepage_dependencies', []):
                path = store.vault_root / store._source(dependency['source'])
                if hashlib.sha256(path.read_bytes()).hexdigest() != dependency['sha256']:
                    return False
            if 'homepage_scope_sha256' in record:
                from beyin_v3_homepages import scope_stamp
                if scope_stamp(store.vault_root) != record['homepage_scope_sha256']:
                    return False
        return True
    except (ValueError, OSError, KeyError, TypeError):
        return False


def _clear(advice, code):
    return dict(advice, scores={}, facet_scores={}, relations={}, degraded=True,
                diagnostics=advice.get('diagnostics', []) + [code])


def remote_allowed(record):
    """Local-only is a data policy, not a lower ranking or permission to send a title."""
    flags = normalize_privacy_metadata(record)[0]  # a row indexed by an older release can hold `Remote_allowed`
    return (effective_visibility(record) in ('public', 'internal') and flags.get('remote_allowed', True) is True
            and flags.get('sensitivity', 'internal') in ('public', 'internal', 'normal'))


REMOTE_POLICY_FILE = '.beyin-remote.json'
REMOTE_POLICY_KEYS = ('local_only_folders', 'local_only_files')
REMOTE_POLICY_MAX_BYTES = 64 * 1024


def _unique_keys(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise ValueError('duplicate key')
    return dict(pairs)


def _policy_bytes(path):
    """One handle, no link following, regular file only, bounded, unchanged while read."""
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        if os.path.lexists(path):  # a dangling link where O_NOFOLLOW is unavailable
            raise ValueError('remote policy must be a regular vault-local file') from None
        return None
    except OSError as exc:  # permission, a link refused by O_NOFOLLOW, anything else: not absent
        raise ValueError('remote policy file could not be read') from exc
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):  # a directory or FIFO is never read
            raise ValueError('remote policy must be a regular vault-local file')
        raw = b''
        while len(raw) <= REMOTE_POLICY_MAX_BYTES:
            chunk = os.read(fd, REMOTE_POLICY_MAX_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw += chunk
        after = os.fstat(fd)
    except OSError as exc:
        raise ValueError('remote policy file could not be read') from exc
    finally:
        os.close(fd)
    if len(raw) > REMOTE_POLICY_MAX_BYTES:
        raise ValueError('remote policy file is larger than 64 KB')
    try:
        # A link (where O_NOFOLLOW is unavailable) or a replaced file is not the file just read.
        unchanged = (os.path.samestat(os.lstat(path), before) and
                     (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns))
    except OSError:
        unchanged = False
    if not unchanged:
        raise ValueError('remote policy file changed while it was read')
    return raw


@names_file(REMOTE_POLICY_FILE)
def read_remote_policy(vault_root):
    """Vault-root paths whose records never reach a remote advisor (#1206); None when absent.

    Entries follow the .beyin-projects.json path rules (vault-relative, NFC, case-insensitive,
    folder boundary). Unlike that file, one bad entry invalidates the whole policy: any
    ValueError here means no remote request at all, never a partly applied policy. Only a
    missing file is absent; an unreadable one is invalid.
    """
    raw = _policy_bytes(Path(vault_root) / REMOTE_POLICY_FILE)
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError('remote policy JSON is too deeply nested') from exc
    except ValueError as exc:
        raise ValueError('invalid remote policy file; expected JSON without duplicate keys') from exc
    if not isinstance(data, dict) or set(data) - set(REMOTE_POLICY_KEYS):
        raise ValueError('remote policy accepts only local_only_folders and local_only_files')
    policy = {}
    for key in REMOTE_POLICY_KEYS:
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise ValueError(key + ' must be a list')
        if any(isinstance(entry, str) and ('*' in entry or '?' in entry) for entry in entries):
            # A pattern read as a literal folder would match nothing and keep nothing local.
            raise ValueError(key + ' entries are literal paths; * and ? are not supported')
        paths = []
        try:
            for entry in entries:
                path = _scope_path(entry)
                path.encode('utf-8')  # JSON escapes can decode to lone surrogates.
                if '\x00' in path:
                    raise ValueError('NUL in path')
                paths.append(PurePosixPath(path).as_posix())
        except ValueError:
            raise ValueError(key + ' entries must be vault-relative paths') from None
        policy[key] = paths
    return policy


def _policy_key(value):
    """_scope_key plus Turkish i: casefold keeps ı and İ apart from i, so `kaldık` missed `KALDIK`.

    Folding them together can only match more paths, which keeps more notes local.
    """
    return _scope_key(value).replace('i\u0307', 'i').replace('ı', 'i')


def policy_local_only(vault_root):
    """The path half of remote_gate: a predicate for vault-relative paths the remote policy keeps local.

    None without a policy file. Raises ValueError for an unusable policy, as remote_gate does.
    A writer that copies text from one note into another asks this as well as remote_allowed(),
    so a file kept local by path never feeds a note that remote models may read.
    """
    policy = read_remote_policy(vault_root)
    if policy is None:
        return None
    return _path_rule(vault_root, policy['local_only_folders'], policy['local_only_files'])


def _path_rule(vault_root, folders, files=(), *, unresolved=True):
    """True for a source in one of the folders or files; `unresolved` for a path outside the vault."""
    folders = tuple(_policy_key(folder) + '/' for folder in folders)
    files = {_policy_key(name) for name in files}
    root = os.path.realpath(vault_root)

    def matches(path):
        key = _policy_key(path)
        return key in files or key.startswith(folders)

    def local_only(source):
        source = str(source)
        if matches(source):
            return True
        if not source:
            return False
        # A directory link inside the vault (Takma -> Yerel) must not route around the rule:
        # match the resolved vault-relative path too; unresolvable or outside the vault stays local.
        try:
            real = os.path.relpath(os.path.realpath(os.path.join(root, source)), root)
        except (OSError, ValueError):
            return unresolved
        if os.path.isabs(real) or real == os.pardir or real.startswith(os.pardir + os.sep):
            return unresolved
        return matches(real)
    return local_only


def remote_gate(store):
    """The one remote-send decision: remote_allowed() narrowed by the vault's remote policy.

    Every advisor path (context --jev, jev-review, jev-answer, jev-memory, per-turn
    auto_context) builds this, through advisor_gate(), once per call and filters with it right before cards are
    made, so a record read from the index, the passage index or a cached request meets
    the same decision. Matching is by path, so a note created later in a listed folder is
    covered without frontmatter. It only narrows: nothing remote_allowed() refuses passes.
    Raises ValueError for an unusable policy; callers then make no remote request.
    """
    local_only = policy_local_only(store.vault_root)
    if local_only is None:
        return remote_allowed

    def allowed(record):
        # A workspace homepage carries text from its dependencies; any local-only one keeps it local.
        sources = [record.get('source', '')] + [d.get('source', '') for d in record.get('homepage_dependencies', [])]
        return remote_allowed(record) and not any(local_only(source) for source in sources)
    return allowed


def advisor_gate(store):
    """remote_gate() for Jev itself: session logs (daily/) never go to a provider either.

    With or without a policy file, on every advisor path, and also when a search setting
    (strict_keep) or a homepage brings one in. Apart from remote_gate because the Ruya lab uses
    that one to read the user's session logs.
    """
    allowed = remote_gate(store)
    session_log = _path_rule(store.vault_root, [folder.rstrip('/') for folder in MemoryStore.STRICT_EXCLUDE], unresolved=False)

    def sendable(record):
        sources = [record.get('source', '')] + [d.get('source', '') for d in record.get('homepage_dependencies', [])]
        return allowed(record) and not any(session_log(source) for source in sources)
    return sendable


def remote_policy_status(vault_root):
    """For `jev status` and doctor: the configured paths only, never a note.

    An entry that names nothing keeps nothing local, so it is listed: missing_folders, and
    missing_files for file entries with no file under the send-time folding (a renamed note,
    a path through a link, or a folder written as a file; the latter also in
    files_naming_folders). A warning only.
    """
    try:
        policy = read_remote_policy(vault_root)
    except ValueError as exc:
        return dict(status='error', error=str(exc), remote_requests='blocked')
    if policy is None:
        return dict(status='absent')
    listings = {}

    def listing(folder):
        # (key, is folder, is file) per child, once per folder. A link or junction is
        # neither: sync never indexes a note under such a spelling and the gate matches entries
        # against indexed sources without resolving them, so such an entry keeps nothing local.
        if folder not in listings:
            children = []
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            info = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        # Links only: here a file that OneDrive manages has a tag too, without the link bit.
                        plain = not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_reparse_tag', 0) & 0x20000000
                        children.append((_policy_key(entry.name), plain and stat.S_ISDIR(info.st_mode),
                                         plain and stat.S_ISREG(info.st_mode), entry.path))
            except OSError:
                pass
            listings[folder] = children
        return listings[folder]

    def kinds(name):
        # Every same-key spelling is followed (Notlar and NOTLAR on a case-sensitive disk).
        parts = name.split('/')
        level, found = [os.fspath(vault_root)], set()
        for index, part in enumerate(parts):
            key, last, below = _policy_key(part), index == len(parts) - 1, []
            for folder in level:
                for child_key, is_dir, is_file, path in listing(folder):
                    if child_key != key:
                        continue
                    if is_dir and not last:
                        below.append(path)
                    elif last and (is_dir or is_file):
                        found.add('folder' if is_dir else 'file')
            level = below
            if not level:
                break
        return found
    named = {name: kinds(name) for name in policy['local_only_files']}
    return dict(status='ok', **policy,
                missing_folders=[folder for folder in policy['local_only_folders']
                                 if not _scope_folder_exists(vault_root, folder, _policy_key)],
                missing_files=[name for name in policy['local_only_files'] if 'file' not in named[name]],
                files_naming_folders=[name for name in policy['local_only_files'] if named[name] == {'folder'}])


def _signature(records):
    # Include index-only policy metadata as well as the source revision and hash.
    return {r['id']: hashlib.sha256(json.dumps({k: v for k, v in r.items() if k not in ('text', 'text_truncated')}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            for r in records}


def _interleave(groups):
    """Round-robin coverage without a local-only prefix that can consume all slots."""
    seen, result = set(), []
    for offset in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if offset < len(group) and group[offset]['id'] not in seen:
                record = group[offset]
                result.append(record)
                seen.add(record['id'])
    return result


MANUAL_POOL = 16
MANUAL_EXCERPT = 800


def _packaged(store, query, cards, project, versions, facets, mode, transport, *, source_guard=None):
    """One advisor call, or up to client.PACKAGE_LIMIT when the pool is over one request's budget.

    Sixteen ordinary notes with 800-character excerpts exceed the default 24,000-character
    request, so the whole pool used to be refused before any network call and the command
    silently kept local order. Packages are planned locally and sent once each, never
    retried; if any package fails, the whole advice is degraded and local order stands, so
    a partial ranking never reorders only part of the pool.
    """
    parts = client.packages(store.state_dir, query, cards, facets=facets)
    if parts is None or len(parts) == 1:
        # None: over the package limit; evaluate reports budget_exceeded before any call.
        advice = client.evaluate(store.state_dir, query, cards, scope='project:' + project,
                                 source_versions=versions, facets=facets, transport=transport, source_guard=source_guard,
                                 checked_policy=mode)
        return dict(advice, packages=0 if parts is None else 1)

    def ask(part):
        return client.evaluate(store.state_dir, query, part, scope='project:' + project,
                               source_versions={c['id']: versions[c['id']] for c in part},
                               facets=facets, transport=transport, source_guard=source_guard, checked_policy=mode)
    # A local single-worker server (laya) would only queue parallel requests.
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1 if mode.get('provider') == 'laya' else len(parts)) as pool:
        advices = list(pool.map(ask, parts))
    # Counters cover every package that was sent, including a failed one.
    usage = {k: sum(a['usage'][k] for a in advices) for k in ('input_tokens', 'output_tokens', 'cost')
             if all(k in a.get('usage', {}) for a in advices)}
    counters = dict(packages=len(parts), usage=usage,
                    network_requests=sum(a['network_requests'] for a in advices),
                    http_requests=sum(a['http_requests'] for a in advices),
                    latency_ms=round((time.monotonic() - started) * 1000, 3),
                    request_hash=None, request_hashes=[a['request_hash'] for a in advices])
    failed = [a for a in advices if a['degraded']]
    if failed:
        return dict(failed[0], **counters)
    advice = dict(advices[0], **counters,
                  diagnostics=list(dict.fromkeys(d for a in advices for d in a['diagnostics'])),
                  cache_hit=all(a['cache_hit'] for a in advices),
                  scores={k: v for a in advices for k, v in a['scores'].items()},
                  facet_scores={j: {k: v for a in advices for k, v in a['facet_scores'].get(j, {}).items()}
                                for j in range(len(facets))})
    # OpenRouter, Google and OpenAI read `on` as `shadow` per answer from an unmeasured model; one such
    # package keeps the whole pool unapplied rather than reordering only part of it.
    unverified = [a for a in advices if a.get('calibration') == 'unverified_for_model']
    if unverified and {a['mode'] for a in advices} <= {'on', 'shadow'}:
        advice.update(mode='shadow', calibration='unverified_for_model')
    elif len({a['mode'] for a in advices}) != 1:
        advice = _clear(advice, 'configuration_changed')
    return advice


def advise_context(store, query, *, project, audience='internal', statuses=None,
                   limit=5, budget_chars=8000, transport=None):
    """Retrieve a bounded pool, judge permitted cards, then pack final source records."""
    if not isinstance(project, str) or not project.strip():
        raise ValueError('advisor_requires_explicit_project')
    if audience not in ('public', 'internal'):
        raise ValueError('advisor_private_audience_not_supported')
    params = dict(project=project, audience=audience, statuses=statuses)
    result = store.retrieve(query, **params, limit=limit, budget_chars=budget_chars)
    mode = client.inspect_config(store.state_dir)
    if not mode['valid'] or mode['mode'] == 'off' or 'context' not in mode.get('features', []):
        result['jev'] = dict(mode='off', degraded=not mode['valid'],
                             diagnostics=mode.get('diagnostics', []), scores={})
        return result
    try:
        sendable = advisor_gate(store)
    except ValueError:
        result['jev'] = _clear({'mode': mode['mode']}, 'remote_policy_invalid')
        return result
    records = store.candidates(query, **params, limit=MANUAL_POOL)
    before = _signature(records)
    strict_pool = store.candidates(query, **params, strict=True, limit=MANUAL_POOL)
    held = {}

    def withheld(record):
        # A note holding a secret anywhere is local-only data, whichever excerpt would be cut.
        if not sendable(record):
            return True
        if record['id'] not in held:
            held[record['id']] = _holds_secret(store, record)
        return held[record['id']]
    remote = [r for r in records if not withheld(r)]
    # A local-only note needs meaningful local evidence; common-word matches don't
    # gain unconditional admission merely because the provider cannot inspect them.
    local_only = [r for r in strict_pool if withheld(r)]
    try:
        cards = [dict(id=r['id'], title=str(r.get('title') or '')[:160], statement=json.dumps(dict(text=card_excerpt(r, query, project, MANUAL_EXCERPT, fill=True),
                      excerpt_truncated=len(r['text']) > MANUAL_EXCERPT, project=r.get('project'), status=r.get('status'), updated_at=r.get('updated_at')), ensure_ascii=False),
                      scope='project:' + project, domains=[r.get('kind', 'note')]) for r in remote]
        _safe(store, [query, cards])
    except (ValueError, OSError):
        result['jev'] = _clear({'mode': mode['mode']}, 'advisor_sensitive_or_invalid_input')
        return result
    # Semicolon-separated subrequests are independent facets, not fabricated topics.
    facets = [part.strip() for part in query.split(';') if part.strip()]
    facets = facets if 1 <= len(facets) <= 3 else [query]
    if not _fresh(store, records):
        result['jev'] = _clear({'mode': mode['mode']}, 'source_or_dependency_changed')
        return result
    advice = _packaged(store, query, cards, project, before, facets, mode, transport,
                       source_guard=_source_guard(store, records, project, remote))
    current = store.candidates(query, **params, limit=MANUAL_POOL)
    if before != _signature(current) or not _fresh(store, records):
        result = store.retrieve(query, **params, limit=limit, budget_chars=budget_chars)
        advice = _clear(advice, 'source_or_index_changed')
    elif client.inspect_config(store.state_dir) != mode:
        advice = _clear(advice, 'configuration_changed')
    elif advice['mode'] == 'on' and not advice['degraded']:
        groups = []
        for scores in advice.get('facet_scores', {}).values():
            # Score is an expected ordinal rubric level, NOT probability of correctness.
            groups.append(sorted([r for r in remote if scores.get(r['id'], 0) >= 1.0],
                                 key=lambda r: (-scores.get(r['id'], 0), r['id'])))
        ranked = _interleave([_interleave(groups), local_only])
        # The question goes along, as in retrieve: without it a long note is clipped to its opening.
        result = pack_context(ranked, limit, budget_chars, result.get('stale_count', 0),
                              query=query, project=project)
    result['jev'] = advice
    return result


AUTO_MIN_CHARS = 12  # a one or two word prompt carries no reliable topic
AUTO_PROMPT = 2000
AUTO_EXCERPT = 600
AUTO_POOL = 8
AUTO_SCAN = 64  # loose candidates looked at per order before AUTO_POOL cards are chosen (#533)
AUTO_LIMIT = 5
# timeout_cap is the whole budget the hook can give: local work before the call, the provider's
# wait and the re-checks after it. AUTO_RESERVE is held back for the work after the answer; a
# call that could wait less than AUTO_MIN_WAIT is not made.
AUTO_RESERVE = 0.25
AUTO_MIN_WAIT = 0.15
# Live synthetic calibration: greetings scored <= 0.16 on the gate and real topics >= 0.39;
# past the gate, off-topic notes stayed <= 0.31 and on-topic ones >= 0.76. A strict local match
# already has lexical evidence, so it is kept unless clearly off topic. A loose match enters
# only when Jev is confident. Shadow mode is how a vault checks these on its own notes.
# The values live in client.THRESHOLDS, keyed by (provider, checkpoint).


def limits(mode, advice=None):
    """Thresholds for the configured provider and checkpoint (Jev's unless provider is laya).

    OpenRouter's and OpenAI's rows are chosen by the model that answered (`advice`), not the
    configured name.
    """
    if mode.get('provider') in ('openrouter', 'openai'):
        return client.thresholds(mode['provider'], (advice or {}).get('reported_model'))
    return client.thresholds(mode.get('provider'), mode.get('model'))


def _unclipped(context):
    """The strict records as retrieved, before packing clipped them to the budget.

    The advisor's pool is packed again below; packing a clip a second time would lose the text
    the first pass cut, so a source keeps its whole excerpt until the final pack.
    """
    records = context.get('records') or []
    sources = getattr(context, 'sources', ())
    if len(sources) == len(records) and all(s['id'] == r['id'] for s, r in zip(sources, records)):
        return list(sources)
    return records


def _card_heading(head, limit, overlap):
    """Keep the maintainer's bounded, query-matching heading window."""
    if len(head) <= limit:
        return head
    windows = [head[:limit]]
    for match in re.finditer(r'\S+', head):
        if overlap(match.group()):
            start = max(0, match.end() - limit)
            windows.append(head[start:start + limit])
    return max(windows, key=overlap)


def card_excerpt(record, query='', project=None, limit=None, fill=False):
    """Best-matching heading-aware passage excerpt for a Jev candidate card (#507).

    If the candidate already carries a strict passage excerpt (text_truncated=True)
    or is shorter than limit, its opening slice is already authoritative.
    For longer loose/ambient notes, locate the Markdown block with highest lexical
    overlap with query terms, preserving the section heading path for Jev.
    """
    limit = AUTO_EXCERPT if limit is None else limit
    text = record.get('text', '')
    if not text or len(text) <= limit or record.get('text_truncated'):
        return text[:limit]

    if not query or not isinstance(query, str):
        return text[:limit]

    try:
        from beyin_v3 import _tokens, STOPWORDS, _strict_terms, _query_roots
        from beyin_v3_passage import split_blocks
        ignored = STOPWORDS | _tokens(project or '')
        terms = _strict_terms(_tokens(query) - ignored)
        if not terms:
            return text[:limit]

        # Admission already selected this candidate. Use the shared conservative
        # query-root rules only to locate its matching excerpt, never to admit notes.
        vocabulary = _tokens(text)
        roots = _query_roots(terms, lambda token: int(token in vocabulary), ignored)

        def overlap(value):
            tokens = _tokens(value)
            return sum(term in tokens or roots.get(term) in tokens for term in terms)

        blocks = split_blocks(text, target=limit // 2, overlap=limit // 6)
        if not blocks:
            return text[:limit]

        best_score = (0, 0, 0)
        best_block = None
        for head, start, end in blocks:
            # Score only the bounded window that will actually reach the advisor.
            # Reserve up to a third for headings; long paragraphs are split above.
            head_limit = limit // 3 - 2
            head = _card_heading(head, head_limit, overlap)
            lead = head + '\n\n' if head else ''
            passage = (lead + text[start:end])[:limit]
            score = (overlap(passage), 0, 0)
            if fill:
                # The explicit manual path keeps its full budget, so continue past the block. Rank by
                # what the whole window holds: the words may be spread over neighbouring sections. An
                # earlier window that only just reaches the matching section ties with that section,
                # so the block's own words decide next, then a heading that names the question.
                own = score[0]
                passage = (lead + text[start:])[:limit]
                score = (overlap(passage), own, overlap(head))
            if score > best_score:
                best_score = score
                best_block = passage

        if best_block is not None:
            return best_block
    except Exception:
        pass

    return text[:limit]


class _OutOfTime(Exception):
    """auto_context's deadline passed between two steps of its local work."""


def _within(seconds, function, *args, **kwargs):
    """function's result, or None when it does not finish within seconds.

    It runs on a daemon thread, as the client bounds a provider call: a late result is
    dropped, nothing waits for it, and it ends with the hook process.
    """
    if seconds <= 0:
        return None
    output = queue.Queue(maxsize=1)

    def call():
        try:
            output.put((True, function(*args, **kwargs)))
        except Exception as exc:
            output.put((False, exc))
    threading.Thread(target=call, daemon=True).start()
    try:
        success, value = output.get(timeout=seconds)
    except queue.Empty:
        return None
    if not success:
        raise value
    return value


def auto_context(store, harness, query, context, *, budget_chars, timeout_cap=2.0, transport=None, project=None):
    """Per-turn hook path: strict local matches plus a loose lexical pool, judged in one call.

    Multiword strict queries require two shared words (one-word queries require one), so
    a paraphrased question can still find nothing. The
    loose pool passes the same visibility, trust, freshness and supersession gates; only the
    word-overlap bar is lower, and a loose record needs the rescue threshold. Any failure
    or doubt returns the strict result untouched.

    timeout_cap bounds the call, local work included: the hook passes what is left of its own
    budget, so out of time means the strict result, never a later hook. The checks after the
    answer read only the records involved and fit in AUTO_RESERVE; only a source that changes
    during the call makes the strict pass run again.
    """
    deadline = time.monotonic() + timeout_cap

    def left():
        return deadline - time.monotonic()

    mode = client.inspect_config(store.state_dir)
    if (not mode['valid'] or mode['mode'] == 'off' or 'auto_context' not in mode['features']
            or not isinstance(query, str) or len(query.strip()) < AUTO_MIN_CHARS):
        return context
    try:
        allowed = advisor_gate(store)
    except ValueError:
        client.log_event(store.state_dir, dict(event='auto_context', mode=mode['mode'], outcome='skipped_remote_policy'))
        return context
    # Projection-level privacy still applies when packing chose an extension
    # and the unclipped source excerpt is a separate object.
    if any(r.get('visibility') == 'private' for r in context.get('records') or []):
        return context
    strict = _unclipped(context)
    if any(r.get('visibility') == 'private' for r in strict):
        return context
    # The gates read only the records involved, not the whole index (one decode, no file reads
    # beyond these sources); a full pass per turn grew with the vault past the hook's limit.
    indexed = store._records()
    eligible = _eligible(store, project, ids={r['id'] for r in strict}, records=indexed)
    valid_strict = [eligible[r['id']] for r in strict if r['id'] in eligible]
    if _signature(strict) != _signature(valid_strict):
        if left() < AUTO_RESERVE + AUTO_MIN_WAIT:
            return context
        context = store.context_for(harness, query, project=project, strict=True, budget_chars=budget_chars)
        strict = _unclipped(context)
    known = {r['id'] for r in strict}
    try:
        from beyin_v3_passage import settings as passage_settings, _matches_keep, _path_key, loose_ranking
        config = passage_settings(store.state_dir)
        exclude_prefixes = tuple(_path_key(p) for p in config.get('exclude', ()))
        keep_prefixes = config.get('strict_keep', ())
    except ImportError:
        exclude_prefixes = ()
        keep_prefixes = ()
        _path_key = lambda s: str(s).lower()
        loose_ranking = lambda *args, **kwargs: []

    def sendable(record):
        return str(record.get('text', '')).strip() and allowed(record)

    def loose_admissible(record):
        source = str(record.get('source', ''))
        return (record['id'] not in known and sendable(record) and not source.startswith(store.STRICT_EXCLUDE)
                and not (exclude_prefixes and _path_key(source).startswith(exclude_prefixes)))

    from beyin_v3_evidence import loose_passages, loose_delivery, card_excerpt as passage_card
    wider = dict(getattr(context, 'wider', {}))
    extensions = dict(getattr(context, 'extensions', {}))
    evidence = dict(getattr(context, 'evidence', {}))
    whole = {r.get('id'): r for r in indexed}
    # Strict records have verified lexical matches and take precedence in the advisor pool.
    strict_remote = [r for r in strict if sendable(r)]

    def due():
        if left() < AUTO_RESERVE + AUTO_MIN_WAIT:
            raise _OutOfTime

    def select():
        """The loose pool, the secret gate and the cards: local work that grows with note length.

        It runs under the deadline and stops at the next step once the deadline has passed, so
        an abandoned run ends after the step it is in rather than finishing the whole pool.
        """
        # Filter before the cutoff (#533): session logs, strict matches and local-only notes used to
        # take places in the first 2 * AUTO_POOL hits and were dropped only afterwards, leaving the
        # remote slots empty. The store ranks every match anyway; a longer slice costs nothing.
        found = store.candidates(query, project=project, limit=AUTO_SCAN)
        due()
        by_words = [r for r in found if loose_admissible(r)]
        # A second, passage-level order puts a long note whose one section answers the prompt next
        # to the short notes whole-note BM25 prefers. The orders alternate, so the first word match
        # keeps its slot; the same gates apply to both, and the cards sent stay AUTO_POOL.
        ranked_ids = loose_ranking(store, query, project, AUTO_SCAN)
        passage_pool = _eligible(store, project, ids=set(ranked_ids), records=indexed) if ranked_ids else {}
        by_passage = [passage_pool[i] for i in ranked_ids
                      if i in passage_pool and loose_admissible(passage_pool[i])]
        loose_remote = _interleave([by_words, by_passage])

        # The secret gate reads each record whole, before a card window can hide part of a secret.
        # A strict record may be a passage of its note, so the indexed note is read as well, once;
        # the record itself only when its text differs. Only records about to take a slot are
        # scanned; a withheld one stays local.
        notes, withheld = {}, []

        def holds_secret(record):
            note = whole.get(record['id'])
            if note is None:
                return _holds_secret(store, record)
            if record['id'] not in notes:
                notes[record['id']] = _holds_secret(store, note)
            return notes[record['id']] or (_scan_text(record) != _scan_text(note) and _holds_secret(store, record))

        def clean(records, slots):
            chosen = []
            for record in records:
                if len(chosen) >= slots:
                    break
                due()
                if holds_secret(record):
                    withheld.append(record['id'])
                else:
                    chosen.append(record)
            return chosen

        # Fill up to AUTO_POOL with remote-allowed candidates: strict first, then loose.
        evaluated_strict = clean(strict_remote, AUTO_POOL)
        evaluated_loose = clean(loose_remote, max(0, AUTO_POOL - len(evaluated_strict)))
        selected_loose = []
        for record in evaluated_loose:
            due()
            narrow, broad, ref = loose_passages(record, query, project)
            selected_loose.append(narrow)
            evidence[record['id']] = ref
            if broad is not None:
                wider[record['id']] = broad

        remote_pool = evaluated_strict + selected_loose
        records = list(remote_pool)
        # Overflow or local-only strict records remain eligible locally without consuming remote slots.
        records += [r for r in strict if r not in remote_pool]
        keys = {'k' + str(i): r for i, r in enumerate(remote_pool) if str(r.get('text', '')).strip()}
        if not keys:
            return records, keys, None, withheld

        def excerpt(record):
            # Selected ranges give each passage its share of the card. A strict record
            # without them (the note-level fallback while the passage index builds) keeps
            # the heading-aware best block of #507: one card implementation per case.
            due()
            ref = evidence.get(record['id'])
            if ref is None:
                return card_excerpt(record, query, project)
            return passage_card(query, record, wider.get(record['id']), ref, AUTO_EXCERPT, project=project)

        cards = [dict(id=k, title=str(r.get('title') or '')[:160], excerpt=excerpt(r),
                      project=str(r.get('project') or ''), status=str(r.get('status') or ''),
                      updated_at=str(r.get('updated_at') or '')) for k, r in keys.items()]
        try:
            _safe(store, [query, cards])
        except (ValueError, OSError):
            cards = None
        return records, keys, cards, withheld

    # On a large vault or with long notes this alone can outlast the budget, so it gets only what
    # is left and is abandoned past that: out of time means the strict result and no call.
    try:
        selected = _within(left() - AUTO_RESERVE - AUTO_MIN_WAIT, select)
    except _OutOfTime:
        return context
    if selected is None or left() < AUTO_RESERVE + AUTO_MIN_WAIT:
        return context
    records, keys, cards, withheld = selected
    if not keys:
        if withheld:
            client.log_event(store.state_dir, dict(event='auto_context', mode=mode['mode'], strict=0, loose=0,
                                                   outcome='skipped_sensitive'))
        return context
    before = _signature(records)
    sent_strict = sum(1 for r in keys.values() if r['id'] in known)
    sent_loose = sum(1 for r in keys.values() if r['id'] not in known)
    outcome = dict(event='auto_context', mode=mode['mode'], strict=sent_strict, loose=sent_loose)
    if cards is None:
        client.log_event(store.state_dir, dict(outcome, outcome='skipped_sensitive'))
        return context
    if not _fresh(store, records):
        if left() < AUTO_RESERVE:
            return context
        return store.context_for(harness, query, project=project, strict=True, budget_chars=budget_chars)
    # The provider waits only for what local work left, less the reserve for the checks below.
    wait = min(timeout_cap, left() - AUTO_RESERVE)
    if wait < AUTO_MIN_WAIT:
        return context
    advice = client.evaluate(store.state_dir, query[:AUTO_PROMPT], cards, scope='project:' + project if project else 'auto', purpose='auto_context',
                             source_versions={k: _signature([r])[r['id']] for k, r in keys.items()},
                             transport=transport, timeout_cap=wait, checked_policy=mode,
                             source_guard=_source_guard(store, records, project, list(keys.values())))
    # Reapply index-only permissions/scope/supersession too, even on transport failure.
    current = _eligible(store, project, ids={r['id'] for r in records})
    surviving = [current[r['id']] for r in records if r['id'] in current]
    if before != _signature(surviving) or not _fresh(store, records):
        if left() <= 0:
            return context
        return store.context_for(harness, query, project=project, strict=True, budget_chars=budget_chars)
    if client.inspect_config(store.state_dir) != mode:
        return context
    scores = advice['scores']
    if advice['degraded'] or advice['mode'] == 'off' or not scores:
        return context
    bar = limits(mode, advice)
    if not bar['verified']:
        # Use the historical baseline only to simulate changes in the log.
        bar = dict(client.thresholds('typesafe', '*'), **bar)
    passed = scores['topical'] >= bar['gate']
    by_record = {r['id']: scores[k] for k, r in keys.items()}
    unscored_strict = known - {r['id'] for r in keys.values()}
    protected_strict = unscored_strict | {
        r['id'] for r in strict if keep_prefixes and _matches_keep(_path_key(r['source']), keep_prefixes)
    }
    keep = [r for r in records if r['id'] in protected_strict or
            (passed and by_record.get(r['id'], 0.0)
             >= (bar['keep'] if r['id'] in known else bar['rescue']))]
    dropped = len([r for r in strict if r not in keep])
    rescued = len([r for r in keep if r['id'] not in known])
    client.log_event(store.state_dir, dict(outcome, outcome='scored' if bar['verified'] else 'scored_unverified',
                                           gate_passed=passed, dropped=dropped, rescued=rescued))
    audit_cfg = load_audit_config(store.state_dir)
    if audit_cfg.get('enabled'):
        kept_ids = {r['id'] for r in keep}
        notes_detail = []
        for k, r in keys.items():
            record_id = r['id']
            is_strict = record_id in known
            score = by_record.get(record_id, 0.0)
            threshold = bar['keep'] if is_strict else bar['rescue']
            kept = record_id in kept_ids
            notes_detail.append({
                'key': k,
                'source_id': record_id,
                'strict': is_strict,
                'score': score if audit_cfg.get('include_scores') else None,
                'threshold': threshold if audit_cfg.get('include_scores') else None,
                'kept': kept,
                'outcome': 'rescued' if (not is_strict and kept) else ('kept' if kept else 'dropped'),
            })
        topical_score = scores.get('topical')
        audit_entry = {
            'at': time.time(),
            'query_hash': hashlib.sha256(query.encode('utf-8')).hexdigest()[:16],
            'mode': mode['mode'],
            'gate_passed': passed,
            'topical_score': topical_score if audit_cfg.get('include_topical') else None,
            'gate_threshold': bar['gate'],
            'keep_threshold': bar['keep'],
            'rescue_threshold': bar['rescue'],
            'verified': bar['verified'],
            'notes': notes_detail,
            'summary': {
                'strict_sent': sent_strict,
                'loose_sent': sent_loose,
                'kept': len(keep),
                'dropped': dropped,
                'rescued': rescued,
            },
        }
        _write_audit_log(store.state_dir, audit_entry)
    if not bar['verified'] or advice['mode'] != 'on' or not (dropped or rescued):
        return context
    if not _fresh(store, records) or client.inspect_config(store.state_dir) != mode:
        return context
    # Cards keep query-selected evidence. Delivery reserves the source's opening
    # and adds the primary match only from genuinely spare envelope room.
    for i, record in enumerate(keep):
        ident = record['id']
        if ident in known:
            continue
        narrow, broad, ref = loose_delivery(current[ident], evidence[ident], query)
        keep[i] = narrow
        evidence[ident] = ref
        wider.pop(ident, None)
        if broad is not None:
            wider[ident] = broad
    # Keep every unscored strict record (policy local-only, secret-withheld or pool overflow)
    # interleaved in its original strict order instead of sorting it at score 0 in ranked_remote.
    ranked_remote = sorted([r for r in keep if r['id'] in by_record],
                           key=lambda r: (-by_record[r['id']], r['id']))
    ranked_local = [r for r in keep if r['id'] not in by_record and r['id'] in known]
    packed = pack_widened(_interleave([ranked_remote, ranked_local]), wider, AUTO_LIMIT, budget_chars,
                          extensions=extensions)
    selected_ids = {r['id'] for r in packed['records']}
    # Report delivered membership changes, not pre-budget model intentions.
    result = PackedContext(context, **packed)
    result.sources, result.wider = packed.sources, packed.wider  # the final envelope repacks from these
    result.extensions = packed.extensions
    result.seconds = getattr(context, 'seconds', {})
    result.evidence = {ident: evidence[ident] for ident in selected_ids if ident in evidence}
    result['jev'] = dict(dropped=len(known - selected_ids), added=len(selected_ids - known))
    return result


def _eligible(store, project, ids=None, records=None):
    """Records that pass the runtime gates: scope, visibility, trust, freshness, supersession, status.

    With `ids`, only those records are checked: one index decode and a read of their sources,
    instead of every source in the vault. Supersession is still resolved over the whole index.
    A workspace homepage is resolved by the store against the whole index too, reading only the
    page and its dependency sources, so a homepage costs no full pass either. `records` reuses
    an index already decoded in the same step.
    """
    if ids is not None:
        everything = store._records() if records is None else records
        wanted = [r for r in everything if r.get('id') in ids]
        passed, _stale = store._eligible('internal', project, records=wanted)
        superseded = store._superseded_ids(everything)
        return {r['id']: r for r in passed if r['id'] not in superseded
                and _status_allowed(r, None) and not r.get('text_truncated')}
    # Existing runtime gates enforce scope, visibility, trust, freshness and supersession.
    eligible = store._retrieve('', project=project, audience='internal',
                               limit=100000, budget_chars=10000000, snapshot=True)['records']
    return {r['id']: r for r in eligible if not r.get('text_truncated')}


def _index_rows(store, records):
    with store._connect() as db:
        rows = [db.execute('SELECT payload FROM records WHERE id=?', (r['id'],)).fetchone() for r in records]
    return [json.loads(row[0]) if row else {} for row in rows]


def _source_guard(store, records, project, sent=None):
    """Rechecked right before dispatch: the sources and their index rows are unchanged, and every
    record that is sent (`sent`, or all of them) may still leave. The row counts on its own because
    update_task can set remote_allowed there without touching the file."""
    sent = records if sent is None else sent

    def allowed(rows=sent):
        try:
            gate = advisor_gate(store)
        except ValueError:
            return False
        return all(gate(r) for r in rows)
    if not any('homepage_dependencies' in r or 'homepage_scope_sha256' in r for r in records):
        ids = {r['id'] for r in sent}

        def indexed():
            # A sync can rewrite a row under the same revision, so its permission is read as well.
            rows = _index_rows(store, records)
            return (all(row.get('id') == r['id'] and row.get('revision') == r.get('revision') for r, row in zip(records, rows))
                    and allowed([row for row in rows if row['id'] in ids]))
        return lambda: indexed() and _fresh(store, records)
    versions = _signature(records)

    def ready():
        if not allowed():
            return False
        current = _eligible(store, project, ids={r['id'] for r in records})
        return (all(r['id'] in current for r in records) and
                versions == _signature([current[r['id']] for r in records]) and
                _fresh(store, records))

    return ready


def _verified_evidence(store, evidence, project, by_id=None):
    by_id = _eligible(store, project) if by_id is None else by_id
    refs = []
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {'record_id', 'source_sha256', 'quote'}:
            raise ValueError('invalid_evidence_fields')
        record = by_id.get(item['record_id'])
        quote = item['quote']
        if (record is None or item['source_sha256'] != record['source_sha256']
                or not isinstance(quote, str) or not quote.strip() or quote not in record['text']):
            raise ValueError('evidence_not_current_or_exact')
        # The exact match is the one above. read_text turns CRLF into LF, so the quote gets the same line
        # ends here: the index keeps CRLF, and a record stored with `ingest` can hold LF for a CRLF file.
        raw = (store.vault_root / store._source(record['source'])).read_text(encoding='utf-8')
        if quote.replace('\r\n', '\n').replace('\r', '\n') not in raw:
            raise ValueError('evidence_not_in_source')
        refs.append(record)
    if not _fresh(store, refs):
        raise ValueError('evidence_changed')
    return refs


def review_candidate(store, proposal, *, project, transport=None):
    """Judge exact source evidence, without ingesting or approving a proposal."""
    if not isinstance(proposal, dict) or set(proposal) != {'status', 'project', 'claim', 'evidence'}:
        raise ValueError('invalid_proposal_fields')
    proposal = json.loads(json.dumps(proposal, ensure_ascii=False))
    if len(json.dumps(proposal, ensure_ascii=False)) > 24000:
        raise ValueError('proposal_too_large')
    if (proposal['status'] != 'proposed' or not isinstance(project, str) or not project.strip()
            or proposal['project'] != project or not isinstance(proposal['claim'], str)
            or not proposal['claim'].strip()):
        raise ValueError('proposal_scope_or_status_invalid')
    evidence = proposal['evidence']
    if not isinstance(evidence, list) or not 1 <= len(evidence) <= 8:
        raise ValueError('proposal_requires_evidence')

    refs = _verified_evidence(store, evidence, project)
    mode = client.inspect_config(store.state_dir)
    enabled = mode['valid'] and mode['mode'] != 'off' and 'review' in mode.get('features', [])
    if enabled:
        try:
            allowed = advisor_gate(store)
        except ValueError:
            return dict(status='advisory_only', approved=False, memory_written=False,
                        jev=_clear({'mode': mode['mode']}, 'remote_policy_invalid'))
    if enabled and not all(allowed(r) for r in refs):
        return dict(status='advisory_only', approved=False, memory_written=False,
                    jev=_clear({'mode': mode['mode']}, 'source_local_only'))
    if enabled:
        _safe(store, proposal)
    versions = _signature(refs)
    contexts = []
    if enabled:
        try:
            contexts = _context(refs, context_limit(mode))
            _safe(store, contexts)
        except (ValueError, OSError):
            return dict(status='advisory_only', approved=False, memory_written=False,
                        jev=_clear({'mode': mode['mode']}, 'source_context_unavailable'))
    card = dict(id='proposal', title='Unapproved proposal', scope='project:' + project, domains=[],
                statement=json.dumps({'stored_claim': proposal['claim'],
                                      'evidence_quotes': [e['quote'] for e in evidence], 'source_context': contexts}, ensure_ascii=False))
    result = client.evaluate(store.state_dir, proposal['claim'], [card], scope='project:' + project,
                             source_versions=versions, purpose='evidence_review',
                             facets=['Do the exact quotes support the entire claim in its original scope?'],
                             transport=transport, source_guard=_source_guard(store, refs, project), checked_policy=mode)
    try:
        now = _verified_evidence(store, evidence, project)
        if versions != _signature(now):
            raise ValueError('evidence_changed')
        if client.inspect_config(store.state_dir) != mode:
            raise ValueError('configuration_changed')
    except (ValueError, OSError):
        result = _clear(result, 'source_or_configuration_changed')
    return dict(status='advisory_only', approved=False, memory_written=False, jev=result)


BATCH = 8            # claims per request; hard items weaken late in a longer list
CONTEXT_LIMIT = 4000  # Jev; a provider with a smaller window reports context_limit
VERDICTS = dict(supports='supported', contradicts='contradicted', says_nothing='insufficient')


def source_context(record):
    """Complete indexed text plus canonical scope/lifecycle metadata, never a summary."""
    value = dict(text=record['text'], metadata={k: record[k] for k in
                 ('project', 'status', 'kind', 'updated_at') if k in record})
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class SourceContextIncomplete(ValueError):
    """Sizes and record ids only, never text: says which source to split or shorten."""

    def __init__(self, detail):
        super().__init__('source_context_incomplete')
        self.detail = detail


def context_size_detail(refs, limit):
    """`oversized_records` lists sources that exceed the limit alone; empty means only the sum does."""
    windows = []
    seen_windows = set()
    oversized = {}
    for record in refs:
        text = source_context(record)
        if text not in seen_windows:
            seen_windows.add(text)
            windows.append(text)
        ident = record['id']
        if ident not in oversized and len(text) > limit:
            oversized[ident] = len(text)
    return dict(context_chars=sum(len(text) for text in windows), context_limit=limit,
                oversized_records=list(oversized), oversized_record_chars=oversized)


def _context(refs, limit):
    """A cancelled status or far-away correction must not disappear around a quote."""
    windows = list(dict.fromkeys(source_context(r) for r in refs))
    if sum(len(text) for text in windows) > limit:
        raise SourceContextIncomplete(context_size_detail(refs, limit))
    return windows


def context_limit(mode):
    return mode.get('context_limit') or CONTEXT_LIMIT


def _calibration(result, mode, advices=()):
    """Mark decisions made with thresholds nobody measured for this provider.

    OpenRouter and OpenAI are measured per answering model and Google per configured model;
    client.evaluate already read an unmeasured model's `on` as `shadow`, so the mark only
    explains why nothing was applied.
    """
    if not mode.get('valid') or mode.get('mode') == 'off':
        return result
    if mode.get('provider') in ('openrouter', 'google', 'openai'):
        if any(a.get('calibration') == 'unverified_for_model' for a in advices):
            result['calibration'] = 'unverified_for_model'
    elif not limits(mode)['verified']:
        result['calibration'] = 'unverified_for_provider'
    return result


def verify_answer(store, claims, *, project, transport=None):
    """Advisory claim checks; exact local evidence gates precede remote scoring."""
    if not isinstance(project, str) or not project.strip():
        raise ValueError('advisor_requires_explicit_project')
    if not isinstance(claims, list) or not 1 <= len(claims) <= 20:
        raise ValueError('claims_limit_1_20')
    raw = json.dumps(claims, ensure_ascii=False)
    if len(raw) > 32000:
        raise ValueError('claims_too_large')
    claims = json.loads(raw)
    mode = client.inspect_config(store.state_dir)
    enabled = mode['valid'] and mode['mode'] != 'off' and 'answer' in mode.get('features', [])
    if enabled:
        _safe(store, claims)
        try:
            allowed = advisor_gate(store)
        except ValueError:
            allowed = None
    # Validate the whole request before any network call.
    for claim in claims:
        if (not isinstance(claim, dict) or set(claim) != {'text', 'citations'}
                or not isinstance(claim['text'], str) or not claim['text'].strip()
                or not isinstance(claim['citations'], list) or len(claim['citations']) > 8):
            raise ValueError('invalid_claim')
        for cite in claim['citations']:
            if (not isinstance(cite, dict) or set(cite) != {'record_id', 'source_sha256', 'quote'}
                    or any(not isinstance(v, str) or not v.strip() for v in cite.values())):
                raise ValueError('invalid_citation')
    results, items, snapshots, references, advices = [], {}, {}, {}, {}
    by_id = _eligible(store, project)  # one full-index pass per phase, not per claim
    for index, claim in enumerate(claims):
        item = dict(index=index, verdict='insufficient', mechanical_verified=False, diagnostics=[])
        results.append(item)
        if not claim['citations']:
            item['diagnostics'] = ['citation_missing']
            continue
        try:
            refs = _verified_evidence(store, claim['citations'], project, by_id)
        except (ValueError, OSError):
            item['diagnostics'] = ['citation_not_current_or_exact']
            continue
        item['mechanical_verified'] = True
        if not enabled:
            item.update(verdict='uncertain', diagnostics=['semantic_off'])
            continue
        if allowed is None:
            item.update(verdict='uncertain', diagnostics=['remote_policy_invalid'])
            continue
        if not all(allowed(r) for r in refs):
            item.update(verdict='uncertain', diagnostics=['source_local_only'])
            continue
        try:
            context = _context(refs, context_limit(mode))
        except ValueError as exc:
            item.update(verdict='uncertain', diagnostics=['source_context_incomplete'],
                        **getattr(exc, 'detail', {}))
            continue
        try:
            _safe(store, context)
        except ValueError:
            # The surrounding text goes to the provider too, so it passes the same gate.
            item.update(verdict='degraded', diagnostics=['context_sensitive'])
            continue
        snapshots[index] = _signature(refs)
        references[index] = refs
        items[index] = dict(id='k' + str(index), claim=claim['text'],
                            quotes=[c['quote'] for c in claim['citations']], context=context)
    if items:
        def ask(indexes):
            advice = client.evaluate(store.state_dir, '', [items[i] for i in indexes], scope='project:' + project,
                                     source_versions={str(i): snapshots[i] for i in indexes},
                                     purpose='answer_check', transport=transport, checked_policy=mode,
                                     source_guard=_source_guard(store, [r for i in indexes for r in references[i]], project))
            if 'budget_exceeded' in advice.get('diagnostics', []) and len(indexes) > 1:
                # The budget is checked before any network call; halve and retry.
                half = len(indexes) // 2
                return {**ask(indexes[:half]), **ask(indexes[half:])}
            return {i: advice for i in indexes}
        order = list(items)
        # A local single-worker server (laya) would only queue parallel batches.
        with ThreadPoolExecutor(max_workers=1 if mode.get('provider') == 'laya' else 4) as pool:
            for part in pool.map(ask, [order[i:i + BATCH] for i in range(0, len(order), BATCH)]):
                advices.update(part)
        try:
            by_id = _eligible(store, project)
        except (ValueError, OSError):
            by_id = {}
        for index, versions in snapshots.items():
            item, advice = results[index], advices[index]
            try:
                refs = _verified_evidence(store, claims[index]['citations'], project, by_id)
                if versions != _signature(refs):
                    raise ValueError('evidence_changed')
                if client.inspect_config(store.state_dir) != mode:
                    raise ValueError('configuration_changed')
            except (ValueError, OSError):
                item.update(verdict='degraded', mechanical_verified=False, diagnostics=['source_or_configuration_changed'])
                continue
            if advice.get('degraded'):
                item.update(verdict='degraded', diagnostics=advice.get('diagnostics', []))
            elif advice.get('mode') != 'on':
                item.update(verdict='uncertain', diagnostics=['semantic_' + advice.get('mode', 'unavailable')])
            else:
                relation = advice['relations']['k' + str(index)]
                item.update(relation=relation['choice'], confidence=relation['confidence'])
                if relation['confidence'] >= limits(mode, advice)['confidence']:
                    item['verdict'] = VERDICTS[relation['choice']]
                else:
                    item.update(verdict='uncertain', diagnostics=['low_confidence'])
    return _calibration(dict(status='advisory_only', claims=results, approved=False,
                             memory_written=False, rewrites=False), mode, advices.values())
