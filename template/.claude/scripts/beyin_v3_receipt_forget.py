"""Explicit forgetting of a single receipt. Durable intent contains only its filename hash."""
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

from beyin_v3 import receipt_forgotten
from beyin_v3_receipt_preview import PreviewError, _digest, _file, _stat, preview
try:
    from beyin_v3_files import remove_file, replace_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import replace as replace_file

    def remove_file(path):
        Path(path).unlink(missing_ok=True)

SUFFIX = '.forgotten'
# Hashes only, in machine-local state; beyin_v3_sync reads the same file name.
LOCAL_RECORD = 'receipt-forget-local.json'
LOCAL_RECORD_MAX = 4096


def _evidence(vault, relative):
    """Read local Git refs only, without running repository programs or fetching objects."""
    try:
        from beyin_v3_devices import _GIT_REPO_ENV, HARDENED_GIT_CONFIG, find_git
    except ImportError:
        return {'status': 'unavailable'}
    exe = find_git(vault)  # absolute PATH entries only, never a git from the vault
    if not exe:
        return {'status': 'unavailable'}
    # A parent Git process must not redirect -C, and a partial clone must not fetch missing trees.
    env = {key: value for key, value in os.environ.items() if key.upper() not in _GIT_REPO_ENV}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    if os.name == 'nt':
        env['NoDefaultCurrentDirectoryInExePath'] = '1'  # Git's own helper lookups

    def read(*args):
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
    digest = Path(source).stem
    result['marker_present'] = receipt_forgotten(vault, digest)
    result['git'] = _evidence(vault, source)
    result['mutation_queue_records'] = _queue(state, digest, scrub=False)
    return result


def _queue(state, digest, *, scrub):
    """Best effort. A locked or damaged queue must not abort a committed forget."""
    try:
        from beyin_v3_mutation import forget_receipt, receipt_records
        return forget_receipt(state, digest) if scrub else receipt_records(state, digest)
    except Exception:
        return None


def _record_local(state, digest):
    """Remember that this device forgot the hash, so its sync never reports its own marker."""
    from beyin_v3_sync import atomic
    from beyin_v3_notes import _unlinked, read_json
    path = Path(state) / LOCAL_RECORD
    _unlinked(path)  # a link stops the record; only a missing or damaged file starts a new one
    try:
        data = read_json(path)
        digests = [item for item in data['digests'] if isinstance(item, str) and item != digest]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        digests = []
    atomic(path, json.dumps({'schema': 1, 'digests': (digests + [digest])[-LOCAL_RECORD_MAX:]}) + '\n')


def _receipt_source(engine, path, name, ident, payload):
    info = _stat(path)
    if info is None:
        return None
    if not _file(info) or info.st_nlink > 1:
        raise PreviewError('Source must be one ordinary, unaliased file')
    from beyin_v3_sync import render_receipt
    from beyin_v3 import _receipt_lf
    raw = path.read_bytes()
    event = engine._receipt_event('receipts/' + name, (payload or {}).get('summary'), raw=raw)
    canonical = render_receipt(event)
    # Hiding a receipt by hand is the one edit that adds no text of the user.
    unhidden = raw.replace(b'\n  "visibility": "private"', b'\n  "visibility": "internal"', 1)
    if payload is None and unhidden != raw:  # sync drops the row of a private one: nothing shows a changed summary
        raise PreviewError('Receipt is private and no longer indexed, so a change to its text cannot be ruled out; '
                           'source preserved. Read it, then delete the file by hand, or set its visibility to '
                           'internal, run sync and forget it again')
    if ((ident is not None and event['event_id'] != ident)
            or (payload is not None and _receipt_lf(render_receipt(payload)) != _receipt_lf(canonical))
            or _receipt_lf(canonical.encode('utf-8')) not in (_receipt_lf(raw), _receipt_lf(unhidden))):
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
        remove_file(path)
    pending.rmdir()


def _remove_checked(path, expected, pending):
    """Move before comparing so a concurrent replacement cannot be unlinked by mistake."""
    if expected is None:
        return
    pending.mkdir(mode=0o700)
    parked = pending / 'source'
    replace_file(path, parked)
    info = parked.lstat()
    if not _file(info) or info.st_nlink > 1 or hashlib.sha256(parked.read_bytes()).digest() != expected:
        # Never replace a newer file. Leave an unresolved version for the owner.
        try:
            os.link(parked, path, follow_symlinks=False)
        except (AttributeError, OSError, NotImplementedError):  # no os.link on Termux
            pass
        else:
            remove_file(parked)
            pending.rmdir()
        raise PreviewError('Source changed; inspect the pending receipt before retrying')
    remove_file(parked)
    pending.rmdir()


def apply(engine, event_id, digest):
    from beyin_v3_notes import _fsync_parent, vault_locked
    digest = _digest(event_id) if event_id is not None else digest.lower()
    folder = engine.root / 'receipts'
    info = _stat(folder)
    if info and (not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0)):
        raise PreviewError('Redirected or non-directory receipts path')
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
        # The queue is only read here, without its lock: replay takes that one before the vault's.
        if not already and not row and expected is None and not _queue(engine.state, digest, scrub=False):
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
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_view_receipts'").fetchone():
            # The view quarantine keys rows by the exact event id, even after the receipt row is gone.
            for ident, in db.execute('SELECT id FROM receipt_view_receipts').fetchall():
                if isinstance(ident, str) and _digest(ident) == digest:
                    db.execute('DELETE FROM receipt_view_receipts WHERE id=?', (ident,))
        db.execute("DELETE FROM metadata WHERE key='receipt_scan_signature'")
    # Take the queue lock only after releasing the vault lock, as replay does.
    scrubbed = _queue(engine.state, digest, scrub=True)
    refreshed = engine.sync()
    uninspected = ['copies_and_backups', 'independently_authored_notes', 'note_versions', 'git_history']
    return {'status': 'forgotten' if refreshed['status'] == 'succeeded' else 'review_required',
            'source_path': 'receipts/' + path.name, 'marker_present': True,
            'source_removed': expected is not None, 'indexed_row_removed': bool(row),
            'queue_records_scrubbed': scrubbed,
            'view_sync': refreshed['status'], 'scope': 'one_receipt',
            'uninspected': uninspected + (['mutation_queue'] if scrubbed is None else [])}
