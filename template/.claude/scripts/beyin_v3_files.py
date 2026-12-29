"""Atomic writes and file diagnostics. Also loaded by path by the standalone installer."""
from contextlib import contextmanager
import errno
from functools import wraps
import json
import os
from pathlib import Path
import re
import stat
import time

WAITS = (0.015, 0.03, 0.06, 0.12, 0.24, 0.48)  # seconds between the attempts; under one second in all


def sqlite_uri(path, mode='ro'):
    """The address of an absolute path for sqlite3.connect(uri=True). Path.as_uri loads an address parser for
    this in every hook process, from Python 3.14 on the whole HTTP client. SQLite needs only these three quoted."""
    text = path.as_posix().replace('%', '%25').replace('?', '%3f').replace('#', '%23')
    return 'file://' + '/' * (not text.startswith('/')) + text + '?mode=' + mode


def _read_only(path):
    """True only for a file that carries the Windows read-only attribute.

    Read from the file's own attributes: os.access also answers False for a target it cannot
    query at all, such as one pending deletion, and that one is worth a retry.
    """
    try:
        return bool(os.stat(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
    except (OSError, AttributeError):
        return False


def _patiently(operation, *paths, waits=WAITS, recheck=None):
    """Run a rename or a removal; wait only while Windows says that another program holds the file.

    A POSIX PermissionError is a real refusal and is raised at once, as is any other error and
    WinError 5 for a read-only target, which no wait will lift (#230). A caller that looked at the file
    before it asked passes `recheck`: it looks again after each wait and raises when somebody saved meanwhile.
    """
    for attempt, wait in enumerate((*waits, None)):
        looking = attempt > 0 and recheck is not None
        try:
            if looking:
                recheck()
                looking = False
            return operation(*paths)
        except PermissionError as exc:  # while looking: the file cannot even be read yet
            if os.name != 'nt' or not looking and getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            read_only = _read_only(paths[-1])
            if read_only or wait is None:
                exc.strerror = ('Dosya salt okunur; bu işareti kaldırıp yeniden deneyin' if read_only else
                                'Dosyayı başka bir program kullanıyor olabilir (virüs tarayıcı, OneDrive, açık '
                                'bir düzenleyici); biraz sonra yeniden deneyin')
                raise
        time.sleep(wait)


def replace_file(source, destination, waits=WAITS, recheck=None):
    _patiently(os.replace, source, destination, waits=waits, recheck=recheck)


def rename_file(source, destination):
    _patiently(os.rename, source, destination)


def remove_file(path, waits=WAITS, recheck=None):
    def look():
        if os.path.lexists(path):  # gone meanwhile: what the caller wanted
            recheck()
    try:
        _patiently(os.unlink, path, waits=waits, recheck=recheck and look)
    except FileNotFoundError:
        pass


def write_file(path, data, *, mode=None, durable=True, waits=WAITS, before_replace=None, keep_edits=False):
    """Give `path` exactly the bytes `data`: a reader, a full disk or a kill sees the old file or the new one.

    The bytes go to a temporary file in the same folder, which then takes the name. The file keeps its
    permissions; a new one is private. `mode` sets them instead. A link at `path` is replaced, not
    followed: resolve the path first to keep it. durable=False skips the disk flush, for a cache or
    marker that can be made again; waits=() gives up at once, where a prompt is waiting.
    before_replace(temporary) is the caller's last look, repeated after each wait; it may raise.
    keep_edits=True is that look for a settings file: what somebody saves during the wait stays.
    """
    path = os.fspath(path)
    if keep_edits:
        def content():
            try:
                with open(path, 'rb') as stream:
                    return stream.read()
            except FileNotFoundError:
                return None
        before = content()

        def before_replace(_):
            if content() != before:
                raise OSError(errno.EBUSY, 'Dosya bu sırada değişti ve olduğu gibi bırakıldı; yeniden deneyin', path)
    folder = os.path.dirname(path) or os.curdir
    # The retention sweep removes this exact name when a killed process left it behind.
    temporary = os.path.join(folder, '.beyin-' + os.urandom(4).hex())
    if mode is None:
        try:
            info = os.lstat(path)
            mode = stat.S_IMODE(info.st_mode) & 0o777 if stat.S_ISREG(info.st_mode) else 0o600
        except OSError:
            mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    created = False
    try:
        descriptor = os.open(temporary, flags, 0o600)
        created = True
        try:
            opened = os.fdopen(descriptor, 'wb')
        except BaseException:
            os.close(descriptor)
            raise
        with opened as out:
            out.write(data)
            if durable:
                out.flush()
                try:
                    os.fsync(out.fileno())
                except OSError as exc:  # a volume that has no flush; a full disk is still an error
                    if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                        raise
        if os.name != 'nt' and mode != 0o600:  # Windows would only mark the temporary file read-only
            try:
                os.chmod(temporary, mode)
            except OSError:
                pass  # a volume without permissions; the file is private there or as open as every other
        if before_replace is not None:
            before_replace(temporary)
        replace_file(temporary, path, waits, before_replace and (lambda: before_replace(temporary)))
    except BaseException as exc:
        if created:
            try:
                remove_file(temporary)
            except OSError:
                pass  # held open as well; the retention sweep takes it
        if isinstance(exc, OSError) and exc.errno is not None and exc.filename in (None, temporary):
            exc.filename = path  # the person knows this file, not the temporary one
            if exc.filename2 is not None:
                del exc.filename2
        raise
    if durable and os.name != 'nt':  # the new name itself survives a power loss; Windows has no such call
        try:
            descriptor = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            pass


SUFFIXES = ('.json', '.jsonl', '.enabled', '.sqlite3', '.toml', '.yaml', '.md', '.txt', '.zip')  # an OSError's file
LIMIT = 4 << 20  # bytes a settings file may have; the RECORDS below hold copies of whole files
RECORDS = ('v3-install.json', 'last-update.json', 'update-journal.json')

CONTENT = ('boş', 'UTF-8', 'beklenenden', 'geçerli JSON', 'git ')  # what _inspect finds in a file it could read
NO_ACCESS = 'okunamadı: okuma izni yok'
SPECIAL = 'normal bir dosya değil'
INPUT = 'Girdiyi düzeltip komutu yeniden çalıştırın.'
RETRY = 'Dosyayı düzeltin ya da yedeğinden geri yükleyin, sonra komutu yeniden çalıştırın.'
DEFAULTS = 'Dosyayı düzeltin ya da başka bir yere taşıyın; dosya yokken varsayılan ayar geçerlidir.'
REBUILT = 'Dosyayı başka bir yere taşıyıp komutu yeniden çalıştırın; Beyin onu yeniden yazar.'
UPDATE = "Beyin'i güncelleyin: beyin.py update"
REINSTALL = ('Dosyayı başka bir yere taşıyın, sonra resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault ve '
             '--state ile çalıştırın; notlarınıza dokunmaz.')
# Only suggest moving files whose absence cannot silently disable a policy.
# Only files whose absence is safe get a step that moves them away. A policy file (projects, remote,
# parts, exclusions, workspaces) stays with RETRY: without it, what it held back would be let go.
STEPS = {
    **dict.fromkeys((
        '.beyin-note-language.json', '.beyin-daily-layout.json', '.beyin-person-template.json',
        'query-aliases.json', 'parallel-sessions.json', 'context-dedupe.json', 'project-context.json',
        'companion-context.json', 'companion-limits.json', 'context-fill.json', 'context-share.json',
        'hygiene.json', 'inbox-report.json', 'jev.json', 'mutation-queue-settings.json',
    ), DEFAULTS),
    **dict.fromkeys(('chat-trace-sessions', 'receipt-gaps.json', 'update-lock.sqlite3',
                     'hook-health.json', 'hook-error.json'), REBUILT),
    'chat-trace.json': 'Dosyayı başka bir yere taşıyın; dosya yokken kayıt kapalıdır, açmak için: beyin.py chat-trace on',
    'note-usage.sqlite3': 'Dosyayı başka bir yere taşıyın; sayaçlar yeni oturumlarla baştan başlar, notlarınız etkilenmez.',
    'release-preferences.json': ('Dosyayı düzeltin ya da başka bir yere taşıyıp bildirimi yeniden seçin: '
                                 'beyin.py preferences --update-notifications off (ya da on).'),
    '.beyin-preferences.json': ('Dosyayı başka bir yere taşıyın, sonra varsayılan ayarları yazın: '
                                'beyin.py preferences --profile normal'),
    'chat-trace-backfill.json': 'Dosyayı düzeltin ya da başka bir yere taşıyın; Beyin yenisini başlatır.',
    'kapi.json': 'Dosyayı başka bir yere taşıyın, sonra proje klasörlerinizi yeniden bağlayın: beyin.py bagla',
    '.beyin-runtime.json': REINSTALL,
    '.beyin-version': REINSTALL,
    'v3-install.json': 'Dosyayı yedeğinden geri yükleyin. Yedek yoksa: ' + REINSTALL,
    'update-journal.json': ('Dosyayı yedeğinden geri yükleyin. Yedek yoksa dosyayı başka bir yere taşıyıp yarım kalan sürümün '
                            'kurucusunu (scripts/install_v3.py) aynı --vault ve --state ile çalıştırın.'),
    'memory.sqlite3': 'Dosyayı başka bir yere taşıyın, sonra beyin.py sync ve beyin.py sync --recover-views çalıştırın; indeks notlarınızdan yeniden kurulur.',
}


@contextmanager
def about(path):
    try:
        yield
    except Exception as exc:
        if getattr(exc, 'beyin_file', None) is None:  # the innermost block knows best
            exc.beyin_file = os.fspath(path)
        raise


def names_file(name):
    """Decorator for a reader whose first argument is the folder that holds the file `name`."""
    def decorate(read):
        @wraps(read)
        def named(*args, **kwargs):
            with about(os.path.join([*args, *kwargs.values()][0], name)):
                return read(*args, **kwargs)
        return named
    return decorate


def _inspect(path):
    whole = path.endswith((*RECORDS, '.jsonl'))
    try:
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            return 'bir dosya değil, klasör', None
        if not stat.S_ISREG(mode):
            return SPECIAL, None
        with open(path, 'rb') as stream:
            raw = stream.read(-1 if whole else LIMIT + 1)
    except PermissionError:
        return NO_ACCESS, None
    except OSError:
        return 'okunamadı', None
    if not raw.strip() and not path.endswith('.enabled'):
        return 'boş', None
    if not path.lower().endswith(('.json', '.jsonl', '.txt', '.md', '.toml', '.beyin-version')):
        return None, None
    if len(raw) > LIMIT and not whole:
        return 'beklenenden çok büyük', None
    try:
        text = raw.decode('utf-8-sig')
        return None, json.loads(text) if path.lower().endswith('.json') else None
    except UnicodeDecodeError:
        return 'UTF-8 kodlamasında değil', None
    except json.JSONDecodeError as exc:
        if re.search(r'^(<{7}|>{7})(?: |\r?$)', text, re.M):
            return 'git çakışma işaretleri içeriyor (<<<<<<<, >>>>>>>)', None
        return _position(exc), None
    except (RecursionError, ValueError):  # nested too deep, or a number past the digit limit
        return 'geçerli JSON değil', None


def _position(exc):
    return f'geçerli JSON değil (satır {exc.lineno}, sütun {exc.colno})'


def explain(exc, state=None):
    """Return a file and repair hint when the exception identifies a file."""
    path = getattr(exc, 'beyin_file', None)
    if isinstance(getattr(exc, 'beyin_hint', None), str):
        return {**({'file': str(path)} if path else {}), 'hint': exc.beyin_hint}
    if path is None and isinstance(exc, ValueError) and state is not None:
        found = re.search(r'([\w-]+\.json) in the runtime state\b', str(exc))
        path = found and os.path.join(state, found[1])
    if path is None and isinstance(exc, OSError):
        path = exc.filename2 or exc.filename  # a replace fails on its target
        if not isinstance(path, (str, os.PathLike)) or not (
                os.fspath(path).endswith(SUFFIXES) or os.path.basename(path).startswith('.beyin-')):
            return {}
    if not path:
        return {}
    parsed = link = None  # link stays None if lstat fails
    if path != '-':
        try:
            link = stat.S_ISLNK(os.lstat(path).st_mode)
        except OSError as error:
            problem = 'bulunamadı' if isinstance(error, FileNotFoundError) else 'okunamadı'
        else:
            if link and not os.path.exists(path):
                problem = 'olmayan bir dosyayı gösteren bir bağlantı'
                link = False
            else:
                problem, parsed = _inspect(str(path))
    if path == '-' or problem == SPECIAL and isinstance(exc, json.JSONDecodeError):  # stdin or a pipe
        path, name = 'standart girdi', 'Standart girdiden gelen metin'
        problem = (_position(exc) if isinstance(exc, json.JSONDecodeError) else
                   'UTF-8 değil' if isinstance(exc, UnicodeError) else None)
        step = INPUT
    else:
        name = os.path.basename(path)
        if link is None and isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
            return {}  # a new file in a folder that Beyin may not write to
        if isinstance(exc, OSError) and exc.errno is not None and (
                problem is None or problem.startswith(CONTENT) or
                problem.startswith('okunamadı') and getattr(exc, 'winerror', None) in (5, 32, 33)):
            return {}  # a full disk, a read-only place or another program: not what the file holds
        if link and re.search('symlink|regular|config_invalid', str(exc)):
            problem = 'bir bağlantı; burada dosyanın kendisi olmalı'  # a live link that the reader refuses
        step = INPUT if getattr(exc, 'beyin_input', False) else STEPS.get(
            'chat-trace-sessions' if 'chat-trace-sessions' in os.path.dirname(path) else name, RETRY)
        if name.endswith('.enabled'):
            step = REBUILT
        if name.endswith('.zip'):
            step = 'Paketi yeniden indirip komutu yeniden çalıştırın.'
        if link is None and step.startswith('Dosyayı başka'):
            step = 'Dosyayı yedeğinden geri yükleyip komutu yeniden çalıştırın.'
        if problem == NO_ACCESS:
            step = 'Dosyanın okuma iznini geri verin, sonra komutu yeniden çalıştırın.'
    if problem is None and isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        problem = 'eksik: "' + exc.args[0][:60] + '" alanı yok'
    elif problem is None and isinstance(parsed, dict):
        schema = parsed.get('schema', parsed.get('schema_version'))
        if type(schema) is int and schema > 1:
            problem, step = "daha yeni bir Beyin sürümünden (şema " + str(schema)[:12] + ')', UPDATE
    problem = problem or 'geçersiz ya da eksik bir değer içeriyor'
    return {'file': str(path), 'hint': f'{name} {problem}. {step}'}


@contextmanager
def advisory_lock(lock_path, *, timeout=10.0, step=0.05, timeout_error=None, refuse_symlink=False,
                  busy_errors=OSError, on_open_error=None, on_lock_error=None):
    """Exclusive non-blocking advisory lock (msvcrt on Windows, flock on POSIX); never unlinks the lock."""
    lock_path = os.fspath(lock_path)
    try:
        if refuse_symlink and os.path.islink(lock_path):
            raise OSError('lock must not be a symlink')
        handle = Path(lock_path).open('a+b')
    except OSError as exc:
        if on_open_error:
            raise on_open_error(exc) from exc
        raise
    deadline = time.monotonic() + timeout
    acquired = False

    def switch(posix, windows):
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), getattr(msvcrt, windows), 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), getattr(fcntl, posix) | fcntl.LOCK_NB)

    try:
        while not acquired:
            try:
                switch('LOCK_EX', 'LK_NBLCK')
                acquired = True
            except busy_errors as exc:
                if on_lock_error:
                    on_lock_error(exc)
                if time.monotonic() >= deadline:
                    raise (timeout_error() if timeout_error else TimeoutError(f'lock busy: {lock_path}')) from None
                time.sleep(step)
        yield
    finally:
        try:
            if acquired:
                switch('LOCK_UN', 'LK_UNLCK')
        except OSError:
            pass
        try:
            handle.close()
        except OSError:
            pass
