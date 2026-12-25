"""Say which settings, state or input file stopped a command, what is wrong with it and the next step.

A reader that refuses a file sets `beyin_file` on the exception it raises and keeps its own message
and type. The places where a command ends (beyin.py, the CLI, the installer) call explain() with that
exception and show the sentence as the error's hint. The file is looked at again here, so no reader
has to tell an empty file from a cut-off or a wrongly encoded one. No file content is ever repeated:
only its name, a line and column, or the name of a missing field.

Standard library only and no Beyin import: the installer loads this module by its path.
"""
from contextlib import contextmanager
from functools import wraps
import json
import os
import re
import stat

SUFFIXES = ('.json', '.jsonl', '.enabled', '.sqlite3', '.toml', '.yaml', '.md', '.txt', '.zip')  # an OSError's file
LIMIT = 4 << 20  # bytes a settings file may have; the RECORDS below hold copies of whole files
RECORDS = ('v3-install.json', 'last-update.json', 'update-journal.json')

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
        if problem is None and isinstance(exc, OSError) and exc.errno is not None:
            return {}  # a full disk or a read-only place: nothing is wrong with the file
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
