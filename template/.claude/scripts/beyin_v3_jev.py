"""Explicit optional advisor; local retrieval and source authority remain in V3."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import cache
import hashlib
from itertools import chain
import json
import os
from pathlib import Path, PurePosixPath
import queue
import re
import stat
import sys
import threading
import time

from beyin_v3_jev_client import names_file, write_file
import beyin_v3_jev_client as client
from beyin_v3_secrets import RULES_SHA256, _custom_literals, redact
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
        for name, default in AUTO_AUDIT_DEFAULTS.items():
            if type(result[name]) is not bool:
                result[name] = default
        return result
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return dict(AUTO_AUDIT_DEFAULTS)


def save_audit_config(state_dir, config):
    path = _audit_config_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_file(path, json.dumps(config, ensure_ascii=False).encode('utf-8'), mode=0o600)


def _write_audit_log(state_dir, entry):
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
        # Card statements and evidence can contain JSON inside JSON.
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
    # JSON escaping can hide line-leading keys. Reject matches without recording them.
    text = json.dumps(value, ensure_ascii=False) + '\n' + '\n'.join(_strings(value))
    _, count = redact(text, store.state_dir)
    from beyin_v3_secrets import recovery_phrase_paths  # a phrase split over values, one word each
    if count or recovery_phrase_paths(value):
        raise ValueError('advisor_sensitive_input')


def _holds_secret(store, record):
    """A window can hide a secret's prefix. Scan the entire note and fail closed."""
    try:
        return bool(redact(_scan_text(record), store.state_dir)[1])
    except (ValueError, OSError, TypeError):
        return True


CLEAN_FILE = 'jev-clean-notes.txt'
CLEAN_LIMIT = 4096


class _NoteScan:
    """_holds_secret for whole notes: one that was found clean is read again only after something changed.

    The file holds a digest per clean note: of its text, the rules, the Python that ran them and the user's
    own literals. A note with a secret is never listed. A digest that is missing or damaged matches nothing,
    and the note is scanned. Written after each scan: the time of a prompt can end before the last one.
    """

    def __init__(self, store):
        self.store, self.path = store, Path(store.state_dir) / CLEAN_FILE
        try:
            with open(self.path, 'rb') as stream:
                self.clean = dict.fromkeys(stream.read(CLEAN_LIMIT * 65).decode('ascii').split())
        except (OSError, ValueError):
            self.clean = {}

    def holds_secret(self, note):
        try:
            rules = [RULES_SHA256, sys.version, _custom_literals(self.store.state_dir)]
            digest = hashlib.sha256(json.dumps([rules, _scan_text(note)]).encode('ascii')).hexdigest()
        except (ValueError, OSError, TypeError):
            return True
        if digest in self.clean:
            return False
        if _holds_secret(self.store, note):
            return True
        self.clean = dict.fromkeys([digest, *self.clean][:CLEAN_LIMIT])
        with suppress(OSError):
            write_file(self.path, '\n'.join(self.clean).encode('ascii'), mode=0o600, durable=False, waits=())
        return False


def _scan_text(record):
    parts = [record.get('text')] + [record.get(k) for k in ('title', 'project', 'status', 'kind', 'updated_at')]
    return '\n'.join(str(p) for p in parts if p is not None)


def _fresh(store, records):
    try:
        for record in records:
            sources = [(record['source'], record['source_sha256'])]
            sources += [(d['source'], d['sha256']) for d in record.get('homepage_dependencies', [])]
            for source, digest in sources:
                path = store.vault_root / store._source(source)
                if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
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
    """Vault-root paths whose records never reach a remote advisor; None only when the file is absent. One
    bad entry invalidates the whole policy: no remote request at all."""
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
    """The same local-only rule applies when copying text into another note."""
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
        # Check directory aliases too. Unresolved paths stay local under a remote policy.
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


def _from_any(record, rule):
    sources = [r.get('source', '') for r in (record, *record.get('homepage_dependencies', []))]
    return any(rule(source) for source in sources)


def remote_gate(store):
    """The one remote-send decision: remote_allowed() narrowed by the vault's remote policy.

    Every advisor path builds this, through advisor_gate(), once per call and filters with it right before
    cards are made, so a record from any index or cache meets the same decision. It only narrows.
    Raises ValueError for an unusable policy; callers then make no remote request.
    """
    local_only = policy_local_only(store.vault_root)
    if local_only is None:
        return remote_allowed
    return lambda record: remote_allowed(record) and not _from_any(record, local_only)


def advisor_gate(store):
    """Only Ruya may include session logs, so Jev narrows the shared gate here."""
    allowed = remote_gate(store)
    session_log = _path_rule(store.vault_root, [folder.rstrip('/') for folder in MemoryStore.STRICT_EXCLUDE], unresolved=False)
    return lambda record: allowed(record) and not _from_any(record, session_log)


def remote_policy_status(vault_root):
    """List ineffective entries for doctor without reading any notes."""
    try:
        policy = read_remote_policy(vault_root)
    except ValueError as exc:
        return dict(status='error', error=str(exc), remote_requests='blocked')
    if policy is None:
        return dict(status='absent')

    @cache
    def listing(folder):
        children = {}
        with suppress(OSError), os.scandir(folder) as entries:
            for entry in entries:
                children.setdefault(_policy_key(entry.name), []).append(entry)
        return children

    def matches(folder, key):
        # Follow every matching spelling, but never a link or Windows junction.
        for entry in listing(folder).get(key, ()):
            with suppress(OSError):
                info = entry.stat(follow_symlinks=False)
                if getattr(info, 'st_reparse_tag', 0) & 0x20000000:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    yield entry.path, 'folder'
                elif stat.S_ISREG(info.st_mode):
                    yield entry.path, 'file'

    def kinds(name):
        level = [(os.fspath(vault_root), 'folder')]
        for part in name.split('/'):
            key = _policy_key(part)
            level = [child for path, kind in level if kind == 'folder' for child in matches(path, key)]
            if not level:
                break
        return {kind for _, kind in level}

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
    """Ask once per package. A single failure leaves the entire pool in local order."""
    def ask(part, sources):
        return client.evaluate(store.state_dir, query, part, scope='project:' + project, source_versions=sources,
                               facets=facets, transport=transport, source_guard=source_guard, checked_policy=mode)

    parts = client.packages(store.state_dir, query, cards, facets=facets)
    if parts is None or len(parts) == 1:
        # None: over the package limit; evaluate reports budget_exceeded before any call.
        return dict(ask(cards, versions), packages=0 if parts is None else 1)
    # A local single-worker server (laya) would only queue parallel requests.
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1 if mode.get('provider') == 'laya' else len(parts)) as pool:
        advices = list(pool.map(lambda part: ask(part, {c['id']: versions[c['id']] for c in part}), parts))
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
    # One unverified answer puts every package in shadow mode.
    unverified = [a for a in advices if a.get('calibration') == 'unverified_for_model']
    if unverified and {a['mode'] for a in advices} <= {'on', 'shadow'}:
        advice.update(mode='shadow', calibration='unverified_for_model')
    elif len({a['mode'] for a in advices}) != 1:
        advice = _clear(advice, 'configuration_changed')
    return advice


def advise_context(store, query, *, project, audience='internal', statuses=None,
                   limit=5, budget_chars=8000, transport=None):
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
    held, scan = {}, _NoteScan(store)

    def withheld(record):
        # A note holding a secret anywhere is local-only data, whichever excerpt would be cut.
        if not sendable(record):
            return True
        if record['id'] not in held:
            held[record['id']] = scan.holds_secret(record)
        return held[record['id']]
    remote = [r for r in records if not withheld(r)]
    # Withheld notes still need strict local evidence.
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
AUTO_SCAN = 64  # loose candidates looked at per order before AUTO_POOL cards are chosen
AUTO_LIMIT = 5
# Reserve time for the checks after dispatch.
AUTO_RESERVE = 0.25
AUTO_MIN_WAIT = 0.15


def limits(mode, advice=None):
    if mode.get('provider') in ('openrouter', 'openai'):
        return client.thresholds(mode['provider'], (advice or {}).get('reported_model'))
    return client.thresholds(mode.get('provider'), mode.get('model'))


def _unclipped(context):
    records = context.get('records') or []
    sources = getattr(context, 'sources', ())
    if len(sources) == len(records) and all(s['id'] == r['id'] for s, r in zip(sources, records)):
        return list(sources)
    return records


def _card_heading(head, limit, overlap):
    if len(head) <= limit:
        return head
    windows = [head[:limit]]
    for match in re.finditer(r'\S+', head):
        if overlap(match.group()):
            start = max(0, match.end() - limit)
            windows.append(head[start:start + limit])
    return max(windows, key=overlap)


def card_excerpt(record, query='', project=None, limit=None, fill=False):
    """Choose a heading and passage inside an already admitted note."""
    limit = AUTO_EXCERPT if limit is None else limit
    text = record.get('text', '')
    if (not text or len(text) <= limit or record.get('text_truncated')
            or not query or not isinstance(query, str)):
        return text[:limit]

    try:
        from beyin_v3 import _tokens, STOPWORDS, _strict_terms, _query_roots
        from beyin_v3_passage import split_blocks
        ignored = STOPWORDS | _tokens(project or '')
        terms = _strict_terms(_tokens(query) - ignored)
        if not terms:
            return text[:limit]

        vocabulary = _tokens(text)
        roots = _query_roots(terms, lambda token: int(token in vocabulary), ignored)

        def overlap(value):
            tokens = _tokens(value)
            return sum(term in tokens or roots.get(term) in tokens for term in terms)

        best_score = (0, 0, 0)
        best_block = text[:limit]
        for head, start, end in split_blocks(text, target=limit // 2, overlap=limit // 6):
            head_limit = limit // 3 - 2
            head = _card_heading(head, head_limit, overlap)
            lead = head + '\n\n' if head else ''
            passage = (lead + text[start:end])[:limit]
            score = (overlap(passage), 0, 0)
            if fill:
                # Manual cards fill past the block. Use block and heading scores to break ties.
                own = score[0]
                passage = (lead + text[start:])[:limit]
                score = (overlap(passage), own, overlap(head))
            if score > best_score:
                best_score = score
                best_block = passage

        return best_block
    except Exception:
        return text[:limit]


class _OutOfTime(Exception):
    """auto_context's deadline passed between two steps of its local work."""


def _within(seconds, function):
    """function's result, or None when it does not finish within seconds.

    It runs on a daemon thread: a late result is dropped and the thread ends with the hook process.
    """
    if seconds <= 0:
        return None
    output = queue.Queue(maxsize=1)

    def call():
        try:
            output.put((True, function()))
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
    """Use strict local context on any doubt. The deadline includes selection and source checks."""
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
    # Check both the packed projection and its source.
    if any(r.get('visibility') == 'private' for r in context.get('records') or []):
        return context
    strict = _unclipped(context)
    if any(r.get('visibility') == 'private' for r in strict):
        return context
    # The gates read only the records involved: a full pass per turn would grow with the vault.
    indexed = store._records()
    eligible = _eligible(store, project, ids={r['id'] for r in strict}, records=indexed)
    if _signature(strict) != _signature(eligible.values()):
        if left() < AUTO_RESERVE + AUTO_MIN_WAIT:
            return context
        context = store.context_for(harness, query, project=project, strict=True, budget_chars=budget_chars)
        strict = _unclipped(context)
    known = {r['id'] for r in strict}
    try:
        from beyin_v3_passage import settings as passage_settings, _matches_keep, _path_key
        config = passage_settings(store.state_dir)
        exclude_prefixes = tuple(_path_key(p) for p in config.get('exclude', ()))
        keep_prefixes = config.get('strict_keep', ())
    except ImportError:
        exclude_prefixes = ()
        keep_prefixes = ()
        _path_key = lambda s: str(s).lower()

    def loose_admissible(record):
        source = str(record.get('source', ''))
        return (record['id'] not in known and not source.startswith(store.STRICT_EXCLUDE)
                and not (exclude_prefixes and _path_key(source).startswith(exclude_prefixes)))

    from beyin_v3_evidence import loose_passages, loose_delivery, card_excerpt as passage_card
    wider = dict(getattr(context, 'wider', {}))
    evidence = dict(getattr(context, 'evidence', {}))
    whole = {r.get('id'): r for r in indexed}

    def due():
        if left() < AUTO_RESERVE + AUTO_MIN_WAIT:
            raise _OutOfTime

    def select():
        # Filter before the cutoff: session logs, strict matches and local-only notes must not take the
        # places of loose candidates.
        found = store.candidates(query, project=project, limit=AUTO_SCAN)
        due()
        remote_pool, withheld, scan = [], False, _NoteScan(store)
        # Strict matches take the first slots. Screen loose notes only until the pool fills.
        for record in chain(strict, filter(loose_admissible, found)):
            due()
            if not str(record.get('text', '')).strip() or not allowed(record):
                continue
            ident = record['id']
            # Check the indexed note as well as any distinct passage shown on the card.
            note = whole.get(ident, record)
            if (scan.holds_secret(note) or
                    (_scan_text(record) != _scan_text(note) and _holds_secret(store, record))):
                withheld = True
                continue
            if ident not in known:
                due()
                record, broad, evidence[ident] = loose_passages(record, query, project)
                if broad is not None:
                    wider[ident] = broad
            remote_pool.append(record)
            if len(remote_pool) == AUTO_POOL:
                break
        # Overflow or local-only strict records remain eligible locally without consuming remote slots.
        records = remote_pool + [r for r in strict if r not in remote_pool]
        keys = {'k' + str(i): r for i, r in enumerate(remote_pool) if str(r.get('text', '')).strip()}
        if not keys:
            return records, keys, None, withheld

        def excerpt(record):
            due()
            ref = evidence.get(record['id'])
            if ref is None:
                return card_excerpt(record, query, project)
            found = ref['variants'][-1]
            if ref['channel'] == 'strict' and len(found['text']) > AUTO_EXCERPT and record['id'] in whole:
                # A passage of the search is longer than the card and may answer in two places.
                ref = loose_passages(whole[record['id']], query, project, found['spans'])[2]
            return passage_card(query, record, wider.get(record['id']), ref, AUTO_EXCERPT, project=project)

        cards = [dict(id=k, title=str(r.get('title') or '')[:160], excerpt=excerpt(r),
                      project=str(r.get('project') or ''), status=str(r.get('status') or ''),
                      updated_at=str(r.get('updated_at') or '')) for k, r in keys.items()]
        try:
            _safe(store, [query, cards])
        except (ValueError, OSError):
            cards = None
        return records, keys, cards, withheld

    # Local work alone can outlast the budget: it is abandoned then, with the strict result and no call.
    try:
        selected = _within(left() - AUTO_RESERVE - AUTO_MIN_WAIT, select)
    except _OutOfTime:
        return context
    if selected is None or left() < AUTO_RESERVE + AUTO_MIN_WAIT:
        return context
    records, keys, cards, withheld = selected
    if not keys and not withheld:
        return context
    sent_strict = sum(1 for r in keys.values() if r['id'] in known)
    sent_loose = len(keys) - sent_strict
    outcome = dict(event='auto_context', mode=mode['mode'], strict=sent_strict, loose=sent_loose)
    if cards is None:
        client.log_event(store.state_dir, dict(outcome, outcome='skipped_sensitive'))
        return context
    before = _signature(records)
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
    current = _eligible(store, project, ids=before)
    if before != _signature(current.values()) or not _fresh(store, records):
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
    protected_strict = {r['id'] for r in strict if r['id'] not in by_record or
                        (keep_prefixes and _matches_keep(_path_key(r['source']), keep_prefixes))}
    keep = [r for r in records if r['id'] in protected_strict or
            (passed and by_record.get(r['id'], 0.0)
             >= (bar['keep'] if r['id'] in known else bar['rescue']))]
    if all(_path_key(r['source']).startswith(exclude_prefixes) and not _matches_keep(_path_key(r['source']), keep_prefixes) for r in keep):
        keep = []  # a day of daily/ never comes by itself
    dropped = len([r for r in strict if r not in keep])
    rescued = len([r for r in keep if r['id'] not in known])
    client.log_event(store.state_dir, dict(outcome, outcome='scored' if bar['verified'] else 'scored_unverified',
                                           gate_passed=passed, dropped=dropped, rescued=rescued))
    audit = load_audit_config(store.state_dir)
    if audit['enabled']:
        kept_ids = {r['id'] for r in keep}
        notes = []
        for k, r in keys.items():
            is_strict, kept = r['id'] in known, r['id'] in kept_ids
            threshold = bar['keep'] if is_strict else bar['rescue']
            notes.append({
                'key': k,
                'source_id': r['id'],
                'strict': is_strict,
                'score': by_record[r['id']] if audit['include_scores'] else None,
                'threshold': threshold if audit['include_scores'] else None,
                'kept': kept,
                'outcome': 'rescued' if (not is_strict and kept) else ('kept' if kept else 'dropped'),
            })
        _write_audit_log(store.state_dir, {
            'at': time.time(),
            'query_hash': hashlib.sha256(query.encode('utf-8')).hexdigest()[:16],
            'mode': mode['mode'],
            'gate_passed': passed,
            'topical_score': scores['topical'] if audit['include_topical'] else None,
            'gate_threshold': bar['gate'],
            'keep_threshold': bar['keep'],
            'rescue_threshold': bar['rescue'],
            'verified': bar['verified'],
            'notes': notes,
            'summary': {
                'strict_sent': sent_strict,
                'loose_sent': sent_loose,
                'kept': len(keep),
                'dropped': dropped,
                'rescued': rescued,
            },
        })
    if not bar['verified'] or advice['mode'] != 'on' or not (dropped or rescued):
        return context
    if not _fresh(store, records) or client.inspect_config(store.state_dir) != mode:
        return context
    # Deliver the opening first, then the match if it fits.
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
    # Interleave unscored strict notes in local order. They have no remote score.
    # Keep every unscored strict record (policy local-only, secret-withheld or pool overflow)
    # interleaved in its original strict order instead of sorting it at score 0 in ranked_remote.
    ranked_remote = sorted([r for r in keep if r['id'] in by_record],
                           key=lambda r: (-by_record[r['id']], r['id']))
    ranked_local = [r for r in keep if r['id'] not in by_record and r['id'] in known]
    packed = pack_widened(_interleave([ranked_remote, ranked_local]), wider, AUTO_LIMIT, budget_chars)
    selected_ids = {r['id'] for r in packed['records']}
    # Report delivered membership changes, not pre-budget model intentions.
    result = PackedContext(context, **packed)
    result.sources, result.wider = packed.sources, packed.wider  # the final envelope repacks from these
    result.matching, result.beside = getattr(context, 'matching', {}), getattr(context, 'beside', {})
    result.evidence = {ident: evidence[ident] for ident in selected_ids if ident in evidence}
    result['jev'] = dict(dropped=len(known - selected_ids), added=len(selected_ids - known))
    return result


def _eligible(store, project, ids=None, records=None):
    """Even a lookup by id resolves supersession against the full index."""
    everything = store._records() if records is None else records
    wanted = everything if ids is None else [r for r in everything if r.get('id') in ids]
    passed, _stale = store._eligible('internal', project, records=wanted)
    superseded = store._superseded_ids(everything)
    return {r['id']: r for r in passed if r['id'] not in superseded
            and _status_allowed(r, None) and not r.get('text_truncated')}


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
        # read_text turns CRLF into LF, so the quote gets the same line ends; the exact match is the one above.
        raw = (store.vault_root / store._source(record['source'])).read_text(encoding='utf-8')
        if quote.replace('\r\n', '\n').replace('\r', '\n') not in raw:
            raise ValueError('evidence_not_in_source')
        refs.append(record)
    if not _fresh(store, refs):
        raise ValueError('evidence_changed')
    return refs


def review_candidate(store, proposal, *, project, transport=None):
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

    def advisory(advice):
        return dict(status='advisory_only', approved=False, memory_written=False, jev=advice)

    def refused(code):
        return advisory(_clear({'mode': mode['mode']}, code))
    if enabled:
        try:
            allowed = advisor_gate(store)
        except ValueError:
            return refused('remote_policy_invalid')
        if not all(allowed(r) for r in refs):
            return refused('source_local_only')
        _safe(store, proposal)
    versions = _signature(refs)
    contexts = []
    if enabled:
        try:
            contexts = _context(refs, context_limit(mode))
            _safe(store, contexts)
        except (ValueError, OSError):
            return refused('source_context_unavailable')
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
    return advisory(result)


BATCH = 8            # claims per request; hard items weaken late in a longer list
CONTEXT_LIMIT = 4000  # Jev; a provider with a smaller window reports context_limit
VERDICTS = dict(supports='supported', contradicts='contradicted', says_nothing='insufficient')


def source_context(record):
    value = dict(text=record['text'], metadata={k: record[k] for k in
                 ('project', 'status', 'kind', 'updated_at') if k in record})
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


class SourceContextIncomplete(ValueError):
    """Report only ids and sizes, never source text."""

    def __init__(self, detail):
        super().__init__('source_context_incomplete')
        self.detail = detail


def _windows(refs, limit):
    windows, oversized = {}, {}
    for record in refs:
        text = source_context(record)
        windows[text] = len(text)
        if len(text) > limit:
            oversized.setdefault(record['id'], len(text))
    return list(windows), dict(context_chars=sum(windows.values()), context_limit=limit,
                               oversized_records=list(oversized), oversized_record_chars=oversized)


def context_size_detail(refs, limit):
    return _windows(refs, limit)[1]


def _context(refs, limit):
    """A cancelled status or far-away correction must not disappear around a quote."""
    # Each quote was checked, but several can refer to the same indexed record.
    windows, detail = _windows({r['id']: r for r in refs}.values(), limit)
    if detail['context_chars'] > limit:
        raise SourceContextIncomplete(detail)
    return windows


def context_limit(mode):
    return mode.get('context_limit') or CONTEXT_LIMIT


def _calibration(result, mode, advices=()):
    """Show why unverified scores stayed in shadow mode."""
    if not mode.get('valid') or mode.get('mode') == 'off':
        return result
    if mode.get('provider') in ('openrouter', 'google', 'openai'):
        if any(a.get('calibration') == 'unverified_for_model' for a in advices):
            result['calibration'] = 'unverified_for_model'
    elif not limits(mode)['verified']:
        result['calibration'] = 'unverified_for_provider'
    return result


def verify_answer(store, claims, *, project, transport=None):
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
        blocked = ('semantic_off' if not enabled else
                   'remote_policy_invalid' if allowed is None else
                   'source_local_only' if not all(allowed(r) for r in refs) else None)
        if blocked:
            item.update(verdict='uncertain', diagnostics=[blocked])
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
