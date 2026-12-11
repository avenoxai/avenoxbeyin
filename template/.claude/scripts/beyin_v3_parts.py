"""Declarative registry of the parts Beyin writes into a vault (docs/v3/PARTS.md). Read-only.

The registry is data. The installer and the hook worker read only read_switches(), the user's
.beyin-parts.json; nothing here writes. tests/v3_parts_contract_test.py keeps the registry equal to
what a real install, hook turn and worker write, and to the exclusion mechanism.
A part's paths are the area it writes, not a claim that every file there is Beyin's: never decide
to delete or overwrite from owners(); that stays with the install manifest's file digests.
"""
import json
from pathlib import Path
import re
import unicodedata

from beyin_v3_exclusions import EXCLUDABLE_COMPONENTS, read_exclusions
from beyin_v3_managed import COMPONENT_PATHS, SKILL_ROOTS
from beyin_v3_preferences import read_person_template

KINDS = ('core', 'files', 'region', 'seed', 'job')
# exclusion: a name in .beyin-exclusions.json (the part's id, or only its group);
# person_template: .beyin-person-template.json; parts_file: .beyin-parts.json; none: always on today.
SWITCHES = ('exclusion', 'person_template', 'parts_file', 'none')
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
                                   '.beyin-version', '.beyin-exclusions.json'), 'none'),
    _part('core/note-lock', 'core', ('.beyin-note-write/',), 'none'),
    _part('hooks/claude', 'region', ('.claude/settings.local.json', '.claude/settings.json'), 'none'),
    _part('hooks/codex', 'region', ('.codex/hooks.json', '.codex/config.toml'), 'none'),
    _part('harnesses/antigravity', 'region', ('.agents/hooks.json',), 'exclusion'),
    *(_part(name, 'files', COMPONENT_PATHS[name], 'exclusion', 'adapters')
      for name in ('adapters/hermes', 'adapters/kiro', 'adapters/omp', 'adapters/opencode', 'adapters/pi')),
    _part('launchers', 'files', LAUNCHERS, 'exclusion'),
    _part('agents_block', 'region', ('AGENTS.md', 'CLAUDE.md'), 'exclusion'),
    *(_part('skills/' + name, 'files', (root + '/skills/' + name + '/' for root in SKILL_ROOTS), 'exclusion', 'skills')
      for name in SKILLS),
    _part('seed/person-template', 'seed', (PERSON_TEMPLATE,), 'person_template'),
    _part('seed/companion', 'seed', (COMPANION_DIRECTORY + '/' + name for name in COMPANION_STARTERS), 'parts_file'),
    # The worker mirrors every skill folder, the user's own included, across the three roots. A copy
    # (always on Windows, elsewhere when a link cannot be made) parks backups beside the root it writes.
    _part('jobs/skill-mirror', 'job', (*(root + '/skills/' for root in SKILL_ROOTS),
                                       *(root + '/.skill-backups/' for root in SKILL_ROOTS)), 'parts_file'),
    _part('legacy/v2-runners', 'files', LEGACY_RUNNERS, 'none'),
)


# .beyin-parts.json: the user's own file, synced with the vault, never written by this release.
# Older releases never read it, and this reader ignores what it does not know, so a new part name
# never breaks a rollback the way a new name in .beyin-exclusions.json would.
PARTS_FILE = '.beyin-parts.json'
PARTS_FILE_LIMIT = 64 * 1024
FILE_SWITCHED = tuple(part['id'] for part in PARTS if part['switch'] == 'parts_file')


def _ignored_reason(name):
    if name in EXCLUDABLE_COMPONENTS:
        return 'exclusion'  # .beyin-exclusions.json stays the one place for these names
    part = next((part for part in PARTS if part['id'] == name), None)
    if part is None:
        return 'unknown_part'
    return 'core' if part['kind'] == 'core' else 'not_switchable'


def read_switches(vault):
    """{'off': [...], 'ignored': [{'name', 'reason'}], 'error': None or str} from .beyin-parts.json.

    Never raises and never writes. A missing file switches nothing off. An unknown part, state or
    top-level key is ignored; only "off" for a part in FILE_SWITCHED switches it off. A damaged
    file (a symlink, not a regular file, unreadable, too large, not a UTF-8 JSON object, "parts"
    not an object) switches nothing off: every part runs as it does without the file."""
    result = {'off': [], 'ignored': [], 'error': None}
    path = Path(vault) / PARTS_FILE
    try:
        if path.is_symlink():
            raise ValueError('a symbolic link is not read; use a regular file')
        if not path.exists():
            return result
        if not path.is_file():
            raise ValueError('not a regular file')
        with path.open('rb') as stream:
            raw = stream.read(PARTS_FILE_LIMIT + 1)
        if len(raw) > PARTS_FILE_LIMIT:
            raise ValueError('larger than ' + str(PARTS_FILE_LIMIT // 1024) + ' KB')
        data = json.loads(raw.decode('utf-8').removeprefix('\ufeff'))
        if not isinstance(data, dict):
            raise ValueError('expected a JSON object')
        parts = data.get('parts', {})
        if not isinstance(parts, dict):
            raise ValueError('"parts" must be an object')
    except (OSError, ValueError, RecursionError) as exc:
        result['error'] = PARTS_FILE + ': ' + str(exc)
        return result
    for name, value in parts.items():
        if name in FILE_SWITCHED:
            if value == 'off':
                result['off'].append(name)
            elif value != 'on':  # "on" is the same as no entry
                result['ignored'].append({'name': name, 'reason': 'unknown_state'})
        else:
            result['ignored'].append({'name': name, 'reason': _ignored_reason(name)})
    return result


SHOWN_NAMES, SHOWN_LENGTH = 10, 60


def _shown(name):
    """A name read from the user's file as one short token a terminal prints as is."""
    text = ''.join(ch if ch.isprintable() else '?' for ch in str(name))
    return text if len(text) <= SHOWN_LENGTH else text[:SHOWN_LENGTH - 3] + '...'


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


REAPPLY_COMMAND = 'beyin.py update --reapply'


def pending_exclusions(state, excluded):
    """Exclusion names set but not yet applied: doctor's pending_exclusions, from the install record.

    As in doctor, a missing record applies no exclusion; an unreadable one is left to doctor."""
    path = Path(state) / 'v3-install.json'
    try:
        record = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    except (OSError, ValueError):
        return []
    installed = record.get('excluded_components') if isinstance(record, dict) else None
    if not isinstance(installed, list):
        installed = []
    return sorted(set(excluded) ^ set(installed))


def status(vault, state=None):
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
    if state is not None and excluded is not None:
        pending = pending_exclusions(state, excluded)
        if pending:
            result['pending_exclusions'] = pending
            result['apply_command'] = REAPPLY_COMMAND
    switches = read_switches(vault)
    if switches['error']:
        result['parts_file_error'] = switches['error']
    if switches['ignored']:
        result['parts_file_ignored'] = switches['ignored']
    for part in PARTS:
        if part['switch'] == 'exclusion':
            state = ('unknown' if excluded is None else
                     'off' if part['id'] in excluded or part['group'] in excluded else 'on')
        elif part['switch'] == 'person_template':
            state = 'unknown' if person_template is None else 'off' if person_template == 'off' else 'on'
        elif part['switch'] == 'parts_file':
            state = 'off' if part['id'] in switches['off'] else 'on'  # a damaged file leaves them on
        else:
            state = 'on'
        result['parts'].append({**part, 'paths': list(part['paths']), 'state': state})
    return result


def switch_text(part):
    if part['switch'] == 'person_template':
        return 'preferences --person-template'
    if part['switch'] == 'parts_file':
        return PARTS_FILE
    if part['switch'] == 'exclusion':
        if part['id'] in EXCLUDABLE_COMPONENTS:
            return 'hariç tutma: ' + part['id'] + (' (ya da ' + part['group'] + ')' if part['group'] else '')
        return 'hariç tutma: yalnız ' + part['group'] + ' grubuyla'
    if part['kind'] == 'core':
        return 'yok (çekirdek)'
    return 'yok (V2 göçü)' if part['id'].startswith('legacy/') else 'henüz yok'


def format_human(result):
    names = {'on': 'açık', 'off': 'kapalı', 'unknown': 'bilinmiyor'}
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
    if result.get('parts_file_error'):
        lines.append(PARTS_FILE + ' okunamadı; bu dosyayla kapatılan parçalar açık çalışır: '
                     + result['parts_file_error'])
    reasons = {'exclusion': 'eski hariç tutma adı, .beyin-exclusions.json ile kapatılır',
               'core': 'çekirdek, kapatılamaz', 'not_switchable': 'bu dosyayla kapatılamaz',
               'unknown_part': 'bu sürüm tanımıyor', 'unknown_state': 'bu sürüm yalnız "off" değerini bilir'}
    ignored = result.get('parts_file_ignored') or []
    if ignored:
        more = len(ignored) - SHOWN_NAMES
        lines.append(PARTS_FILE + ' içinde yok sayılanlar: ' + '; '.join(
            _shown(entry['name']) + ' (' + reasons.get(entry['reason'], entry['reason']) + ')'
            for entry in ignored[:SHOWN_NAMES]) + (' ve ' + str(more) + ' tane daha' if more > 0 else '') + '.')
    if result.get('pending_exclusions'):
        lines.append('Bekleyen hariç tutma farkı: ' + ', '.join(_shown(name) for name in result['pending_exclusions']) +
                     '. Önce bakmak için: ' + REAPPLY_COMMAND + ' --plan; uygulamak için: ' + REAPPLY_COMMAND + '.')
    lines.append('Bu liste salt okunurdur ve kurulu hali değil ayarı gösterir: bir hariç tutma kurulumda, '
                 'güncellemede ya da aynı sürümde ' + REAPPLY_COMMAND + ' ile uygulanır, o zamana kadar '
                 'bekleyen farkı beyin.py doctor pending_exclusions alanında gösterir. ' + PARTS_FILE + ' kararı kurulumda ve bir sonraki '
                 'kanca işçisi turunda uygulanır; kapatmak dosya silmez. Yollar --json çıktısında.')
    return '\n'.join(lines)
