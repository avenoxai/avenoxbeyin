"""scheduled-check (#267): sync then doctor for an OS scheduler the user sets up themselves.

No model call, no service installed, nothing repaired. Everything this writes lives in the
machine-local runtime state, never in the vault: a record synced through git or iCloud would
reach another machine whose health it does not describe. Files:

- `scheduled-check.json`: the last run (status, issue kinds with counts, notification bookkeeping).
- `scheduled-check.lock`: an OS advisory lock (flock / msvcrt, the `_portalock` primitive, inline
  as in beyin_v3_compact because the installer ships only beyin_v3* modules), released by the OS
  when the run ends or dies, so there is no stale lock to reclaim. The file stays; unlinking a
  held advisory-lock file lets a later run lock a new inode while the first still owns the old one.
- `scheduled-notice.json`: one line for the next session start. It is written whenever a run
  turns to needs attention (and at each weekly reminder), with or without a notification:
  whether an OS notification was really seen cannot be known (osascript returns 0 under Focus,
  a Windows toast can drop silently), so the notification is an extra channel, never the only
  one. The first session that claims the line says it once; a healthy run takes it back.
  It also carries the open topics of Threads.md that got no new date for two weeks (#1401), as
  counts and at most every REMIND_SECONDS. That is a reminder, never an issue: it changes neither
  the status nor the exit code and sends no OS notification.

The notification is opt-in (`scheduled-check --notify`) and uses only what the platform ships:
Windows PowerShell 5.1 toast on Windows, osascript on macOS, notify-send on Linux. It fires on
a state change (healthy -> needs attention, needs attention -> healthy), when a kind of issue
nobody was told about joins an open problem and, while a problem lasts, once more every
REMIND_SECONDS. Its text is built from fixed phrases and counts only,
never a note title, path or project name: the corner of a shared screen is not a private place.
The text reaches the notifier as an argument, never through a shell.
"""
import base64
import calendar
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
try:
    from beyin_v3_files import remove_file, replace_file, write_file
except ImportError:  # no beyin_v3_files.py beside this file (interrupted update, rollback)
    from os import replace as replace_file

    def remove_file(path):
        Path(path).unlink(missing_ok=True)

    def write_file(path, data, **_):
        from beyin_v3_update import atomic
        atomic(path, data)

RECORD_FILE = 'scheduled-check.json'
LOCK_FILE = 'scheduled-check.lock'
NOTICE_FILE = 'scheduled-notice.json'
REMIND_SECONDS = 7 * 86400
STEP_TIMEOUT = 900
NOTIFY_TIMEOUT = 30
MAX_FILE_BYTES = 16384
TITLE = 'Avenox Beyin'
# 0 ok, 1 the check itself failed, 3 another run holds the lock, 4 needs attention.
# 2 stays argparse's usage error: a typo in the scheduler command must never read as "attention".
EXIT_CODES = {'ok': 0, 'error': 1, 'already_running': 3, 'needs_attention': 4}
STATUSES = ('ok', 'needs_attention', 'error')
ISSUE_LABELS = (('sync_conflict', 'sync cakismasi'), ('sync_degraded', 'sync uyarisi'),
                ('hook', 'hook uyarisi'), ('skill_or_instruction', 'skill/talimat cakismasi'),
                ('managed_files', 'yonetilen dosya farki'), ('damaged_files', 'bozuk dosya'),
                ('index_rebuilt', 'yeniden kurulan arama dizini'),
                ('task', 'gorev kaydi sorunu'), ('validity', 'gecerlilik sorunu'))
ISSUE_KINDS = tuple(kind for kind, _ in ISSUE_LABELS)
DELIVERIES = ('shown', 'failed', 'unavailable')
THREAD_COUNTS = ('open', 'stale', 'undated', 'days')


def _utc(seconds):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(seconds))


def _seconds(text):
    return calendar.timegm(time.strptime(text, '%Y-%m-%dT%H:%M:%SZ'))


def _read(path):
    """A small JSON object from the state, or None when it is missing or unusable."""
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open('rb') as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            return None
        value = json.loads(data.decode('utf-8'))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _write(path, value):
    path = Path(path)
    if path.is_symlink():
        raise OSError(path.name + ' must be a regular file')
    write_file(path, (json.dumps(value, ensure_ascii=True, indent=2) + '\n').encode('utf-8'))


def _lock(handle):
    """True when this process now holds the run lock; False when another run holds it."""
    try:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def issues(sync_result, doctor_result):
    """{kind: count} from the sync and doctor JSON; kinds and numbers only, never a path."""
    found = {}
    sync_status = sync_result.get('status')
    if sync_status == 'conflict':
        found['sync_conflict'] = max(1, len(sync_result.get('conflicts') or []))
    elif sync_status == 'degraded':
        found['sync_degraded'] = max(1, len(sync_result.get('warnings') or []))
    if ((doctor_result.get('hook_paths') or {}).get('status') == 'stale' or doctor_result.get('hook-error.json')
            or doctor_result.get('hook_registrations_missing')):
        found['hook'] = 1
    count = len(doctor_result.get('skill_conflicts') or []) + len(doctor_result.get('instruction_conflicts') or [])
    if count:
        found['skill_or_instruction'] = count
    changes = (doctor_result.get('katman') or {}).get('degisen_yonetilen')
    if changes:
        found['managed_files'] = len(changes)
    if sync_result.get('index_rebuilt'):
        found['index_rebuilt'] = 1  # repaired, and still said once: a disk that damages files must not go unseen
    damaged = doctor_result.get('damaged_files')
    if damaged:
        found['damaged_files'] = len(damaged)
    for kind, key, value in (('task', 'task_completion', 'strict_issue_count'),
                             ('validity', 'validity', 'ignored_rejection_count')):
        report = doctor_result.get(key) or {}
        count = (report.get(value) or 0) + (1 if report.get('error') else 0)
        if count:
            found[kind] = count
    return found


def thread_counts(vault, state, now):
    """Counts from triage's own scan of Threads.md: never a title, a date or a path. A topic without a
    readable date is counted apart, so "0 stale" does not pass for "all current"."""
    try:
        from beyin_v3_triage import scan_stale_threads
        report = scan_stale_threads(Path(vault), now, state=Path(state))
    except Exception:  # a reminder must never fail the health check
        return {'status': 'unavailable'}
    if report['status'] != 'ok':
        return {'status': report['status']}  # off, absent or unavailable: unknown is not zero
    return {'status': 'ok', 'open': report['open_count'], 'stale': report['stale_count'],
            'undated': report['undated_count'], 'days': report['stale_days_threshold']}


def known_thread_counts(value):
    """The counts of a record, or None: only this module's own numbers pass on."""
    if not isinstance(value, dict):
        return None
    counts = {key: value.get(key) for key in THREAD_COUNTS}
    return counts if all(type(count) is int and 0 <= count < 10 ** 6 for count in counts.values()) else None


def thread_message(counts):
    return ('Beyin: ' + str(counts['stale']) + ' acik konuda en az ' + str(counts['days']) + ' gundur yeni tarih yok (toplam ' +
            str(counts['open']) + ', tarihsiz ' + str(counts['undated']) + ') - ayrinti: beyin.py triage')


def message(status, found, reminder=False):
    """The notification text: issue kinds and counts, never a note title or a path."""
    if status == 'ok':
        return 'Beyin: sorunlar giderildi, kasa saglikli.'
    parts = [label + ' (' + str(found[kind]) + ')' for kind, label in ISSUE_LABELS if kind in found]
    return ('Beyin' + (' (hatirlatma)' if reminder else '') + ': ' +
            (', '.join(parts) or 'kontrol gerektiren bir sorun') + ' - ayrinti: beyin.py doctor')


TOAST_SCRIPT = (
    "param($Title, $Text)\n"
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null\n"
    "$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02)\n"
    "$nodes = $xml.GetElementsByTagName('text')\n"
    "$nodes.Item(0).AppendChild($xml.CreateTextNode($Title)) > $null\n"
    "$nodes.Item(1).AppendChild($xml.CreateTextNode($Text)) > $null\n"
    "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'\n"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show("
    "[Windows.UI.Notifications.ToastNotification]::new($xml))\n")


def _windows_powershell():
    root = os.environ.get('SystemRoot') or os.environ.get('SYSTEMROOT') or r'C:\Windows'
    return os.path.join(root, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')


def _encoded(script, *arguments):
    """-EncodedCommand value running `script` (a param() block) with `arguments` as literals."""
    for value in arguments:
        if not value.isascii() or not value.isprintable():
            # Outside printable ASCII PowerShell also reads typographic quotes as quote marks.
            raise ValueError('notification text must be printable ASCII')
    literals = ' '.join("'" + value.replace("'", "''") + "'" for value in arguments)
    command = '& {\n' + script + '} ' + literals + '\nexit $LASTEXITCODE'
    return base64.b64encode(command.encode('utf-16le')).decode('ascii')


def notify_command(text, platform=None):
    """(argv, extra environment) for the platform's own notifier, or None when there is none."""
    platform = sys.platform if platform is None else platform
    if platform == 'win32':
        # Windows PowerShell 5.1 (absolute launcher, as in the hook commands): pwsh 7 has no WinRT
        # toast types. PowerShell 5.1 takes no arguments after -EncodedCommand, so, as the hook
        # commands do, the script block receives them as single-quoted literals inside the
        # encoded command: a quoted literal is never parsed, and the text is ASCII by construction.
        return [_windows_powershell(), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                _encoded(TOAST_SCRIPT, TITLE, text)], {}
    if platform == 'darwin':
        return (['/usr/bin/osascript', '-e', 'on run argv', '-e',
                 'display notification (item 2 of argv) with title (item 1 of argv)', '-e', 'end run', TITLE, text], {})
    executable = shutil.which('notify-send')
    if executable is None:
        return None
    return [executable, '--app-name=' + TITLE, TITLE, text], {}


def show(text, platform=None):
    """'shown', 'failed' (the notifier ran and refused) or 'unavailable' (no notifier here)."""
    try:
        command = notify_command(text, platform)
    except ValueError:
        return 'failed'
    if command is None:
        return 'unavailable'
    argv, extra = command
    options = {'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL,
               'timeout': NOTIFY_TIMEOUT, 'env': dict(os.environ, **extra)}
    if os.name == 'nt':
        options['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        return 'shown' if subprocess.run(argv, **options).returncode == 0 else 'failed'
    except FileNotFoundError:
        return 'unavailable'
    except (OSError, subprocess.SubprocessError):
        return 'failed'


def _due(last, now):
    """True when something was never said, or last said REMIND_SECONDS ago or more (or in the future)."""
    try:
        since = now - _seconds(last) if isinstance(last, str) else None
    except ValueError:
        since = None
    return since is None or not 0 <= since < REMIND_SECONDS


def told_kinds(previous):
    """The issue kinds the user was told about. An older release's record has no such list: its last run stands in."""
    told = previous.get('told_issues', previous.get('issues'))
    kinds = {kind for kind in ISSUE_KINDS if isinstance(told, (list, dict)) and kind in told}
    # A conflict or a damaged index also fails the sync of the hooks, which leaves hook-error.json: one fault, said once.
    return kinds | {'hook'} if kinds & {'sync_conflict', 'damaged_files'} else kinds


def decide(previous, status, now, found=()):
    """(text or None, reminder): what to tell the user for this run, given the last record.

    The last status the user was told about starts as healthy, so a first run that finds a
    problem says so and a first healthy run stays quiet. A failed check changes nothing.
    A kind that heals and comes back while another stays open is not new until the next reminder.
    """
    told = previous.get('told_status') if previous.get('told_status') in STATUSES else 'ok'
    if status == 'needs_attention':
        if told != 'needs_attention' or set(found) - told_kinds(previous):
            return 'attention', False
        if _due(previous.get('told_at'), now):
            return 'attention', True
    elif status == 'ok' and told == 'needs_attention':
        return 'recovered', False
    return None, False


def run(vault, state, cli, notify=False, now=None, display=None):
    """(record, exit code). Runs `sync` then `doctor` as child processes of the same CLI, so the
    report is exactly what `doctor` prints by hand; the record goes to the runtime state."""
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    lock = state / LOCK_FILE
    if lock.is_symlink():
        raise OSError(LOCK_FILE + ' must be a regular file')
    with lock.open('a+b') as handle:
        if not _lock(handle):
            return {'status': 'already_running'}, EXIT_CODES['already_running']
        started = time.time() if now is None else now
        previous = _read(state / RECORD_FILE) or {}
        record = {'schema': 1, 'started_at': _utc(started)}
        try:
            outputs = {}
            for command in ('sync', 'doctor'):
                ran = subprocess.run([sys.executable, str(cli), '--vault', str(vault), '--state', str(state), command],
                                     capture_output=True, text=True, encoding='utf-8', timeout=STEP_TIMEOUT,
                                     stdin=subprocess.DEVNULL)
                if ran.returncode and command == 'doctor':
                    raise RuntimeError(command + ' exited ' + str(ran.returncode))
                # A damaged index stops sync; doctor still runs and names the file.
                outputs[command] = {'status': 'error'} if ran.returncode else json.loads(ran.stdout)
            if outputs['sync'].get('status') == 'error' and not outputs['doctor'].get('damaged_files'):
                raise RuntimeError('sync failed')
            record['sync_status'] = outputs['sync'].get('status')
            record['doctor_status'] = outputs['doctor'].get('status')
            record['issues'] = issues(outputs['sync'], outputs['doctor'])
            attention = record['doctor_status'] == 'needs_attention' or bool(record['issues'])
            record['status'] = 'needs_attention' if attention else 'ok'
        except Exception as exc:  # the record says why; a failed check is never reported as healthy
            record['status'] = 'error'
            # The type only: a child's message can quote a note path.
            record['error'] = type(exc).__name__
        record['finished_at'] = _utc(time.time() if now is None else now)
        for key in ('told_status', 'told_at', 'told_issues', 'threads_told_at'):
            if key in previous:
                record[key] = previous[key]
        record['notify'] = bool(notify)
        waiting = _read(state / NOTICE_FILE) or {}
        notice = dict(waiting)
        if record['status'] != 'error':
            record['threads'] = thread_counts(vault, state, started)
            counts = known_thread_counts(record['threads'])
            if counts and not counts['stale']:
                notice.pop('threads', None)  # an unsaid reminder that no longer holds
            elif counts and ('threads' in notice or _due(previous.get('threads_told_at'), started)):
                notice['threads'] = thread_message(counts)
                record['threads_told_at'] = record['finished_at']
        kind, reminder = decide(previous, record['status'], started, record.get('issues', ()))
        if kind:
            text = message(record['status'], record.get('issues', {}), reminder)
            record['told_status'] = record['status']
            record['told_at'] = record['finished_at']
            known = told_kinds(previous) if kind == 'attention' and not reminder else set()
            record['told_issues'] = sorted(known | set(record['issues']))
            # The session line is the channel that always works; a recovery takes back an unsaid one.
            if kind == 'attention':
                notice['text'] = text
            else:
                notice.pop('text', None)
            if notify:
                delivery = (display or show)(text)
                record['notification'] = delivery if delivery in DELIVERIES else 'failed'
        if notice != waiting:
            if 'text' in notice or 'threads' in notice:
                _write(state / NOTICE_FILE, dict(notice, schema=1, at=record['finished_at']))
            else:
                remove_file(state / NOTICE_FILE)
        _write(state / RECORD_FILE, record)
        # A timestamp rounded to a second cannot tell whether this run queued a
        # notice: repeated checks may finish in the same second, and a session
        # may already have consumed the previous notice. Report the actual
        # pending state without adding another persisted setting.
        result = dict(record, session_notice_pending='text' in (_read(state / NOTICE_FILE) or {}))
        return result, EXIT_CODES[record['status']]


def doctor(state, now=None):
    """The last run for doctor, with its age. Only known fields of known types pass: the file
    is in the user's state folder and a hand edit must not inject text into doctor."""
    path = Path(state) / RECORD_FILE
    if not path.exists() and not path.is_symlink():
        return {'status': 'never_run'}
    record = _read(path)
    try:
        if record is None or record.get('status') not in STATUSES:
            raise ValueError('shape')
        finished = _seconds(record['finished_at'])
        shown = {'status': record['status'], 'finished_at': record['finished_at'],
                 'age_hours': max(0, int(((time.time() if now is None else now) - finished) // 3600)),
                 'notify': record.get('notify') is True}
    except (ValueError, KeyError, TypeError):
        return {'status': 'unreadable'}
    found = record.get('issues')
    if isinstance(found, dict):
        shown['issues'] = {kind: count for kind, count in found.items()
                           if kind in ISSUE_KINDS and type(count) is int and 0 < count < 10 ** 6}
    counts = known_thread_counts(record.get('threads'))
    if counts:
        shown['threads'] = counts
    if record.get('error') in ('RuntimeError', 'ValueError', 'TimeoutExpired', 'OSError', 'JSONDecodeError'):
        shown['error'] = record['error']
    elif record['status'] == 'error':
        shown['error'] = 'other'
    if record.get('notification') in DELIVERIES:
        shown['notification'] = record['notification']
    last = record.get('told_at')
    if isinstance(last, str):
        try:
            _seconds(last)
            shown['told_at'] = last
        except ValueError:
            pass
    return shown


def session_notice(state):
    """The line for a run that found a problem, and the one about quiet topics; said by one session, once.

    The notice is claimed by renaming it first, so two sessions opening together cannot both
    print it. Only a text this module wrote passes (ASCII, one line, bounded)."""
    path = Path(state) / NOTICE_FILE
    claimed = Path(state) / ('.scheduled-notice-' + str(os.getpid()) + '-' + str(time.monotonic_ns()))
    try:
        if path.is_symlink():
            return ''
        replace_file(path, claimed)
    except OSError:
        return ''
    try:
        value = _read(claimed) or {}
    finally:
        remove_file(claimed)
    lines = ''
    for key, lead in (('text', 'Zamanlanmis denetim dikkat gerektiren bir sonuc buldu; kullaniciya soyle: '),
                      ('threads', 'Zamanlanmis denetim acik konulari saydi; kullaniciya soyle, sormadan konu kapatma: ')):
        text = value.get(key)
        if isinstance(text, str) and text.startswith('Beyin') and len(text) <= 300 \
                and text.isascii() and '\n' not in text and '\r' not in text:
            lines += lead + text + '\n'
    return lines
