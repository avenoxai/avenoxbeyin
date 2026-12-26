"""devices: opt-in, staged multi-device layout for one vault. Off by default.

Beyin stays local-first: nothing here runs unless the user asks for it, and the default
installation is unchanged. Three staged levels are supported without a central server or
background daemon:

- `solo`       one computer. The default; nothing is configured.
- `phone`      one computer plus phones/tablets through a file sync service the user already
               has (iCloud Drive, Obsidian Sync, or another service).
- `computers`  multiple computers sharing one Git remote; bounded `--sync-once` runs one
               fetch/rebase + local index sync turn without silently committing dirty files,
               overwriting rebase conflicts or landing links, launch files and local-only paths
               from the remote.

Rules this module keeps:

- `--detect` and `--plan` write nothing and make no network call. `--apply` writes only the
  settings file in the machine-local runtime state; it never writes into the vault.
- Git is taken from absolute PATH entries only, never from the vault or the current folder. The
  `--detect`/`--plan` probes read refs, config and the index without refreshing it, so they run
  no program the repository's own configuration names (fsmonitor, filters).
- Settings live in the runtime state, never in the vault, so they are not synchronised to a
  device they do not describe and a rollback to an older engine ignores them.
- Standard library only.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
try:
    from beyin_v3_files import remove_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

SETTINGS_FILE = 'devices.json'
LAST_SYNC_FILE = 'devices-sync-last.json'
SYNC_LOCK_FILE = 'devices-sync.lock'
LEVELS = ('solo', 'phone', 'computers')
PHONE_SYNCS = ('icloud', 'obsidian-sync', 'other')
GIT_TIMEOUT = 20
STASH_PROBE_TIMEOUT = 0.5
MAX_GITATTRIBUTES_BYTES = 1024 * 1024
SYNC_TIMEOUT = 60
TRANSFER_TIMEOUT = 600  # fetch and push move attachments over the user's own line
TIMED_OUT = 124
DOC = 'docs/v3/DEVICES.md'

_UNION_RULES = (
    '**/Last-Session.md merge=union',
    '**/Journal.md merge=union',
    '**/Kararlar.md merge=union',
)
_SERVICES = (
    ('Library/Mobile Documents/iCloud~md~obsidian/', 'icloud', True),
    ('Library/Mobile Documents/', 'icloud', False),
    ('Library/CloudStorage/Dropbox', 'dropbox', False),
    ('Library/CloudStorage/OneDrive', 'onedrive', False),
    ('Library/CloudStorage/GoogleDrive', 'google-drive', False),
    ('/iCloudDrive/', 'icloud', False),
    ('/Dropbox/', 'dropbox', False),
    ('/OneDrive/', 'onedrive', False),
    ('/OneDrive - ', 'onedrive', False),
    ('/Google Drive/', 'google-drive', False),
)


class DevicesError(ValueError):
    pass


class _BusyLockError(OSError):
    pass


def _atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_file(path, text.encode('utf-8'))


@contextmanager
def _sync_lock(state):
    """Non-blocking machine-local lock for bounded `--sync-once` runs."""
    lock_path = Path(state) / SYNC_LOCK_FILE
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a+b') as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK, 13, 36):
                raise _BusyLockError('another devices --sync-once is running on this machine') from exc
            raise
        try:
            yield lock_path
        finally:
            handle.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


# ---------------------------------------------------------------- settings

def default_settings():
    return {'schema': 1, 'level': 'solo', 'phone_sync': None}


def _valid(data):
    if not isinstance(data, dict) or data.get('schema') != 1:
        return False
    if data.get('level') not in LEVELS or data.get('phone_sync') not in (None, *PHONE_SYNCS):
        return False
    return (data['level'] == 'phone') == (data['phone_sync'] is not None)


def read_settings(state):
    """Return (settings, valid). A missing file is the valid default; a broken file reads as
    the default with valid False and is never overwritten silently."""
    path = Path(state) / SETTINGS_FILE
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return default_settings(), True
    except (OSError, ValueError):  # ValueError covers UnicodeDecodeError and broken JSON
        return default_settings(), False
    merged = {**default_settings(), **data} if isinstance(data, dict) else data
    if not _valid(merged):
        return default_settings(), False
    return merged, True


def _local_sync_failure():
    # Never relay arbitrary recovery text from a callback or a stored record.
    return {
        'phase': 'local_sync',
        'recovery_steps': [
            'Run `beyin.py sync` to inspect and resolve local vault sync errors before pushing.',
        ],
    }


def _read_last_sync(state):
    path = Path(state) / LAST_SYNC_FILE
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, OSError, ValueError):
        return None
    if not isinstance(data, dict) or 'status' not in data:
        return None
    summary = {key: data[key] for key in ('status', 'at', 'conflicts_count', 'pushed', 'rebased', 'error_type')
               if key in data}
    if data['status'] == 'sync_degraded' and data.get('phase') == 'local_sync':
        summary.update(_local_sync_failure())
    return summary


def _write_last_sync(state, result):
    summary = {
        'status': result.get('status'),
        'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
        'conflicts_count': len(result.get('conflicts') or []),
        'pushed': bool(result.get('pushed', False)),
        'rebased': bool(result.get('rebased', False)),
    }
    if summary['status'] == 'sync_degraded' and result.get('phase') == 'local_sync':
        summary.update(_local_sync_failure())
    if result.get('error_type'):
        summary['error_type'] = result['error_type']
    _atomic(Path(state) / LAST_SYNC_FILE, json.dumps(summary, ensure_ascii=False, indent=2) + '\n')


def status(vault, state):
    settings, valid = read_settings(state)
    result = {'valid': valid, 'enabled': settings['level'] != 'solo', **settings}
    if settings['level'] == 'computers':
        last_sync = _read_last_sync(state)
        if last_sync is not None:
            result['last_sync'] = last_sync
        stash_count = _stash_count(vault)
        if stash_count > 0:
            result['stash_count'] = stash_count
            result['warnings'] = [_stash_warning(stash_count)]
    return result


def doctor(state, vault=None):
    """Read-only line for doctor: only the switch while the feature is off."""
    settings, valid = read_settings(state)
    if valid and settings['level'] == 'solo':
        return {'enabled': False}
    result = {'enabled': settings['level'] != 'solo', 'valid': valid, 'level': settings['level'],
              'phone_sync': settings['phone_sync']}
    if settings['level'] == 'computers':
        last_sync = _read_last_sync(state)
        if last_sync is not None:
            result['last_sync'] = last_sync
        if vault is not None:
            attrs = _gitattributes_summary(vault)
            result['gitattributes'] = attrs
            if attrs['archive_union_conflict']:
                result.setdefault('warnings', []).append(_archive_union_warning())
            stash_count = _stash_count(vault)
            if stash_count > 0:
                result['stash_count'] = stash_count
                result.setdefault('warnings', []).append(_stash_warning(stash_count))
    return result


# ---------------------------------------------------------------- git operations

# Repository-scoped settings inherited from a parent Git process must not override -C.
# Keep transport, credential and global configuration for the selected vault.
_GIT_REPO_ENV = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE", "GIT_COMMON_DIR",
    "GIT_NAMESPACE", "GIT_QUARANTINE_PATH",
})


# Repository settings that make an index read start a program or keep a cache the read would
# rewrite. Every probe passes these; a probe that must not run filters also avoids commands that
# compare work tree content (status, diff against the work tree), since filter names are open-ended.
HARDENED_GIT_CONFIG = ('-c', 'core.fsmonitor=false', '-c', 'core.untrackedCache=false')


def _inside(path, folder):
    try:
        return path == folder or folder in path.parents
    except (TypeError, ValueError):
        return False


def find_executable(name, vault=None):
    """Absolute path of `name` from the absolute PATH entries only, or None.

    shutil.which looks in the current directory first on Windows and follows relative PATH
    entries everywhere; the current directory is usually the vault. Here a relative entry is
    skipped, and so is a result in the current directory or inside the vault."""
    try:
        cwd = Path.cwd().resolve()
    except OSError:
        cwd = None
    try:
        root = Path(vault).resolve() if vault is not None else None
    except (OSError, RuntimeError):
        root = None
    names = [name]
    if os.name == 'nt':
        exts = [ext for ext in os.environ.get('PATHEXT', '.COM;.EXE;.BAT;.CMD').split(os.pathsep) if ext.strip()]
        if not any(name.lower().endswith(ext.lower()) for ext in exts):
            names = [name + ext for ext in exts]
    for entry in (os.environ.get('PATH') or os.defpath).split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry) or (os.name == 'nt' and not os.path.splitdrive(entry)[0]):
            continue
        for candidate in names:
            full = os.path.join(entry, candidate)
            try:
                if not os.path.isfile(full) or not os.access(full, os.X_OK):
                    continue
                real = Path(full).resolve()
                folder = Path(entry).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if (cwd is not None and folder == cwd) or (root is not None and (_inside(real, root) or _inside(folder, root))):
                continue
            return full
    return None


def find_git(vault=None):
    """The git to run for `vault`: from absolute PATH entries, never the vault or current folder."""
    return find_executable('git', vault)


def _git(vault, *args, timeout=GIT_TIMEOUT, local_only=False, stdin=None):
    exe = find_git(vault)
    if not exe:
        return subprocess.CompletedProcess(args, 127, '', 'git not found')
    env = {key: value for key, value in os.environ.items() if key.upper() not in _GIT_REPO_ENV}
    env.update({'GIT_TERMINAL_PROMPT': '0', 'LC_ALL': 'C', 'LANGUAGE': 'C'})
    if os.name == 'nt':
        # Git's own helper lookups on Windows must not fall back to the current folder either.
        env['NoDefaultCurrentDirectoryInExePath'] = '1'
    if local_only:
        env.update(GIT_OPTIONAL_LOCKS='0', GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    try:
        return subprocess.run([exe, '-C', str(vault), '-c', 'core.quotePath=false', *HARDENED_GIT_CONFIG, *args],
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=timeout, env=env, input=stdin)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, TIMED_OUT, '', 'timeout after ' + str(timeout) + 's')


def _git_facts(vault, *, timeout=GIT_TIMEOUT):
    """Whether the vault is a git work tree and where its git directory lives. Local commands
    only; remotes are not read."""
    vault = Path(vault).resolve()
    top = _git(vault, 'rev-parse', '--show-toplevel', timeout=timeout, local_only=True)
    try:
        root = Path(top.stdout.strip()).resolve()
        # Git answers in the disk's spelling, the vault path may be typed in another letter case or
        # Unicode form. A repository above the vault has a shorter path and is not the vault's own.
        if top.returncode != 0 or (root != vault and (len(root.parts) != len(vault.parts)
                                                      or not os.path.samefile(root, vault))):
            return {'repository': False}
    except OSError:
        return {'repository': False}
    vault = root  # the git directory below is spelled like this too
    done = _git(vault, 'rev-parse', '--absolute-git-dir', timeout=timeout, local_only=True)
    git_dir = Path(done.stdout.strip()).resolve() if done.returncode == 0 and done.stdout.strip() else None
    return {'repository': True,
            'git_dir_inside_vault': bool(git_dir and (git_dir == vault / '.git' or vault in git_dir.parents)),
            # `git init --separate-git-dir` leaves a .git file holding this machine's absolute path.
            'git_file_in_vault': (vault / '.git').is_file()}


def _gitattributes_text(path):
    # Doctor also inspects repositories it did not create. Never follow a link or
    # block on a pipe, even if the directory entry changes during the check.
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_GITATTRIBUTES_BYTES
            or getattr(info, 'st_reparse_tag', 0)):
        raise OSError('not a bounded regular file')
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_NOFOLLOW', 0)
    with os.fdopen(os.open(path, flags), 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            raise OSError('file changed')
        data = handle.read(MAX_GITATTRIBUTES_BYTES + 1)
    if len(data) > MAX_GITATTRIBUTES_BYTES:
        raise OSError('file grew')
    return data.decode('utf-8-sig', errors='replace')


def _gitattributes_summary(vault):
    path = Path(vault) / '.gitattributes'
    unavailable = False
    try:
        text = _gitattributes_text(path)
        exists = True
    except FileNotFoundError:
        text, exists = '', False
    except OSError:
        text, exists, unavailable = '', True, True
    receipts_text = receipts_eol = archive_text = archive_merge = None
    archive_pattern = '**/Arşiv/*.md'
    quoted_archive = '"' + archive_pattern + '"'
    union_patterns = {rule.split(' ', 1)[0]: rule for rule in _UNION_RULES}
    union_rules = set()
    for line in text.split('\n'):
        # Git ends a line at LF and treats CR, tabs and spaces as token separators.
        line = re.sub(r'[ \t\r]+', ' ', line).strip(' ')
        if not line or line.startswith('#'):
            continue
        if line.startswith(quoted_archive):
            pattern, values = archive_pattern, line[len(quoted_archive):]
        elif line.startswith('"') and '" ' in line[1:]:
            closing = line.find('"', 1)
            pattern, values = line[1:closing], line[closing + 2:]
        else:
            pattern, _, values = line.partition(' ')
        attributes = values.split(' ')
        # In Git the last matching line and last token per attribute win; `binary` implies `-diff -merge -text`.
        merge = [item for item in attributes if item.lstrip('-!').partition('=')[0] in ('merge', 'binary')]
        if pattern in union_patterns and merge:
            (union_rules.add if merge[-1] == 'merge=union' else union_rules.discard)(union_patterns[pattern])
        if pattern == 'receipts/**':
            for item in attributes:
                if item == 'binary':
                    receipts_text = '-text'
                elif item in ('text', '-text', '!text', 'text=auto'):
                    receipts_text = item
                elif item in ('-eol', '!eol') or item.startswith('eol='):
                    receipts_eol = item
        elif pattern == archive_pattern:
            for item in attributes:
                if item == 'binary':
                    archive_text = '-text'
                    archive_merge = '-merge'
                elif item in ('text', '-text', '!text', 'text=auto'):
                    archive_text = item
                elif item.lstrip('-!').partition('=')[0] == 'merge':
                    archive_merge = item
    receipts_no_text = receipts_text == '-text' or receipts_eol == 'eol=lf'
    archive_no_text = archive_text == '-text'
    archive_union_conflict = archive_merge == 'merge=union'
    missing_union = [rule for rule in _UNION_RULES if rule not in union_rules]
    return {
        'exists': exists,
        **({'unavailable': True} if unavailable else {}),
        'receipts_no_text': receipts_no_text,
        'archive_no_text': archive_no_text,
        'archive_union_conflict': archive_union_conflict,
        'missing_union_rules': missing_union,
    }


def _unmerged_files(vault):
    # The index alone lists unmerged paths; a work tree diff would run the repository's filters.
    listed = _git(vault, 'ls-files', '--unmerged', local_only=True)
    if listed.returncode != 0:
        return []
    names = (line.partition('\t')[2].strip() for line in listed.stdout.splitlines())
    return list(dict.fromkeys(name for name in names if name))


def _in_progress_conflict(vault):
    done = _git(vault, 'rev-parse', '--absolute-git-dir', local_only=True)
    if done.returncode == 0 and done.stdout.strip():
        git_dir = Path(done.stdout.strip())
        if any((git_dir / marker).exists() for marker in (
                'rebase-merge', 'rebase-apply', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD')):
            return True
    return bool(_unmerged_files(vault))


_CONTINUE_REBASE = ('Run: git add <resolved-files> && git rebase --continue (a note saved since the stop has to be '
                    'added too, if git asks for it)')
_ABORT_REBASE = ('git rebase --abort to cancel the interrupted rebase. It also erases what was written since it stopped: '
                 'first copy the changed files that `git status` lists to another folder.')


def _conflict_steps(vault):
    """How to finish what is open. A merge (a plain `git pull`) has no rebase to continue."""
    done = _git(vault, 'rev-parse', '--absolute-git-dir', local_only=True)
    git_dir = Path(done.stdout.strip())
    if any((git_dir / marker).exists() for marker in ('rebase-merge', 'rebase-apply')):
        return [_CONTINUE_REBASE, 'Or run ' + _ABORT_REBASE]
    if (git_dir / 'MERGE_HEAD').exists():
        return ['Run: git add <resolved-files> && git commit --no-edit',
                'Or run git merge --abort to cancel the interrupted merge.']
    for marker, command in (('CHERRY_PICK_HEAD', 'cherry-pick'), ('REVERT_HEAD', 'revert')):
        if (git_dir / marker).exists():
            return [f'Run: git add <resolved-files> && git {command} --continue',
                    f'Or run git {command} --abort to cancel the interrupted {command}.']
    # Unmerged paths without either, for example after `git stash pop`.
    return ['Run: git add <resolved-files> && git commit -m "Resolve conflict" (there is no rebase or merge to continue).']


def _stash_warning(count):
    return (f'Git stash holds {count} pending entry(ies) (for example from an automatic pull stash). '
            'Check `git stash list` before syncing or compacting so local notes are not left behind.')


def _stash_count(vault, *, known_repo=False):
    """Count pending Git stash entries in this vault without reading stash messages or paths."""
    try:
        if not known_repo and not _git_facts(vault, timeout=STASH_PROBE_TIMEOUT).get('repository'):
            return 0
        out = _git(vault, 'stash', 'list', '--format=%H', '--no-show-signature',
                   timeout=STASH_PROBE_TIMEOUT, local_only=True)
    except OSError:
        # An unavailable Git probe must not prevent reporting the sync result.
        return 0
    if out.returncode != 0:
        return 0
    return sum(1 for line in out.stdout.splitlines() if line.strip())


def _computers_readiness(vault):
    """Local read-only Git readiness inspection for `computers` level; makes no network call."""
    git_available = find_git(vault) is not None
    facts = _git_facts(vault) if git_available else {'repository': False}
    attrs = _gitattributes_summary(vault)
    if not facts.get('repository'):
        return {
            'git_available': git_available,
            'repository': False,
            'branch': None,
            'remotes': [],
            'upstream': None,
            'gitattributes': attrs,
            'in_progress_conflict': False,
        }
    # No `git status` here: it compares work tree content and so runs the repository's filters.
    # Uncommitted changes are checked only by --sync-once, which the user asked to run Git.
    branch_out = _git(vault, 'symbolic-ref', '--short', 'HEAD', local_only=True)
    branch = branch_out.stdout.strip() if branch_out.returncode == 0 and branch_out.stdout.strip() else None
    remote_out = _git(vault, 'remote', local_only=True)
    remotes = [line.strip() for line in remote_out.stdout.splitlines() if line.strip()] if remote_out.returncode == 0 else []
    upstream_out = _git(vault, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}', local_only=True)
    upstream = upstream_out.stdout.strip() if upstream_out.returncode == 0 and upstream_out.stdout.strip() else None
    in_progress = _in_progress_conflict(vault)
    return {
        'git_available': git_available,
        'repository': True,
        'branch': branch,
        'remotes': remotes,
        'upstream': upstream,
        # A stopped rebase detaches HEAD: a checkout now would leave the resolved text behind.
        'upstream_command': None if upstream or in_progress else _upstream_command(vault, branch, remotes),
        'gitattributes': attrs,
        'in_progress_conflict': in_progress,
    }


def _upstream_command(vault, branch, remotes):
    """The command that gives `branch` an upstream. --set-upstream-to fails for a branch the remote
    does not have yet (a first setup, a new local branch); that one has to be pushed."""
    if not branch:
        return 'git checkout <branch>'  # a detached HEAD has nothing to track yet
    configured = _git(vault, 'config', '--get', 'branch.%s.remote' % branch, local_only=True).stdout.strip()
    remote = configured if configured in remotes else remotes[0] if len(remotes) == 1 else None
    if remote and _git(vault, 'rev-parse', '--verify', '--quiet', 'refs/remotes/%s/%s' % (remote, branch),
                       local_only=True).returncode == 0:
        return 'git branch --set-upstream-to=' + _shell_word('%s/%s' % (remote, branch))
    # The notes go where the upstream is, so with several remotes the user says which one is theirs.
    return 'git push -u %s %s' % (_shell_word(remote) if remote else '<remote>' if remotes else 'origin', _shell_word(branch))


def _shell_word(name):
    return name if re.fullmatch(r'[\w./+-]+', name) else shlex.quote(name)


def _upstream_step(command):
    if not command.startswith('git push'):
        return command
    return command + ' (this uploads your notes: first check with `git remote -v` that the repository is private)'


# ---------------------------------------------------------------- detection

def sync_location(path):
    """Which file sync service, if any, owns this path. Pure path inspection: no file is read."""
    text = Path(path).as_posix() + '/'
    fold = os.name == 'nt' or sys.platform == 'darwin'
    haystack = text.casefold() if fold else text
    for marker, service, phone in _SERVICES:
        needle = marker.casefold() if fold else marker
        if needle in haystack:
            return {'service': service, 'obsidian_ios_folder': phone}
    return {'service': None, 'obsidian_ios_folder': False}


def _obsidian(vault):
    folder = Path(vault) / '.obsidian'
    result = {'vault': folder.is_dir(), 'sync_plugin': False, 'syncthing': (Path(vault) / '.stfolder').exists()}
    try:
        plugins = json.loads((folder / 'core-plugins.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return result
    # Older Obsidian wrote a list of enabled ids, newer versions a {id: bool} object.
    result['sync_plugin'] = ('sync' in plugins if isinstance(plugins, list)
                             else bool(plugins.get('sync')) if isinstance(plugins, dict) else False)
    return result


def detect(vault, state):
    """Describe this machine for level selection. Writes nothing; makes no network call."""
    vault, state = Path(vault), Path(state)
    location = sync_location(vault)
    result = {
        'platform': 'macos' if sys.platform == 'darwin' else 'windows' if sys.platform.startswith('win') else 'linux',
        'python': '.'.join(map(str, sys.version_info[:3])),
        'vault_sync_service': location['service'],
        'vault_in_obsidian_ios_folder': location['obsidian_ios_folder'],
        'state_sync_service': sync_location(state)['service'],
        'obsidian': _obsidian(vault),
        'git': _git_facts(vault),
        'computers': _computers_readiness(vault),
    }
    result['levels'] = _eligibility(result)
    result['current_fit'] = _current_fit(result)
    return result


def _eligibility(found):
    """What each option still needs on this machine."""
    phone = {'icloud': [], 'obsidian-sync': [], 'other': []}
    if found['platform'] != 'macos':
        phone['icloud'].append('a Mac that keeps the vault in the Obsidian iCloud folder')
    elif not found['vault_in_obsidian_ios_folder']:
        phone['icloud'].append('move the vault under iCloud Drive/Obsidian (see ' + DOC + ')')
    if not found['obsidian']['sync_plugin']:
        phone['obsidian-sync'].append('an Obsidian Sync subscription and the Sync core plugin turned on in this vault')
    else:
        # The core plugin can be on without a subscription, and core-plugins.json often travels
        # with the vault to machines that never used Sync, so it is not proof of one.
        phone['obsidian-sync'].append('an Obsidian Sync subscription (the Sync core plugin is on; '
                                      'Beyin cannot see whether a subscription is active)')

    comp = found.get('computers') or {}
    computers_needs = []
    if not comp.get('git_available', True):
        computers_needs.append('install git and ensure it is on PATH')
    elif not comp.get('repository'):
        computers_needs.append('initialize or clone a git repository in this vault')
    else:
        if not comp.get('remotes'):
            computers_needs.append('add a shared git remote (e.g. git remote add origin <url>)')
        elif comp.get('in_progress_conflict'):
            computers_needs.append('finish the merge or rebase that stopped (devices --sync-once says how)')
        elif not comp.get('branch'):
            computers_needs.append('checkout a branch before setting an upstream (HEAD is detached)')
        elif not comp.get('upstream'):
            computers_needs.append('set an upstream tracking branch: ' + _upstream_step(comp['upstream_command']))
    return {
        'solo': {'needs': []},
        'phone': {'needs_per_option': phone},
        'computers': {'needs': computers_needs},
    }


def _current_fit(found):
    """What the environment already looks like, as a starting suggestion and nothing more.

    The Sync core plugin flag alone does not pick obsidian-sync: it is not proof of a subscription
    (see _eligibility), so it stays a need to confirm instead of a suggestion."""
    phone = ('icloud' if found['vault_in_obsidian_ios_folder'] else
             'other' if found['vault_sync_service'] or found['obsidian']['syncthing'] else None)
    if phone:
        return {'level': 'phone', 'phone_sync': phone}
    comp = found.get('computers') or {}
    if comp.get('repository') and comp.get('remotes'):
        return {'level': 'computers', 'phone_sync': None}
    return {'level': 'solo', 'phone_sync': None}


# ---------------------------------------------------------------- options, plan, apply

def normalize(options, state):
    """Validate CLI options against the stored settings; raise DevicesError with a plain reason."""
    stored, valid = read_settings(state)
    if not valid:
        # An explicit --level solo is the way back, also from a file this version cannot read.
        if options.get('level') != 'solo':
            raise DevicesError(SETTINGS_FILE + ' in the runtime state is invalid or from a newer version; '
                               'fix or remove it, or reset with --apply --level solo')
        stored = default_settings()
    level = options.get('level') or stored['level']
    if level not in LEVELS:
        raise DevicesError('--level must be one of: ' + ', '.join(LEVELS))
    phone_sync = options.get('phone_sync') if options.get('phone_sync') is not None else stored['phone_sync']
    if phone_sync not in (None, *PHONE_SYNCS):
        raise DevicesError('--phone-sync must be one of: ' + ', '.join(PHONE_SYNCS))
    if level in ('solo', 'computers'):
        if options.get('phone_sync'):
            raise DevicesError('--phone-sync needs --level phone')
        phone_sync = None
    elif not phone_sync:
        raise DevicesError('--level phone needs --phone-sync ' + '|'.join(PHONE_SYNCS))
    return {**stored, 'schema': 1, 'level': level, 'phone_sync': phone_sync}


def _archive_union_scope():
    return ('This check looks for rule lines in the root .gitattributes file. Verify the attributes Git applies '
            'to a particular archive file with `git check-attr text merge -- <archive-file>`.')


def _archive_union_warning():
    return ('Remove `**/Arşiv/*.md merge=union` from .gitattributes and use `**/Arşiv/*.md -text` instead: '
            'union merge deduplicates `<!-- /beyin-compact-v1 -->` closers and breaks archive verification '
            '(see docs/v3/MULTI-MACHINE.md). ' + _archive_union_scope())


def _plan_computers(vault, location, manual, warnings):
    comp = _computers_readiness(vault)
    if location['service'] or (Path(vault) / '.stfolder').exists():
        warnings.append('This vault is inside a file sync folder while using Git (`computers`). '
                        'File sync services corrupt .git metadata; keep Git vaults outside cloud sync folders (see ' + DOC + ').')
    if not comp['git_available']:
        manual.append('Install git and ensure it is on PATH.')
    elif not comp['repository']:
        manual.append('Clone the shared vault repository or initialize git and add a shared remote.')
    else:
        if not comp['remotes']:
            manual.append('Add a shared remote: git remote add origin <url>')
        if comp['in_progress_conflict']:
            pass  # a stopped merge or rebase has its own warning below
        elif not comp['branch']:
            manual.append('HEAD is detached; checkout a branch before setting an upstream (e.g. git checkout main).')
        elif not comp['upstream']:
            manual.append('Track your remote branch: ' + _upstream_step(comp['upstream_command']))
    attrs = comp['gitattributes']
    scope = _archive_union_scope()
    if attrs['archive_union_conflict']:
        warnings.append(_archive_union_warning())
    if attrs.get('unavailable'):
        warnings.append('Cannot inspect .gitattributes. Check access and use a regular file no larger than 1 MiB.')
    elif not attrs['receipts_no_text'] or not attrs['archive_no_text'] or attrs['missing_union_rules']:
        manual.append('Add the recommended rules to .gitattributes (receipts/** -text, **/Arşiv/*.md -text, and '
                      'merge=union for Last-Session.md, Journal.md, Kararlar.md; see docs/v3/MULTI-MACHINE.md). ' + scope)
    if comp['in_progress_conflict']:
        warnings.append('An unresolved merge or rebase is currently in progress in this vault; resolve it before syncing.')
    stash_count = _stash_count(vault, known_repo=True) if comp['repository'] else 0
    if stash_count:
        warnings.append(_stash_warning(stash_count))
    manual.append('Run `beyin.py devices --sync-once` (or `--sync-once --push`) to sync commits and refresh the local index.')
    return stash_count


def plan(vault, state, options):
    """What `--apply` would store and what is left for the user. Writes nothing."""
    vault, state = Path(vault), Path(state)
    settings = normalize(options, state)
    stored, valid = read_settings(state)
    manual, warnings = [], []
    stash_count = 0
    location = sync_location(vault)
    if sync_location(state)['service']:
        warnings.append('The runtime state is inside a file sync folder. Keep it outside: a synced SQLite index gets corrupted.')

    choice = settings['phone_sync']
    if settings['level'] == 'computers':
        stash_count = _plan_computers(vault, location, manual, warnings)
    elif choice == 'icloud':
        if sys.platform != 'darwin':
            warnings.append('The iCloud bridge is built for a Mac. On other systems iCloud Drive may be missing or keep '
                            'notes as online-only placeholders that Beyin cannot index.')
        if not location['obsidian_ios_folder']:
            manual.append('Move the vault into iCloud Drive/Obsidian so the iPhone or iPad Obsidian app can open it, '
                          'then run the installer with --rebind-state (docs/v3/MULTI-MACHINE.md, moving a vault).')
        manual.append('On the phone: install Obsidian, choose "Open folder as vault" under iCloud Drive/Obsidian. '
                      'Run Beyin on one computer only at this level; the phone reads and edits notes.')
        warnings.append('iCloud also uploads hidden folders. .beyin-note-write/ holds note backups; they stay in your own '
                        'iCloud account. Do not keep the vault in iCloud and Obsidian Sync at the same time.')
    elif choice == 'obsidian-sync':
        if location['service'] == 'icloud':
            warnings.append('This vault is in iCloud. Obsidian advises against combining iCloud with Obsidian Sync; '
                            'pick one of them for this vault.')
        manual.append('In Obsidian on every device: Settings > Core plugins > Sync, sign in and connect the same remote '
                      'vault. Obsidian Sync skips hidden folders other than .obsidian, so each computer keeps its own '
                      'Beyin installation files.')
    elif choice == 'other':
        manual.append('Exclude .beyin-note-write/ and any .git folder from your sync service if it allows exclusions. '
                      'Conflict copies the service creates are reported by `beyin.py sync`, never merged or deleted.')
    # Obsidian Sync skips hidden folders; iCloud, Syncthing, Dropbox and the like carry them.
    synced = choice in ('icloud', 'other') or location['service'] or (Path(vault) / '.stfolder').exists()
    facts = _git_facts(vault) if choice and synced else {}
    if facts.get('git_dir_inside_vault'):
        warnings.append('This vault is a git repository whose .git folder is inside the synced folder. File sync '
                        'services corrupt git data and carry it to other devices; keep the git directory outside the '
                        'synced folder or stop using git in this vault (see ' + DOC + ').')
    elif facts.get('git_file_in_vault'):
        warnings.append('The vault holds a .git file that points to this machine\'s git directory by absolute path. '
                        'A file sync service carries it to other devices, where that path is wrong (see ' + DOC + ').')
    result = {'level': settings['level'], 'phone_sync': choice, 'manual_steps': manual, 'warnings': warnings,
              'settings': settings, 'changes_settings': not valid or settings != stored}
    if stash_count:
        result['stash_count'] = stash_count
    return result


def public_plan(result):
    """The plan as shown to a person."""
    return {key: value for key, value in result.items() if key != 'settings'}


def apply(vault, state, options):
    """Store the chosen level in the runtime state. Nothing in the vault is written."""
    planned = plan(vault, state, options)
    if planned['changes_settings']:
        _atomic(Path(state) / SETTINGS_FILE, json.dumps(planned['settings'], ensure_ascii=False, indent=2) + '\n')
    if planned['settings']['level'] == 'solo':
        remove_file(Path(state) / LAST_SYNC_FILE)
    return {**public_plan(planned), 'status': 'applied' if planned['changes_settings'] else 'unchanged'}


# ---------------------------------------------------------------- bounded computers sync

def _rev_counts(vault):
    counts = _git(vault, 'rev-list', '--left-right', '--count', 'HEAD...@{u}')
    if counts.returncode != 0:
        raise DevicesError('cannot compare HEAD with its upstream: ' + _short_err(counts))
    parts = counts.stdout.strip().split()
    if len(parts) != 2 or not all(value.isdecimal() for value in parts):
        raise DevicesError('git returned invalid upstream counts')
    return int(parts[0]), int(parts[1])


def _short_err(proc):
    text = (proc.stderr or proc.stdout or '').strip()
    return text.splitlines()[-1][:240] if text else 'git command failed'


def _sync_summary(sync_out):
    if not isinstance(sync_out, dict):
        return None
    return {
        'status': sync_out.get('status'),
        'indexed': sync_out.get('indexed', 0),
        'deleted': sync_out.get('deleted', 0),
        'conflicts_count': len(sync_out.get('conflicts') or []),
        'warnings_count': len(sync_out.get('warnings') or []),
    }


# What the remote brings is checked before the rebase writes it into the work tree. A note edit
# never produces these entries; each is something a later step on this machine follows or runs.
_ENTRY_MODES = {'120000': 'link', '160000': 'submodule'}
# At the vault root `beyin.py` puts the folder on Python's import path, and yt-dlp and npm read
# their configuration from the folder they start in.
_ROOT_LAUNCH_FILES = ('yt-dlp.conf', '.npmrc', 'package.json')
_BYTECODE_SUFFIXES = ('.pyc', '.pyo')
_ROOT_MODULE_SUFFIXES = ('.py', '.pyw', '.so', '.pyd') + _BYTECODE_SUFFIXES
UNSAFE_LIST_LIMIT = 30


def _incoming_reason(path, added):
    """Why one incoming path may not land, or None. Names compare without letter case, as on a
    case-insensitive disk they land in the same place."""
    parts = path.casefold().split('/')
    # Yakala keeps raw text (`.ham`) and captured files (`<inbox>/Yakala/dosyalar`) on this machine.
    if '.ham' in parts or any(a == 'yakala' and b == 'dosyalar' for a, b in zip(parts, parts[1:])):
        return 'yakala_local'
    if added and ('node_modules' in parts or '__pycache__' in parts or parts[-1].endswith(_BYTECODE_SUFFIXES)
                  or (len(parts) == 1 and (parts[0].endswith(_ROOT_MODULE_SUFFIXES) or parts[0] in _ROOT_LAUNCH_FILES))
                  or (len(parts) == 2 and parts[1].startswith('__init__.'))):
        # Python started in the vault imports a root module in any of its forms (source, bytecode,
        # extension, package), and runs cached bytecode in place of a script next to it.
        return 'launch_file'
    return None


def _incoming_unsafe(vault, target):
    """Paths the upstream commit `target` brings since the merge base that sync-once will not land.

    Reads only trees and this machine's ignore rules; nothing in the work tree changes."""
    base = _git(vault, 'merge-base', 'HEAD', target, timeout=SYNC_TIMEOUT)
    if base.returncode == 1 and not base.stdout.strip():
        # Unrelated histories: everything the upstream holds is incoming.
        base = _git(vault, 'hash-object', '-t', 'tree', '--stdin', stdin='', timeout=SYNC_TIMEOUT)
    if base.returncode != 0 or not base.stdout.strip():
        raise DevicesError('cannot inspect incoming changes: ' + _short_err(base))
    diff = _git(vault, 'diff', '--raw', '-z', '--no-renames', '--no-ext-diff', '--no-textconv',
                '--ignore-submodules=none', base.stdout.strip(), target, '--', timeout=SYNC_TIMEOUT)
    if diff.returncode != 0:
        raise DevicesError('cannot inspect incoming changes: ' + _short_err(diff))
    fields = diff.stdout.split('\0')
    unsafe, landing, added, removed = {}, [], [], set()
    for header, path in zip(fields[0::2], fields[1::2]):
        meta = header.lstrip(':').split()
        if len(meta) < 5 or not path:
            raise DevicesError('git returned an unexpected incoming change list')
        mode, change = meta[1], meta[4][:1]
        if change == 'D':
            removed.add(path)
            continue
        if change == 'A':
            added.append(path)
        reason = _ENTRY_MODES.get(mode) or _incoming_reason(path, change == 'A')
        if reason:
            unsafe[path] = reason
        else:
            landing.append(path)
    if added and _git(vault, 'config', '--bool', 'core.ignorecase').stdout.strip() == 'true':
        # Two names that differ only in letter case are one file on this disk: the rebase would
        # write one note over the other and leave the work tree dirty.
        # Local commits count too: the rebase replays each one, also a name renamed away later.
        tracked = _git(vault, 'ls-files', '-z', timeout=SYNC_TIMEOUT)
        replayed = _git(vault, 'log', '--format=', '--name-only', '--no-renames', '-z', target + '..HEAD', '--',
                        timeout=SYNC_TIMEOUT)
        for listed in (tracked, replayed):
            if listed.returncode != 0:
                raise DevicesError('cannot inspect incoming changes: ' + _short_err(listed))
        names = (tracked.stdout + '\0' + replayed.stdout).split('\0')
        spelled = {name.lower(): name for name in (item.lstrip('\n') for item in names) if name not in removed}
        for path in added:
            if spelled.setdefault(path.lower(), path) != path:
                unsafe.setdefault(path, 'case_clash')
    if landing:
        # A path this machine ignores and does not track (check-ignore skips tracked paths) would
        # replace or remove a local-only file, for example this machine's installation or its local
        # settings. That holds for a modified path too, when this machine stopped tracking it.
        ignored = _git(vault, 'check-ignore', '-z', '--stdin', stdin='\0'.join(landing) + '\0',
                       timeout=SYNC_TIMEOUT)
        if ignored.returncode not in (0, 1):
            raise DevicesError('cannot inspect incoming changes: ' + _short_err(ignored))
        for path in ignored.stdout.split('\0'):
            if path:
                unsafe.setdefault(path, 'ignored_here')
    return [{'path': path, 'reason': reason} for path, reason in sorted(unsafe.items())]


def sync_once(vault, state, *, push=False, sync_callback=None):
    """Run one bounded Git fetch/rebase + local index sync turn for `computers` level."""
    vault, state = Path(vault), Path(state)
    settings, valid = read_settings(state)
    if not valid or settings['level'] != 'computers':
        raise DevicesError('devices --sync-once requires --level computers; enable it with: '
                           'beyin.py devices --apply --level computers')
    try:
        with _sync_lock(state):
            result = _run_sync_once(vault, state, push=push, sync_callback=sync_callback)
            stash_count = _stash_count(vault, known_repo=True)
    except _BusyLockError as exc:
        result = {'status': 'busy', 'pushed': False, 'rebased': False, 'message': str(exc)}
        stash_count = _stash_count(vault)
    if stash_count:
        result['stash_count'] = stash_count
        result.setdefault('warnings', []).append(_stash_warning(stash_count))
    return result


def _dirty_result(vault, state):
    """The refusal when the work tree holds uncommitted changes, else None."""
    status_out = _git(vault, 'status', '--porcelain')
    if status_out.returncode != 0:
        raise DevicesError(_short_err(status_out))
    dirty_lines = [line.strip() for line in status_out.stdout.splitlines() if line.strip()]
    if dirty_lines:
        result = {
            'status': 'dirty_worktree',
            'dirty_files': dirty_lines[:30],
            'pushed': False,
            'rebased': False,
            'recovery_steps': [
                'Commit or stash local changes before running devices --sync-once.',
            ],
        }
        _write_last_sync(state, result)
        return result
    return None


def _run_sync_once(vault, state, *, push, sync_callback):
    comp = _computers_readiness(vault)
    if not comp['git_available']:
        raise DevicesError('git is required for devices --sync-once')
    if not comp['repository']:
        raise DevicesError('vault is not a git repository')
    if comp['in_progress_conflict']:
        conflicts = _unmerged_files(vault)
        result = {
            'status': 'conflict',
            'phase': 'preflight',
            'conflicts': conflicts,
            'pushed': False,
            'rebased': False,
            'recovery_steps': [
                'Resolve the in-progress merge or rebase conflicts before running devices --sync-once.',
                *_conflict_steps(vault),
            ],
        }
        _write_last_sync(state, result)
        return result
    if not comp['branch']:
        raise DevicesError('HEAD is detached; checkout a branch before running devices --sync-once')
    if not comp['upstream']:
        raise DevicesError('current branch has no upstream; run: ' + _upstream_step(comp['upstream_command']))

    dirty = _dirty_result(vault, state)
    if dirty:
        return dirty

    remote_cfg = _git(vault, 'config', '--get', 'branch.' + comp['branch'] + '.remote')
    remote = remote_cfg.stdout.strip() if remote_cfg.returncode == 0 and remote_cfg.stdout.strip() else comp['upstream'].split('/', 1)[0]
    fetched = _git(vault, 'fetch', '--prune', '--', remote, timeout=TRANSFER_TIMEOUT)
    if fetched.returncode == TIMED_OUT:
        # Nothing of a cut fetch is kept, so repeating this command alone would start over each time.
        raise DevicesError('git fetch did not finish within ' + str(TRANSFER_TIMEOUT) + ' s; no note was changed. '
                           'On a slow line run `git fetch` in the vault yourself, then devices --sync-once again.')
    if fetched.returncode != 0:
        raise DevicesError('git fetch failed: ' + _short_err(fetched))

    ahead_before, behind_before = _rev_counts(vault)
    rebased = False
    if behind_before > 0:
        # One resolved commit for the check and the rebase, so a fetch in between cannot slip past it.
        target_proc = _git(vault, 'rev-parse', '--verify', '@{u}^{commit}')
        target = target_proc.stdout.strip()
        if target_proc.returncode != 0 or not re.fullmatch(r'[0-9a-f]{40,64}', target):
            raise DevicesError('cannot resolve the upstream commit: ' + _short_err(target_proc))
        unsafe = _incoming_unsafe(vault, target)
        if unsafe:
            result = {
                'status': 'unsafe_incoming',
                'ahead_before': ahead_before,
                'behind_before': behind_before,
                'unsafe_paths': unsafe[:UNSAFE_LIST_LIMIT],
                'unsafe_count': len(unsafe),
                'pushed': False,
                'rebased': False,
                'message': ('The remote brings links, submodules, launch files, paths this machine keeps out of '
                            'Git or names that differ only in letter case; nothing was changed.'),
                'recovery_steps': [
                    'Inspect the incoming commits: git log --stat HEAD..@{u}',
                    'If the listed paths were not added on purpose, remove them on the device that pushed them.',
                    ('case_clash: do not delete the note. On the device that pushed it (or another that has it), git mv '
                     'it to a name that differs by more than letter case, commit and push.'),
                    ('Keep installation files, Python caches (__pycache__/, *.pyc) and Yakala .ham/ dosyalar/ '
                     'folders out of Git (docs/v3/MULTI-MACHINE.md).'),
                ],
            }
            _write_last_sync(state, result)
            return result
        rebased_proc = _git(vault, 'rebase', target, timeout=SYNC_TIMEOUT)
        if rebased_proc.returncode != 0:
            conflicts = _unmerged_files(vault)
            if not conflicts and not _in_progress_conflict(vault):
                # Git never started the rebase (a leftover index.lock, a file it cannot replace):
                # there is nothing to resolve or continue, so give Git's own reason.
                lines = [line.strip() for line in rebased_proc.stderr.splitlines()]
                reason = next((line[:400] for line in lines if line.startswith(('error:', 'fatal:'))),
                              _short_err(rebased_proc))
                try:
                    _write_last_sync(state, {'status': 'rebase_failed'})
                except OSError:
                    pass  # a full disk must not hide the reason below
                if (re.search(r'error: unable to (?:unlink|create|write)', rebased_proc.stderr)
                        and _git(vault, 'status', '--porcelain', local_only=True).stdout.strip()):
                    # Git replaced some files, then met one that is in use. A commit now would delete notes
                    # on every device. (A note edited during the fetch is refused before anything changes.)
                    raise DevicesError(
                        'git stopped halfway and left files half changed. Do not commit them: that would delete '
                        'notes on your other devices. Close the program that uses the file, or free some disk space if the disk is full. Copy any note you '
                        'edited in the last minutes to another folder. Then run `git reset --hard` to put your '
                        'last commit back. New files listed by `git status` after that came from the other '
                        'device: commit them and try again. Git said: ' + reason)
                if 'index.lock' in reason:
                    reason += ' Close other Git programs; if none is running, delete that file.'
                raise DevicesError('git rebase did not start: ' + reason)
            result = {
                'status': 'conflict',
                'phase': 'rebase',
                'ahead_before': ahead_before,
                'behind_before': behind_before,
                'conflicts': conflicts,
                'pushed': False,
                'rebased': False,
                'recovery_steps': [
                    'Resolve the listed conflict files manually without discarding either device record.',
                    _CONTINUE_REBASE,
                    'Re-run: beyin.py devices --sync-once',
                    'Or run ' + _ABORT_REBASE,
                ],
            }
            _write_last_sync(state, result)
            return result
        rebased = True

    try:
        sync_out = sync_callback() if sync_callback is not None else None
    except Exception as exc:
        result = {
            'status': 'sync_degraded',
            **_local_sync_failure(),
            'ahead_before': ahead_before,
            'behind_before': behind_before,
            'rebased': rebased,
            'pushed': False,
            'error_type': type(exc).__name__,
            # The error can contain private note contents and local paths.
            'message': 'Local index sync failed.',
        }
        _write_last_sync(state, result)
        return result
    sync_summary = _sync_summary(sync_out)
    if isinstance(sync_out, dict) and (sync_out.get('status') in ('conflict', 'degraded') or sync_out.get('conflicts')):
        result = {
            'status': 'sync_degraded',
            'ahead_before': ahead_before,
            'behind_before': behind_before,
            'rebased': rebased,
            'pushed': False,
            'sync': sync_summary,
            'recovery_steps': [
                'Run `beyin.py sync` to inspect and resolve local vault sync conflicts/warnings before pushing.',
            ],
        }
        _write_last_sync(state, result)
        return result

    ahead_after, behind_after = _rev_counts(vault)
    pushed = False
    if push and ahead_after > 0:
        target = _git(vault, 'config', '--get-all', 'branch.' + comp['branch'] + '.merge')
        branches = target.stdout.splitlines()
        if target.returncode or len(branches) != 1 or not branches[0].startswith('refs/heads/'):
            raise DevicesError('the upstream must be a single remote branch')
        pushed_proc = _git(vault, 'push', '--', remote, 'HEAD:' + branches[0], timeout=TRANSFER_TIMEOUT)
        if pushed_proc.returncode != 0:
            # A push cut at the limit was not refused, and the transfer it started can still finish.
            timed_out = pushed_proc.returncode == TIMED_OUT
            result = {
                'status': 'push_timeout' if timed_out else 'push_rejected',
                'ahead_before': ahead_before,
                'behind_before': behind_before,
                'ahead_after': ahead_after,
                'behind_after': behind_after,
                'rebased': rebased,
                'pushed': False,
                'sync': sync_summary,
                'message': _short_err(pushed_proc),
                'recovery_steps': [
                    'The remote did not refuse the push; it may still arrive. Wait a little and re-run '
                    '`beyin.py devices --sync-once --push`: up_to_date means that it arrived.',
                    'If it did not arrive, run `git push` in the vault yourself; it has no time limit.',
                ] if timed_out else [
                    'Re-run `beyin.py devices --sync-once --push` to fetch and rebase newer remote commits.',
                ],
            }
            _write_last_sync(state, result)
            return result
        pushed = True
        ahead_after, behind_after = _rev_counts(vault)

    final_status = 'synced' if (rebased or pushed) else 'up_to_date'
    result = {
        'status': final_status,
        'branch': comp['branch'],
        'upstream': comp['upstream'],
        'ahead_before': ahead_before,
        'behind_before': behind_before,
        'ahead_after': ahead_after,
        'behind_after': behind_after,
        'rebased': rebased,
        'pushed': pushed,
    }
    if sync_summary is not None:
        result['sync'] = sync_summary
    _write_last_sync(state, result)
    return result
