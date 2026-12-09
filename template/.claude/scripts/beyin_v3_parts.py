"""Declarative registry of the parts Beyin writes into a vault (docs/v3/PARTS.md). Read-only.

Data only: installer, hooks and doctor do not read it yet. tests/v3_parts_contract_test.py keeps
it equal to what a real install, hook turn and worker write, and to the exclusion mechanism.
"""
from pathlib import Path
import unicodedata

from beyin_v3_exclusions import EXCLUDABLE_COMPONENTS, read_exclusions
from beyin_v3_managed import COMPONENT_PATHS, SKILL_ROOTS
from beyin_v3_preferences import read_person_template

KINDS = ('core', 'files', 'region', 'seed', 'job')
# exclusion: a name in .beyin-exclusions.json (the part's id, or only its group);
# person_template: .beyin-person-template.json; none: always on today.
SWITCHES = ('exclusion', 'person_template', 'none')
GROUPS = ('adapters', 'skills')
# Kept equal to install_v3.PERSON_TEMPLATE_PATH, install_v3.EMBEDDED_SKILLS and
# beyin_v3_companion.DEFAULT_DIRECTORY / STARTERS by the contract test.
PERSON_TEMPLATE = '📋 Templates/Kisi.md'
COMPANION_DIRECTORY = '🔮 850-Companion'
COMPANION_STARTERS = ('Core.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Last-Session.md', 'Threads.md', 'Journal.md')
SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle', 'beyin-kontrol', 'veri-cek')


def _part(part_id, kind, paths, switch, group=None):
    return {'id': part_id, 'kind': kind, 'paths': tuple(paths), 'switch': switch, 'group': group}


# A path entry is a vault-relative prefix, matched like beyin_v3_managed.is_component_excluded;
# an entry ending in "/" is a folder. A vault path belongs to the part with the longest matching
# entry, so .claude/scripts/beyin_v3_hermes_compat.py is the Hermes adapter's, not the runtime's.
PARTS = (
    _part('core/runtime', 'core', ('.claude/scripts/beyin_v3', 'beyin.py', '.beyin-runtime.json',
                                   '.beyin-version', '.beyin-exclusions.json'), 'none'),
    _part('core/note-lock', 'core', ('.beyin-note-write/',), 'none'),
    _part('hooks/claude', 'region', ('.claude/settings.local.json', '.claude/settings.json'), 'none'),
    _part('hooks/codex', 'region', ('.codex/hooks.json', '.codex/config.toml'), 'none'),
    _part('harnesses/antigravity', 'region', ('.agents/hooks.json',), 'exclusion'),
    *(_part(name, 'files', COMPONENT_PATHS[name], 'exclusion', 'adapters')
      for name in ('adapters/hermes', 'adapters/kiro', 'adapters/omp', 'adapters/opencode', 'adapters/pi')),
    _part('launchers', 'files', COMPONENT_PATHS['launchers'], 'exclusion'),
    _part('agents_block', 'region', ('AGENTS.md', 'CLAUDE.md'), 'exclusion'),
    *(_part('skills/' + name, 'files', (root + '/skills/' + name + '/' for root in SKILL_ROOTS), 'exclusion', 'skills')
      for name in SKILLS),
    _part('seed/person-template', 'seed', (PERSON_TEMPLATE,), 'person_template'),
    _part('seed/companion', 'seed', (COMPANION_DIRECTORY + '/' + name for name in COMPANION_STARTERS), 'none'),
    # The worker mirrors every skill folder, the user's own included, across the three roots.
    _part('jobs/skill-mirror', 'job', (*(root + '/skills/' for root in SKILL_ROOTS), '.agents/.skill-backups/'), 'none'),
)


def _relative(path):
    return unicodedata.normalize('NFC', str(path).replace('\\', '/')).removeprefix('./')


def owners(path):
    """Ids of the parts that own a vault-relative path: one, none (the user's), or a tie (a bug)."""
    text, best, found = _relative(path), 0, []
    for part in PARTS:
        length = max((len(entry) for entry in part['paths'] if text.startswith(entry)), default=0)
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
    for part in PARTS:
        if part['switch'] == 'exclusion':
            state = ('unknown' if excluded is None else
                     'off' if part['id'] in excluded or part['group'] in excluded else 'on')
        elif part['switch'] == 'person_template':
            state = 'unknown' if person_template is None else 'off' if person_template == 'off' else 'on'
        else:
            state = 'on'
        result['parts'].append({**part, 'paths': list(part['paths']), 'state': state})
    return result


def switch_text(part):
    if part['switch'] == 'person_template':
        return 'preferences --person-template'
    if part['switch'] == 'exclusion':
        if part['id'] in EXCLUDABLE_COMPONENTS:
            return 'hariç tutma: ' + part['id'] + (' (ya da ' + part['group'] + ')' if part['group'] else '')
        return 'hariç tutma: yalnız ' + part['group'] + ' grubuyla'
    return 'yok (çekirdek)' if part['kind'] == 'core' else 'henüz yok'


def format_human(result):
    names = {'on': 'açık', 'off': 'kapalı', 'unknown': 'bilinmiyor'}
    parts = result['parts']
    counts = ', '.join(str(sum(p['state'] == key for p in parts)) + ' ' + name
                       for key, name in names.items() if any(p['state'] == key for p in parts))
    width = max(len(p['id']) for p in parts)
    lines = ['Beyin parçaları (' + str(len(parts)) + '): ' + counts + '.']
    lines += ['  ' + names[p['state']].ljust(10) + p['id'].ljust(width + 2) + switch_text(p) for p in parts]
    if result.get('exclusions_error'):
        lines.append('.beyin-exclusions.json geçersiz; hariç tutmayla açılıp kapanan parçaların durumu '
                     'bilinmiyor: ' + result['exclusions_error'])
    if result.get('person_template_error'):
        lines.append('.beyin-person-template.json geçersiz; kişi şablonunun durumu bilinmiyor: '
                     + result['person_template_error'])
    lines.append('Bu liste salt okunurdur. Hariç tutma: beyin.py preferences --exclude-component <ad>; '
                 'bir sonraki kurulum ya da güncellemede uygulanır.')
    return '\n'.join(lines)
