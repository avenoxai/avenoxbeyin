"""Part registry contract (docs/v3/PARTS.md).

The registry is data: it must match what a real install, a hook turn and the worker write into a
vault, the existing exclusion mechanism and the documented table. `beyin.py parts` only reads.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unicodedata
import unittest
import unittest.mock

from v3_package_helpers import INSTALLER, ROOT, inherited_env, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion  # noqa: E402
import beyin_v3_exclusions as exclusions  # noqa: E402
import beyin_v3_launchers as launchers  # noqa: E402
import beyin_v3_managed as managed  # noqa: E402
import beyin_v3_parts as parts  # noqa: E402
import beyin_v3_preferences as preferences  # noqa: E402
import beyin_v3_skills as skills  # noqa: E402
import beyin_v3_update as updater  # noqa: E402

SPEC = importlib.util.spec_from_file_location('parts_contract_installer', INSTALLER)
INSTALL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INSTALL)
BY_ID = {part['id']: part for part in parts.PARTS}


def tree(root):
    """Vault-relative NFC path -> digest for files, symlinks and empty folders (a folder ends in /)."""
    found = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(folder) / name
            rel = unicodedata.normalize('NFC', path.relative_to(root).as_posix())
            if path.is_symlink():
                found[rel] = 'link:' + os.readlink(path)
            elif path.is_file():
                found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif not any(path.iterdir()):
                found[rel + '/'] = 'folder'
    return found


def switched_off(names):
    return {part['id'] for part in parts.PARTS if part['switch'] == 'exclusion'
            and (part['id'] in names or part['group'] in names)}


class RegistryTest(unittest.TestCase):
    def test_ids_kinds_and_switches(self):
        self.assertEqual(len(BY_ID), len(parts.PARTS))
        for part in parts.PARTS:
            with self.subTest(part=part['id']):
                self.assertIn(part['kind'], parts.KINDS)
                self.assertIn(part['switch'], parts.SWITCHES)
                self.assertTrue(part['paths'])
                self.assertIn(part['group'], (None, *parts.GROUPS))
                self.assertEqual(part['switch'] == 'none', part['kind'] == 'core' or part['id'] in (
                    'hooks/claude', 'hooks/codex', 'seed/companion', 'jobs/skill-mirror', 'legacy/v2-runners'))
        entries = [entry for part in parts.PARTS for entry in part['paths']]
        self.assertEqual(len(entries), len(set(entries)), 'two parts declare the same path')

    def test_registry_is_the_exclusion_mechanism_not_a_copy(self):
        # Every excludable name is a part or a group; every exclusion part is reachable by one.
        groups = {part['group'] for part in parts.PARTS if part['group']}
        self.assertEqual(groups, set(parts.GROUPS))
        for name in exclusions.EXCLUDABLE_COMPONENTS:
            self.assertTrue(name in groups or BY_ID.get(name, {}).get('switch') == 'exclusion', name)
        for part in parts.PARTS:
            if part['switch'] == 'exclusion':
                self.assertTrue({part['id'], part['group']} & set(exclusions.EXCLUDABLE_COMPONENTS), part['id'])
        # Path-based components carry the installer's paths. The installer matches them as
        # prefixes; the registry matches a file entry exactly, so a user's backup copy stays the user's.
        for name, paths in managed.COMPONENT_PATHS.items():
            if name == 'launchers':
                self.assertEqual({p for p in paths if any(n.startswith(p) for n in parts.LAUNCHERS)}, set(paths))
                self.assertTrue(all(n.startswith(paths) for n in BY_ID[name]['paths']))
            elif name in BY_ID:
                self.assertEqual(BY_ID[name]['paths'], paths, name)
                for entry in paths:
                    if not entry.endswith('/'):
                        self.assertTrue(managed.is_component_excluded(entry + '.bak', {name}))
                        self.assertEqual(parts.owners(entry + '.bak'), [], entry)
            else:
                self.assertIn(name, groups, 'an excludable path without a part: ' + name)
        planned = launchers.plan_launchers(Path(tempfile.gettempdir()), Path(tempfile.gettempdir()))
        self.assertTrue(set(planned) <= set(parts.LAUNCHERS), planned)
        # Excluding a name removes exactly the installed files of the parts it switches off.
        # agents_block and harnesses/antigravity edit shared files outside the path mechanism; the
        # skill mirror is no installed file (excluding skills does not stop it today).
        regions = {'agents_block', 'harnesses/antigravity', 'jobs/skill-mirror'}
        for name in exclusions.EXCLUDABLE_COMPONENTS:
            for part in parts.PARTS:
                for entry in part['paths']:
                    sample = entry + 'SKILL.md' if entry.endswith('/') else entry
                    if part['id'] in regions or parts.owners(sample) != [part['id']]:
                        continue
                    with self.subTest(name=name, path=sample):
                        self.assertEqual(managed.is_component_excluded(sample, {name}),
                                         part['id'] in switched_off({name}))

    def test_seed_and_skill_names_follow_their_sources(self):
        self.assertEqual(parts.PERSON_TEMPLATE, INSTALL.PERSON_TEMPLATE_PATH)
        self.assertEqual(parts.COMPANION_DIRECTORY, companion.DEFAULT_DIRECTORY)
        self.assertEqual(set(parts.COMPANION_STARTERS), set(companion.STARTERS))
        self.assertEqual(parts.SKILLS, INSTALL.STARTER_SKILLS + tuple(name for name, _ in INSTALL.EMBEDDED_SKILLS))
        self.assertEqual(parts.LEGACY_RUNNERS, INSTALL.LEGACY_RUNNERS)

    def test_ownership_of_single_paths(self):
        cases = {'.claude/scripts/beyin_v3_hook.py': 'core/runtime',
                 '.claude/scripts/beyin_v3_hermes_compat.py': 'adapters/hermes',
                 '.claude\\skills\\beyin-doktor\\SKILL.md': 'skills/beyin-doktor',
                 '.kiro/skills/kendi-skill': 'jobs/skill-mirror', 'Beyni Guncelle.cmd': 'launchers',
                 unicodedata.normalize('NFD', 'Beyni Güncelle.command'): 'launchers',
                 'Notlar/kahve.md': None, '.claude/settings.local.json': 'hooks/claude',
                 'beyin.py-notlar.md': None, 'AGENTS.md.bak': None, 'Beyni Guncelle notlari.md': None,
                 '.claude/scripts/beyin_v3_hook.py.bak': None, '.claude/scripts/kendi/beyin_v3.py': None,
                 '.claude/hooks/session-start.sh': 'legacy/v2-runners'}
        for path, expected in cases.items():
            self.assertEqual(parts.part_for(path), expected, path)

    def test_the_import_record_and_its_temporary_file_belong_to_one_part(self):
        """skill-import writes .beyin-imports.json through a temporary file beside it; both are core/runtime's."""
        real = tempfile.mkstemp
        made = []

        def recorded(*args, **kwargs):
            found = real(*args, **kwargs)
            made.append(found[1])
            return found

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            vault, source = base / 'vault', base / 'ornek'
            vault.mkdir()
            source.mkdir()
            (source / 'SKILL.md').write_text('---\nname: ornek\ndescription: Ornek.\n---\n', encoding='utf-8')
            with unittest.mock.patch.object(tempfile, 'mkstemp', side_effect=recorded):
                skills.import_skill(vault, base / 'state', source)
            written = [Path(name).relative_to(vault).as_posix() for name in made
                       if Path(name).resolve().parent == vault]
            self.assertTrue(written)
            for path in written + ['.beyin-imports.json']:
                self.assertEqual(parts.owners(path), ['core/runtime'], path)

    def test_documented_table_lists_the_registry(self):
        text = (ROOT / 'docs/v3/PARTS.md').read_text(encoding='utf-8')
        table = re.search(r'<!-- parts-table:start -->\n(.*?)<!-- parts-table:end -->', text, re.S).group(1)
        rows = re.findall(r'(?m)^\| `([^`]+)` \| .* \| ([^|]+) \|$', table)
        self.assertEqual(rows, [(part['id'], parts.switch_text(part)) for part in parts.PARTS])

    def test_new_module_travels_with_old_updaters(self):
        self.assertTrue(updater.allowed('template/.claude/scripts/beyin_v3_parts.py'))


class SourceCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-parts-source-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))

    def parts_json(self):
        done = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.base / 'missing',
                                                         'parts'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return json.loads(done.stdout)

    def test_runs_without_state_and_reports_broken_switch_files(self):
        self.assertEqual({part['state'] for part in self.parts_json()['parts']}, {'on'})
        for content in ('{"excluded_components": ["nope"]}', '{bozuk', '﻿["skills"'):
            (self.vault / '.beyin-exclusions.json').write_text(content, encoding='utf-8', newline='\n')
            (self.vault / '.beyin-person-template.json').write_text(content, encoding='utf-8', newline='\n')
            result = self.parts_json()
            self.assertIn('exclusions_error', result)
            self.assertIn('person_template_error', result)
            unknown = {part['id'] for part in result['parts'] if part['state'] == 'unknown'}
            self.assertEqual(unknown, switched_off(exclusions.EXCLUDABLE_COMPONENTS) | {'seed/person-template'})
            human = parts.format_human(result)
            self.assertIn('geçersiz', human)
            self.assertRegex(human, r'bilinmiyor +adapters/hermes ')
        self.assertFalse((self.base / 'missing').exists())
        self.assertEqual(sorted(os.listdir(self.vault)), ['.beyin-exclusions.json', '.beyin-person-template.json'])


class InstalledVaultTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-parts-installed-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Örnek Kasa', self.base / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')

    def install_and_run_hooks(self, *flags):
        done = run_python(INSTALLER, ['--vault', self.vault, '--state', self.state, *flags], ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        # One full Claude Code turn, every event the installer registers, then the worker.
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        events = (('SessionStart', {'source': 'startup'}), ('UserPromptSubmit', {'prompt': 'kahve notunu bul'}),
                  ('PostToolUse', {'tool_name': 'Write', 'tool_input': {'file_path': str(self.vault / 'Not.md')}}),
                  ('Stop', {}), ('PreCompact', {'trigger': 'manual'}), ('SessionEnd', {'reason': 'exit'}))
        calls = [([], {'session_id': 'parts-contract', 'hook_event_name': event, 'cwd': str(self.vault),
                       'transcript_path': str(self.base / 'transcript.jsonl'), **extra}) for event, extra in events]
        for extra, data in calls + [(['--drain-queue'], {})]:
            done = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *extra],
                              self.vault, self.env, payload=data)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        drained = json.loads(done.stdout)
        self.assertGreaterEqual(drained['processed'], 1)
        self.assertEqual(drained['failed'], 0)

    def beyin(self, *args):
        done = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        return done.stdout.decode('utf-8')

    def assert_written_paths_have_one_part(self, before, launchers=True):
        after = tree(self.vault)
        self.assertEqual(set(before) - set(after), set())
        written = {path for path, digest in after.items() if before.get(path) != digest}
        for path in sorted(written):
            self.assertEqual(len(parts.owners(path)), 1, path + ' -> ' + repr(parts.owners(path)))
        found = {path for path in written if parts.part_for(path) == 'launchers'}
        expected = ({'Beyni Guncelle.cmd'} if os.name == 'nt' else {'Beyni Güncelle.command'}
                    if sys.platform == 'darwin' else {'Beyni Güncelle.sh', 'Beyni Güncelle.desktop'})
        self.assertEqual(found, expected if launchers else set())
        return after

    def test_every_written_path_belongs_to_one_part_and_user_files_to_none(self):
        # Files of the user's own beside Beyin's, in every root Beyin writes into.
        own = ('Notlarım/kahve.md', 'beyin.py-notlar.md', 'AGENTS.md.bak', 'Beyni Guncelle notlari.md',
               '📋 Templates/Toplanti.md', '.claude/notlar.md', '.claude/scripts/kendi_araci.py',
               '.agents/notlar.md', '.codex/notlar.md', '.kiro/notlar.md', '🔮 850-Companion/Fikirler.md')
        for name in own:
            self.write(name, '# Kendi notum\n')
        user = {'AGENTS.md': '# Kurallarım\n', '.claude/settings.json': '{"permissions": {"allow": []}}',
                '.claude/skills/kendi-skill/SKILL.md': '---\nname: kendi-skill\ndescription: Kendi.\n---\n'}
        for name, text in user.items():
            self.write(name, text)
        before = tree(self.vault)
        self.install_and_run_hooks()
        after = self.assert_written_paths_have_one_part(before)
        for name in own:
            self.assertEqual(after[name], before[name], name)
            self.assertEqual(parts.owners(name), [], name)
        # The user's own skill is unchanged; it sits in the roots the skill mirror manages.
        self.assertEqual(after['.claude/skills/kendi-skill/SKILL.md'], before['.claude/skills/kendi-skill/SKILL.md'])
        self.assertEqual(parts.part_for('.claude/skills/kendi-skill/SKILL.md'), 'jobs/skill-mirror')
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', after)
        self.assertIn('# Kurallarım', (self.vault / 'AGENTS.md').read_text(encoding='utf-8'))
        owned = {part for path in after for part in parts.owners(path)}
        self.assertEqual(owned, set(BY_ID) - {'legacy/v2-runners'})

    def test_copy_mode_mirror_writes_only_its_own_area(self):
        # Windows always copies; elsewhere a copy replaces a link that cannot be made. A copy parks
        # backups beside every root it writes, which the default POSIX run above never does.
        self.write('.claude/skills/kendi-skill/SKILL.md', '---\nname: kendi-skill\ndescription: Kendi.\n---\n')
        done = run_python(INSTALLER, ['--vault', self.vault, '--state', self.state], ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        before = tree(self.vault)
        result = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(result['conflicts'], [])
        after = tree(self.vault)
        written = {path for path, digest in after.items() if before.get(path) != digest}
        self.assertIn('.kiro/.skill-backups/.gitignore', written)
        self.assertIn('.agents/skills/kendi-skill/SKILL.md', written)
        for path in sorted(written):
            self.assertEqual(parts.owners(path), ['jobs/skill-mirror'], path)

    def test_v2_runners_retired_by_a_migration_belong_to_the_legacy_part(self):
        for name in parts.LEGACY_RUNNERS:
            self.write(name, (ROOT / 'template' / name).read_text(encoding='utf-8'))
        before = tree(self.vault)
        self.install_and_run_hooks()
        after = self.assert_written_paths_have_one_part(before)
        for name in parts.LEGACY_RUNNERS:
            self.assertNotEqual(after[name], before[name], name)
            self.assertEqual(parts.owners(name), ['legacy/v2-runners'])

    def test_status_follows_exclusions_and_the_person_template(self):
        names = ['adapters', 'launchers', 'skills/beyin-doktor', 'agents_block', 'harnesses/antigravity']
        preferences.save_person_template(self.vault, 'off')
        before = tree(self.vault)
        self.install_and_run_hooks(*[flag for name in names for flag in ('--exclude-component', name)])
        after = self.assert_written_paths_have_one_part(before, launchers=False)
        snapshot = (tree(self.vault), tree(self.state))
        result = json.loads(self.beyin('--json', 'parts'))
        human = self.beyin('--human', 'parts')
        self.assertEqual((tree(self.vault), tree(self.state)), snapshot, 'parts wrote to the vault or state')
        off = switched_off(names) | {'seed/person-template'}
        self.assertEqual({part['id'] for part in result['parts'] if part['state'] == 'off'}, off)
        self.assertEqual({part['state'] for part in result['parts']} - {'on', 'off'}, set())
        present = {part for path in after for part in parts.owners(path)}
        self.assertEqual(present & off, set())
        # With no skill of the user's, the mirror has nothing of its own to write.
        self.assertEqual(set(BY_ID) - off - present, {'jobs/skill-mirror', 'legacy/v2-runners'})
        self.assertRegex(human, r'kapalı +launchers ')
        self.assertIn('pending_exclusions', human)


if __name__ == '__main__':
    unittest.main()
