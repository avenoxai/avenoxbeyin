"""Explicit forgetting of a single receipt. Durable intent contains only its filename hash."""
import errno
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

from beyin_v3 import receipt_forgotten
from beyin_v3_receipt_preview import PreviewError, _digest, _file, _stat, preview

SUFFIX = '.forgotten'
# Hashes only, in machine-local state; beyin_v3_sync reads the same file name.
LOCAL_RECORD = 'receipt-forget-local.json'
LOCAL_RECORD_MAX = 4096


def _checked_folder(vault):
    folder = vault / 'receipts'
    info = _stat(folder)
    if info and (not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0)):
        raise PreviewError('Redirected or non-directory receipts path')
    return folder


def _evidence(vault, relative):
    """Only local Git refs are evidence. No fetching, content, paths or remote URLs in output."""
    try:
        # The same launcher as devices and doctor. A partly updated vault can pair this module
        # with an older devices module that lacks these names; that counts as Git unavailable.
        from beyin_v3_devices import _GIT_REPO_ENV, HARDENED_GIT_CONFIG, find_git
    except ImportError:
        return {'status': 'unavailable'}
    # Absolute PATH entries only: never a git from the vault, the current folder or a relative entry.
    exe = find_git(vault)
    if not exe:
        return {'status': 'unavailable'}
    # A parent Git process must not redirect -C, and a partial clone must not fetch missing trees.
    env = {key: value for key, value in os.environ.items() if key.upper() not in _GIT_REPO_ENV}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    if os.name == 'nt':
        # Git's own helper lookups on Windows must not fall back to the current folder either.
        env['NoDefaultCurrentDirectoryInExePath'] = '1'

    def read(*args):
        # The preview only reads; a program named in the user's Git config must not run for it.
        return subprocess.run([exe, *HARDENED_GIT_CONFIG, '--no-optional-locks', '-C', str(vault), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=4,
                              stdin=subprocess.DEVNULL, env=env)
    try:
        if read('rev-parse', '--is-inside-work-tree').stdout.strip() != b'true':
            return {'status': 'not_in_worktree_or_unavailable'}
        def seen(revision):
            result = read('log', '--no-ext-diff', '--no-textconv', '--no-show-signature', '-1', '--format=%H', revision,
                          '--', relative)
            if result.returncode:
                raise ValueError()
            return bool(result.stdout.strip())
        index = read('ls-files', '--error-unmatch', '--', relative)
        if index.returncode not in (0, 1):
            raise ValueError()
        return {'status': 'checked_local_refs', 'in_index': index.returncode == 0,
                'seen_in_local_refs': seen('--all'), 'seen_in_remote_tracking_refs': seen('--remotes')}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'status': 'unavailable'}


def plan(vault, state, event_id, digest):
    result = preview(vault, state, event_id, digest)
    source = result['source_path']
    result['marker_present'] = receipt_forgotten(vault, Path(source).stem)
    result['git'] = _evidence(vault, source)
    # Only a count: the opt-in offline queue keeps whole receipt payloads until apply scrubs them.
    result['mutation_queue_records'] = _queue(state, Path(source).stem, scrub=False)
    return result


def _queue(state, digest, *, scrub):
    """Matching mutation-queue records (removed when scrub), or None if the queue was not inspected.

    Best effort by design: apply scrubs after the forget has committed, so nothing here (an old
    module, a damaged queue, a queue lock another process holds past its timeout) may abort it.
    """
    try:
        from beyin_v3_mutation import forget_receipt, receipt_records
        return forget_receipt(state, digest) if scrub else receipt_records(state, digest)
    except Exception:
        return None


def _record_local(state, digest):
    """Remember that this device forgot the hash, so its sync never reports its own marker."""
    from beyin_v3_sync import atomic
    from beyin_v3_notes import _unlinked
    path = Path(state) / LOCAL_RECORD
    _unlinked(path)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        digests = [item for item in data['digests'] if isinstance(item, str) and item != digest]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        digests = []
    atomic(path, json.dumps({'schema': 1, 'digests': (digests + [digest])[-LOCAL_RECORD_MAX:]}) + '\n')


def _receipt_source(engine, path, name, ident, payload):
    info = _stat(path)
    if info is None:
        return None
    if not _file(info) or info.st_nlink != 1:
        raise PreviewError('Source must be one ordinary, unaliased file')
    from beyin_v3_sync import render_receipt
    from beyin_v3 import _receipt_lf
    raw = path.read_bytes()
    event = engine._receipt_event('receipts/' + name, (payload or {}).get('summary'), raw=raw)
    if ((ident is not None and event['event_id'] != ident)
            or (payload is not None and _receipt_lf(render_receipt(payload)) != _receipt_lf(render_receipt(event)))
            or _receipt_lf(raw) != _receipt_lf(render_receipt(event).encode('utf-8'))):
        raise PreviewError('Receipt was edited; source preserved')
    return hashlib.sha256(raw).digest()


def _finish_pending(engine, pending, name, ident, payload):
    info = _stat(pending)
    if info is None:
        return
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
        raise PreviewError('Invalid pending receipt directory')
    members = {item.name for item in pending.iterdir()}
    if members:
        if members != {'source'}:
            raise PreviewError('Unknown files in pending receipt directory; preserved')
        path = pending / 'source'
        _receipt_source(engine, path, name, ident, payload)
        path.unlink()
    pending.rmdir()


def _remove_checked(path, expected, pending):
    """Move before comparing so a concurrent replacement cannot be unlinked by mistake."""
    if expected is None:
        return
    pending.mkdir(mode=0o700)
    parked = pending / 'source'
    os.replace(path, parked)
    info = parked.lstat()
    if not _file(info) or info.st_nlink != 1 or hashlib.sha256(parked.read_bytes()).digest() != expected:
        # Never replace a newer file. Leave an unresolved version for the owner.
        try:
            if not hasattr(os, 'link'):  # Termux CPython has no os.link; same as a volume without hard links
                raise OSError(errno.ENOSYS, 'hard links are not available on this platform')
            os.link(parked, path, follow_symlinks=False)
        except (OSError, NotImplementedError):
            pass
        else:
            parked.unlink()
            pending.rmdir()
        raise PreviewError('Source changed; inspect the pending receipt before retrying')
    parked.unlink()
    pending.rmdir()


def _scrub_write_log(store, payload):
    """Best-effort removal of the forgotten receipt's write-log context and evidence snapshot."""
    if payload is None:
        return
    try:
        from beyin_v3 import _json
        from beyin_v3_writelog import connect_log, log_path
        if not log_path(store.state_dir, store.write_log_generation).exists():
            return
        fingerprint = hashlib.sha256(_json(payload).encode('utf-8')).hexdigest()
        with connect_log(store, write=True) as log:
            log.execute('PRAGMA secure_delete=ON')
            for table in ('receipt_write_context', 'receipt_evidence_snapshot'):
                if log.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    log.execute(f'DELETE FROM {table} WHERE fingerprint=?', (fingerprint,))
    except Exception:
        pass


def apply(engine, event_id, digest):
    from beyin_v3_notes import _fsync_parent, vault_locked
    digest = _digest(event_id) if event_id is not None else digest.lower()
    folder = _checked_folder(engine.root)
    path = folder / (digest + '.md')
    marker = folder / (digest + SUFFIX)
    pending = folder / ('.' + digest + '.forget-pending')
    with vault_locked(engine.root), engine.store._connect() as db:
        # Zero the deleted row's bytes in the page instead of leaving them as free space.
        db.execute('PRAGMA secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        already = receipt_forgotten(engine.root, digest)
        if event_id is None:
            event_id = next((key for key, in db.execute('SELECT id FROM receipts') if _digest(key) == digest), None)
        row = db.execute('SELECT payload FROM receipts WHERE id=?', (event_id,)).fetchone()
        payload = json.loads(row[0]) if row else None
        if _stat(pending) is not None:
            if not already:
                raise PreviewError('Pending receipt has no matching marker; preserved')
            _finish_pending(engine, pending, path.name, event_id, payload)
        expected = _receipt_source(engine, path, path.name, event_id, payload)
        if not already and not row and expected is None:
            raise PreviewError('No matching local receipt; no marker created')
        _record_local(engine.state, digest)
        if not already:
            folder.mkdir(exist_ok=True)
            _fsync_parent(folder)
            with marker.open('xb') as stream:
                os.fsync(stream.fileno())
            _fsync_parent(marker)
        _remove_checked(path, expected, pending)
        _fsync_parent(path)
        db.execute('DELETE FROM receipts WHERE id=?', (event_id,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_private_refs'").fetchone():
            db.execute('DELETE FROM receipt_private_refs WHERE digest=?', (digest,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_ref_origins'").fetchone():
            db.execute('DELETE FROM receipt_ref_origins WHERE digest=?', (digest,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_receipts'").fetchone():
            # The view quarantine keys rows by the exact event id, even after the receipt row is gone.
            for ident, in db.execute('SELECT id FROM receipt_view_receipts').fetchall():
                if isinstance(ident, str) and _digest(ident) == digest:
                    db.execute('DELETE FROM receipt_view_receipts WHERE id=?', (ident,))
        db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
    # The offline queue holds whole payloads; its own lock comes after the vault lock is released,
    # the order replay takes them in. A replay in between is refused by the marker.
    _scrub_write_log(engine.store, payload)
    scrubbed = _queue(engine.state, digest, scrub=True)
    # Regenerate owned projections, retaining human edits and reporting conflicts.
    refreshed = engine.sync()
    uninspected = ['copies_and_backups', 'independently_authored_notes', 'note_versions', 'git_history']
    return {'status': 'forgotten' if refreshed['status'] == 'succeeded' else 'review_required',
            'source_path': 'receipts/' + path.name, 'marker_present': True,
            'source_removed': expected is not None, 'indexed_row_removed': bool(row),
            'queue_records_scrubbed': scrubbed,
            'view_sync': refreshed['status'], 'scope': 'one_receipt',
            'uninspected': uninspected + (['mutation_queue'] if scrubbed is None else [])}
