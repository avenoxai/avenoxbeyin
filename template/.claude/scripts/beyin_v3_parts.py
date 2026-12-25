"""Declarative registry of the parts Beyin writes into a vault (docs/v3/PARTS.md). Read-only.

The registry is data. The installer and the hook worker read only read_switches(), the user's
.beyin-parts.json; nothing here writes. tests/v3_parts_contract_test.py keeps the registry equal to
what a real install, hook turn and worker write, and to the exclusion mechanism.
A part's paths are the area it writes, not a claim that every file there is Beyin's: never decide
to delete or overwrite from owners(); that stays with the install manifest's file digests.
"""
import json
import os
from pathlib import Path
import re
import stat
import unicodedata

from beyin_v3_exclusions import EXCLUDABLE_COMPONENTS, read_exclusions
from beyin_v3_managed import COMPONENT_PATHS, SKILL_ROOTS
from beyin_v3_preferences import read_person_template

KINDS = ('core', 'files', 'region', 'seed', 'job')
# exclusion: a name in .beyin-exclusions.json (the part's id, or only its group);
# parts_file: .beyin-parts.json; none: always on today.
SWITCHES = ('exclusion', 'parts_file', 'none')
GROUPS = ('adapters', 'skills')
# Kept equal to install_v3.PERSON_TEMPLATE_PATH, install_v3.EMBEDDED_SKILLS and
# beyin_v3_companion.DEFAULT_DIRECTORY / STARTERS by the contract test.
PERSON_TEMPLATE = '📋 Templates/Kisi.md'
COMPANION_DIRECTORY = '🔮 850-Companion'
COMPANION_STARTERS = ('Core.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-kontrol', 'veri-cek')
# beyin_v3_launchers.plan_launchers names, one per platform; each starts with a launchers prefix.
LAUNCHERS = ('Beyni Guncelle.cmd', 'Beyni Güncelle.command', 'Beyni Güncelle.sh', 'Beyni Güncelle.desktop')
# install_v3.LEGACY_RUNNERS: V2 runners a migration rewrites as retired stubs.
LEGACY_RUNNERS = (*('.claude/hooks/' + name + suffix
                    for name in ('session-start', 'session-end', 'pre-compact', 'prompt-counter')
                    for suffix in ('.sh', '.ps1')),
                  '.claude/scripts/flush.py', '.claude/scripts/compile.py')


def _part(part_id, kind, paths, switch, group=None):
    return {'id': part_id, 'kind': kind, 'paths': tuple(paths), 'switch': switch, 'group': group}


# A path entry is an exact file, a folder (ends in "/") or a pattern ("*" matches within one name).
# Unlike beyin_v3_managed.is_component_excluded, a file entry is no prefix: AGENTS.md.bak stays the
# user's. The longest matching entry wins, so .claude/scripts/beyin_v3_hermes_compat.py is the
# Hermes adapter's, not the runtime's.
PARTS = (
    _part('core/runtime', 'core', ('.claude/scripts/beyin_v3*.py', 'beyin.py', '.beyin-runtime.json',
                                   '.beyin-version', '.beyin-exclusions.json', '.beyin-parts.json',
                                   '.beyin-preferences.json', '.beyin-person-template.json', '.beyin-daily-layout.json',
                                   '.beyin-note-language.json', '.beyin-projects.json', '.beyin-workspaces.json',
                                   '.beyin-remote.json'), 'none'),
    _part('core/note-lock', 'core', ('.beyin-note-write/',), 'none'),
    _part('hooks/claude', 'region', ('.claude/settings.local.json', '.claude/settings.json'), 'parts_file'),
    _part('hooks/codex', 'region', ('.codex/hooks.json', '.codex/config.toml'), 'parts_file'),
    _part('harnesses/antigravity', 'region', ('.agents/hooks.json',), 'exclusion'),
    *(_part(name, 'files', COMPONENT_PATHS[name], 'exclusion', 'adapters')
      for name in ('adapters/hermes', 'adapters/kiro', 'adapters/omp', 'adapters/opencode', 'adapters/pi')),
    _part('launchers', 'files', LAUNCHERS, 'exclusion'),
    _part('agents_block', 'region', ('AGENTS.md', 'CLAUDE.md'), 'exclusion'),
    *(_part('skills/' + name, 'files', (root + '/skills/' + name + '/' for root in SKILL_ROOTS), 'exclusion', 'skills')
      for name in SKILLS),
    _part('seed/person-template', 'seed', (PERSON_TEMPLATE,), 'parts_file'),
    _part('seed/companion', 'seed', (COMPANION_DIRECTORY + '/' + name for name in COMPANION_STARTERS), 'parts_file'),
    # The worker mirrors every skill folder, the user's own included, across the three roots. A copy
    # (always on Windows, elsewhere when a link cannot be made) parks backups beside the root it writes.
    _part('jobs/skill-mirror', 'job', (*(root + '/skills/' for root in SKILL_ROOTS),
                                       *(root + '/.skill-backups/' for root in SKILL_ROOTS)), 'parts_file'),
    # Only the reserved view area. A flat daily filename alone never distinguishes a human note.
    _part('jobs/receipt-gate', 'job', ('daily/v3/', 'knowledge/v3/outcomes.md'), 'parts_file'),
    _part('legacy/v2-runners', 'files', LEGACY_RUNNERS, 'none'),
)


# .beyin-parts.json: the user's own file, synced with the vault. Only the installer writes it, when it
# repairs a vault that lost its hidden files: the clients the install record shows as switched off.
# Older releases never read it, and this reader ignores what it does not know, so a new part name
# never breaks a rollback the way a new name in .beyin-exclusions.json would.
PARTS_FILE = '.beyin-parts.json'
PARTS_FILE_LIMIT = 64 * 1024
FILE_SWITCHED = tuple(part['id'] for part in PARTS if part['switch'] == 'parts_file')
HOOK_PARTS = {part['id']: part['paths'] for part in PARTS if part['id'].startswith('hooks/')}


def hook_states(switches):
    """Non-default ownership only. A held registration must stay exactly as found."""
    states = {entry['name']: 'held' for entry in switches['held']}
    states.update(dict.fromkeys(switches['off'], 'off'))
    states.update(dict.fromkeys(switches.get('replaced', ()), 'replaced'))
    return {key: states[key] for key in HOOK_PARTS if key in states}


def unmanaged_hooks(vault):
    return {path for name in hook_states(read_switches(vault)) for path in HOOK_PARTS[name]}


def _ignored_reason(name):
    if name in EXCLUDABLE_COMPONENTS:
        return 'exclusion'  # .beyin-exclusions.json stays the one place for these names
    part = next((part for part in PARTS if part['id'] == name), None)
    if part is None:
        return 'unknown_part'
    return 'core' if part['kind'] == 'core' else 'not_switchable'


def _no_duplicates(pairs):
    """A JSON object whose keys are all different: a name given twice (a careless merge) has no one answer."""
    names = [name for name, _ in pairs]
    if len(set(names)) != len(names):
        raise ValueError('a key is given more than once')
    return dict(pairs)


def _value_text(value):
    try:
        return _shown(json.dumps(value, ensure_ascii=False))
    except (ValueError, RecursionError):
        return '?'


def read_switches(vault):
    """{'off', 'held', 'ignored', 'error'} from .beyin-parts.json. Never raises and never writes.

    A missing file switches nothing off and holds nothing. 'off' lists the parts the user switched
    off. 'held' ({'name', 'reason'}) lists parts this release cannot tell the user wants:
    - reason 'unreadable_file': every part the file switches, when the file is there but cannot be
      read (a symlink, not a regular file, unreadable, too large, not a UTF-8 JSON object, a key
      given twice, "parts" not an object);
    - reason 'unknown_state': a value the part does not support. Only hook registrations accept
      "replaced", reported separately when present.
    A held part does not run, as an off one: running it would write into the vault a part the user
    may have switched off, while holding it only waits until the file is fixed. stopped() is the set
    no caller may run. Unknown part names and top-level keys are ignored."""
    result = {'off': [], 'held': [], 'ignored': [], 'error': None}
    path = Path(vault) / PARTS_FILE
    try:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return result
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('a symbolic link is not read; use a regular file')
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('not a regular file')
        # No link followed and no pipe waited on, even if the file is swapped after the check above.
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
        try:
            descriptor = os.open(path, flags)
        except FileNotFoundError:  # removed between the two calls: as missing
            return result
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('not a regular file')
            raw = stream.read(PARTS_FILE_LIMIT + 1)
        if len(raw) > PARTS_FILE_LIMIT:
            raise ValueError('larger than ' + str(PARTS_FILE_LIMIT // 1024) + ' KB')
        data = json.loads(raw.decode('utf-8').removeprefix('\ufeff'), object_pairs_hook=_no_duplicates)
        if not isinstance(data, dict):
            raise ValueError('expected a JSON object')
        parts = data.get('parts', {})
        if not isinstance(parts, dict):
            raise ValueError('"parts" must be an object')
    except (OSError, ValueError, RecursionError) as exc:
        # The reader's message only: a parse position or an OS reason, never the file's content or path.
        reason = (exc.strerror or type(exc).__name__) if isinstance(exc, OSError) else str(exc)
        result['error'] = PARTS_FILE + ': ' + reason
        result['held'] = [{'name': name, 'reason': 'unreadable_file'} for name in FILE_SWITCHED]
        return result
    for name, value in parts.items():
        if name in FILE_SWITCHED:
            if value == 'off':
                result['off'].append(name)
            elif value == 'replaced' and name in HOOK_PARTS:
                result.setdefault('replaced', []).append(name)
            elif value != 'on':  # "on" is the same as no entry
                result['held'].append({'name': name, 'reason': 'unknown_state', 'value': _value_text(value)})
        else:
            result['ignored'].append({'name': name, 'reason': _ignored_reason(name)})
    return result


def stopped(switches):
    """The parts no installer, worker or command may run: switched off, or held by the file."""
    return frozenset(switches['off']) | frozenset(switches.get('replaced', ())) | frozenset(entry['name'] for entry in switches['held'])


SHOWN_NAMES, SHOWN_LENGTH = 10, 60


def _shown(name, limit=SHOWN_LENGTH):
    """A name read from the user's file as one short token a terminal prints as is."""
    text = ''.join(ch if ch.isprintable() else '?' for ch in str(name))
    return text if len(text) <= limit else text[:limit - 3] + '...'


def _relative(path):
    return unicodedata.normalize('NFC', str(path).replace('\\', '/')).removeprefix('./')


def _matches(text, entry):
    if entry.endswith('/'):
        return text.startswith(entry)
    if '*' in entry:
        return re.fullmatch('[^/]*'.join(map(re.escape, entry.split('*'))), text) is not None
    return text == entry


def owners(path):
    """Ids of the parts whose area holds a vault-relative path: one, none (the user's), or a tie (a bug).

    Case-sensitive: on a case-insensitive file system a lower-case agents.md is reported as the user's."""
    text, best, found = _relative(path), 0, []
    for part in PARTS:
        length = max((len(entry) for entry in part['paths'] if _matches(text, entry)), default=0)
        if length and length >= best:
            found = ([] if length > best else found) + [part['id']]
            best = length
    return found


def part_for(path):
    """The id of the one part that owns path, or None for a path no part writes."""
    found = owners(path)
    if len(found) > 1:
        raise ValueError('vault path owned by several parts: ' + ', '.join(found))
    return found[0] if found else None


def status(vault):
    """Each part with its current on/off state, from today's switches. Writes nothing."""
    vault = Path(vault)
    result = {'parts': [], 'groups': list(GROUPS)}
    try:
        excluded = set(read_exclusions(vault))
    except (ValueError, OSError) as exc:  # reported like doctor's exclusions_error, never raised
        excluded = None
        result['exclusions_error'] = str(exc)
    try:
        person_template = read_person_template(vault)
    except (ValueError, OSError) as exc:
        person_template = None
        result['person_template_error'] = str(exc)
    switches = read_switches(vault)
    if switches['error']:
        result['parts_file_error'] = switches['error']
    if switches['held']:
        result['parts_file_held'] = switches['held']
    if switches['ignored']:
        result['parts_file_ignored'] = switches['ignored']
    held = {entry['name'] for entry in switches['held']}
    for part in PARTS:
        if part['switch'] == 'exclusion':
            state = ('unknown' if excluded is None else
                     'off' if part['id'] in excluded or part['group'] in excluded else 'on')
        elif part['switch'] == 'parts_file':
            # Held: the file cannot say, so the part does not run until it is fixed.
            state = ('unknown' if part['id'] in held else 'off' if part['id'] in switches['off']
                     else 'replaced' if part['id'] in switches.get('replaced', ()) else 'on')
            if part['id'] == 'seed/person-template' and state == 'on':
                state = 'unknown' if person_template is None else 'off' if person_template == 'off' else 'on'
        else:
            state = 'on'
        result['parts'].append({**part, 'paths': list(part['paths']), 'state': state})
    return result


def switch_text(part):
    if part['id'] == 'seed/person-template':
        return PARTS_FILE + ' ve preferences --person-template'
    if part['switch'] == 'parts_file':
        return PARTS_FILE
    if part['switch'] == 'exclusion':
        if part['id'] in EXCLUDABLE_COMPONENTS:
            return 'hariç tutma: ' + part['id'] + (' (ya da ' + part['group'] + ')' if part['group'] else '')
        return 'hariç tutma: yalnız ' + part['group'] + ' grubuyla'
    if part['kind'] == 'core':
        return 'yok (çekirdek)'
    return 'yok (V2 göçü)' if part['id'].startswith('legacy/') else 'henüz yok'


def held_text(error, held):
    """One line for parts the file holds: which decision is not honoured and the way out."""
    names = ', '.join(_shown(entry.get('name')) for entry in held if isinstance(entry, dict))
    if error:
        return (PARTS_FILE + ' okunamadı (' + _shown(error, 240) + '). Hangi parçayı kapattığınız bilinemediği için '
                'bu dosyanın açıp kapattığı parçalar (' + names + ') dosya düzelene kadar çalışmaz: companion '
                'notları ekilmez, skill\'ler kökler arasında eşitlenmez, kanca kayıtları değiştirilmez, receipt kapısı '
                'bekler. Dosyayı düzeltin; silerseniz hepsi '
                'açık çalışır.')
    entry = held[0]
    return (PARTS_FILE + ': ' + names + ' için bu sürümün bilmediği değer ' + _shown(entry.get('value', '?')) +
            '; parça değer "on" ya da "off" olana kadar çalışmaz.')


def format_human(result):
    names = {'on': 'açık', 'off': 'kapalı', 'replaced': 'devralındı', 'unknown': 'bilinmiyor'}
    parts = result['parts']
    counts = ', '.join(str(sum(p['state'] == key for p in parts)) + ' ' + name
                       for key, name in names.items() if any(p['state'] == key for p in parts))
    width, label = max(len(p['id']) for p in parts), max(len(name) for name in names.values())
    lines = ['Beyin parçaları, ayara göre (' + str(len(parts)) + '): ' + counts + '.']
    lines += ['  ' + names[p['state']].ljust(label + 2) + p['id'].ljust(width + 2) + switch_text(p) for p in parts]
    if result.get('exclusions_error'):
        lines.append('.beyin-exclusions.json geçersiz; hariç tutmayla açılıp kapanan parçaların durumu '
                     'bilinmiyor: ' + result['exclusions_error'])
    if result.get('person_template_error'):
        lines.append('.beyin-person-template.json geçersiz; kişi şablonunun durumu bilinmiyor: '
                     + result['person_template_error'])
    held = result.get('parts_file_held') or []
    if result.get('parts_file_error'):
        lines.append(held_text(result['parts_file_error'], held))
    else:
        lines += [held_text(None, [entry]) for entry in held]
    reasons = {'exclusion': 'eski hariç tutma adı, .beyin-exclusions.json ile kapatılır',
               'core': 'çekirdek, kapatılamaz', 'not_switchable': 'bu dosyayla kapatılamaz',
               'unknown_part': 'bu sürüm tanımıyor'}
    ignored = result.get('parts_file_ignored') or []
    if ignored:
        more = len(ignored) - SHOWN_NAMES
        lines.append(PARTS_FILE + ' içinde yok sayılanlar: ' + '; '.join(
            _shown(entry['name']) + ' (' + reasons.get(entry['reason'], entry['reason']) + ')'
            for entry in ignored[:SHOWN_NAMES]) + (' ve ' + str(more) + ' tane daha' if more > 0 else '') + '.')
    lines.append('Bu liste salt okunurdur ve kurulu hali değil ayarı gösterir: bir hariç tutma daha yeni '
                 'bir sürüme güncellenince ya da kurucu yeniden çalıştırılınca uygulanır, o zamana kadar '
                 'bekleyen farkı beyin.py doctor pending_exclusions alanında gösterir. ' + PARTS_FILE + ' kararı kurulumda ve bir sonraki '
                 'kanca işçisi turunda uygulanır. Receipt kapısı bir sonraki kancada ayarı okur. '
                 'Kapatmak dosya silmez. Yollar --json çıktısında.')
    return '\n'.join(lines)
