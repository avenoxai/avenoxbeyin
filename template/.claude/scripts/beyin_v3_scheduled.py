"""Run sync and doctor for the OS scheduler. Keep all state local to this machine.

Never unlink the advisory lock. Another run could lock a different inode.
A notification can disappear silently, so queue a session notice even with --notify.
Only fixed phrases and counts may appear on a shared screen. Stale threads get
a weekly session reminder without a notification or change of exit status.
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
NOTICE_LOCK = 'scheduled-notice.lock'
REMIND_SECONDS = 7 * 86400
STEP_TIMEOUT = 900
NOTIFY_TIMEOUT = 30
MAX_FILE_BYTES = 16384
TITLE = 'Avenox Beyin'
REMINDER_PREFIX = 'Beyin (hatirlatma): '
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
    if path.is_symlink():
        raise OSError(path.name + ' must be a regular file')
    write_file(path, (json.dumps(value, ensure_ascii=True, indent=2) + '\n').encode('utf-8'))


def _lock(handle):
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
    status = sync_result.get('status')
    if status in ('conflict', 'degraded'):
        key = 'conflicts' if status == 'conflict' else 'warnings'
        found['sync_' + status] = max(1, len(sync_result.get(key) or []))
    if ((doctor_result.get('hook_paths') or {}).get('status') == 'stale' or doctor_result.get('hook-error.json')
            or doctor_result.get('hook_registrations_missing')):
        found['hook'] = 1
    found['skill_or_instruction'] = sum(len(doctor_result.get(key) or ())
                                        for key in ('skill_conflicts', 'instruction_conflicts'))
    found['managed_files'] = len((doctor_result.get('katman') or {}).get('degisen_yonetilen') or ())
    # Repaired, and still said once: a disk that damages files must not go unseen.
    found['index_rebuilt'] = int(bool(sync_result.get('index_rebuilt')))
    found['damaged_files'] = len(doctor_result.get('damaged_files') or ())
    for kind, key, value in (('task', 'task_completion', 'strict_issue_count'),
                             ('validity', 'validity', 'ignored_rejection_count')):
        report = doctor_result.get(key) or {}
        found[kind] = (report.get(value) or 0) + int(bool(report.get('error')))
    return {kind: count for kind, count in found.items() if count}


def thread_counts(vault, state, now):
    """Topics without a readable date are counted apart, so "0 stale" does not pass for "all current"."""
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
    if isinstance(value, dict):
        counts = {key: value.get(key) for key in THREAD_COUNTS}
        if all(type(n) is int and 0 <= n < 10 ** 6 for n in counts.values()):
            return counts
    return None


def thread_message(counts):
    return ('Beyin: ' + str(counts['stale']) + ' acik konuda en az ' + str(counts['days']) + ' gundur yeni tarih yok (toplam ' +
            str(counts['open']) + ', tarihsiz ' + str(counts['undated']) + ') - ayrinti: beyin.py triage')


def message(status, found, reminder=False):
    if status == 'ok':
        return 'Beyin: sorunlar giderildi, kasa saglikli.'
    parts = [label + ' (' + str(found[kind]) + ')' for kind, label in ISSUE_LABELS if kind in found]
    return ((REMINDER_PREFIX if reminder else 'Beyin: ') +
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
    # PowerShell treats typographic quotes as quote marks too.
    if any(not value.isascii() or not value.isprintable() for value in arguments):
        raise ValueError('notification text must be printable ASCII')
    literals = ' '.join("'" + value.replace("'", "''") + "'" for value in arguments)
    # Without Stop a WinRT error is only printed and PowerShell still exits 0.
    command = "$ErrorActionPreference = 'Stop'\n& {\n" + script + '} ' + literals + '\nexit $LASTEXITCODE'
    return base64.b64encode(command.encode('utf-16le')).decode('ascii')


def notify_command(text, platform=None):
    platform = sys.platform if platform is None else platform
    if platform == 'win32':
        # WinRT needs Windows PowerShell 5.1. Encode arguments as literals.
        return [_windows_powershell(), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                _encoded(TOAST_SCRIPT, TITLE, text)], {}
    if platform == 'darwin':
        return (['/usr/bin/osascript', '-e', 'on run argv', '-e',
                 'display notification (item 2 of argv) with title (item 1 of argv)', '-e', 'end run', TITLE, text], {})
    executable = shutil.which('notify-send')
    return ([executable, '--app-name=' + TITLE, TITLE, text], {}) if executable is not None else None


def show(text, platform=None):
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
    try:
        return not isinstance(last, str) or not 0 <= now - _seconds(last) < REMIND_SECONDS
    except ValueError:
        return True


def told_kinds(previous):
    told = previous.get('told_issues', previous.get('issues'))
    kinds = {kind for kind in ISSUE_KINDS if isinstance(told, (list, dict)) and kind in told}
    # A conflict or a damaged index also fails the sync of the hooks, which leaves hook-error.json: one fault, said once.
    return kinds | {'hook'} if kinds & {'sync_conflict', 'damaged_files'} else kinds


def decide(previous, status, now, found=()):
    """Announce changes, new issue kinds and weekly reminders. Errors preserve the last notice."""
    told = previous.get('told_status')
    if status == 'needs_attention':
        if told != 'needs_attention' or set(found) - told_kinds(previous):
            return 'attention', False
        if _due(previous.get('told_at'), now):
            return 'attention', True
    elif status == 'ok' and told == 'needs_attention':
        return 'recovered', False
    return None, False


def _notice_lock(state):
    # Separate from the potentially long sync, doctor and desktop notification.
    path = Path(state) / NOTICE_LOCK
    if path.is_symlink():
        raise OSError(NOTICE_LOCK + ' must be a regular file')
    return path.open('a+b')


def _refresh_notice(state, previous, record, started, kind, text):
    # A session may have taken the old line during the checks. Only refresh
    # what is still pending, with no claim between the read and the write.
    with _notice_lock(state) as queue:
        deadline = time.monotonic() + 2
        while not _lock(queue):
            if time.monotonic() >= deadline:
                raise OSError('scheduled notice is busy')
            time.sleep(0.01)
        waiting = _read(state / NOTICE_FILE) or {}
        notice = dict(waiting)
        counts = known_thread_counts(record.get('threads'))
        refresh_threads = False
        if counts and not counts['stale']:
            notice.pop('threads', None)
        elif counts and ('threads' in notice or _due(previous.get('threads_told_at'), started)):
            notice['threads'] = thread_message(counts)
            refresh_threads = True
        if kind == 'attention':
            notice['text'] = text
        elif kind == 'recovered':
            notice.pop('text', None)
        elif record['status'] == 'needs_attention' and isinstance(notice.get('text'), str):
            reminder = notice['text'].startswith(REMINDER_PREFIX)
            notice['text'] = message(record['status'], record['issues'], reminder)
        if notice != waiting:
            if 'text' in notice or 'threads' in notice:
                _write(state / NOTICE_FILE, dict(notice, schema=1, at=record['finished_at']))
            else:
                remove_file(state / NOTICE_FILE)
        if refresh_threads:
            record['threads_told_at'] = record['finished_at']
        return 'text' in notice


def run(vault, state, cli, notify=False, now=None, display=None):
    """Return the run record and scheduler exit code."""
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
        retained = ('told_status', 'told_at', 'told_issues', 'threads_told_at')
        record.update((key, previous[key]) for key in retained if key in previous)
        record['notify'] = bool(notify)
        if record['status'] != 'error':
            record['threads'] = thread_counts(vault, state, started)
        kind, reminder = decide(previous, record['status'], started, record.get('issues', ()))
        text = message(record['status'], record.get('issues', {}), reminder) if kind else None
        try:
            pending = _refresh_notice(state, previous, record, started, kind, text)
        except OSError:
            # Leave the previous delivery timestamps intact so the next run can retry.
            record.update(status='error', error='OSError')
            _write(state / RECORD_FILE, record)
            return dict(record, session_notice_pending=False), EXIT_CODES['error']
        if kind:
            record['told_status'] = record['status']
            record['told_at'] = record['finished_at']
            known = told_kinds(previous) if kind == 'attention' and not reminder else set()
            record['told_issues'] = sorted(known | set(record['issues']))
            if notify:
                delivery = (display or show)(text)
                record['notification'] = delivery if delivery in DELIVERIES else 'failed'

        _write(state / RECORD_FILE, record)
        # A session may have claimed the queued line during desktop delivery.
        result = dict(record, session_notice_pending=pending and os.path.isfile(state / NOTICE_FILE))
        return result, EXIT_CODES[record['status']]


def doctor(state, now=None):
    """Expose only known fields of known types, even after hand edits."""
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
    """Claim by rename so simultaneous sessions cannot say the same line twice."""
    path = Path(state) / NOTICE_FILE
    claimed = Path(state) / ('.scheduled-notice-' + str(os.getpid()) + '-' + str(time.monotonic_ns()))
    try:
        if path.is_symlink() or not path.is_file():
            return ''
        with _notice_lock(state) as queue:
            if not _lock(queue):  # Never delay SessionStart. The line is still queued.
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
