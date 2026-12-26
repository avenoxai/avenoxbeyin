"""One way to write a file that another program may be using, and one way to say which file is damaged.

Writing. An antivirus scan, OneDrive, the search indexer or an editor can hold a file for a moment.
Windows then refuses to replace, rename or remove it (WinError 5, 32 or 33), although the same call works
a moment later. A write also must never leave half a file behind when the disk is full or it is killed.

    write_file(path, data)            the old file stays until the whole new one takes its place
    replace_file(source, destination) os.replace
    rename_file(source, destination)  os.rename; on Windows it refuses an existing destination
    remove_file(path)                 a file that is already gone is fine

Reading. A reader that refuses a settings, state or input file keeps its own message and type; the place
where the command ends (beyin.py, the CLI, the installer) adds the file, what is wrong with it and one step.

    about(path), names_file(name)     mark an error with the file it is about
    explain(error)                    {'file', 'hint'} for that error; never any content of the file

An update can stop half way and leave a new module without this file, so import these names with a
fallback, as the modules beside this one do. beyin_v3_update.py (it must run alone in that state),
beyin_v3_yakala.py and some extras (each can be copied and run alone) carry the same _read_only and
_patiently; tests/v3_file_writes_test.py fails when a copy differs or code replaces a file another way.
Standard library only and no Beyin import: the installer loads this module by its path.
"""
from contextlib import contextmanager
import errno
from functools import wraps
import json
import os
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


# Which file is damaged. explain() looks at the file again, so no reader has to tell an empty file from
# a cut-off or a wrongly encoded one.
SUFFIXES = ('.json', '.jsonl', '.enabled', '.sqlite3', '.toml', '.yaml', '.md', '.txt', '.zip')  # an OSError's file
LIMIT = 4 << 20  # bytes a settings file may have; the RECORDS below hold copies of whole files
RECORDS = ('v3-install.json', 'last-update.json', 'update-journal.json')

CONTENT = ('boş', 'UTF-8', 'beklenenden', 'geçerli JSON', 'git ')  # what _inspect finds in a file it could read
NO_ACCESS = 'okunamadı: okuma izni yok'
INPUT = 'Girdiyi düzeltip komutu yeniden çalıştırın.'
RETRY = 'Dosyayı düzeltin ya da yedeğinden geri yükleyin, sonra komutu yeniden çalıştırın.'
DEFAULTS = 'Dosyayı düzeltin ya da başka bir yere taşıyın; dosya yokken varsayılan ayar geçerlidir.'
REBUILT = 'Dosyayı başka bir yere taşıyıp komutu yeniden çalıştırın; Beyin onu yeniden yazar.'
UPDATE = "Beyin'i güncelleyin: beyin.py update"
REINSTALL = ('Dosyayı başka bir yere taşıyın, sonra resmi paketin kurucusunu (scripts/install_v3.py) aynı --vault ve '
             '--state ile çalıştırın; notlarınıza dokunmaz.')
# Only files whose absence is safe get a step that moves them away. A policy file (projects, remote,
# parts, exclusions, workspaces) stays with RETRY: without it, what it held back would be let go.
STEPS = {
    '.beyin-note-language.json': DEFAULTS,
    '.beyin-daily-layout.json': DEFAULTS,
    '.beyin-person-template.json': DEFAULTS,
    'query-aliases.json': DEFAULTS,
    'chat-trace.json': 'Dosyayı başka bir yere taşıyın; dosya yokken kayıt kapalıdır, açmak için: beyin.py chat-trace on',
    'chat-trace-sessions': REBUILT,
    'receipt-gaps.json': REBUILT,
    'update-lock.sqlite3': REBUILT,
    'note-usage.sqlite3': 'Dosyayı başka bir yere taşıyın; sayaçlar yeni oturumlarla baştan başlar, notlarınız etkilenmez.',
    'parallel-sessions.json': DEFAULTS,
    'context-dedupe.json': DEFAULTS,
    'project-context.json': DEFAULTS,
    'hook-health.json': REBUILT,
    'hook-error.json': REBUILT,
    'companion-context.json': DEFAULTS,
    'companion-limits.json': DEFAULTS,
    'context-fill.json': DEFAULTS,
    'context-share.json': DEFAULTS,
    'hygiene.json': DEFAULTS,
    'inbox-report.json': DEFAULTS,
    'jev.json': DEFAULTS,
    'mutation-queue-settings.json': DEFAULTS,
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
    """Errors raised in this block are about the file at path ('-' for standard input)."""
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
    """(problem, parsed): the first thing wrong with the file at path, or None and its JSON value.

    A file that is not JSON by name is checked for everything but its syntax; parsed is then None."""
    path = str(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 'bulunamadı', None
    except OSError:
        return 'okunamadı', None
    if stat.S_ISLNK(info.st_mode) and not os.path.exists(path):
        return 'olmayan bir dosyayı gösteren bir bağlantı', None
    try:
        mode = os.stat(path).st_mode
        if stat.S_ISDIR(mode):
            return 'bir dosya değil, klasör', None
        if not stat.S_ISREG(mode):
            return 'normal bir dosya değil', None
        with open(path, 'rb') as stream:
            raw = stream.read(-1 if path.endswith((*RECORDS, '.jsonl')) else LIMIT + 1)
    except PermissionError:
        return NO_ACCESS, None
    except OSError:
        return 'okunamadı', None
    if not raw.strip() and not str(path).endswith('.enabled'):
        return 'boş', None
    if not str(path).lower().endswith(('.json', '.jsonl', '.txt', '.md', '.toml', '.beyin-version')):
        return None, None
    if len(raw) > LIMIT and not path.endswith((*RECORDS, '.jsonl')):
        return 'beklenenden çok büyük', None
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return 'UTF-8 kodlamasında değil', None
    if not str(path).lower().endswith('.json'):
        return None, None
    try:
        return None, json.loads(text)
    except json.JSONDecodeError as exc:
        if re.search(r'^(<{7}|>{7})(?: |\r?$)', text, re.M):
            return 'git çakışma işaretleri içeriyor (<<<<<<<, >>>>>>>)', None
        return _position(exc), None
    except (RecursionError, ValueError):  # nested too deep, or a number past the digit limit
        return 'geçerli JSON değil', None


def _position(exc):
    return 'geçerli JSON değil (satır ' + str(exc.lineno) + ', sütun ' + str(exc.colno) + ')'


def _named(exc, state):
    """The path an exception is about: set by the reader, or named by a refusal of a state file."""
    path = getattr(exc, 'beyin_file', None)
    if path is None and isinstance(exc, ValueError) and state is not None:
        found = re.search(r'([\w-]+\.json) in the runtime state\b', str(exc))
        path = found and os.path.join(state, found[1])
    if path is None and isinstance(exc, OSError):
        path = exc.filename2 or exc.filename  # a replace fails on its target
        if not isinstance(path, (str, os.PathLike)) or not (
                os.fspath(path).endswith(SUFFIXES) or os.path.basename(path).startswith('.beyin-')):
            return None
    return path


def explain(exc, state=None):
    """{'file', 'hint'} for an exception that is about one file, or {} for every other error.

    The hint stands under the reader's own message, so it does not repeat it."""
    if isinstance(getattr(exc, 'beyin_hint', None), str):  # the refusal brings its own next step
        path = getattr(exc, 'beyin_file', None)
        return {**({'file': str(path)} if path else {}), 'hint': exc.beyin_hint}
    path, step = _named(exc, state), None
    if not path:
        return {}
    if isinstance(exc, json.JSONDecodeError) and path != '-' and not os.path.isfile(path) and os.path.exists(path) \
            and not os.path.isdir(path):
        path = '-'  # a pipe (`--file /dev/stdin`): what it held is gone, only the position is known
    if path == '-':
        name, parsed = 'Standart girdiden gelen metin', None
        problem = (_position(exc) if isinstance(exc, json.JSONDecodeError) else
                   'UTF-8 değil' if isinstance(exc, UnicodeError) else None)
        step = INPUT
    else:
        name = os.path.basename(path)
        problem, parsed = _inspect(path)
        given = getattr(exc, 'beyin_input', False)
        if not os.path.lexists(path) and isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
            return {}  # a new file in a folder that Beyin may not write to
        if isinstance(exc, OSError) and exc.errno is not None and (
                problem is None or problem.startswith(CONTENT) or
                problem.startswith('okunamadı') and getattr(exc, 'winerror', None) in (5, 32, 33)):
            return {}  # a full disk, a read-only place or another program: not what the file holds
        if os.path.islink(path) and os.path.exists(path) and re.search('symlink|regular|config_invalid', str(exc)):
            problem = 'bir bağlantı; burada dosyanın kendisi olmalı'  # a live link that the reader refuses
        step = INPUT if given else STEPS.get(
            'chat-trace-sessions' if 'chat-trace-sessions' in os.path.dirname(path) else name, RETRY)
        if name.endswith('.enabled'):
            step = REBUILT
        if name.endswith('.zip'):
            step = 'Paketi yeniden indirip komutu yeniden çalıştırın.'
        if not os.path.lexists(path) and step.startswith('Dosyayı başka'):
            step = 'Dosyayı yedeğinden geri yükleyip komutu yeniden çalıştırın.'
        if problem == NO_ACCESS:
            step = 'Dosyanın okuma iznini geri verin, sonra komutu yeniden çalıştırın.'
    if problem is None and isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        problem = 'eksik: "' + exc.args[0][:60] + '" alanı yok'
    if problem is None and isinstance(parsed, dict):
        schema = parsed.get('schema', parsed.get('schema_version'))
        if type(schema) is int and schema > 1:
            problem, step = "daha yeni bir Beyin sürümünden (şema " + str(schema)[:12] + ')', UPDATE
    if problem is None:
        problem = 'geçersiz ya da eksik bir değer içeriyor'
    return {'file': 'standart girdi' if path == '-' else str(path), 'hint': name + ' ' + problem + '. ' + step}
