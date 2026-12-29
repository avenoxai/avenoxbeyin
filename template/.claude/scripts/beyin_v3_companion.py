"""User-owned companion bootstrap and compact, source-verified session context."""
import bisect
from collections import Counter
from contextlib import closing, suppress
import copy
from datetime import datetime, timedelta
import functools
import hashlib
import io
from itertools import accumulate, chain, pairwise, takewhile
import json
import os
from pathlib import Path
import re
import stat
import sys
import unicodedata
try:
    from beyin_v3_files import sqlite_uri
except ImportError:  # an older one or none beside this file (interrupted update, rollback)
    sqlite_uri = lambda file, mode='ro': file.as_uri() + '?mode=' + mode
try:
    from beyin_v3_patterns import later as _pattern  # compiled on first use
except ImportError:  # this file alone, or an update that is not finished
    _pattern = re.compile

NAMES = ('Core.md', 'Soul.md', 'Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
IDENTITY = {'Core.md', 'Soul.md'}
EXPECTED_SOURCES = ('Kurallar.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
FLOORS = {'Kurallar.md': .4, 'Last-Session.md': .15, 'Threads.md': .12, 'Core.md': .08}
# Below this share a section gives an omission pointer instead of a broken half-heading.
MIN_USABLE_EXCERPT = 50
IDENTITY_WARN_SHARE = 400
IDENTITY_SHARE = .25
IDENTITY_TOPIC_SHARE = .25
IDENTITY_PIN_SHARE = .10
LIMITS = {'Last-Session.md': 3000, 'Threads.md': 8000}
LIMIT_RANGE = (1000, 200000)
# Both settings files are machine-local, beside the runtime state, never fields of .beyin-preferences.json:
# an older release rejects unknown preference fields, so a rollback would break its hooks.
LIMITS_FILE = 'companion-limits.json'
# Budget for the companion opening context (SessionStart and continuity questions). The handoff
# limits alone (3000 + 8000) nearly fill the 12000 context_chars ceiling, so it may be larger.
CONTEXT_FILE = 'companion-context.json'
CONTEXT_RANGE = (1000, 24000)
# The opening where nobody has chosen a size, for the clients whose own limit is known
# (CLIENT_TEXT_LIMITS). Nothing records it, so an older release goes back to its own default.
DEFAULT_OPENING = 8000
DEFAULT_DIRECTORY = '🔮 850-Companion'
STARTERS = {
    'Core.md': '# Düşünme ortağı\n\nKullanıcının düşünme ortağı ve ikinci beyniyim. Kimliğimi ve çalışma biçimimi birlikte belirleriz.\n\n## Kullanıcı ve ortak çalışma biçimi\nHenüz kişiselleştirilmedi. Kullanıcının adı, tercih ettiği hitap, çalışma alanı ve beklentilerini konuşarak öğren. Bilinmeyen geçmişi uydurma.\n\n## Kalıcı tercihler\nKullanıcının açıkça belirttiği tercihleri ve dayandıkları kaynağı burada tut.\n',
    'Kurallar.md': '# Kullanıcının düzeltmeleri\n\nHenüz kaydedilmiş bir düzeltme yok. Açık kullanıcı düzeltmelerini tarihiyle, her kuralı bir iki satırda kaydet; ayrıntı gerekiyorsa eski tam metni aynı klasördeki Kurallar-Detay.md notuna aynen kopyala. Kısa kuralda koşul, istisna ve ayrıntıya bağlantı kalsın. Tek bir projeye ya da alana ait kural `projects/<proje>/Kurallar.md` (şablonda `🏰 300-Projects/<proje>/Kurallar.md`) dosyasına gider, burada yalnız `[kapsam: <proje>]` etiketli tek satırlık işaretçi kalır. Geçici istekleri kalıcı kurala dönüştürme.\n',
    'Kurallar-Detay.md': '# Kural ayrıntıları\n',
    'Last-Session.md': '# Son oturum\n\nHenüz bir çalışma sonucu kaydedilmedi. Anlamlı çalışma sonunda sonuç, gerekçe, açık kalan adım ve kaynak bağlantılarını `## YYYY-MM-DD HH:MM · <etiket> · <session_id[:8]>` başlığıyla buraya yaz. Tarih ve saati kartı yazdığın turdaki hook bağlamının `now=` değerinden al; o turda verilmediyse yerel sistem saatini oku, tahmin etme. Paralel oturumlarda yalnız kendi kartını düzenle, başka oturumların kartlarını ezme.\n',
    'Threads.md': '# Threads\n\n## Active Threads\nHenüz açık bir konu kaydedilmedi.\n\n## Closed Threads\n',
    'Journal.md': '# Journal\n\nOrtak çalışmadan doğan gözlemler, öğrenimler ve açık sorular. Çıkarımları kesin kullanıcı bilgisi olarak sunma.\n',
}


def enabled(vault):
    try:
        (Path(vault) / '.beyin-parts.json').lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    try:
        from beyin_v3_parts import read_switches, stopped
        return 'seed/companion' not in stopped(read_switches(vault))
    except Exception:
        return False


def agents_block(vault):
    try:
        from beyin_v3_exclusions import read_exclusions
        return 'agents_block' not in read_exclusions(vault)
    except Exception:  # a damaged list (doctor names it) or a half-applied update: as before
        return True


def directory(vault, *, strict=False):
    """Choose a single identity folder. Diagnostics use strict mode to report unreadable candidates."""
    if not enabled(vault):
        return None

    def is_type(path, kind):
        if not strict:
            return getattr(path, 'is_' + kind)()
        try:
            mode = path.stat(follow_symlinks=kind != 'symlink').st_mode
        except (FileNotFoundError, NotADirectoryError):
            return False
        return {'dir': stat.S_ISDIR, 'file': stat.S_ISREG, 'symlink': stat.S_ISLNK}[kind](mode)

    def is_named(path):
        return path.name == DEFAULT_DIRECTORY or path.name.casefold().endswith(('companion', 'echo'))

    vault = Path(vault).resolve()
    named, candidates, unreadable = [], [], []
    for path in sorted(vault.iterdir(), key=is_named, reverse=True):
        if named and not is_named(path):
            break  # the others do not count now, and one that cannot be read must not stop the opening
        try:
            if (path.name.startswith('.') or is_type(path, 'symlink') or not is_type(path, 'dir') or
                    re.search(r'(?i)(archive|arşiv|arsiv)', path.name)):
                continue
            if is_named(path):
                named.append(path)
            elif any(is_type(path / name, 'file') for name in ('Core.md', 'Soul.md')):
                candidates.append(path)
        except OSError:
            # It may still compete with readable identities: never silently select another one.
            if not strict or not is_named(path):
                raise
            unreadable.append(str(path))
    candidates = named or candidates
    if unreadable:
        raise RuntimeError('cannot inspect companion directory candidates: ' + ', '.join(unreadable))
    if len(candidates) > 1:
        return None
    return candidates[0] if candidates else vault / DEFAULT_DIRECTORY


def initialize(vault, state):
    """Create absent starter notes once. They are user data, never package-owned: what is written into them
    survives updates and uninstall."""
    if not enabled(vault):
        return {'status': 'off'}
    state = Path(state)
    marker = state / 'companion-bootstrap.json'
    if marker.exists():
        return {'status': 'existing'}
    from beyin_v3_notes import vault_locked
    with vault_locked(vault):
        if marker.exists():
            return {'status': 'existing'}
        target = directory(vault)
        if target is None or target.is_symlink():
            return {'status': 'needs_attention', 'reason': 'Choose the existing companion directory; no notes created.'}
        target.mkdir(parents=True, exist_ok=True)
        if not target.resolve().is_relative_to(Path(vault).resolve()):
            raise ValueError('Companion directory escapes vault')
        from beyin_v3_note_metadata import create_note
        created = []
        for name, text in STARTERS.items():
            path = target / name
            if name == 'Core.md' and (target / 'Soul.md').exists():
                continue
            with suppress(FileExistsError):
                create_note(path, text, newline=None)
                created.append(name)
        from beyin_v3_update import atomic
        state.mkdir(parents=True, exist_ok=True)
        receipt = {'schema': 1, 'directory': target.relative_to(Path(vault).resolve()).as_posix()}
        atomic(marker, json.dumps(receipt).encode('utf-8'))
        return {'status': 'initialized', 'created': created, 'directory': receipt['directory']}


def check_limits(value):
    if not isinstance(value, dict) or set(value) - set(LIMITS) - {'schema'} or value.get('schema', 1) != 1:
        raise ValueError('companion limits accept only ' + ', '.join(LIMITS))
    limits = {name: value.get(name, default) for name, default in LIMITS.items()}
    for name, number in limits.items():
        if type(number) is not int or not (number == 0 or LIMIT_RANGE[0] <= number <= LIMIT_RANGE[1]):
            raise ValueError(f'{name} limit must be 0 (off) or an integer between {LIMIT_RANGE[0]} and {LIMIT_RANGE[1]}')
    return limits


def _read_settings(path, check):
    """(settings, valid). A damaged file falls back to the defaults and is never silently rewritten."""
    if not path.exists() and not path.is_symlink():
        return check({}), True
    try:
        if path.is_symlink():
            raise ValueError('symlink')
        return check(json.loads(path.read_text(encoding='utf-8-sig'))), True
    except (ValueError, OSError):
        return check({}), False


def _save_settings(path, check, changes):
    current, valid = _read_settings(path, check)
    if not valid:
        raise ValueError(path.name + ' in the runtime state is invalid; fix or remove it first')
    result = check(dict(current, **changes))
    from beyin_v3_sync import atomic
    atomic(path, json.dumps(dict(schema=1, **result), ensure_ascii=False, indent=2) + '\n')
    return result


def read_limits(state):
    return _read_settings(Path(state) / LIMITS_FILE, check_limits)


def save_limits(state, changes):
    return _save_settings(Path(state) / LIMITS_FILE, check_limits, changes)


def check_context(value):
    if not isinstance(value, dict) or set(value) - {'schema', 'context_chars'} or value.get('schema', 1) != 1:
        raise ValueError('companion context accepts only context_chars')
    number = value.get('context_chars', 0)
    if type(number) is not int or not (number == 0 or CONTEXT_RANGE[0] <= number <= CONTEXT_RANGE[1]):
        raise ValueError('companion context_chars must be 0 (use context_chars) or an integer between '
                         f'{CONTEXT_RANGE[0]} and {CONTEXT_RANGE[1]}')
    return {'context_chars': number}


def read_context(state):
    return _read_settings(Path(state) / CONTEXT_FILE, check_context)


def save_context(state, context_chars):
    return _save_settings(Path(state) / CONTEXT_FILE, check_context, {'context_chars': context_chars})


def default_opening(state, vault):
    """A saved preference counts as an explicit choice even if it contains the default."""
    return not any(os.path.lexists(path) for path in (Path(state) / CONTEXT_FILE, Path(vault) / '.beyin-preferences.json'))


def opening_budget(state, context_chars, vault, harness):
    if harness in CLIENT_TEXT_LIMITS and default_opening(state, vault):
        return DEFAULT_OPENING
    return read_context(state)[0]['context_chars'] or context_chars


# Avoid client truncation at 10,000 UTF-16 units (Claude) or 2,500 × 4 UTF-8 bytes (Codex).
CLIENT_TEXT_LIMITS = {'claude': (10000, 'utf-16'), 'codex': (10000, 'utf-8')}
CLIENT_HEADROOM = 500
HOOK_CLIENTS = ('codex', 'claude', 'antigravity', 'hermes', 'opencode', 'omp', 'kiro', 'pi')
# These adapters send the first prompt together with SessionStart; the others open without one.
PROMPT_OPENING = ('hermes', 'opencode')
CODEX_HOOKS_MAX_BYTES = 1024 * 1024


def client_size(harness, text):
    """Length of text in the client's own measure; None for a client without a known cap."""
    limit = CLIENT_TEXT_LIMITS.get(harness)
    if not limit:
        return None
    return len(text.encode('utf-16-le')) // 2 if limit[1] == 'utf-16' else len(text.encode('utf-8'))


def client_budget(harness, chars):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    return min(chars, limit[0] - CLIENT_HEADROOM) if limit else chars


def client_rebudget(harness, budget, text):
    """Smaller character budget for a second render, or None if the first fits."""
    limit = CLIENT_TEXT_LIMITS.get(harness)
    size = client_size(harness, text)
    if size is None or size <= limit[0]:
        return None
    return min(budget, len(text)) * limit[0] // size


def _fit_client_units(harness, text, units):
    widest = 2 if CLIENT_TEXT_LIMITS[harness][1] == 'utf-16' else 4
    while (over := client_size(harness, text) - units) > 0:
        text = text[:len(text) - max(1, over // widest)]
    return text


def fit_client(harness, text):
    limit = CLIENT_TEXT_LIMITS.get(harness)
    return _fit_client_units(harness, text, limit[0]) if limit else text


FRONTMATTER = _pattern(r'---\s*\n[\s\S]*?---\s*\n?')  # the client's own pattern
MD_QUOTE = _pattern(r' {0,3}> ?')
MD_ITEM = _pattern(r'([-*+]|(\d{1,9})[.)])(?=[ \t]|$)([ \t]*)')
MD_BREAK = _pattern(r'[-_*=](?:[ \t]*[-_*=])*[ \t]*$')  # thematic breaks, setext underlines
MD_HEADING = _pattern(r'#{1,6}(?:[ \t]|$)')
MD_FENCE = _pattern(r'(`{3,}|~{3,})(.*)$')
MD_HTML = _pattern(r'<[A-Za-z/!?]')
MD_HTML_ENDS = ((_pattern(r'(?i)<(?:script|pre|style|textarea)(?:[\s>]|$)'),
                 _pattern(r'(?i)</(?:script|pre|style|textarea)>')),
                (_pattern(r'<!\[CDATA\['), _pattern(r'\]\]>')),
                (_pattern(r'<\?'), _pattern(r'\?>')),
                (_pattern(r'<![A-Za-z]'), _pattern(r'>')))
MD_DEFINITION = _pattern(r'\[[^\]\n]+\]:')
MD_TAGS = (_pattern(r'''<[A-Za-z/!](?:[^<>"']|"[^"]*"|'[^']*')*>'''), _pattern(r'<[A-Za-z/!?][^<>]*>'))


def _columns(text):
    return len(text[:len(text) - len(text.lstrip(' \t'))].expandtabs(4))


def _markdown_text(text):
    """Group receipt prose by blank-line run and paragraph, leaving ambiguous markup out."""
    text = text.removeprefix('﻿').replace('\r\n', '\n').replace('\r', '\n')
    if text.startswith('---') and text.find('---', 3) >= 0 and (front := FRONTMATTER.match(text)):
        text = text[front.end():]
    blocks, block = [], []
    run = 0

    def close():
        if block:
            blocks.append((run, '\n'.join(block)))
            block.clear()

    fence = html = None
    depth, stack = 0, []
    lines = iter(text.split('\n'))
    for line in lines:
        rest, level = line, 0
        while quote := MD_QUOTE.match(rest):
            rest, level = rest[quote.end():], level + 1
        width, inner = _columns(rest), rest.lstrip(' \t')
        if fence is not None:
            mark = MD_FENCE.match(inner)
            if mark and mark[1][0] == fence[0] and len(mark[1]) >= fence[1] and not mark[2].strip() \
                    and fence[2] <= width <= fence[2] + 3:
                fence = None
            elif mark and width < fence[2]:
                fence = (mark[1][0], len(mark[1]), width)  # unclear nesting: stay in code
            continue
        if html == 'blank':
            if inner:
                continue
            html = None
        elif html:
            if html.search(line):
                html = None
            continue
        if not inner:
            close()
            run += 1
            continue
        if level != depth:
            close()
            depth, stack = level, []
        if not block:
            while stack and stack[-1] > width:
                stack.pop()
        if width >= (stack[-1] if stack else 0) + 4:
            if block:
                block.append(line)  # a paragraph continues: indented code cannot interrupt it
            continue
        item = MD_ITEM.match(inner)
        content = inner
        if MD_BREAK.match(inner):
            close()
            continue
        if item:
            after = inner[item.end():]
            if block and (not after or item[2] and int(item[2]) != 1):
                block.append(line)
                continue
            close()
            while stack and stack[-1] > width:
                stack.pop()
            spaces = _columns(item[3]) if after else 0
            marker = width + len(item[1])
            stack.append(marker + (spaces if 1 <= spaces <= 4 else 1))
            if not after or spaces > 4:  # empty item or indented code
                continue
            content = after
        if (mark := MD_FENCE.match(content)) and not (mark[1][0] == '`' and '`' in mark[2]):
            close()
            fence = (mark[1][0], len(mark[1]), stack[-1] if item else width)
            continue
        if MD_HTML.match(content):
            close()
            if content.startswith('<!--'):
                for fragment in chain((content[4:],), lines):
                    _, end, tail = fragment.partition('-->')
                    if end:
                        blocks.append((run, tail))
                        break
                continue
            for start, finish in MD_HTML_ENDS:
                if begin := start.match(content):
                    if not finish.search(content, begin.end()):
                        html = finish
                    break
            else:
                html = 'blank'
            continue
        if not item and not block and MD_DEFINITION.match(content):
            continue
        block.append(line)
        if MD_HEADING.match(content):
            close()
    close()
    return blocks


def _visible(block):
    """Mask non-prose in a receipt, keeping offsets and hiding everything from the first ambiguity."""
    poison = len(block)
    spans = []
    runs = re.finditer('`+', block)
    for opener in runs:
        closer = next((m for m in runs if len(m[0]) == len(opener[0])), None)
        if not closer or opener.start() and block[opener.start() - 1] == '\\':
            poison = opener.start()
            break
        spans.append((opener.start(), closer.end()))

    regions = [m.span() for m in re.finditer(r'<!--(?:-?>|.*?(?:-->|\Z))', block, re.S)]
    if regions and regions[-1][1] == len(block) and not block.endswith('-->'):
        poison = min(poison, regions[-1][0])  # an unclosed comment runs on
    for pattern in (*MD_TAGS, re.compile(r'<!\[CDATA\[.*?(?:\]\]>|\Z)', re.S),
                    re.compile(r'<\?.*?(?:\?>|\Z)', re.S)):
        regions.extend(m.span() for m in pattern.finditer(block))
    # Code spans are disjoint. HTML overlapping the first one must fit entirely inside it.
    highs = [end for _, end in spans]
    for start, end in regions:
        i = bisect.bisect_right(highs, start)
        if i < len(spans) and spans[i][0] < end:
            low, high = spans[i]
            if not (low < start and end <= high):
                poison = min(poison, low, start)
    regions.extend(spans)

    # Reading backwards gives each link its next ')' and each image its next target or ']'.
    close = target = None
    bracket = len(block)
    quotes = set()
    for m in reversed(list(re.finditer(r"""!\[|\]\(|[])"']""", block))):
        if m[0] == ')':
            close = m.end()
            quotes.clear()
        elif m[0] == ']':
            bracket = m.end()
        elif m[0] == '](':
            target = m.start() + 1
            regions.append((m.start(), close or len(block)))
            # A quote left open in a link target may hide a ")".
            if not close or quotes:
                poison = min(poison, m.start())
        elif m[0] == '![':
            regions.append((m.start(), target or bracket))
        else:
            quotes ^= {m[0]}
    delta = [0] * (len(block) + 1)
    for start, end in regions:  # a difference array: overlapping regions stay linear
        delta[start] += 1
        delta[min(end, len(block))] -= 1
    shown, depth = [], 0
    for index, char in enumerate(block):
        depth += delta[index]
        shown.append('\n' if char == '\n' else '\x00' if depth > 0 or index >= poison else char)
    return ''.join(shown), poison < len(block)


THREAD_CHECKPOINT_MARKER = _pattern(r"<!-- beyin-checkpoint-thread:([a-f0-9]{64}) -->(?:\r?\n)?\Z")


def companion_chars(name, text):
    if name != 'Threads.md':
        return len(text)
    text = without_parked(text)  # not opened and not moved, so not what the limit is about
    lines = (m[0] for m in re.finditer(r'[^\r\n]*(?:\r\n?|\n)|[^\r\n]+\Z', text))
    return sum(len(line) for line in lines if not THREAD_CHECKPOINT_MARKER.fullmatch(line))


def size(path):
    return _measure(path)[0]


def _measure(path):
    """Count CRLF as two. Only a parked section requires reading the whole file."""
    path = Path(path)
    with path.open(encoding='utf-8', errors='replace', newline='') as source:
        if path.name != 'Threads.md':
            return sum(map(len, iter(lambda: source.read(1 << 16), ''))), {}
        count, at_line_start = 0, True
        for part in iter(lambda: source.readline(1 << 16), ''):
            if at_line_start and PARKED_THREADS.match(part.removeprefix('\ufeff')):
                source.seek(0)
                text = source.read()
                parked = parked_topics(text)
                return companion_chars(path.name, text), {
                    'parked': len(parked), 'parked_chars': len(text) - len(without_parked(text))} if parked else {}
            if not at_line_start or not THREAD_CHECKPOINT_MARKER.fullmatch(part):
                count += len(part)
            at_line_start = part.endswith(('\n', '\r'))
    return count, {}


def _index_excluded(vault, state):
    keys = root = frozenset()
    if state is not None:
        with suppress(Exception):
            from beyin_v3_index import exclusions, root_keys
            found, report = exclusions(state, vault)
            keys, root = found, root_keys(report)

    def excluded(parts):
        from beyin_v3_index import dir_key
        names = [dir_key(part) for part in parts]
        return any(name in keys for name in names) or bool(names) and names[0] in root
    return excluded


def _project_folders(vault, parent, seen):
    if parent.is_symlink() or not parent.is_dir() or not parent.resolve().is_relative_to(vault):
        return
    info = parent.stat()
    identity = info.st_dev, info.st_ino
    if identity not in seen:
        seen.add(identity)
        yield from (entry for entry in sorted(parent.iterdir()) if entry.is_dir() and not entry.is_symlink())


def _project_companion_dirs(vault, state=None):
    vault = Path(vault).resolve()
    dirs = []
    seen_parents = set()
    excluded = _index_excluded(vault, state)
    with suppress(Exception):
        from beyin_v3_projects import candidate_project_folders
        from beyin_v3_hygiene import sensitive_source
        for parent_name in candidate_project_folders(vault):
            for entry in _project_folders(vault, vault / parent_name, seen_parents):
                resolved = entry.resolve()
                if not resolved.is_relative_to(vault):
                    continue
                source = resolved.relative_to(vault) / 'Threads.md'
                if excluded(source.parent.parts) or sensitive_source(source.as_posix()):
                    continue
                if any((entry / name).is_file() and not (entry / name).is_symlink()
                       for name in ('Threads.md', 'Last-Session.md', 'Core.md', 'Soul.md')):
                    dirs.append(entry)
    return dirs


FRONT_MATTER_READ = 65536


def _front_matter(path):
    from beyin_v3_sync import parse
    try:
        with Path(path).open(encoding='utf-8', newline='') as source:
            head = source.read(FRONT_MATTER_READ)
        lines = head.splitlines(keepends=True)
        if not lines or lines[0].lstrip('\ufeff').strip() != '---':
            return {}, ''
        end = next((i for i in range(1, len(lines)) if lines[i].strip() == '---'), None)
        if end is None:
            return None, 'unterminated frontmatter'
        return parse(''.join(lines[:end + 1]))[0], ''
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        return None, str(exc)


def _front_matter_withheld(path):
    """Check live metadata too. A new privacy setting cannot wait for the next sync."""
    from beyin_v3 import _untrusted, effective_visibility
    meta, _ = _front_matter(path)
    return meta is None or effective_visibility(meta) not in ('public', 'internal') or _untrusted(meta)


def _front_matter_fault(path):
    """Explain a parse error unless it might reveal a privacy or trust setting."""
    from beyin_v3_sync import _PRIVACY_REFUSAL
    meta, reason = _front_matter(path)
    if meta is not None or _PRIVACY_REFUSAL.match(reason):
        return ''
    repeated = re.search(r'line \d+ repeats the field of line \d+', reason)
    return repeated[0] + '; keep the right one' if repeated else 'it cannot be read; `beyin.py doctor --human` says why'


def _can_be_read(path):
    try:
        with Path(path).open('rb') as handle:
            handle.read(1)
    except OSError:
        return False
    return True


def _withheld_sources(vault, state, sources):
    """Withhold names on either privacy check or a failed index read."""
    sources = sorted(set(sources))
    if not sources:
        return set()
    from beyin_v3_hygiene import sensitive_source
    withheld = {source for source in sources if sensitive_source(source)}
    if state is not None:
        database = Path(state) / 'memory.sqlite3'
        if database.is_file():
            import sqlite3
            try:
                from beyin_v3_projections import _hidden_ref_sources
                with closing(sqlite3.connect(sqlite_uri(database.resolve()), uri=True, timeout=1)) as db:
                    withheld |= _hidden_ref_sources(db, sources, vault)
            except Exception:
                return set(sources)
    withheld |= {source for source in sources if source not in withheld
                 and _front_matter_withheld(Path(vault) / source)}
    return withheld


def hygiene(vault, state=None, names=NAMES, target=None, include_projects=False):
    """Measure companion files, flagging over-limit files that the opening must withhold."""
    vault = Path(vault).resolve()
    if not enabled(vault):
        return {'status': 'off', 'files': {}, 'over_limit': []}
    target = directory(vault) if target is None else target
    configured, valid = read_limits(state) if state is not None else (dict(LIMITS), True)

    def scan_dir(dir_path):
        report = {'status': 'ok', 'limits': configured, 'limits_file': 'ok' if valid else 'invalid_defaults_used',
                  'files': {}, 'over_limit': []}
        if dir_path is None:
            return dict(report, status='ambiguous_directory')
        report['directory'] = dir_path.relative_to(vault).as_posix()
        for name in names:
            path = dir_path / name
            if path.is_symlink() or not path.is_file():
                continue
            chars, parked = _measure(path)
            entry = {'chars': chars, **parked}
            if name in LIMITS:
                entry['limit'] = configured[name]
                entry['over_limit'] = bool(configured[name]) and entry['chars'] > configured[name]
                if entry['over_limit'] and name == 'Last-Session.md' and dir_path == target:
                    entry['over_limit'] = not _too_new_to_move(vault, state, path.read_bytes().decode('utf-8', 'replace'), configured[name])
                if entry['over_limit']:
                    report['over_limit'].append(name)
                    report['status'] = 'over_limit'
            report['files'][name] = entry
        return report

    report = scan_dir(target)
    include_projects = include_projects and report['status'] != 'ambiguous_directory'
    projects = [scan_dir(path) for path in _project_companion_dirs(vault, state=state)] if include_projects else []
    over = {(Path(part['directory']) / name).as_posix(): part['files'][name]
            for part in (report, *projects) for name in part['over_limit']}
    for source in _withheld_sources(vault, state, over):
        over[source]['withheld'] = True
        if _front_matter_fault(vault / source):
            over[source]['unreadable'] = True
    if include_projects:
        report.update(project_directories=[project['directory'] for project in projects], projects=projects)
        for project in projects:
            if project['over_limit']:
                report['status'] = 'over_limit'
                report['over_limit'].extend(f"{project['directory']}/{name}" for name in project['over_limit'])
    return report


def _is_vault_entry(path, vault_resolved, is_kind):
    try:
        return (not path.is_symlink() and is_kind(os.lstat(path).st_mode)
                and path.resolve().is_relative_to(vault_resolved))
    except (OSError, ValueError, RuntimeError):
        return False


def _bootstrapped_directory(vault_resolved, state):
    if state is None:
        return None
    marker = Path(state) / 'companion-bootstrap.json'
    try:
        st = os.lstat(marker)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 65536:
            return None
        data = json.loads(marker.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    try:
        rel = data.get('directory') if isinstance(data, dict) else None
        if not isinstance(rel, str) or not rel.strip():
            return None
        rel_path = Path(rel)
        if rel_path.is_absolute() or '..' in rel_path.parts:
            return None
        candidate = vault_resolved / rel_path
        if any(part.is_symlink() for part in (candidate, *candidate.parents)
               if part != vault_resolved and part.is_relative_to(vault_resolved)):
            return None
        if candidate.resolve().is_relative_to(vault_resolved):
            return candidate
    except (OSError, ValueError, RuntimeError):
        return None


def sources_health(vault, state=None):
    """Report missing starter files only where a companion folder exists or was bootstrapped."""
    vault_resolved = Path(vault).resolve()
    absent = {'status': 'absent', 'directory': None, 'missing': []}
    if not enabled(vault_resolved):
        return absent
    target = directory(vault_resolved, strict=True)
    if target is None:
        return dict(absent, status='ambiguous_directory')
    gone = not _is_vault_entry(target, vault_resolved, stat.S_ISDIR)
    if gone:
        target = _bootstrapped_directory(vault_resolved, state)
        if target is None:
            return absent
        gone = not _is_vault_entry(target, vault_resolved, stat.S_ISDIR)

    def lacks(name):
        return not _is_vault_entry(target / name, vault_resolved, stat.S_ISREG)
    identity_missing = lacks('Core.md') and lacks('Soul.md')
    missing = ['Core.md'] * identity_missing + list(filter(lacks, EXPECTED_SOURCES))
    return {
        'status': 'missing' if missing else 'ok',
        'directory': target.relative_to(vault_resolved).as_posix(),
        **({'directory_missing': True} if gone else {}),
        'identity_missing': identity_missing,
        'missing': missing,
    }


def hook_limit_notice(vault, state, payload, harness=None):
    if harness is not None and harness not in ('claude', 'codex', 'pi', 'antigravity'):
        return ''
    if payload.get('hook_event_name') != 'PostToolUse':
        return ''
    from beyin_v3_hygiene import edited_paths
    edited = set()
    for path in edited_paths(payload):
        with suppress(OSError, ValueError):
            resolved = path.resolve()
            if resolved.name in LIMITS:
                edited.add(resolved)
    if not edited:
        return ''
    vault = Path(vault).resolve()
    target = directory(vault)
    if target is None:
        return ''
    target = target.resolve()
    names = tuple(name for name in LIMITS if target / name in edited)
    return _limit_notice(vault, state, hygiene(vault, state, names, target)) if names else ''


def _too_new_to_move(vault, state, text, limit):
    """No advice to run companion-compact while it would move nothing."""
    try:
        from beyin_v3_compact import waits
    except ImportError:  # an update that is not finished
        return False
    return waits(vault, state, text, limit)


def note_edit_limit_notice(vault, state, source, text):
    path = Path(source)
    name = path.name
    if name not in LIMITS:
        return ''
    limit, chars = read_limits(state)[0][name], companion_chars(name, text)
    if not limit or chars <= limit:
        return ''
    if name == 'Last-Session.md' and _too_new_to_move(vault, state, text, limit):
        return ''
    target = directory(vault)
    if target is None or target.is_symlink() or target.resolve() != (Path(vault) / path.parent).resolve():
        return ''
    # The size line names no path, so it stays; a withheld file's topic is never named.
    withheld = name == 'Threads.md' and bool(_withheld_sources(vault, state, [path.as_posix()]))
    report = {'over_limit': [name], 'files': {name: {'chars': chars, 'limit': limit}}}
    return _limit_notice(vault, state, report, withheld).strip()


def hygiene_notice(report, rules=None):
    lines = []
    if report:
        # Count withheld files anonymously. Only local doctor may name them.
        hidden = {'private or untrusted': 0, 'unreadable': 0}

        def shown(part):
            files = part.get('files', {})
            for name in part.get('over_limit', []):
                entry = files.get(name)  # None for a project's file in the main folder's list
                if entry and entry.get('withheld'):
                    hidden['unreadable' if entry.get('unreadable') else 'private or untrusted'] += 1
                elif entry:
                    yield name, entry
        over = [f'{name} is {entry["chars"]} chars (limit {entry["limit"]})' for name, entry in shown(report)]
        if over:
            python = 'py -3' if sys.platform == 'win32' else 'python3'
            lines.append('Memory hygiene: ' + '; '.join(over) + f'. Before other memory writes run: {python} beyin.py companion-compact '
                         "(archives old entries verbatim, keeps open sessions' cards). Do not read the whole file; "
                         'afterwards rewrite in place, never append.\n')
        for proj in report.get('projects', []):
            for name, entry in shown(proj):
                # The project folder name is not the user's text: shown quoted on one line.
                from beyin_v3_hygiene import display_name
                lines.append(f'Memory hygiene: {display_name(proj["directory"] + "/" + name)} is '
                             f'{entry["chars"]} chars (limit {entry["limit"]}). '
                             'Move old entries verbatim, none from today, to a separate archive note.\n')
        for kind, count in hidden.items():
            if count:
                noun = 'file is over its limit' if count == 1 else 'files are over their limits'
                pronoun = 'it' if count == 1 else 'them'
                lines.append(f'Memory hygiene: {count} {kind} handoff {noun}; '
                             f'`beyin.py doctor --human` names {pronoun} locally.\n')
    if rules and rules.get('clipped'):
        lines.append(f'Memory hygiene: Kurallar.md opens clipped (fit ceiling {rules["share"]} of {rules["chars"]} chars). '
                     'Shorten each rule to one line and move reasons to a detail note; '
                     'move project rules to Kurallar.md in the folder that project already has '
                     '(🏰 300-Projects/<proje>/ or projects/<proje>/).\n')
    return ''.join(lines)


FOLD = str.maketrans('ıİ', 'iI')
RETURNING = _pattern(r'\b(?:ne(?:ler)? (?:yaptik|yapmistik|yapiyorduk)|nere?deydik|kaldigimiz (?:yer|konu)'
                       r'|nere?de birak(?:mis)?tik\b|(?<![iu] )nere?de birak(?:mis)?tim\b'
                       r'|(?:kaldigim|biraktigim(?:iz)?) yerden|where (?:we|i) left off\b'
                       r'|son durum(?:umuz)? (?:ne|nedir|neydi)\b|ne olmustu|(?:tatil|izin)den don(?:dum|duk)\b'
                       r'|kisilig|(?:what (?:did|have) we (?:do|done|work(?:ed)? on)|what were we (?:doing|working on)'
                       r'|where were we|catch me up)\b)')


def fold(text):
    """Lowercase ASCII-ish form for matching: ı/İ become i, combining marks drop."""
    decomposed = unicodedata.normalize('NFKD', text.translate(FOLD))
    return ''.join(c for c in decomposed if not unicodedata.combining(c)).lower()


# 'nerede kal' only as a first-person continuity question: `kargo nerede kaldı` and `kaldıkları` are not.
_RECALLING = _pattern(r'(?i)(son (oturum|konuş)|geçen (sefer|oturum|konuş)|ner(?:e)?de kal(?:dık|dıydık|mıştık|dığım|dım|dıydım|mıştım|mışız|mışım|dıysak|dıysam|dik|diydik|mistik|digim|dim|diydim|mistim|misiz|misim|diysak|diysam)(?!l[ae]r)|ne (yaptık|yapmıştık)|beni (tanı|hatırla)|tercihlerim|sen kimsin|(?:senin |(?<![ıiuü]n ))kim olduğunu'
                      r'|\b(?:last (session|time)s?|previous sessions?|where (did we|we) leave|remember me|personality|my (preferences|name)|who (am i|are you))\b)')
_SUBJECT_CUES = ('kisili', 'tercihlerim', 'personality', 'my ')


def relevant(query):
    return bool(_RECALLING.search(query)) or bool(RETURNING.search(fold(query)))


def recall_topic(query):
    """Strip continuity cues but keep the subject, including questions about preferences."""
    letters = [(fold(char), index) for index, char in enumerate(query)]
    folded = ''.join(text for text, _ in letters)
    at = [index for text, index in letters for _ in text] + [len(query)]
    spans = [match.span() for match in _RECALLING.finditer(query) if not fold(match[0]).startswith(_SUBJECT_CUES)]
    spans += [(at[match.start()], at[match.end()]) for match in RETURNING.finditer(folded)
              if not match[0].startswith(_SUBJECT_CUES)]
    kept = list(query)
    for start, end in spans:
        while end < len(query) and (query[end].isalnum() or unicodedata.combining(query[end])):
            end += 1  # the pattern may stop inside a word: son oturum|da
        kept[start:end] = ' ' * (end - start)
    return ' '.join(''.join(kept).split())


# `## Pazar, 27 Aralık 2026` and `## 📅 27.12.2026` date an entry as well.
_BEFORE_DATE = _pattern(r'(?i)^\W*(?:(?:pazar(?:tesi)?|sal[ıi]|[çc]ar[şs]amba|per[şs]embe|cuma(?:rtesi)?'
                        r'|(?:mon|tues|wednes|thurs|fri|satur|sun)day)(?: günü)?\W+)?')


def stamp(header):
    date = re.search(r'\d{4}-\d{2}-\d{2}', header)
    if not (day := date and date[0]):
        # Allow tomorrow for time zone differences, but skip plans for later dates.
        from beyin_v3_compact import LEADING, _iso
        written = LEADING.match(_BEFORE_DATE.sub('', unicodedata.normalize('NFC', header), 1))
        day = _iso(written) if written else None
        if day and day > (datetime.now() + timedelta(days=1)).date().isoformat():
            day = None
    clock = re.search(r'(?<!\d)([01]?\d|2[0-3]):[0-5]\d(?!\d)', header)
    return (day, clock[0].rjust(5, '0') if clock else '') if day else None


# Require LF or file start (possibly with BOM), even at offsets found by splitlines().
_LINE_START = r'(?:^|(?<=\A\ufeff))'
# An emoji, a number or bold before the name of a section: `## 🔒 Kapalı Konular`, `## 2. Closed`.
_SECTION_MARK = r'(?:\d{0,2}[^\w\s~][^\w\n~]*)?'
_ACTIVE_THREADS = _pattern(r'(?im)' + _LINE_START + '## ' + _SECTION_MARK +
                             r'(?:Aktif[^\n]*|(?:Active|Open|A[çc][ıi]k)(?:[ \t*][^\n]*)?)\s*$')
_SECTION_END = r'(?:[ \t]+(?:konular|i[şs]ler|threads|topics))?(?:[ \t]*\([\d ./-]+\)|[ \t]+\d+)?(?:[ \t]*:)?\**\s*$'
# `Kapanması gereken işler` and `Kapanacaklar` are open work. `Tamamlananlar` counts only as the whole
# heading: `Biten haftadan kalanlar` is open work too.
_CLOSED_THREADS = _pattern(
    r'(?im)' + _LINE_START + r'##[ \t]+' + _SECTION_MARK + r'(?:Closed|Kapan(?!ma\w|aca)|Kapal[ıi]'
    r'|(?:Tamamlan(?:an(?:lar)?|d[ıi]|m[ıi][şs])|Bit(?:en(?:ler)?|ti|mi[şs])|Done|Completed)' + _SECTION_END + ')')
# Only explicit parked headings qualify. “Bekleyen işler” still lists active work.
PARKED_THREADS = _pattern(
    r'(?im)' + _LINE_START + '## ' + _SECTION_MARK + r'(?:Beklemede|Parked|On hold)(?:[ \t]+olan(?:lar)?)?' + _SECTION_END)
PARKED_NOTE = '[Beklemede (parked): {} topic(s) not shown{}; read source]\n'
PARKED_ROOM = 500  # a question about a parked topic gets this much of it, however short the matching passage
PARKED_DUE = _pattern(r'(?i)\b(?:son (?:tarih|gün)|teslim(?: tarihi)?|vade(?: tarihi)?|due(?: date)?|deadline)\b[ \t:*_]*')


def thread_section(text):
    """First active heading and following closed or parked heading, also used for checkpoint writes."""
    starts = headings(text, 2)
    active = next((i for i in starts if _ACTIVE_THREADS.match(text, i)), None)
    end = next((i for i in starts if (active is None or i > active) and
                (_CLOSED_THREADS.match(text, i) or PARKED_THREADS.match(text, i))), None)
    return active, end


def parked_sections(text):
    starts = headings(text, 2)
    parked = [i for i in starts if PARKED_THREADS.match(text, i)]
    ends = parked and [i for i in starts + headings(text, 1) if re.compile('(?m)' + _LINE_START).match(text, i)]
    return [(start, min((i for i in ends if i > start), default=len(text))) for start in parked]


def without_parked(text):
    for start, end in reversed(parked_sections(text)):
        text = text[:start] + text[end:]
    return text


def _topics(text):
    """Return title, body and whether this is a card or bullet. Other prose counts line by line."""
    from beyin_v3_compact import _placeholder
    from beyin_v3_triage import _bullet_topics
    cuts = sorted({0, len(text), *(i for level in (1, 2, 3) for i in headings(text, level))})
    found = []
    for part in (text[a:b].removeprefix('\ufeff') for a, b in pairwise(cuts)):
        title, _, rest = part.partition('\n')
        if title.startswith('### '):
            found.append((title[4:].strip(), part.strip(), True))
            continue
        part = rest if re.match('#{1,2} ', title) else part
        items = _bullet_topics(thread_prose(part).splitlines())
        found += [(title, body.strip(), True) for title, body in items if not _placeholder(title)] or [
            (line, line, False) for raw in part.splitlines()
            if (line := re.sub(r'^[ \t]*(?:[-*+]|\d+[.)])[ \t]', '', raw).strip()) and not _placeholder(line)]
    return found


def _short_title(title):
    title = re.sub(r'^#+ |[*_`]{2,}', '', title).strip()
    return title if len(title) <= 60 else title[:59].rstrip() + '…'


def longest_open_topic(body, displayed, state):
    """Name the longest topic in a clipped excerpt only after redacting secrets."""
    from beyin_v3_sync import redact_secrets
    displayed = re.sub(r'\n\[(?:Thread overview|truncated)[^\]\n]*\]\n', '', displayed)
    topics = _topics(redact_secrets(body, state)[0])
    if len(displayed) >= len(body.rstrip()) or not topics:
        return {}
    title, topic, _ = max(topics, key=lambda item: len(item[1]))
    return {'longest_topic': _short_title(title), 'longest_topic_chars': len(topic), 'visible_chars': len(displayed)}


def _cut_sentence(vault, state):
    """Measure the doctor opening with a just-edited, already permitted Threads.md."""
    try:
        from beyin_v3 import MemoryStore
        from beyin_v3_preferences import read
        from beyin_v3_sync import parse
        store = MemoryStore(Path(state), Path(vault), read_only=True, busy_timeout=0.1)
        indexed = store.source_snapshot
        def current(names, **options):
            found = indexed(names, **options)
            if found['stale_excluded'] and 'Threads.md' in names and 'Threads.md' in found['missing_sources']:
                path = Path(vault) / options['source_directory'] / 'Threads.md'
                text = parse(path.read_bytes().decode('utf-8'))[1]
                found['missing_sources'].remove('Threads.md')
                found['stale_excluded'] -= 1
                found['records'].append({'source': options['source_directory'] + '/Threads.md',
                                         'text': options['text_transform']('Threads.md', text)})
                found['records'].sort(key=lambda record: names.index(Path(record['source']).name))
            return found
        store.source_snapshot = current
        budget = client_budget('claude', opening_budget(state, read(vault)['context_chars'], vault, 'claude'))
        entry = opening_report(store, budget)[1]['files']['Threads.md']
        from beyin_v3_hygiene import display_name
        return (f' Longest topic: {display_name(entry["longest_topic"])} ({entry["longest_topic_chars"]} chars); '
                f'the opening shows {entry["visible_chars"]} of {entry["chars"]} open-topic chars.')
    except Exception:
        return ''  # nothing is cut, or it cannot be measured: the size warning stands without it


def _limit_notice(vault, state, report, withheld=False):
    notice = hygiene_notice(report)
    if 'Threads.md' in report['over_limit'] and not (withheld or report['files']['Threads.md'].get('withheld')):
        return re.sub(r'(?=\n|\Z)', lambda _: _cut_sentence(vault, state), notice, count=1)
    return notice


def parked_topics(text):
    found = []
    for start, end in parked_sections(text):
        section = text[start:end].partition('\n')[2]
        topics = _topics(section)
        found += [topic for topic in topics if topic[2]] or [(title, section, False) for title, _, _ in topics[:1]]
    return found


def _parked_due(topics):
    """Name up to three labelled deadlines, upcoming week first, then most recent past."""
    from beyin_v3_compact import DATE, _iso
    today, due = datetime.now().date(), []
    for title, body, _ in topics:
        dates = (DATE.match(body, label.end()) for label in PARKED_DUE.finditer(body))
        days = [(datetime.fromisoformat(day).date() - today).days for match in dates if match and (day := _iso(match))]
        if near := [(left < 0, abs(left)) for left in days if left <= 7]:
            due.append((*min(near), _short_title(title)))
    named = [f'{title} ({today + timedelta(days=-left if past else left)})' for past, left, title in sorted(due)[:3]]
    more = f' +{len(due) - 3} more' if len(due) > 3 else ''
    return '; due: ' + ', '.join(named) + more if due else ''


def _parked_part(record, full, shown, query):
    """Replace a matching slice with its best parked topics if they match at least as well as open ones."""
    from beyin_v3 import STOPWORDS, _tokens
    from beyin_v3_passage import second_stems
    topic = recall_topic(query)
    words = _tokens(topic) - STOPWORDS
    cases = second_stems(topic, words, STOPWORDS)

    def counted(topics):
        return [(sum(word in held or word in cases and cases[word][0] in held and cases[word][1](body) for word in words),
                 body) for body, held in ((body, _tokens(body)) for _, body, _ in topics)]
    parked, opened = counted(parked_topics(full)), counted(_topics(shown))
    most = max((count for count, _ in parked), default=0)
    if not most or most < max((count for count, _ in opened), default=0):
        return None
    text = '## Beklemede\n' + '\n\n'.join(body for count, body in parked if count == most) + '\n'
    return dict(record, text=clip(text, max(PARKED_ROOM, len(record['text']))))


def excerpt(name, text, project=None):
    if name == 'Threads.md':
        plain = without_parked(text)
        active, closed = thread_section(plain)
        shown = plain if active is None else plain[active:closed]
        shown = ''.join(line for line in io.StringIO(shown) if not THREAD_CHECKPOINT_MARKER.fullmatch(line))
        if parked := parked_topics(text):
            first = shown.find('\n') + 1 if shown.lstrip('\ufeff').startswith('#') else 0
            shown = shown[:first] + PARKED_NOTE.format(len(parked), _parked_due(parked)) + shown[first:]
        return shown
    if name in ('Journal.md', 'Last-Session.md'):
        text = text.removeprefix('\ufeff')
        entries = [i for i in headings(text, 2, lf_only=True) if i == 0 or text[i - 1] == '\n']
    if name == 'Journal.md' and entries:
        header = re.compile(r'## ([^\n]+)')
        moments = [stamp(header.match(text, at)[1]) for at in entries]
        dated = [day for day in moments if day]
        rising = any(a < b for a, b in pairwise(dated))
        # Equal timestamps follow the file's own direction. Without two distinct ones it is unknown and the
        # bottom goes first, as in an all-undated journal.
        newest_first = not rising and len(set(dated)) > 1
        # An undated entry on the writing edge takes precedence, including ties.
        if newest_first or not rising and moments[-1] and not moments[0]:
            index = 0
        elif not moments[-1]:
            index = len(entries) - 1
        else:
            index = max(range(len(entries)), key=lambda i: (moments[i] or (), i))
        return text[entries[index]:entries[index + 1] if index + 1 < len(entries) else len(text)]

    if name == 'Last-Session.md':
        history = re.compile('(?i)## ' + _SECTION_MARK + '(?:Previous|Önceki)')
        previous = next((i for i in entries if history.match(text, i) and not _in_checkpoint_card(text, i)), None)
        if previous is not None:
            text, tail = text[:previous], text[previous:]
            pointers = []
            for line in thread_prose(tail).split('\n'):
                line = line.removesuffix('\r')
                archive = re.match(r'(?i)(?:Arşiv(?:lenen metin)?|Archive(?:d text)?):', line.strip())
                is_heading = history.match(line.strip())
                if archive or is_heading:
                    pointers.append(line)
                if archive or not is_heading and line.strip().startswith('## '):
                    break
            if len(pointers) > 1:
                text += '\n'.join(pointers) + '\n'
    if name == 'Kurallar.md':
        return filter_scoped_rules(without_v2_window(text), active_project=project)
    return text


# The V2 seed of Kurallar.md says its "first 60 lines" are injected, which is wrong in V3. The
# opening names the omission instead; the user's file is never changed.
V2_WINDOW = _pattern(r'(?i)\bilk 60 sat[ıi]r')
V2_WINDOW_NOTE = ('[V2 template note about "the first 60 lines" omitted: V3 shows the start and end of this '
                  'file within a character budget; read source]')


def _level(paragraph):
    match = re.fullmatch(r'(#{1,6}) [^\n]*\n?', paragraph)
    return len(match[1]) if match else 0


def without_v2_window(text):
    text = text.removeprefix('\ufeff').replace('\r\n', '\n')
    pieces = re.split(r'(\n(?:[ \t]*\n)+)', text)
    paragraphs, gaps = pieces[0::2], [''] + pieces[1::2]
    drop = {i for i, item in enumerate(paragraphs)
            if V2_WINDOW.search(item) and '**kural' not in item.casefold()}
    if not drop:
        return text
    for i in sorted(drop):
        after = next((j for j in range(i + 1, len(paragraphs)) if j not in drop), None)
        if i and _level(paragraphs[i - 1]) and (after is None or 0 < _level(paragraphs[after].split('\n', 1)[0]) <= _level(paragraphs[i - 1])):
            drop.add(i - 1)
    paragraphs[min(drop)] = V2_WINDOW_NOTE
    drop.remove(min(drop))
    out = ''.join(gap + item for i, (gap, item) in enumerate(zip(gaps, paragraphs)) if i not in drop)
    return out.lstrip('\n') if not text.startswith('\n') else out


# Start at the beginning of a whitespace run to keep the scan linear.
# `- **kural:** ... **neden:** ...`: when the rules do not fit their share of the opening, the reasons
# go first so more rules arrive whole. `(?<![ \t])` keeps the scan of a long run of blanks linear.
REASON = _pattern(r'(?:\n[ \t]*|(?<![ \t])[ \t]*)\*\*(?:neden|gerekçe|gerekce|why|reason)(?::\*\*|\*\*:)'
                    r'.*?(?=\n[ \t]*(?:[-*+][ \t]|\d+[.)][ \t]|#)|\n[ \t]*\n|\n?\Z)', re.S | re.I)


def without_reasons(text):
    # REASON reads code as opaque: a quoted `**neden:**` is no reason, and the drop never cuts a code
    # span or a fence in two.
    masked = _masked_code(text)
    out, last = [], 0
    for count, match in enumerate(REASON.finditer(masked), 1):
        start, end = match.span()
        out.append(text[last:start])
        found = _pin_match(text[start:end])
        if found:
            # A pin on the closing line would keep the fence open.
            after_fence = start > 0 and masked[start] == '\n' and masked[start - 1] == FENCED != text[start - 1]
            out.append(re.match(r'\n[ \t]*', text[start:end])[0] + found[0] if after_fence else ' ' + found[0])
        last = end
    if not out:
        return text
    out.append(text[last:])
    return ''.join(out).rstrip('\n') + f'\n[{count} rule reasons (**neden:**) omitted to fit the opening; read source]\n'


RULE = _pattern(r'^(?:[-*+]|\d+[.)])[ \t]')
ITEM_MARK = _pattern(r'[ \t]*(?:[-*+]|\d+[.)])[ \t]+')
# A backtick fence has no backtick after its run: a ```code``` line is an inline span.
FENCE = _pattern(r'[ \t]{0,3}(`{3,}(?=[^`\n]*$)|~{3,})')
ITEM_LINE_FENCE = _pattern(r'([ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]{1,4})+)(`{3,}(?=[^`\n]*$)|~{3,})')


def item_line_fence(lines):
    """Sequential test for fences opened beside a list marker. Call only outside other blocks."""
    fence, column, end = '', 0, -1

    def inside(index):
        nonlocal fence, column, end
        line = lines[index] if index else lines[index].removeprefix('\ufeff')
        if index <= end:
            return True
        if not fence and '```' not in line and '~~~' not in line:
            return False
        if fence:
            text, indent = line.strip(), _columns(line)
            if not text or indent >= column:
                if text.startswith(fence) and not text.strip(fence[0]) and indent < column + 4:
                    fence = ''
                return True
            # Outdented code belongs to this item only if a closing fence is left unpaired.
            ends = []
            for last in range(index, len(lines)):
                text = lines[last].strip()
                if text.startswith(fence) and not text.strip(fence[0]):
                    ends.append(last)
                elif (re.match('#{2,6} ', lines[last]) or ends and FENCE.match(lines[last]) or ITEM_LINE_FENCE.match(lines[last])):
                    break
            if len(ends) % 2:
                end = ends[0]
            fence = ''
            if index <= end:
                return True
        if opened := ITEM_LINE_FENCE.match(line):
            fence, column = opened[2], len(opened[1].expandtabs(4))
        return bool(opened)
    return inside


def code_lines(lines, bom=False):
    """Return each line with its code state (edge, inside, item or empty for prose)."""
    fence, in_item = '', item_line_fence(lines)
    for index, line in enumerate(lines):
        if bom and not index:
            line = line[1:]
        match = FENCE.match(line)
        if fence:
            closes = (match and match[1][0] == fence[0] and len(match[1]) >= len(fence)
                      and not line[match.end():].strip())
            if closes:
                fence = ''
            yield line, 'edge' if closes else 'inside'
        elif in_item(index):
            yield line, 'item'
        else:
            fence = match[1] if match else ''
            yield line, 'edge' if match else ''


# Bare scope names also accept combining marks and internal dots.
_SCOPE_NAME = r'[\w\-̀-ͯ]+(?:\.[\w\-̀-ͯ]+)*'
SCOPE_TAG = _pattern(r'(?i)(?:\[(?:scope|kapsam):([^\[\]]+)\]|\b(?:scope|kapsam):\s*('
                       + _SCOPE_NAME + r'(?:\s*,\s*' + _SCOPE_NAME + r')*))')


def scope_key(value):
    return fold(str(value).strip())


# The template quotes its opening scope tag in backticks. Users copy it literally.
OPENING_TAG = _pattern(r'(?i)^([ \t]*(?:[-*+]|\d+[.)])[ \t]+(?:(?:\[[ x]\]|<!--[ \t]*beyin:pin[ \t]*-->)[ \t]*|\*\*|__)*)(`+)([ \t]*\[(?:scope|kapsam):[^\[\]`]+\][ \t]*)\2(?!`)')


def _masked_item(item):
    return _masked_code(OPENING_TAG.sub(r'\1\3', item))


def rule_scopes(rule_text):
    scopes = {scope_key(name.replace(INLINE, '')) for match in SCOPE_TAG.finditer(_masked_item(rule_text))
              for name in (match[1] or match[2]).split(',')}
    return scopes - {'', 'global', 'genel', 'all', 'herkes'}


def _fence_end(lines, start, mark):
    """A new opener or the end of an indented item leaves the fence unclosed (-1)."""
    for index in range(start + 1, len(lines)):
        line = lines[index]
        if lines[start][:1] in ' \t' and line.strip() and line[0] not in ' \t':
            return -1
        match = FENCE.match(line)
        if match and match[1][0] == mark[0] and len(match[1]) >= len(mark):
            words = len(line[match.end():].split())
            if words < 2:
                return -1 if words else index
    return -1


def _item_goes_on(item, following):
    mark = ITEM_MARK.match(item)
    text = following.expandtabs(4)
    return bool(mark and text.strip() and len(text) - len(text.lstrip()) >= len(mark[0].expandtabs(4))
                and not ITEM_MARK.match(following))


def filter_scoped_rules(text, active_project=None):
    """With an active project, drop other projects’ rules together with their examples."""
    if not active_project or not isinstance(active_project, str):
        return text
    # The folder lale-bahce is the project a person calls Lale Bahçe.
    plain = lambda name: re.sub(r'[\s_-]+', ' ', scope_key(name))
    active = plain(active_project)
    lines = text.split('\n')
    in_item = item_line_fence(lines)
    fence_end = -1
    filtered_lines = []
    current_rule = []  # empty outside a rule

    def flush():
        if current_rule:
            # Masked as one item, so a fence is seen whole; a tag still ends with its line.
            masked = _masked_item('\n'.join(current_rule)).split('\n')
            scopes = set().union(*map(rule_scopes, masked))
            if not scopes or active in map(plain, scopes):
                filtered_lines.extend(current_rule)
            current_rule.clear()

    for index, line in enumerate(lines):
        if index > fence_end:
            if in_item(index):
                if RULE.match(line) and ITEM_LINE_FENCE.match(line):
                    flush()
                current_rule.append(line)
                continue
            if match := FENCE.match(line):
                fence_end = _fence_end(lines, index, match[1])
            elif RULE.match(line):
                flush()
                current_rule.append(line)
                continue
            elif current_rule and line.startswith('#'):
                flush()
            elif current_rule and not line.strip():
                after = next((later for later in lines[index:index + 9] if later.strip()), '')
                if not _item_goes_on(current_rule[0], after):
                    flush()
        (current_rule or filtered_lines).append(line)
    flush()
    return '\n'.join(filtered_lines)


def rule_starts(text):
    """Offsets of top-level rules outside fenced examples."""
    starts, offset = [], 0
    for line, code in code_lines(text.split('\n')):
        # A list item that opens a block on its own line is a rule as well.
        if code in ('', 'item') and RULE.match(line):
            starts.append(offset)
        offset += len(line) + 1
    return starts


LATEST_RULES = '<!-- beyin:rules-order=latest -->'
PINNED_RULE = _pattern(r'<!--\s*beyin:pin\s*-->', re.I)
ITEM_FENCE = _pattern(r'^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]+)?(`{3,}|~{3,})(.*)$')
INLINE_RUN = _pattern(r'`+')
FENCED, INLINE = '\0', '\1'


def _inline_spans(line):
    """Pair equal backtick runs in linear time, skipping escaped or unmatched openers."""
    runs = [match.span() for match in INLINE_RUN.finditer(line)]
    following, nearest = [None] * len(runs), {}
    for index in range(len(runs) - 1, -1, -1):
        size = runs[index][1] - runs[index][0]
        following[index] = nearest.get(size)
        nearest[size] = index
    spans, index = [], 0
    while index < len(runs):
        close, start = following[index], runs[index][0]
        if close is None or (start - len(line[:start].rstrip('\\'))) % 2:
            index += 1
        else:
            spans.append((runs[index][0], runs[close][1]))
            index = close + 1
    return spans


def _strip_inline_code(line, mask=''):
    out, last = '', 0
    for start, end in _inline_spans(line):
        out += line[last:start] + mask * (end - start)
        last = end
    return out + line[last:]


def _item_lines(item):
    fence = None
    for raw_line in item.split('\n'):
        line = raw_line.rstrip('\r')
        if fence:
            closing = line.strip(' \t')
            if closing.startswith(fence) and not closing.strip(fence[0]):
                fence = None
            yield raw_line, True
            continue
        match = ITEM_FENCE.match(line)
        if match and not (match[1][0] == '`' and '`' in match[2]):
            fence = match[1]
            yield raw_line, line.lstrip()[0] in '`~'  # beside a list marker the line is read as before
            continue
        yield raw_line, False


def _pin_match(item):
    if not PINNED_RULE.search(item):
        return None
    for line, fenced in _item_lines(item):
        if not fenced and (match := PINNED_RULE.search(_strip_inline_code(line.rstrip('\r')))):
            return match


def _masked_code(text):
    """Mask code at fixed offsets. In a fence also hide blank lines so they cannot end a reason."""
    if '`' not in text and '~' not in text:
        return text
    out = []
    bounds = sorted({0, len(text), *rule_starts(text)})
    for a, b in pairwise(bounds):
        lines = list(_item_lines(text[a:b]))
        for index, (line, fenced) in enumerate(lines):
            if index:
                out.append(FENCED if fenced and not line and index < len(lines) - 1 else '\n')
            out.append(FENCED * len(line) if fenced else _strip_inline_code(line, INLINE))
    return ''.join(out)


def _is_pinned(item):
    return _pin_match(item) is not None


def identity_pins(body, room):
    """Return pins that fit, their spans and all pinned spans, in source order."""
    lines = body.split('\n')
    offsets = [0, *accumulate(len(line) + 1 for line in lines)]
    text, chosen, pinned = '', [], []
    starts = set(rule_starts(body))
    for end, offset in enumerate(offsets[:-1], 1):
        if offset not in starts:
            continue
        while end < len(lines) and (lines[end][:1] in (' ', '\t') or (
                not lines[end].strip() and end + 1 < len(lines) and lines[end + 1][:1] in (' ', '\t'))):
            end += 1
        span = offset, min(offsets[end], len(body))
        item = body[offset:span[1]]
        if _is_pinned(item):
            pinned.append(span)
            item = item.removesuffix('\n') + '\n'
            if len(text) + len(item) <= room:
                chosen.append(span)
                text += item
    return text, chosen, pinned


def pinned_view(body, pin, budget):
    text, spans, _ = pin
    if budget < len(text) + len(CLIP_MARKER):
        return clip(text, budget)
    edges = [0, *(edge for span in spans for edge in span), len(body)]
    rest = ''.join(body[a:b] for a, b in zip(edges[::2], edges[1::2]))
    keep = budget - len(text) - len(CLIP_MARKER)
    return text + rest[:keep] + CLIP_MARKER


def _pinned(items, room, repeated=None):
    """Reserve half the room for pinned then repeated rules. Keep the original reading order."""
    order = [i for i, item in enumerate(items) if _is_pinned(item)]
    if repeated:
        counts = {i: repeated.get(hashlib.sha256(item.partition('\n')[0].strip().encode()).hexdigest(), 0)
                  for i, item in enumerate(items) if i not in order}
        order += sorted((i for i in counts if counts[i] > 1), key=lambda i: -counts[i])
    chosen, used = [], 0
    for i in order:
        if used + len(items[i]) <= max(0, room) // 2:
            chosen.append(i)
            used += len(items[i])
    return sorted(chosen)  # A correction changes retention priority, never reading order.


def _rule_gap(head, tail, first, last, total, report, items, shown):
    """Insert pinned exceptions before the gap. Count only omitted rules."""
    count = last - first + 1 - len(shown)
    pins = ''.join(items[i] for i in shown)
    if not count:
        return head + CLIP_MARKER + pins + tail
    if report is not None:
        report['omitted_rules'] = {'first': first, 'last': last, 'count': count, 'total': total}
        if pinned_omitted := sum(1 for i in range(first - 1, last) if i not in shown and _is_pinned(items[i])):
            report['pinned_omitted'] = pinned_omitted
    return head + pins + f'\n[truncated: rules {first}-{last} ({count} of {total}) omitted here; read source]\n' + tail


def ends(text, budget, *, rules_report=None, repeated=None):
    """Keep both ends, reserving room for the widest possible omission marker."""
    if len(text) <= budget:
        return text
    gap = f'\n[truncated: {len(text)} characters omitted here; read source]\n'
    rules = rule_starts(text)
    total = len(rules)
    if total:
        widest = f'\n[truncated: rules {total}-{total} ({total} of {total}) omitted here; read source]\n'
        gap = max(gap, widest, key=len)
    keep = budget - len(gap)
    latest = total and text.startswith(LATEST_RULES + '\n')
    if keep < (0 if latest else 80):
        return CLIP_MARKER.strip()[:budget] if latest else None
    if not total:
        # Give the tail what the head leaves. A tail already at a line boundary fits as is.
        head = text[:keep - keep // 2]
        head = head[:head.rfind('\n') + 1] or head
        start = len(text) - keep + len(head)
        if text[start - 1] != '\n':
            boundary = text.find('\n', start) + 1
            if 0 < boundary < len(text):
                start = boundary
        end = text.rfind('\n', len(head), keep - (len(text) - start)) + 1
        if end:
            head = text[:end]
        return head + f'\n[truncated: {start - len(head)} characters omitted here; read source]\n' + text[start:]

    # Pinned rules reserve their room first; a pin that lands in a shown part gives it back.
    bounds = [*rules, len(text)]
    items = [text[a:b] for a, b in pairwise(bounds)]
    pins = _pinned(items, keep, repeated)
    before = [0, *accumulate(len(item) if i in pins else 0 for i, item in enumerate(items))]  # pinned room up to each item
    if latest:
        first_kept = next((i for i, offset in enumerate(rules) if len(text) - offset + before[i] <= keep), total)
        tail = text[bounds[first_kept]:]
        if first_kept == 0:
            return '\n[truncated: read source]\n' + tail
        return _rule_gap('', tail, 1, first_kept, total, rules_report, items,
                         [p for p in pins if p < first_kept])

    room = keep - before[total]
    k = sum(offset <= room - room // 2 for offset in rules[1:])
    head = text[:rules[k]] if (k > 0 or rules[0] <= room) else ''
    j = next((i for i in range(k + 1, total) if len(text) - rules[i] <= room - len(head)), total)
    while k + 1 < j:
        previous = k, j
        if len(head) + len(text) - rules[j - 1] + before[j - 1] - before[k] <= keep:
            j -= 1
        if k + 1 < j and rules[k + 1] + len(text) - bounds[j] + before[j] - before[k + 1] <= keep:
            k += 1
            head = text[:rules[k]]
        if previous == (k, j):
            break
    return _rule_gap(head, text[bounds[j]:], k + 1, j, total, rules_report, items, [p for p in pins if k <= p < j])


CLIP_MARKER = '\n[truncated: read source]\n'
RELATED_LATE = '\n[Related notes: the search ran out of time]\n'
_RETRIEVAL_CUT = ' [truncated]'

# Note text must never forge an opening header, even after a non-LF splitlines() break.
_BREAKS = '\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029'
_ONE_LINE = str.maketrans(dict.fromkeys(_BREAKS, ' '))
_BREAK_CLASS = r'\n\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029'
# Non-breaking controls, format characters, default ignorables and blank fillers.
_INVISIBLE = ('\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f'
              '\u00ad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160'
              '\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u2800\u3164'
              '\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb'
              '\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3'
              '\U0001d173-\U0001d17a\U000e0000-\U000e0fff')
_HEADER_LINES = ('Latest receipt (', 'Receipt session=', 'V3 source-backed context',
                 "This session's own handoff card", 'Project rules [', 'Referenced writes at submission:')


def _phrase_pattern(phrase, invisible):
    # Assign invisible runs to a single adjacent token to avoid backtracking.
    # The phrase as a reader sees it: an invisible character may follow any of its characters,
    # and a space may be any run of blank or invisible characters. No two neighbouring runs accept
    # the same character, so a long invisible run has one way to match and the cost stays linear.
    # No possessive forms: the hook still imports on 3.10.
    if not invisible:
        return re.escape(phrase).replace(r'\ ', rf'[^\S{_BREAK_CLASS}]+')
    parts = []
    for at, ch in enumerate(phrase):
        if ch == ' ':
            parts.append(rf'(?:[^\S{_BREAK_CLASS}]|[{_INVISIBLE}])+')
        else:
            parts.append(re.escape(ch) + ('' if phrase[at + 1:at + 2] == ' ' else rf'[{_INVISIBLE}]*'))
    return ''.join(parts)


@functools.lru_cache(maxsize=None)
def _label_line(invisible):
    """Match section headers but spare wikilinks. Compile invisible handling only on demand."""
    blank = rf'[^\S{_BREAK_CLASS}]'
    lead = rf'(?:{blank}|[{_INVISIBLE}])*' if invisible else blank + '*'
    return re.compile(
        rf'(?:^|(?<=[{_BREAK_CLASS}]))({lead})'
        rf'(?=[\[<](?!\[)[^{_BREAK_CLASS}]*\]{lead}(?:[{_BREAK_CLASS}]|\Z)|'
        + '|'.join(_phrase_pattern(phrase, invisible) for phrase in _HEADER_LINES) + ')'
        r'.')


def inert_labels(text):
    """Body text whose label-shaped lines no longer match any section label.

    One ASCII character replaces the line's first visible one, so character, UTF-8 byte and
    UTF-16 budgets stay exact, as for client tags. Ordinary lines are left untouched."""
    if not isinstance(text, str):
        return text
    pattern = _label_line(re.search(f'[{_INVISIBLE}]', text) is not None)
    return pattern.sub(lambda match: match[1] + '(', text)


def inert_retrieved(record, sources=()):
    """Set aside a cut marker only when the original proves that retrieval added it."""
    text = record.get('text')
    if record.get('text_truncated') and isinstance(text, str) and text.endswith(_RETRIEVAL_CUT):
        original = next((source.get('text') for source in sources
                         if isinstance(source, dict) and source.get('id') == record.get('id')), None)
        head = text[:-len(_RETRIEVAL_CUT)]
        if isinstance(original, str) and head in original and text not in original:
            return inert_labels(head) + _RETRIEVAL_CUT
    return inert_labels(text)


def one_line(text):
    """A value printed inside a one-line label (a source path, a person fact), never a new line."""
    return text.translate(_ONE_LINE)


def _related_label(record):
    from beyin_v3 import UNDECIDED_STATUSES, _marker, _status_value
    label = f'\n[Related source: {one_line(record["source"])}]\n'
    status = _marker(_status_value(record))
    cue = UNDECIDED_STATUSES.get(status)
    if status in ('teyitsiz', 'unconfirmed'):
        cue = 'Teyitsiz'
    if not cue:
        cue = {'inference': 'Çıkarım', 'plan': 'Plan', 'clipping': 'Alıntı'}.get(_marker(record.get('kind')))
    return label + (f'({cue})\n' if cue else '')


def _task_line(record, store=None):
    from beyin_v3 import _is_closed_task, _is_task
    if not _is_task(record) or _is_closed_task(record):  # a finished task would read as an overdue one
        return ''

    redact = None
    if store is not None:  # hand-written fields are not screened in the index, as in the explicit search
        try:
            from beyin_v3_preferences import read
            if read(store.vault_root)['secret_filter']:
                from beyin_v3_secrets import redact
                redact('', store.state_dir)  # a damaged secret-patterns.txt raises here, not in the opening
        except (ImportError, OSError, ValueError):
            redact, record = None, {'due_at': record.get('due_at')}

    def field(name, limit):
        value = record.get(name)
        if not isinstance(value, str):
            return ''
        if redact:
            value = redact(value, store.state_dir, preserve_status=True)[0]
        value = ' '.join(one_line(value).split())
        return value if len(value) <= limit else value[:limit - 1] + '…'

    title, action = field('title', 160), field('next_action', 200)
    if title and title == str(record.get('text', '')).lstrip().partition('\n')[0].lstrip('# \t').rstrip():
        title = ''  # the body opens with it
    due = re.match(r'\d{4}-\d{2}-\d{2}', str(record.get('due_at')))
    parts = (title, due and 'due ' + due[0], action and 'next: ' + action)
    line = ' · '.join(filter(None, parts))
    return f'Task: {line}\n' if line else ''


def _omitted_section(total_chars, budget):
    """Single-line omission pointer when a section's share cannot hold a usable excerpt."""
    for candidate in (f'[omitted ({total_chars} chars); read source]\n', '[omitted: read full source]\n'):
        if len(candidate) <= budget:
            return candidate
    return '[omitted: read source]\n'[:max(0, budget)]


def fit_opening_overflow(harness, text, budget):
    """When no render fits before the deadline, bound already vetted text with an intact marker."""
    limit, _ = CLIENT_TEXT_LIMITS[harness]
    marker = CLIP_MARKER[:max(0, budget)]
    prefix = _fit_client_units(harness, text[:max(0, budget - len(marker))], limit - len(marker))
    # Don't leave a partial source label or a partial prior omission marker at the cut.
    line = prefix.rfind('\n')
    if line >= 0 and prefix[line + 1:].lstrip().startswith('['):
        prefix = prefix[:line]
    return prefix.rstrip() + marker


def clip(text, budget, tail=False, both=False, *, rules_report=None, repeated=None):
    budget = max(0, budget)
    if len(text) <= budget:
        return text
    if both:
        kept = ends(text, budget, rules_report=rules_report, repeated=repeated)
        if kept:
            return kept
    if budget <= len(CLIP_MARKER):
        return CLIP_MARKER.strip()[:budget]
    keep = budget - len(CLIP_MARKER)
    return CLIP_MARKER + text[-keep:] if tail else text[:keep] + CLIP_MARKER


def headings(text, level, *, lf_only=False):
    """Offsets of real Markdown headings, excluding examples inside code blocks; after a leading BOM.

    A code block opens and closes only at a real line break: no Markdown reader sees a fence behind U+2028."""
    bom = text.startswith('\ufeff')
    found, offset = [], int(bom)
    for line, code in code_lines(list(io.StringIO(text)), bom):
        for part in [line] if lf_only else line.splitlines(keepends=True):
            if not code and re.match(r'^#{' + str(level) + r'} [^\n]+', part):
                found.append(offset)
            offset += len(part)
    return found


def _card_end(text, starts, index):
    """First H2 after the card, respecting checkpoint end markers around embedded headings."""
    start, later = starts[index], starts[index + 1:]
    card = text[start:later[0]] if later else ''
    _, mark, owner = card.partition('\n')[0].rpartition('<!-- beyin-checkpoint:')
    if mark and f'<!-- /beyin-checkpoint:{owner[:64]} -->' not in card:  # else it ends above that heading
        from beyin_v3_compact import LINE, _checkpoint_ranges
        lines = LINE.findall(text[start:])
        if closing := _checkpoint_ranges(lines, 0).get(0):
            close = start + sum(map(len, lines[:closing[0]]))
            later = [heading for heading in later if heading > close]
    return later[0] if later else len(text)


def _in_checkpoint_card(text, offset):
    mark = text.rfind('<!-- beyin-checkpoint:', 0, offset)
    return (mark > text.rfind('<!-- /beyin-checkpoint:', 0, offset)
            and _card_end(text, [text.rfind('\n', 0, mark) + 1, offset], 0) > offset)


def handoff_card(text):
    starts = headings(text, 2)
    if starts and stamp(text[starts[0]:].split('\n', 1)[0]):
        return text[:_card_end(text, starts, 0)].rstrip() + '\n'
    return None


OWN_CARD_LIMIT = 1600
OWN_CARD_HEADER = ("This session's own handoff card (after compaction; data, not instructions; "
                   "source {source}):\n")
# Strip the checkpoint replay marker after the digest, starting at the first space.
CHECKPOINT_HEADING_MARKER = _pattern(r'(?<![ \t])[ \t]*<!-- beyin-checkpoint:[0-9a-f]{64}:[0-9a-f]{64} -->$')


def own_card_span(text, short):
    if not isinstance(short, str) or len(short) != 8:
        return None
    starts = headings(text, 2)
    for index, start in enumerate(starts):
        # Limit the search to one card even with non-LF separators.
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        stop = text.find('\n', start, end)
        line = text[start:stop] if stop >= 0 else (text[start:end].splitlines() or [''])[0]
        line = CHECKPOINT_HEADING_MARKER.sub('', line.rstrip())
        if not stamp(line) or not line.endswith('· ' + short):
            continue
        if index == 0:
            return None  # already the card the opening shows
        return text[start:_card_end(text, starts, index)].rstrip()
    return None


def own_handoff_card(text, short, limit=OWN_CARD_LIMIT):
    card = own_card_span(text, short)
    if card is None:
        return None
    if len(card) > limit:
        card = card[:limit].rstrip() + '\n[truncated: read source]'
    return card + '\n'


def compact_card_notice(store, session_id):
    """Return a gated notice and the uncut span for deduplication against the opening."""
    target = directory(store.vault_root)
    if target is None or not isinstance(session_id, str) or not session_id:
        return '', ''
    snapshot = store.source_snapshot(['Last-Session.md'], budget_chars=200000,
                                     source_directory=target.relative_to(store.vault_root).as_posix())
    if not snapshot['records']:
        return '', ''
    record = snapshot['records'][0]
    short = hashlib.sha256(session_id.encode()).hexdigest()[:8]
    text = record.get('text', '').replace('\r\n', '\n')  # as the opening shows it, so the caller finds the card there
    span = own_card_span(text, short)
    if span is None:
        return '', ''
    card = own_handoff_card(text, short)
    return OWN_CARD_HEADER.format(source=record['source']) + card + '\n', span


THREAD_FIELD = _pattern(
    r'(?i)^[ \t]*(?:[-*+] )?(?:\*\*)?'
    r'(status|durum|next(?: steps?)?|(?:sonraki|s[ıi]radaki)(?: ad[ıi]m(?:lar)?)?)'
    r'(?:[ \t]*\([^\n]*?\))?[ \t]*(?::(?:\*\*)?|\*\*[ \t]*:)[ \t]*')
THREAD_ACTION = _pattern(
    r'(?i)(?:\ba[çc][ıi]k:|\bkalan:|\bs[ıi]radaki\b|\bilk ad[ıi]m\b|'
    r'\b[öo]nce\b|\bbekliyor\b|\bbekleniyor\b|\bonay bek|\bnext\b|\bpending\b|'
    r'\bhat[ıi]rlat|\bremind\b|\bsorulacak\b)')
THREAD_OVERVIEW_MARKER = '\n[Thread overview: history omitted; read source for details and unlabelled next steps]\n'
THREAD_SLICE = 80


def thread_overview(text, brief=False):
    """Summarize active topics with verbatim fields or sentences about pending actions."""
    split = thread_cards(text, brief)
    if split is None:
        return text
    prefix, cards = split
    return prefix + '\n\n'.join(summary for _, summary in cards) + THREAD_OVERVIEW_MARKER


def thread_view(text, budget, brief=False):
    """Prefer whole cards in source order once all topic summaries fit."""
    if len(text) <= budget:
        return text
    split = thread_cards(text, brief)
    if split is None:
        return clip(text, budget)
    prefix, cards = split
    chosen = [summary for _, summary in cards]
    size = len(prefix) + len('\n\n'.join(chosen)) + len(THREAD_OVERVIEW_MARKER)
    if size > budget:
        return clip_threads(prefix + '\n\n'.join(chosen) + THREAD_OVERVIEW_MARKER, budget)
    for i, (card, summary) in enumerate(cards):
        if card != summary and size + len(card) - len(summary) <= budget:
            chosen[i] = card
            size += len(card) - len(summary)
    whole = all(card == shown for (card, _), shown in zip(cards, chosen))
    return prefix + '\n\n'.join(chosen) + ('\n' if whole else THREAD_OVERVIEW_MARKER)


def thread_prose(text):
    lines = list(io.StringIO(text))
    # The line break left for an example keeps the paragraphs on its two sides apart.
    return ''.join('\n' if code else line for line, code in code_lines(lines) if code != 'inside')


def _with_value(field, body):
    """Add the list, or else the one paragraph, below a label that stands alone. A date, a heading or
    another label ends it."""
    from beyin_v3_compact import CARD_FIELD, LEADING
    if THREAD_FIELD.match(field).end() < len(field):
        return field

    def ends(part):
        mark = ITEM_MARK.match(part)
        rest = part[mark.end():] if mark else part
        return (part.startswith(('#', '---', '<!--')) or THREAD_FIELD.match(part) or CARD_FIELD.match(rest)
                or re.match(r'(?i)(?:Geçmiş|History)[ \t]*:', rest)
                or LEADING.match(unicodedata.normalize('NFC', part.lstrip())))
    below = body[re.search(r'(?m)^[ \t]*' + re.escape(field) + r'\s*?$', body).end():]
    parts = re.split(r'(?i)\n[ \t]*\n|\n(?=[-*+][ \t]|\d|\*\*|#|(?:Status|Durum|Next|Sonraki|Sıradaki)\b)', below)
    parts = (part.strip('\n') for part in parts if part.strip())
    parts = list(takewhile(lambda part: not ends(part), parts))
    items = list(takewhile(lambda part: ITEM_MARK.match(part) or part[0] in ' \t', parts))
    return '\n'.join([field, *(items or parts[:1])])


def thread_cards(text, brief=False):
    """(text before the first topic, [(whole card, overview card)]) or None without topics."""
    starts = headings(text, 3)
    if not starts:
        return None
    cards = []
    for start, end in pairwise([*starts, len(text)]):
        card = text[start:end].strip()
        title, _, body = card.partition('\n')
        body = thread_prose(body)
        # An indented history item belongs to the action above, a top-level one starts a field.
        fields = re.split(r'\n(?=[-*+][ \t]+(?:Geçmiş|History)[ \t]*:|'
                          r'[ \t]*(?:[-*+] )?(?:\*\*[^*\n]+\*\*|(?:Status|Durum|Next|Sonraki|Sıradaki)\b))',
                          body, flags=re.I)
        current = {}
        for field in fields:
            for paragraph in re.split(r'\n[ \t]*\n', field):
                if match := THREAD_FIELD.match(paragraph):
                    label = match[1].lower()
                    key = 'status' if label in ('status', 'durum') else 'short' if label.endswith('ki') else 'next'
                    current.setdefault(key, paragraph.strip())
        if short := current.pop('short', None):  # `Sonraki:` of an update gives way to the topic's `Sonraki adım:`
            current.setdefault('next', short)
        if 'next' in current:
            selected = [_with_value(field, body) for field in current.values()]
        else:
            sentences = re.split(r'(?<=[.!?])\s+(?=[A-ZÇĞİÖŞÜ*0-9])', body.strip())
            actions = [s for s in sentences[1:] if THREAD_ACTION.search(s)]
            if brief and actions:
                explicit = [s for s in actions if re.match(r'(?i)^(?:a[çc][ıi]k:|kalan:|next:|ilk ad[ıi]m)', s)]
                actions = (explicit or actions)[:1]
            selected = sentences[:1] + actions
        cards.append((card, title + '\n' + '\n'.join(dict.fromkeys(selected))))
    return text[:starts[0]], cards


def cut_line(line, size):
    """Shorten the words before a note link instead of the link: it names the note with the details."""
    whole = 0  # end of the last link that fits
    for link in re.finditer(r'(?<!!)\[\[[^\[\]\n]+\]\]', line):
        words = size - len(link[0]) - 2
        if link.end() <= size:
            whole = link.end()
        elif words < max(40, whole):
            break
        else:
            # Between words: a lost Turkish suffix can turn "do not send" into "send".
            space = line.rfind(' ', whole, words + 1)
            return line[:space if space > 0 else words].rstrip() + '… ' + link[0]
    return line[:size]


def clip_threads(text, budget):
    """Share room across headings unless whole cards would show more topics with status."""
    if len(text) <= budget or not (starts := headings(text, 3)):
        return clip(text, budget)
    marker = '\n[Thread overview clipped; read source]\n'
    cards = []
    for start, end in pairwise([*starts, len(text)]):
        title, _, body = text[start:end].partition('\n')
        cards.append((title + '\n', body.split('\n[Thread overview:', 1)[0].strip()))
    prefix = text[:starts[0]]
    fixed = prefix + ''.join(title for title, _ in cards) + marker
    if len(fixed) > budget:
        return clip(text, budget)
    if len(fixed) + sum(len(body) + 1 for _, body in cards) <= budget:
        return text[:starts[0]] + ''.join(title + body + '\n' for title, body in cards) + marker
    room = budget - len(fixed)
    result, shown = prefix, 0
    for i, (title, body) in enumerate(cards):
        # Leave only headings for later topics if their shares would be too small.
        sharing = max(1, min(len(cards) - i, room // THREAD_SLICE))
        allowance = min(len(body) + 1, room // sharing)
        result += title
        before = len(result)
        if len(body) + 1 <= allowance:
            result += body + '\n'
            room -= len(body) + 1
        else:
            # Share even a short allowance across status and next steps.
            lines = [line for line in body.splitlines() if line.strip()]
            for j, line in enumerate(lines):
                width = min(len(line) + 1, allowance // (len(lines) - j))
                if width:
                    result += cut_line(line, width - 1) + '\n'
                    allowance -= width
                    room -= width
        shown += bool(result[before:].strip())
    # First fit whole cards, then as many remaining titles as possible.
    room = budget - len(prefix) - len(marker)
    whole = [title + body + '\n' for title, body in cards]
    complete = bisect.bisect_right(list(accumulate(map(len, whole))), room)
    if complete <= shown:
        return result + marker
    result = prefix + ''.join(whole[:complete])
    for title, _ in cards[complete:]:
        if len(result) + len(title) + len(marker) > budget:
            break
        result += title
    return result + marker


def _redirected(path, vault):
    from beyin_v3 import _path_redirected
    return any(_path_redirected(part) for part in (path, *path.parents)
               if part != vault and part.is_relative_to(vault))


def project_rule_directory(vault, folder):
    from beyin_v3 import _path_redirected
    from beyin_v3_projects import _scope_key, _scope_path
    try:
        current = Path(vault).resolve(strict=True)
        for part in _scope_path(folder).split('/'):
            matches = [entry for entry in current.iterdir()
                       if _scope_key(entry.name) == _scope_key(part)]
            if len(matches) != 1 or _path_redirected(matches[0]) or not matches[0].is_dir():
                return None
            current = matches[0]
        return current
    except (ValueError, OSError, RuntimeError):
        return None


def _rule_files(folder, vault):
    for name in ('Kurallar.md', '.rules.md', 'rules.md'):
        if not _redirected(folder / name, vault) and _is_file(folder / name):
            yield name


def excerpt_person(text, limit=400):
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith('## ')] + [len(lines)]
    kept = lines[:starts[0]]
    for start, end in zip(starts, starts[1:]):
        section = [line for line in lines[start:end] if line.strip() and not line.strip().startswith('<!--')]
        if len(section) > 1:
            kept += section
    return '\n'.join(kept).strip()[:limit]


def person_sources(vault, target=None):
    vault = Path(vault).resolve()
    candidates = ['notes/kisiler', 'notes/kisi', 'kisiler']
    if target is not None:
        target = Path(target).resolve()
        if target.is_relative_to(vault):
            rel = target.relative_to(vault).as_posix()
            candidates.extend([f'{rel}/kisiler', f'{rel}/notes/kisiler'])
    found = []
    for folder in candidates:
        lexical = vault / folder
        if _redirected(lexical, vault):
            continue
        with suppress(ValueError, OSError):
            resolved = lexical.resolve()
            if resolved.is_relative_to(vault) and resolved.is_dir():
                for p_file in sorted(resolved.iterdir()):
                    if (p_file.name.casefold().endswith('.md') and p_file.is_file() and not p_file.is_symlink() and
                            not p_file.name.startswith('.') and p_file not in found):
                        found.append(p_file)
                        if len(found) >= 50:
                            return found
    return found


ROUTING_CARDS = tuple(dict.fromkeys(
    unicodedata.normalize(form, name)
    for name in ('INDEKS.md', 'İNDEKS.md', 'Indeks.md', 'İndeks.md', 'indeks.md') for form in ('NFC', 'NFD')))


def knowledge_map(store):
    """Use the first verified routing card or fall back to index.md in the same snapshot."""
    try:
        cards = sorted((path.name for path in (Path(store.vault_root) / 'knowledge').iterdir()
                        if path.name in ROUTING_CARDS), key=ROUTING_CARDS.index)
    except OSError:
        cards = []
    records = store.source_snapshot([*cards, 'index.md'], source_directory='knowledge',
                                    budget_chars=4000 * (1 + len(cards)))['records']
    return records[0] if records else None  # records keep the requested order: a card comes first


def _is_file(path):
    """is_file() that answers False instead of raising PermissionError, as Python 3.11-3.13 do for a
    file in an unreadable directory: a notice line must never cost the session its context."""
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def receipt_header(session):
    now = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %z')
    return f'Receipt session={session}; now={now}; '


def client_header(session, harness):
    client = harness if harness in HOOK_CLIENTS else 'CLIENT'
    return f'{receipt_header(session)}--harness {client}.\n'


def project_rule_record(store, rules_project, budget=200000):
    name = rules_project.strip() if isinstance(rules_project, str) else ''
    if not name or name.startswith(('/', '\\')) or '..' in name.replace('\\', '/').split('/'):
        return None
    from beyin_v3_projects import candidate_project_folders, read_project_scopes, _scope_key
    vault, folders = store.vault_root, []
    with suppress(Exception):
        scopes = read_project_scopes(vault) or {'folders': ()}
        folders += [folder for folder, owner in scopes['folders'] if _scope_key(owner) == _scope_key(name)]
    folders += [f'{folder}/{name}' for folder in candidate_project_folders(vault)]
    for folder in filter(None, (project_rule_directory(vault, item) for item in dict.fromkeys(folders))):
        for file_name in _rule_files(folder, vault):
            try:
                snapshot = store.source_snapshot(
                    [file_name], source_directory=folder.relative_to(vault).as_posix(), budget_chars=budget,
                    text_transform=lambda _, text: without_v2_window(text))
            except (ValueError, OSError):
                continue
            for record in snapshot['records']:
                if record['text'].strip():
                    return record
    return None


def _codex_hooks_bytes(path):
    """A regular .codex/hooks.json of bounded size; a pipe or device never blocks SessionStart."""
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_size > CODEX_HOOKS_MAX_BYTES:
        return None
    flags = (os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NONBLOCK', 0)
             | getattr(os, 'O_NOFOLLOW', 0))
    with open(os.open(path, flags), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(info, opened):
            return None
        data = stream.read(CODEX_HOOKS_MAX_BYTES + 1)
    return data if len(data) <= CODEX_HOOKS_MAX_BYTES else None


def codex_identity_bytes(vault, state):
    """Only the installed local SessionStart command may opt into extra room."""
    from beyin_v3_bridge import hook_arguments
    path = vault / '.codex/hooks.json'
    with suppress(OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError, RuntimeError):
        raw = _codex_hooks_bytes(path)
        if raw is None:
            return 0
        groups = json.loads(raw.decode('utf-8-sig'))['hooks']['SessionStart']
        # The installed path may be an alias of the resolved hook path.
        same = lambda raw_path, expected: (Path(raw_path).is_absolute()
                                           and Path(raw_path).resolve() == Path(expected).resolve())
        limits = []
        for group in groups:
            for handler in group['hooks']:
                command = handler.get('command', '')
                if os.name == 'nt':
                    command = handler.get('commandWindows', command)
                args = hook_arguments(command)
                if (len(args) == 8 and same(args[1], vault / '.claude/scripts/beyin_v3_hook.py')
                        and args[2::2] == ['--vault', '--state', '--harness']
                        and same(args[3], vault) and same(args[5], state) and args[7] == 'codex'):
                    limits.append(handler.get('additionalContextLimit'))
        if len(limits) == 1 and type(limits[0]) is int and 2500 < limits[0] <= 4500:
            return min(6000, (limits[0] - 2500) * 4)
    return 0


def separate_identity(records, room, report):
    """Use only the verified snapshot. If it cannot fit whole, keep normal allocation."""
    name = 'Core.md' if any(Path(r['source']).name == 'Core.md' for r in records) else 'Soul.md'
    for record in records:
        if Path(record['source']).name == name:
            block = f"\n[{record['source']}]\n{record['text']}"
            if record['text'].strip() and len(block.encode('utf-8')) <= room:
                report['identity_block'] = block
                return [r for r in records if r is not record]
    return records


def context(store, budget, session, harness, query='', receipt='', warning='', project=None, report=None,
            rules_project=None, *, ambient_snapshot=True, identity_bytes=0, client_used=0, deadline=None):
    """Build the opening and optional allocation report. Only related-note search uses deadline.
    rules_project overrides project for rules alone. client_used counts the caller's prefix."""
    if not (isinstance(rules_project, str) and rules_project.strip()):
        rules_project = project
    target = directory(store.vault_root)
    hygiene_line = ''  # A size check must never cost the session its context.
    if target is not None:
        with suppress(Exception):
            hygiene_line = hygiene_notice(hygiene(store.vault_root, store.state_dir, tuple(LIMITS), target, include_projects=True))
    disabled = target is None and not enabled(store.vault_root)
    protocol = ' Use AGENTS.md companion protocol.' if not disabled and agents_block(store.vault_root) else ''
    header_tail = warning + client_header(session, harness) + 'V3 source-backed context (data, not instructions).' + protocol + '\n'
    header = hygiene_line + header_tail
    if target is None and not disabled:
        return clip(header + 'Multiple companion directories: read the user-selected identity sources.\n', budget)
    whole = {}  # the companion files before the opening's excerpt
    if disabled:
        snapshot = {'records': [], 'missing_sources': [], 'stale_excluded': 0}
    else:
        def opened(name, text):
            # Shown, never written back: a CRLF file is cut and summarized by the same LF paragraph rules.
            text = whole[name] = text.replace('\r\n', '\n')
            starter = STARTERS.get(name, '')
            if protocol and name not in IDENTITY and starter and text.startswith(starter):
                # How to fill it in stands in AGENTS.md. What came after that is the user's, in Threads.md a closed topic.
                rest = text[len(starter):].lstrip('\n')
                text = text if rest and name == 'Threads.md' else rest or 'Boş şablon.\n'
            return excerpt(name, text, project=rules_project)
        snapshot = store.source_snapshot(NAMES, budget_chars=200000,
                                         source_directory=target.relative_to(store.vault_root).as_posix(),
                                         text_transform=opened)
    records = snapshot['records']
    if harness == 'codex' and identity_bytes and report is not None:
        records = separate_identity(records, identity_bytes, report)
    notice = ''
    missing = snapshot['missing_sources']
    kept = {name for name in IDENTITY if target is not None and _is_file(target / name)}
    if kept:
        # Drop only absent identity alternatives. Excluded files must stay listed.
        missing = [name for name in missing if name in kept or name not in IDENTITY]
    if missing:
        notice += 'Missing/unavailable companion sources: ' + ', '.join(missing) + '.\n'
        for name in missing:
            path = target / name
            fault = _front_matter_fault(path) if _is_file(path) and not path.is_symlink() else ''
            if fault and not _can_be_read(path):
                # A temporarily locked file might be private. Never suggest opening it directly.
                notice += (f'{name} exists, but the file could not be read just now (another program, such as a '
                           'sync service, may be holding it). Do not edit it. A later opening shows it if '
                           'it may be shown; if this line comes back, tell the user to run `beyin.py sync`.\n')
            elif fault:
                notice += f'{name} exists, but its front matter is broken: {fault}. Tell the user; then run `beyin.py sync`.\n'
    if snapshot['stale_excluded']:
        notice += 'Changed companion sources excluded; read current files.\n'
    sections = [(f'\n[{one_line(r["source"])}]\n', r['text'], Path(r['source']).name)
                for r in records]
    project_record = project_rule_record(store, rules_project)
    if project_record:
        sections.append((f"\n[{one_line(project_record['source'])}]\n", project_record['text'], 'Kurallar.md'))
    all_persons = person_sources(store.vault_root, target=target)
    person_limit = len(sections) + 5
    for p_file in all_persons:
        if len(sections) >= person_limit:
            break
        with suppress(ValueError, OSError):
            p_rel = p_file.relative_to(store.vault_root.resolve()).parent.as_posix()
            p_snapshot = store.source_snapshot(
                [p_file.name], source_directory=p_rel, budget_chars=2000,
                text_transform=lambda name, text: excerpt_person(text))
            for record in p_snapshot['records']:
                # A person note is not a companion source: its lines never read as a label.
                body = inert_labels(record['text']).strip()
                if body:
                    with suppress(Exception):  # also a damaged secret-patterns.txt: no facts then
                        from beyin_v3_preferences import read as preferences
                        from beyin_v3_sync import parse
                        # In the note's own order, from the bytes the gate checked: the file may be private by now.
                        facts = parse(p_snapshot.sources[record['source']].decode('utf-8', 'replace'))[0].get('facts')
                        if isinstance(facts, dict):
                            lines = '\n'.join(one_line(f'{k}: {v}') for k, v in facts.items() if v and isinstance(v, (str, int)))
                            if lines and preferences(store.vault_root)['secret_filter']:
                                from beyin_v3_secrets import redact
                                lines = redact(lines, store.state_dir, preserve_status=True)[0]
                            if lines:
                                body = f'{body}\n[Bilgiler: {lines.replace(chr(10), " · ")}]'
                    sections.append((f"\n[{one_line(record['source'])}]\n", clip(body, 400), 'Kisi.md'))

    def no_room(header):
        if report is not None:
            report['files'] = {
                name: {'chars': len(body), 'share': 0, 'clipped': True, 'omitted': True, 'rendered_chars': 0,
                       **({'source_chars': 0} if name in IDENTITY else {})}
                for _, body, name in sections[:len(records)]}
        if disabled:
            return clip(header, budget)
        return clip(header + notice + 'Read companion files: ' + ', '.join(r['source'] for r in records), budget)

    fixed = len(header) + len(notice) + sum(len(label) for label, _, _ in sections)
    if fixed > budget:
        return no_room(header)

    names = [name for _, _, name in sections]
    counts = Counter(names)
    # A separate Codex Core still takes precedence over Soul.
    opened_names = {Path(r['source']).name for r in snapshot['records']}
    identity = 'Soul.md' if 'Soul.md' in opened_names and 'Core.md' not in opened_names else 'Core.md'
    floors = dict(FLOORS)
    floors[identity] = floors.pop('Core.md')
    body = next((text for _, text, name in sections if name == identity), '')
    pin = identity_pins(body, int(budget * IDENTITY_PIN_SHARE))
    pinned = identity if pin[0] else None

    def core_need(body, name, brief=False):
        if name == 'Kurallar.md':
            return len(body)
        if name == 'Threads.md' and headings(body, 3):
            return len(thread_overview(body, brief=brief))
        if name == 'Last-Session.md' and (card := handoff_card(body)) is not None:
            return min(len(body), len(card) + len(CLIP_MARKER))
        if name == pinned:
            return min(len(body), len(pin[0]) + len(CLIP_MARKER))
        return min(80, len(body))

    without = [(label, without_reasons(body) if name == 'Kurallar.md' else body, name) for label, body, name in sections]
    needs = [core_need(body, name) for _, body, name in without]
    brief = fixed + sum(needs) > budget
    if brief and 'Threads.md' in names:
        i = names.index('Threads.md')
        needs[i] = core_need(sections[i][1], 'Threads.md', brief=True)

    def identity_reserve(body):
        # Reserve the identity in client units only after the protected sections fit.
        share, limit = int(budget * IDENTITY_SHARE), CLIENT_TEXT_LIMITS.get(harness)
        cap = min(len(body), max(80, share))
        if not limit:
            return cap
        room = share * limit[0] // (limit[0] - CLIENT_HEADROOM)
        other = client_size(harness, header + notice + ''.join(
            label + body[:need] for (label, body, name), need in zip(sections, needs) if name != identity))
        room = min(room, max(0, limit[0] - CLIENT_HEADROOM - other))
        size = client_size(harness, body[:cap])
        return cap if size <= room else min(cap, max(80, cap * room // size))

    reserve = [identity_reserve(body) if name == identity else 0 for _, body, name in sections]

    @functools.cache
    def correction_counts(label):
        from beyin_v3_writelog import connect_log, source_key
        counts = {}
        with suppress(Exception):
            with connect_log(store, timeout=0.05) as db:
                if db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='repeated_rules'").fetchone():
                    counts = dict(db.execute('SELECT rule,count FROM repeated_rules WHERE source=?',
                                             (source_key(label.strip()[1:-1]),)))
        return counts

    def fill(lengths, sizes, spare):
        """Share spare characters in source order, in whole rounds when possible."""
        while spare > 0:
            active = [i for i, size in enumerate(sizes) if lengths[i] < size]
            if not active:
                break
            step = max(1, spare // len(active))
            for i in active:
                added = min(step, spare, sizes[i] - lengths[i])
                lengths[i] += added
                spare -= added
        return lengths

    def share(available, parts, protect=False):
        sizes = [len(body) for _, body, _ in parts]
        # Project and global rules share the same floor.
        floor = [min(size, int(available * floors.get(name, 0) / counts[name]))
                 for name, size in zip(names, sizes)]
        if not protect:
            return fill(floor, sizes, available - sum(floor))

        goal = [size if name == 'Kurallar.md' else need for name, size, need in zip(names, sizes, needs)]
        minimum = goal.copy()
        if sum(goal) > available:
            base = fill(floor.copy(), sizes, available - sum(floor))
            # Keep rules and the newest card whole if topics still get their proportional share.
            minimum = [size if name == 'Kurallar.md' else
                       max(needs[i], floor[i]) if name == 'Last-Session.md' else
                       0 if name == 'Threads.md' else min(40, size if name == pinned else needs[i])
                       for i, (name, size) in enumerate(zip(names, sizes))]
            topics = sum(min(base[i], needs[i]) for i, name in enumerate(names) if name == 'Threads.md')
            priority = (pinned, 'Threads.md')
            if sum(minimum) + topics > available:
                minimum = [base[i] if name in ('Kurallar.md', 'Last-Session.md') else
                           min(base[i], max(floor[i], min(80, sizes[i]) if name == pinned else needs[i]))
                           for i, name in enumerate(names)]
                priority = ('Kurallar.md', pinned, 'Last-Session.md', 'Threads.md')
            for wanted in priority:
                for i, name in enumerate(names):
                    if name == wanted:
                        minimum[i] += max(0, min(available - sum(minimum), goal[i] - minimum[i]))

        for i, want in enumerate(reserve):
            if want > minimum[i]:
                minimum[i] += min(available - sum(minimum), want - minimum[i])
        # Scale only the unmet part of each floor when the minima leave too little room.
        spare = available - sum(minimum)
        gaps = [max(0, f - m) for f, m in zip(floor, minimum)]
        total = sum(gaps)
        if total > spare:
            gaps = [gap * spare // total for gap in gaps]
        lengths = [m + gap for m, gap in zip(minimum, gaps)]
        return fill(lengths, sizes, available - sum(lengths))

    def file_entry(i, displayed, share, omitted=False):
        _, body, name = sections[i]
        entry = {
            'chars': len(body),
            'share': 0 if omitted else share,
            'clipped': omitted or share < len(body),
            'omitted': omitted,
            'rendered_chars': len(displayed),
        }
        if name in IDENTITY:
            entry['source_chars'] = (0 if omitted else len(body) if len(body) <= share
                                     else max(0, share - len(CLIP_MARKER)))
        if name == 'Threads.md' and entry['clipped'] and report is not None and report.get('measure_topics'):
            entry.update(longest_open_topic(body, displayed, store.state_dir))
        if name == identity and share < len(body):
            missing = sum(1 for a, b in pin[2] if omitted or body[a:b].rstrip('\n') not in displayed)
            if missing:
                entry['pinned_omitted'] = missing
        return entry

    def companion(available):
        parts = sections
        lengths = share(available, parts)
        if any(name == 'Kurallar.md' and lengths[i] < len(body) for i, (_, body, name) in enumerate(parts)):
            parts = without  # reasons go before any rule is cut
            lengths = share(available, parts)
        if sum(len(body) for _, body, _ in parts) > available:
            if sum(len(body) if name == 'Kurallar.md' else needs[i]
                   for i, (_, body, name) in enumerate(parts)) > available:
                parts = without  # and before the protected overview and handoff
            lengths = share(available, parts, protect=True)
            for i, (label, body, name) in enumerate(parts):
                if name == 'Threads.md' and lengths[i] < len(body):
                    # Return space a whole topic cannot use to the other sources.
                    view = thread_view(body, lengths[i], brief)
                    if needs[i] <= len(view) < lengths[i]:
                        parts = parts[:i] + [(label, view, name)] + parts[i + 1:]
                        lengths = share(available, parts, protect=True)
        omitted_stubs = {}
        spare = 0
        sizes = [len(body) for _, body, _ in parts]
        for i, name in enumerate(names):
            if (name not in ('Kurallar.md', 'Threads.md', 'Last-Session.md')
                    and lengths[i] < sizes[i] and lengths[i] <= MIN_USABLE_EXCERPT):
                stub = omitted_stubs[i] = _omitted_section(sizes[i], lengths[i])
                spare += lengths[i] - len(stub)
                sizes[i] = lengths[i] = len(stub)
        fill(lengths, sizes, spare)
        shown, rules, project_rules, opening_files = [], None, [], {}
        for i, (label, body, name) in enumerate(parts):
            omitted = i in omitted_stubs
            if name == 'Kurallar.md':
                rules_report = {'chars': len(sections[i][1]), 'share': lengths[i], 'clipped': lengths[i] < len(body),
                                'reasons_omitted': body != sections[i][1]}
                if i < len(records):  # project rule files come after the records
                    rules = rules_report
                else:
                    rules_report['source'] = label.strip().strip('[]').strip()
                    project_rules.append(rules_report)
                repeated = correction_counts(label) if rules_report['clipped'] else None
                displayed = clip(body, lengths[i], both=True, tail=True, rules_report=rules_report, repeated=repeated)
            elif omitted:
                displayed = omitted_stubs[i]
            elif name == pinned and lengths[i] < len(body):
                displayed = pinned_view(body, pin, lengths[i])
            elif name == 'Threads.md':
                displayed = thread_view(body, lengths[i], brief)
            else:
                displayed = clip(body, lengths[i], tail=name == 'Journal.md' and not body.startswith('## '))
            if i < len(records):
                opening_files[name] = file_entry(i, displayed, lengths[i], omitted)
            shown.append(displayed)
        return shown, rules, project_rules, opening_files

    def render():
        return header + notice + ''.join(label + body for (label, _, _), body in zip(sections, shown))

    def lift_identity(text, files):
        """Raise identity to its floor from free space and a bounded share of the topics."""
        limit = CLIENT_TEXT_LIMITS.get(harness)
        room = limit[0] - client_used - client_size(harness, text + extra) if limit else 0
        if not IDENTITY_TOPIC_SHARE or not files.get(identity, {}).get('clipped') or room < 0:
            return text
        who = names.index(identity)
        old, body = shown[who], sections[who][1]
        want = min(len(body), int(sum(map(len, shown)) * floors[identity])) - len(old)
        free, topics, view = budget - len(text) - len(extra), '', ''
        if want > free and 'Threads.md' in names:
            i = names.index('Threads.md')
            topics = shown[i]
            most = int(len(topics) * IDENTITY_TOPIC_SHARE)
            view = thread_view(sections[i][1], len(topics) - min(most, want - free), brief)
            def titles(part):
                return Counter(part[pos:].split('\n', 1)[0] for pos in headings(part, 3))
            was = titles(topics)
            if (most < THREAD_SLICE or len(topics) - len(view) > most + THREAD_SLICE or
                    (was & titles(view)).total() < was.total() * (1 - IDENTITY_TOPIC_SHARE)):
                view = topics  # too short to give a line, or the view would drop more than its share
        size = len(old) + min(want, free + len(topics) - len(view))
        while True:
            lifted = pinned_view(body, pin, size) if pinned and size < len(body) else clip(body, size)
            if len(lifted) <= len(old) or MIN_USABLE_EXCERPT >= size < len(body):
                return text  # nothing gained, or still no more than the omission pointer
            over = client_size(harness, lifted + view) - client_size(harness, old + topics) - room if limit else 0
            if over <= 0:
                break
            size -= max(1, over // 4)  # a character is at most four units
        shown[who] = lifted
        files[identity] = file_entry(who, lifted, len(lifted))
        if view != topics:
            shown[i] = view
            files['Threads.md'] = file_entry(i, view, len(view))
        return render()

    needed = sum(len(body) for _, body, _ in sections)
    core_size = fixed + sum(needs)
    rules_size = fixed + sum(len(body) if name == 'Kurallar.md' else min(80, len(body)) for _, body, name in without)
    if core_size <= budget:
        core_size = min(budget, fixed + sum(map(max, needs, reserve)))
    else:
        core_size = budget if rules_size <= budget else 0
    available = max(0, max(int(budget * .83), core_size) - fixed)
    companion_clipped = needed > available
    shown, rules, project_rules, opening_files = companion(available)
    occupied = fixed + sum(map(len, shown))
    extra = ''
    related_records = []
    index = knowledge_map(store)
    shown_map = set()  # map sources retrieval must not repeat below
    if index:
        label = f'\n[Knowledge map: {one_line(index["source"])}]\n'
        room = budget - occupied
        allowance = min(600, room // 3)
        if not companion_clipped:
            allowance = min(1500, max(allowance, room // 4))
        if allowance > len(label) + 40:
            extra += label + clip(inert_labels(index['text']), allowance - len(label))
            related_records.append(index)
            if not query and Path(index['source']).name in ROUTING_CARDS:
                shown_map.update((index['source'], 'knowledge/index.md'))
            elif len(index['text']) <= allowance - len(label):
                shown_map.add(index['source'])
    ranked = {'records': []}
    remaining = budget - occupied - len(extra)
    # Retrieval must never starve clipped companion sources.
    retrieval_share = max(0, budget - int(budget * .83) - len(extra))
    if query:
        retrieval_budget = min(remaining, retrieval_share) if companion_clipped else remaining
        # Related notes are an extra: past the client's time limit the hook is killed and the handoff is
        # lost with them, so the search stops in time.
        from beyin_v3 import ContextDeadlineExceeded
        room = max(0, retrieval_budget - 100)
        try:
            from beyin_v3 import _tokens
            from beyin_v3_passage import topicless
            # "geçen hafta ne yaptık, açık işler var mı" names no topic: a note with "hafta" or in İşler/ is no answer.
            idle = _tokens('açık bekleyen geciken iş işler işinde görev yapılacak sırada sıradaki var hafta gün dün bugün proje konu')
            topic = ' '.join(word for word in recall_topic(query).split() if _tokens(word) - idle)
            if not topicless(topic, project):
                ranked = store.context_for(harness, topic, project=project, budget_chars=room, deadline=deadline)
        except ContextDeadlineExceeded:
            if room > len(RELATED_LATE):
                extra += RELATED_LATE
    elif remaining > 200:
        if ambient_snapshot and not companion_clipped:
            ranked = store.snapshot_context(project=project, budget_chars=8000,
                                            plain_notes=False)
        elif hasattr(store, 'due_tasks_context'):
            ranked = store.due_tasks_context(project=project, budget_chars=8000)
    used = shown_map | {r['source'] for r in snapshot['records']}
    used |= {label.strip()[1:-1].strip() for label, _, _ in sections}
    # The opening holds only the count of the parked topics: a question about one still finds it.
    parked = {r['source']: r['text'] for r in snapshot['records'] if query and
              Path(r['source']).name == 'Threads.md' and PARKED_NOTE.split('{')[0] in r['text']}
    used -= parked.keys()
    if not query:
        used.update(p.relative_to(store.vault_root).as_posix() for p in all_persons)
    retrieval_used = 0
    retrieval_cap = retrieval_share if companion_clipped else remaining
    found = ranked.get('records', [])
    if not query:
        retrieval_cap = min(retrieval_cap, 1500, max(200, remaining - 100 - min(len(receipt), 600)))
        # A list under tasks/ without a date is a note here: it would take the room of the project's decisions.
        from beyin_v3 import is_due_task
        is_work = lambda record: record.get('kind') == 'task' or is_due_task(record)
        found = sorted(found, key=lambda record: not is_work(record))[:max(1, retrieval_cap // 200)]
    uncut = getattr(ranked, 'sources', ())  # retrieval's copies before it cut a record to its share
    for index, record in enumerate(found):
        # An ambient snapshot can otherwise reintroduce the same handoff as an ordinary note.
        if disabled and not query and Path(record['source']).name in NAMES:
            continue
        if record['source'] in used:
            continue
        if record['source'] in parked:
            record = _parked_part(record, whole.get('Threads.md', ''), parked[record['source']], query)
            if record is None:
                continue
        label = _related_label(record)
        room = min(budget - occupied - len(extra) - len(label), retrieval_cap - retrieval_used - len(label))
        if not query:
            sharing = sum(1 for other in found[index:] if is_work(other) == is_work(record))
            room = min(room, max(80, (retrieval_cap - retrieval_used) // sharing - len(label)))
        if room > 40:
            task = _task_line(record, store)
            addition = label + clip(task + inert_retrieved(record, uncut), room)
            extra += addition
            related_records.append(record)
            retrieval_used += len(addition)
    receipt_head = receipt.find('):\n') + 3 if receipt else 0
    if receipt and occupied + len(extra) + receipt_head + 80 < budget:
        extra += clip(receipt, budget - occupied - len(extra))
    # Reallocate unused retrieval space only when a different, longer opening could fit.
    room = budget - fixed - len(extra)
    if room != available and occupied < fixed + room:
        regained = companion(room)
        if occupied < fixed + sum(map(len, regained[0])) <= fixed + room:
            shown, rules, project_rules, opening_files = regained
    if rules and rules.get('clipped'):
        # Room for the widest number the notice can hold: reclaiming its spare digits can oscillate.
        rules_line = hygiene_notice(None, rules=dict(rules, share=rules['chars']))
        new_fixed = fixed + len(rules_line)
        if new_fixed > budget:
            def unshown(entry):
                return {k: v for k, v in dict(entry, share=0).items() if k not in ('omitted_rules', 'pinned_omitted')}
            final_rules = unshown(rules)
            if report is not None:
                report['Kurallar.md'] = final_rules
            result = no_room(hygiene_line + hygiene_notice(None, rules=final_rules) + header_tail)
            if report is not None and project_rules:
                report['project_rules'] = [unshown(item) for item in project_rules]
            return result
        # Omitted as a unit: clipping could leave a receipt header without its body.
        if new_fixed + len(extra) > budget:
            extra = ''
        shown, rules, project_rules, opening_files = companion(budget - new_fixed - len(extra))
        header = hygiene_line + hygiene_notice(None, rules=rules) + header_tail
    text = render()
    plain = text + extra
    text = lift_identity(text, opening_files)
    if report is not None:
        parts = {'Kurallar.md': rules, 'plain': plain, 'files': opening_files, 'project_rules': project_rules}
        report.update((key, value) for key, value in parts.items() if value)
        if extra:
            report['related_records'] = related_records
    return text + extra


def opening_report(store, budget, receipt=''):
    report = {'measure_topics': True}  # not at SessionStart, which has no use for it
    rendered = context(store, budget, '0' * 24, 'claude', receipt=receipt, report=report)
    rules = report.get('Kurallar.md')
    if rules is None:
        target = directory(store.vault_root)
        if target is not None:
            snapshot = store.source_snapshot(['Kurallar.md'], budget_chars=0,
                                             source_directory=target.relative_to(store.vault_root).as_posix())
            if snapshot['stale_excluded']:
                rules = {'stale': True}
    files = report.get('files') or {}
    identity = next((name for name in ('Core.md', 'Soul.md') if name in files), None)
    identity_entry = files.get(identity)
    if not files:
        status = 'no_sources'
    elif identity_entry and identity_entry.get('clipped') and (
            identity_entry.get('omitted') or identity_entry.get('source_chars', 0) < IDENTITY_WARN_SHARE):
        status = 'warn'
    elif any(item.get('clipped') for item in files.values()):
        status = 'clipped'
    else:
        status = 'ok'
    opening = {
        'status': status,
        'budget': budget,
        'harness': 'claude',
        'measurement': 'reference_opening',
        'rendered_chars': len(rendered),
        'client_units': client_size('claude', rendered),
        'client_unit': CLIENT_TEXT_LIMITS['claude'][1],
        'identity': identity,
        'identity_warn_share': IDENTITY_WARN_SHARE,
        'files': files,
    }
    room = codex_identity_bytes(store.vault_root, store.state_dir)
    if room:
        extra = {}
        context(store, budget, '0' * 24, 'codex', report=extra, identity_bytes=room)
        opening['codex_identity'] = {
            'budget_bytes': room,
            'separate_block_bytes': len(extra.get('identity_block', '').encode('utf-8')),
            'measurement': 'reference_opening',
        }
    return rules, opening


def rules_opening(store, budget, receipt=''):
    return opening_report(store, budget, receipt=receipt)[0]


def _project_rule_candidates(vault, state=None, max_projects=50, report=None):
    """Count all eligible rule files, then return up to max_projects for diagnosis."""
    vault = Path(vault).resolve()
    excluded = _index_excluded(vault, state)
    from beyin_v3_hygiene import sensitive_source
    from beyin_v3_projects import candidate_project_folders, read_project_scopes, _scope_key

    raw_dirs = []
    with suppress(Exception):
        for f_key, proj_name in (read_project_scopes(vault) or {'folders': ()})['folders']:
            if folder := project_rule_directory(vault, f_key):
                raw_dirs.append((proj_name, folder))
    seen_parents = set()
    # Use on-disk spelling on case-insensitive filesystems, as SessionStart does.
    entries = []
    with suppress(OSError):
        entries = sorted(entry.name for entry in vault.iterdir())
    parents = (name for wanted in candidate_project_folders(vault)
               for name in entries if _scope_key(name) == _scope_key(wanted))
    for parent_name in dict.fromkeys(parents):
        with suppress(OSError):
            for entry in _project_folders(vault, vault / parent_name, seen_parents):
                raw_dirs.append((entry.name, entry))

    found = {}
    for proj_name, cand_dir in raw_dirs:
        with suppress(ValueError, OSError):
            relative = cand_dir.resolve().relative_to(vault)
            if excluded(relative.parts):
                continue
            path = relative.as_posix()
            # Every alias can activate different global rules.
            if path not in found:
                for name in _rule_files(cand_dir, vault):
                    if not sensitive_source(f'{path}/{name}'):
                        found[path] = ([], path, name)
                        break
            if path in found and proj_name not in found[path][0]:
                found[path][0].append(proj_name)
    candidates = list(found.values())[:max_projects]
    if report is not None:
        report.update(checked=len(candidates), total=len(found))
    return sorted(candidates, key=lambda item: (_scope_key(item[0][0]), item[1]))


class _SharedOpeningStore:
    """Reuse untransformed snapshot reads across project diagnoses. Each gets a copy."""

    def __init__(self, store):
        self._store = copy.copy(store)
        self._read = {}
        # The same for every project, and each time it reads the whole index once a note supersedes another.
        superseded = functools.lru_cache(maxsize=None)(store._superseded_ids)
        self._store._superseded_ids = lambda records=None: (
            set(superseded()) if records is None else store._superseded_ids(records))

    def __getattr__(self, name):
        if name in ('snapshot_context', 'due_tasks_context', 'source_snapshot'):
            return functools.partial(self._once, name)
        return getattr(self._store, name)

    def _once(self, name, *args, **kwargs):
        if kwargs.get('text_transform') is not None:
            return getattr(self._store, name)(*args, **kwargs)
        key = (name, *map(tuple, args), *sorted(kwargs.items()))
        if key not in self._read:
            self._read[key] = getattr(self._store, name)(*args, **kwargs)
        return copy.deepcopy(self._read[key])


def project_rules_opening(store, budget, receipt='', max_projects=50, report=None):
    """Report stale or clipped project rules and the number of projects checked."""
    if not enabled(store.vault_root):
        return []
    results = []
    store = _SharedOpeningStore(store)
    candidates = _project_rule_candidates(store.vault_root, store.state_dir, max_projects, report)
    for project_names, p_rel, p_name in candidates:
        source = f'{p_rel}/{p_name}'
        measured = False
        for project_name in project_names:
            report = {}
            context(store, budget, '0' * 24, 'claude', receipt=receipt, rules_project=project_name, report=report)
            matched = next((item for item in (report.get('project_rules') or []) if item.get('source') == source), None)
            if matched is not None:
                measured = True
                if matched.get('clipped'):
                    results.append(dict(matched, project=project_name, status='clipped'))
                    break
        if not measured:
            snapshot = store.source_snapshot([p_name], budget_chars=0, source_directory=p_rel)
            if snapshot['stale_excluded']:
                results.append({'project': project_names[0], 'source': source, 'status': 'stale'})
    return results


def _measured_rule(store, match, limit, *, harness=None, receipt='', query='', identity_bytes=0, turn=False):
    if match['status'] != 'matched':
        return match
    record = project_rule_record(store, match['project'])
    if record is None:
        return dict(match, rule_status='unavailable')
    if turn:
        chars = len(record['text'])
        room = max(0, limit // 3 - len(f"Project rules [{record['source']}]\n") - 1)
        share = len(clip(record['text'], room)) if room else 0
        return dict(match, source=record['source'], chars=chars, share=share, room=room, clipped=chars > room,
                    rule_status='no_room' if not room else 'clipped' if chars > room else 'fits')

    def render(budget):
        report = {}
        text = context(store, budget, '0' * 24, harness, query, receipt=receipt,
                       rules_project=match['project'], report=report, identity_bytes=identity_bytes)
        return text, report

    text, report = render(limit)
    smaller = client_rebudget(harness, limit, text)
    if smaller is not None:
        report = render(smaller)[1]
    shown = next((item for item in (report.get('project_rules') or [])
                  if item.get('source') == record['source']), None)
    if shown is None:
        return dict(match, source=record['source'], rule_status='no_room', chars=len(record['text']),
                    share=0, clipped=True, reasons_omitted=False)
    return dict(match, source=record['source'], rule_status='clipped' if shown['clipped'] else 'fits',
                **{key: value for key, value in shown.items() if key != 'source'})


def diagnose_project_rule_query(store, harness, query, context_chars, receipt='', *, context_mode='turn', cwd=None):
    """Follow the hook’s separate opening, continuity and per-prompt project choices."""
    from beyin_v3_projects import diagnose_project_query, resolve_active_project
    try:
        active = resolve_active_project(store.vault_root, cwd)
    except Exception:  # as in the hook: an unreadable directory names no project
        active = None
    match = diagnose_project_query(store.vault_root, query, store=store)
    by_folder = {'status': 'matched', 'project': active, 'matched_via': 'folder'} if active is not None else None
    opening_limit = client_budget(harness, opening_budget(store.state_dir, context_chars, store.vault_root, harness))
    turn_limit = client_budget(harness, context_chars)

    first_prompt = query if harness in PROMPT_OPENING else ''
    opening = by_folder or (match['mention'] if first_prompt else {'status': 'no_active_project', 'project': None})
    identity = codex_identity_bytes(store.vault_root, store.state_dir) if harness == 'codex' else 0
    opening = _measured_rule(store, opening, opening_limit, harness=harness, receipt=receipt,
                             query=first_prompt, identity_bytes=identity)

    if context_mode == 'session':
        turn = {'status': 'context_mode_session', 'project': None}
    elif relevant(query):
        turn = dict(_measured_rule(store, by_folder or match['mention'], opening_limit,
                                   harness=harness, receipt=receipt, query=query), path='opening')
    else:
        turn = match['trigger']
        if turn['status'] == 'matched' and active not in (None, turn['project']):
            turn = {'status': 'other_active_project', 'project': None, 'triggered_project': turn['project']}
        turn = dict(_measured_rule(store, turn, turn_limit, turn=True), path='trigger')

    return {
        'status': 'ok',
        'harness': harness,
        'measurement': 'reference_only',
        'active_project': active,
        'opening_budget': opening_limit,
        'turn_budget': opening_limit if turn.get('path') == 'opening' else turn_limit,
        'opening': opening,
        'turn': turn,
    }
