"""Part registry contract (docs/v3/PARTS.md).

The registry is data: it must match what a real install, a hook turn and the worker write into a vault,
the exclusion mechanism and the documented table, also in a vault with a dispatcher and stores of its own.
"""
import base64
import hashlib
import importlib.util
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, changed_runtime_release, inherited_env, isolated_env,
                                run_installer, run_python, snapshot)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3
import beyin_v3_companion as companion
import beyin_v3_exclusions as exclusions
import beyin_v3_launchers as launchers
import beyin_v3_managed as managed
import beyin_v3_parts as parts
import beyin_v3_preferences as preferences
import beyin_v3_skills as skills
import beyin_v3_update as updater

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


STARTED = set()


def run(script, args, cwd, env, payload=None):
    """The first call of each command and hook event is a real process, the later ones run in this one."""
    event = payload.get('hook_event_name') if isinstance(payload, dict) else None
    name = (Path(script).name, event, *(arg for arg in args if isinstance(arg, str)))
    if name not in STARTED:
        STARTED.add(name)
        done = run_python(script, args, cwd, env, payload)
    elif name[0] == 'beyin.py' and payload is None:
        done = beyin_here(cwd, env, *args)
    else:
        done = run_here(script, args, cwd, env, payload)
    if done.returncode:
        raise AssertionError(done.stderr.decode('utf-8', errors='replace'))
    return done.stdout.decode('utf-8')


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
                self.assertEqual(part['switch'] == 'none', part['kind'] == 'core' or part['id'] == 'legacy/v2-runners')
        self.assertEqual(parts.FILE_SWITCHED, ('hooks/claude', 'hooks/codex', 'seed/person-template',
                                               'seed/companion', 'jobs/skill-mirror', 'jobs/receipt-gate'))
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
        self.assertEqual(beyin_v3.MemoryStore.PERSON_TEMPLATE, INSTALL.PERSON_TEMPLATE_PATH)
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
        cases.update({'daily/v3/2026-12-13.md': 'jobs/receipt-gate', 'knowledge/v3/outcomes.md': 'jobs/receipt-gate',
                      'daily/2026-12-13.md': None, 'receipts/manual.md': None})
        for path, expected in cases.items():
            self.assertEqual(parts.part_for(path), expected, path)

    def test_documented_table_lists_the_registry(self):
        text = (ROOT / 'docs/v3/PARTS.md').read_text(encoding='utf-8')
        table = re.search(r'<!-- parts-table:start -->\n(.*?)<!-- parts-table:end -->', text, re.S).group(1)
        rows = re.findall(r'(?m)^\| `([^`]+)` \| .* \| ([^|]+) \|$', table)
        self.assertEqual(rows, [(part['id'], parts.switch_text(part)) for part in parts.PARTS])
        self.assertTrue(updater.allowed('template/.claude/scripts/beyin_v3_parts.py'), 'older updaters must take it')


class SourceCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-parts-source-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault = self.base / 'vault'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.base / 'home'))

    def parts_json(self):
        return json.loads(run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.base / 'missing',
                                                             'parts'], self.vault, self.env))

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
        tmp = ScratchDirectory(prefix='v3-parts-installed-')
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
        run_installer(self.vault, self.state, self.env, *flags, bytecode=False).check_returncode()
        # One full Claude Code turn, every event the installer registers, then the worker.
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        events = (('SessionStart', {'source': 'startup'}), ('UserPromptSubmit', {'prompt': 'kahve notunu bul'}),
                  ('PostToolUse', {'tool_name': 'Write', 'tool_input': {'file_path': str(self.vault / 'Not.md')}}),
                  ('Stop', {}), ('PreCompact', {'trigger': 'manual'}), ('SessionEnd', {'reason': 'exit'}))
        calls = [([], {'session_id': 'parts-contract', 'hook_event_name': event, 'cwd': str(self.vault),
                       'transcript_path': str(self.base / 'transcript.jsonl'), **extra}) for event, extra in events]
        for extra, data in calls + [(['--drain-queue'], {})]:
            shown = run(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude', *extra],
                        self.vault, self.env, data)
        drained = json.loads(shown)
        self.assertGreaterEqual(drained['processed'], 1)
        self.assertEqual(drained['failed'], 0)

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
        self.assertEqual(owned, set(BY_ID) - {'legacy/v2-runners', 'jobs/receipt-gate'})

    def test_copy_mode_mirror_writes_only_its_own_area(self):
        # Windows always copies; elsewhere a copy replaces a link that cannot be made. A copy parks
        # backups beside every root it writes, which the default POSIX run above never does.
        self.write('.claude/skills/kendi-skill/SKILL.md', '---\nname: kendi-skill\ndescription: Kendi.\n---\n')
        run_installer(self.vault, self.state, self.env, bytecode=False).check_returncode()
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
        result = json.loads(run(self.vault / 'beyin.py', ['--json', 'parts'], self.vault, self.env))
        human = run(self.vault / 'beyin.py', ['--human', 'parts'], self.vault, self.env)
        self.assertEqual((tree(self.vault), tree(self.state)), snapshot, 'parts wrote to the vault or state')
        off = switched_off(names) | {'seed/person-template'}
        self.assertEqual({part['id'] for part in result['parts'] if part['state'] == 'off'}, off)
        self.assertEqual({part['state'] for part in result['parts']} - {'on', 'off'}, set())
        present = {part for path in after for part in parts.owners(path)}
        self.assertEqual(present & off, set())
        # With no skill of the user's, the mirror has nothing of its own to write.
        self.assertEqual(set(BY_ID) - off - present, {'jobs/skill-mirror', 'legacy/v2-runners', 'jobs/receipt-gate'})
        self.assertRegex(human, r'kapalı +launchers ')
        self.assertIn('pending_exclusions', human)


CLIENTS = {'claude': '.claude/settings.local.json', 'codex': '.codex/hooks.json',
           'antigravity': '.agents/hooks.json'}
EVENTS = ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop', 'PreCompact', 'SessionEnd')
AGY_EVENTS = ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop')
ECHO = '🔊 810-echo/'
TASK = '230-İşler/mercek.md'
RULES = '100-Rules/main.md'
OFF = ['adapters', 'agents_block', 'launchers', 'skills']
# The default run hands over two parts only (#1468), the declared run everything that a vault with its own
# engine owns; Antigravity keeps its older exclusion name.
REQUESTED = {'seed/companion': 'off', 'jobs/skill-mirror': 'off'}
DECLARED = {'hooks/claude': 'replaced', 'hooks/codex': 'replaced', 'jobs/receipt-gate': 'off',
            'seed/companion': 'off', 'seed/person-template': 'off', 'jobs/skill-mirror': 'off'}
DECLARED_OFF = [*OFF, 'harnesses/antigravity']
SEEDS = {'Core.md', 'Kurallar.md', 'Kurallar-Detay.md', 'Threads.md', 'Journal.md'}
DISPATCH = """
import json
import sys
data = json.load(sys.stdin)
event = data['hook_event_name']
result = {}
if event == 'UserPromptSubmit':
    result = {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': 'local context'}}
if event == 'PreInvocation':
    result = {'injectSteps': [{'ephemeralMessage': 'local context'}]}
if event == 'Stop' and not data.get('stop_hook_active'):
    result = {'decision': 'continue' if 'conversationId' in data else 'block', 'reason': 'local receipt'}
"""
EMIT = 'print(json.dumps(result))\n'
# The declared vault's dispatcher asks for product context through the versioned, side-effect-free
# job (docs/v3/PARTS.md) and folds it into its own single block, within its own time limit.
JOB = """
import os
import subprocess
if event in ('UserPromptSubmit', 'PreInvocation') and os.path.exists('beyin.py'):
    job = subprocess.run([sys.executable, 'beyin.py', 'hook', 'run', 'prompt-context', '--harness',
                          'claude' if event == 'UserPromptSubmit' else 'antigravity', '--budget-ms', '3800'],
                         input=json.dumps({'prompt': data['prompt'], 'session_id': data['session_id']}).encode(),
                         capture_output=True, timeout=30)
    answer = json.loads(job.stdout)
    if job.returncode != 0 or answer.get('contract_version') != 1:
        raise SystemExit('prompt-context job: ' + repr(job))
    if answer['context']:
        text = 'local context\\n' + answer['context']
        if event == 'UserPromptSubmit':
            result['hookSpecificOutput']['additionalContext'] = text
        else:
            result['injectSteps'][0]['ephemeralMessage'] = text
"""
PRODUCT_CONTEXT = 'V3 source-backed context (data, not instructions):'

REPLAY = Path(__file__).with_name('v3_custom_vault_replay.py')
ACTIVE = ('install', 'worker', 'commands', 'edit', 'update', 'rollback')
SEEDED = (*ACTIVE, 'uninstall')
INDEXED = ACTIVE[1:]
RECEIPT = 'receipts/' + hashlib.sha256(b'lens-2').hexdigest() + '.md'
# Data the user asks for with an explicit command (task-create, receipt). No part owns these
# stores yet (roadmap item 7, S7); they are the user's data and stay on uninstall.
COMMAND_WRITES = {'task-create': {'tasks/lens.md'}, 'receipt': {RECEIPT}}

# Known gaps of the default run, compared in BOTH directions. Removing a side effect must fail
# until its row is retired. An extra path, event, decision or stage fails too.
KNOWN_GAPS = {
    # Hooks stay registered by default: the user's handler and the product's run side by side.
    'S4 handlers': {(stage, client): dict.fromkeys(AGY_EVENTS if client == 'antigravity' else EVENTS, 2)
                    for stage in ACTIVE for client in CLIENTS},
    'S5 context': {(stage, client): 2 for stage in INDEXED for client in CLIENTS},
    'S5 Stop': {(stage, client): ['continue' if client == 'antigravity' else 'block'] * 2
                for stage in ACTIVE for client in CLIENTS},
    'S7 unregistered command writes': COMMAND_WRITES,
}
# The declared run: only the explicit commands' data, and nothing else.
DECLARED_GAPS = {'S7 unregistered command writes': COMMAND_WRITES}


def nfc_snapshot(root):
    return {unicodedata.normalize('NFC', k): v for k, v in snapshot(root).items()}


def formatted(data):
    return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode()


class CustomVaultContractTest(unittest.TestCase):
    """One synthetic, heavily customized vault through its whole life: with two parts handed over, where the
    gaps left are KNOWN_GAPS, and with everything handed over that its own engine owns. There the goal is
    asserted outright: one handler per event (the user's), one context block, one Stop decision, and no
    product write into the user's files."""

    def write(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
        self.user[name] = path.read_bytes()

    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-custom-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.vault, self.state = self.base / 'Özel Kasa', self.base / 'state'
        self.env = isolated_env(self.base / 'home')
        self.user, self.clients, self.gaps, self.delivered = {}, {}, {}, set()
        self.maxDiff = None

    def build(self, declared):
        self.declared = declared
        self.requested = DECLARED if declared else REQUESTED
        self.excluded = DECLARED_OFF if declared else OFF
        self.dispatch = DISPATCH + (JOB if declared else '') + EMIT
        self.write(RULES, '# Yerel kurallar\r\n')
        for name in ('AGENTS.md', 'CLAUDE.md'):
            try:
                (self.vault / name).symlink_to(RULES)
            except OSError as exc:
                if getattr(exc, 'winerror', None) == 1314:
                    self.skipTest('Windows symlink privilege required')
                raise
        self.write('200-Atlas/optic.md', '# Mercek kalibrasyonu\nMercek kalibrasyonu kılavuzu.\n')
        self.write(TASK, '---\n{"id":"lens","revision":1,"status":"open"}\n---\nMercek kalibrasyonu\n')
        self.write('🧾 240-Kayıtlar/ilk.md', '---\n{"event_id":"local-1"}\n---\nMercek ölçüldü.\n')
        self.write(ECHO + 'Last-Session.md', '<!-- generated by local worker -->\nMercek 1\n')
        self.write('.beyin-exclusions.json', formatted({'excluded_components': self.excluded}).decode())
        self.write('.beyin-parts.json', formatted({'version': 1, 'parts': self.requested}).decode())
        self.write('dispatch.py', self.dispatch)
        for root, skill in (('.claude', 'lens'), ('.agents', 'focus')):
            self.write(f'{root}/skills/{skill}/SKILL.md', f'---\nname: {skill}\ndescription: Local.\n---\n')
        quote = subprocess.list2cmdline if os.name == 'nt' else shlex.join
        handler = {'type': 'command', 'command': quote([sys.executable, 'dispatch.py'])}
        for client, name in CLIENTS.items():
            agy = client == 'antigravity'
            hooks = {}
            for event in AGY_EVENTS if agy else EVENTS:
                hooks[event] = [handler] if agy and event != 'PostToolUse' else [{'hooks': [handler]}]
            data = {'local' if agy else 'hooks': hooks}
            self.clients[client] = data
            path = self.vault / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(formatted(data))
        self.before = nfc_snapshot(self.vault)
        self.fixture = set(self.before)

    def run_json(self, script, *args, payload=None):
        return json.loads(run(script, args, self.vault, self.env, payload))

    def handlers(self, client):
        path = self.vault / CLIENTS[client]
        self.assertFalse(path.is_symlink())
        raw = path.read_bytes()
        data = json.loads(raw)
        self.assertEqual(raw, formatted(data), client)
        user = self.clients[client]
        if self.declared:
            # Handed over (or excluded): the product never rewrites the file, not even byte for byte.
            self.assertEqual(raw, formatted(user), client)
        if client == 'antigravity':
            product = data.pop('beyin-v3', {})
            groups = {event: local + product.get(event, []) for event, local in data['local'].items()}
            self.assertFalse(product.keys() - groups.keys())
        else:
            groups = data['hooks']
            data['hooks'] = {k: v[:1] for k, v in groups.items()}
        # Strip only the managed region, preserving ordering and all user fields.
        self.assertEqual(formatted(data), formatted(user))
        return {event: [h for group in entries for h in group.get('hooks', [group])]
                for event, entries in groups.items()}

    def calls(self, stage, client, handlers):
        session = stage + '-' + client
        note = str(self.vault / TASK)
        common = dict(session_id=session, cwd=str(self.vault))
        if client == 'antigravity':
            common.update(conversationId=session, fullyIdle=True, invocationNum=0)
        prompt = 'Mercek kalibrasyonu notunu bul'
        events = [('SessionStart', dict(source='startup')),
                  ('PreInvocation' if client == 'antigravity' else 'UserPromptSubmit', dict(prompt=prompt)),
                  ('PostToolUse', dict(tool_name='Write', tool_input={'file_path': note},
                                       toolCall={'id': 'edit', 'name': 'write_file', 'args': {'Path': note}},
                                       error='', stepIdx=3)),
                  ('Stop', {}), ('Stop', dict(stop_hook_active=True, continuationActive=True))]
        if client != 'antigravity':
            events.extend([('PreCompact', dict(trigger='manual')), ('SessionEnd', dict(reason='exit'))])
        for event, extra in events:
            if stage != 'install' and event in ('SessionStart', 'PreCompact', 'SessionEnd'):
                continue
            payload = dict(common, hook_event_name=event, **extra)
            for index, handler in enumerate(handlers[event]):
                argv = ['dispatch.py']
                if index:
                    argv = self.product_hook(client, event)
                    command = handler['command']
                    if os.name == 'nt':
                        script = base64.b64decode(command.split(' -EncodedCommand ')[1]).decode('utf-16le')
                        quoted = ' '.join("'" + arg.replace("'", "''") + "'" for arg in [sys.executable, *argv])
                        guard = ("if (-not [IO.File]::Exists('" + argv[0].replace("'", "''")
                                 + "')) { exit 0 }; ") if client == 'claude' else ''
                        self.assertEqual(script, guard + '& ' + quoted + '; exit $LASTEXITCODE')
                    else:
                        words = [sys.executable, *argv]
                        if client == 'claude':
                            words = ['test', '-f', argv[0], '&&', 'exec', *words, ';', 'exit', '0']
                        self.assertEqual(shlex.split(command), words)
                yield client, event, extra.get('stop_hook_active', False), argv, payload

    def product_hook(self, client, event):
        argv = [str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                '--state', str(self.state), '--harness', client]
        return argv + ['--event', event] if client == 'antigravity' else argv

    def replay(self, stage, calls):
        results = self.run_json(REPLAY, payload=[(argv, data) for _, _, _, argv, data in calls])
        pairs = zip(calls, results, strict=True)
        for (client, event, retry), group in itertools.groupby(pairs, key=lambda pair: pair[0][:3]):
            outputs = [result for _, result in group]
            if event in ('UserPromptSubmit', 'PreInvocation'):
                blocks = [o['hookSpecificOutput']['additionalContext'] for o in outputs if 'hookSpecificOutput' in o]
                blocks += [s['ephemeralMessage'] for o in outputs for s in o.get('injectSteps', [])]
                self.assertTrue(blocks[0].startswith('local context') if self.declared
                                else blocks[0] == 'local context', blocks[0][:200])
                self.assertTrue(all(blocks))
                if len(blocks) != 1:
                    self.gaps.setdefault('S5 context', {})[stage, client] = len(blocks)
                if self.declared:
                    # One block, product context inside it at most once, and no product receipt line.
                    self.assertLessEqual(blocks[0].count(PRODUCT_CONTEXT), 1, blocks[0][:400])
                    self.assertNotIn('Receipt session=', blocks[0])
                    if PRODUCT_CONTEXT in blocks[0] and 'Mercek kalibrasyonu' in blocks[0].split(PRODUCT_CONTEXT)[1]:
                        self.delivered.add((stage, client))
            if event == 'Stop':
                decisions = [o['decision'] for o in outputs if 'decision' in o]
                if retry:
                    self.assertEqual(decisions, ['stop'] * (len(outputs) - 1) if client == 'antigravity' else [])
                else:
                    self.assertEqual(outputs[0]['reason'], 'local receipt')
                    self.assertEqual(decisions[0], 'continue' if client == 'antigravity' else 'block')
                    if len(decisions) != 1:
                        self.gaps.setdefault('S5 Stop', {})[stage, client] = decisions

    def check(self, stage):
        for name, content in self.user.items():
            path = self.vault / name
            self.assertFalse(path.is_symlink(), name)
            self.assertEqual(path.read_bytes(), content, name)
        for name in ('CLAUDE.md', 'AGENTS.md'):
            self.assertEqual(Path(os.readlink(self.vault / name)), Path(RULES))
        off = {p['id'] for p in parts.PARTS if p['id'] in self.excluded or p['group'] in self.excluded}
        states = {p['id']: p['state'] for p in parts.status(self.vault)['parts']}
        self.assertLessEqual(set(states.values()), {'on', 'off', 'replaced'})
        disabled = {name for name, state in states.items() if state in ('off', 'replaced')}
        self.assertEqual(disabled - self.requested.keys(), off)
        ignored = {name for name, value in self.requested.items() if states[name] != value}
        if ignored:
            self.gaps.setdefault('S2 ignored switches', {})[stage] = ignored
        self.disabled = disabled
        after = self.check_writes(stage)
        self.check_jobs(stage, after)
        calls = []
        for client in CLIENTS:
            handlers = self.handlers(client)
            if stage in ('plan', 'uninstall'):
                self.assertEqual((self.vault / CLIENTS[client]).read_bytes(), formatted(self.clients[client]))
            counts = {e: len(h) for e, h in handlers.items() if len(h) != 1}
            if counts:
                self.gaps.setdefault('S4 handlers', {})[stage, client] = counts
            calls.extend(self.calls(stage, client, handlers))
        self.replay(stage, calls)
        self.assertEqual(nfc_snapshot(self.vault), after, 'foreground hooks changed the vault')

    def check_writes(self, stage):
        after = nfc_snapshot(self.vault)
        for name in self.before.keys() | after.keys():
            if self.before.get(name) == after.get(name):
                continue
            owner = parts.part_for(name)
            self.assertNotIn(owner, self.disabled, name)
            if self.declared:
                # Only the runtime itself (and the note lock) may appear; no seed, view or mirror.
                self.assertIn(owner, ('core/runtime', 'core/note-lock', None), name)
            if owner is None:
                gap = 'S2 unregistered companion writes' if name.startswith(ECHO) else 'S7 unregistered command writes'
                paths = self.gaps.setdefault(gap, {}).setdefault(stage, set())
                if re.fullmatch(r'daily/v3/\d{4}-\d{2}-\d{2}\.md', name):
                    name = 'daily/v3/YYYY-MM-DD.md'
                self.assertNotIn(name, paths)
                paths.add(name)
        self.before = after
        return after

    def check_jobs(self, stage, after):
        seeds = {name[len(ECHO):] for name in after if name.startswith(ECHO) and name not in self.user}
        if seeds:
            self.gaps.setdefault('S2 companion seeds', {})[stage] = seeds
        mirrors = [f'{root}/skills/{skill}' for root in ('.claude', '.agents', '.kiro')
                   for skill in ('focus', 'lens') if f'{root}/skills/{skill}/SKILL.md' not in self.user
                   and (self.vault / root / 'skills' / skill / 'SKILL.md').is_file()]
        if mirrors:
            self.gaps.setdefault('S2 skill mirror', {})[stage] = set(mirrors)

    def probe_receipt_gate(self):
        """Even a dispatcher that forwards the full lifecycle hook gets no product receipt block."""
        note = str(self.vault / TASK)
        calls = []
        for client in ('claude', 'codex'):
            common = dict(session_id='probe-' + client, cwd=str(self.vault))
            for event, extra in (('PostToolUse', dict(tool_name='Write', tool_input={'file_path': note})),
                                 ('Stop', {})):
                calls.append((self.product_hook(client, event), dict(common, hook_event_name=event, **extra)))
        before = nfc_snapshot(self.vault)
        for output in self.run_json(REPLAY, payload=calls):
            self.assertNotIn('decision', output)
        self.assertEqual(nfc_snapshot(self.vault), before)

    def lifecycle(self, declared):
        self.build(declared)
        target = ['--vault', self.vault, '--state', self.state]
        args = [*target, '--version', '3.0.0']
        plan = self.run_json(INSTALLER, *args, '--plan')
        self.assertEqual(plan['status'], 'plan')
        self.assertEqual(nfc_snapshot(self.vault), self.before)
        self.assertFalse(self.state.exists())
        if declared:
            self.assertEqual({k: v['state'] for k, v in plan['hook_ownership'].items()},
                             {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'})
            self.assertEqual({part for name in plan['write'] for part in [parts.part_for(name)]}, {'core/runtime'})
            self.assertEqual(plan['diger_hooklar'], [])
        self.check('plan')
        self.assertEqual(self.run_json(INSTALLER, *args)['status'], 'installed')
        self.check('install')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        cli = self.vault / 'beyin.py'
        if declared:
            # Nothing queues product events here: index freshness belongs to the vault's dispatcher.
            self.run_json(cli, 'sync')
        result = self.run_json(hook, *target, '--harness', 'claude', '--drain-queue')
        self.assertEqual(result['failed'], 0)
        if not declared:
            self.assertGreater(result['processed'], 0)
        self.check('worker')
        self.run_json(cli, 'task-create', '--file', '-', payload={
            'source': 'tasks/lens.md', 'text': 'Mercek ölç.',
            'metadata': {'id': 'lens-2', 'title': 'Mercek', 'revision': 1, 'status': 'active',
                         'kind': 'task', 'owner': 'local', 'visibility': 'internal'}})
        self.check_writes('task-create')
        self.run_json(cli, 'receipt', '--harness', 'claude', '--event-id', 'lens-2',
                      '--summary', 'Mercek ölçüldü.', '--ref', TASK)
        self.check_writes('receipt')
        self.check('commands')
        if declared:
            doctor = self.run_json(cli, '--json', 'doctor')
            self.assertEqual(doctor['hook_ownership'], {'hooks/claude': 'replaced', 'hooks/codex': 'replaced'})
            self.assertIsNone(doctor['potential_missing_receipts'])
            self.assertEqual(doctor['katman']['diger_hooklar'], [])
            human = run(cli, ['--human', 'doctor'], self.vault, self.env)
            for line in ('Kanca kaydı hooks/claude (devralındı)', 'Kanca kaydı hooks/codex (devralındı)',
                         'Bilgi: jobs/receipt-gate kapalı.'):
                self.assertIn(line, human)
        self.write(TASK, self.user[TASK].decode().replace('"revision":1', '"revision":2'))
        self.write('dispatch.py', self.dispatch + '\n# Local revision 2\n')
        self.write(RULES, '# Yeni kural\r\n')
        self.write(ECHO + 'Last-Session.md', '<!-- generated by local worker -->\nMercek 2\n')
        self.before = nfc_snapshot(self.vault)  # only fixture edits since the last check
        self.check('edit')
        if declared:
            self.probe_receipt_gate()
        package = self.base / 'release.zip'
        package.write_bytes(changed_runtime_release())
        core = self.vault / '.claude/scripts/beyin_v3.py'
        old = core.read_bytes()
        before = nfc_snapshot(self.vault), nfc_snapshot(self.state)
        preview = self.run_json(cli, 'update', '--plan', '--package', package)
        self.assertEqual(preview['status'], 'plan')
        if declared:
            self.assertEqual(preview['hook_ownership'], plan['hook_ownership'])
        self.assertEqual(before, (nfc_snapshot(self.vault), nfc_snapshot(self.state)))
        self.assertEqual(self.run_json(cli, 'update', '--package', package)['status'], 'updated')
        self.assertNotEqual(core.read_bytes(), old)
        self.check('update')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.1')
        self.assertEqual(self.run_json(cli, 'rollback')['status'], 'rolled_back')
        self.assertEqual(core.read_bytes(), old)
        self.check('rollback')
        self.assertEqual((self.vault / '.beyin-version').read_text().strip(), '3.0.0')
        self.assertEqual(self.run_json(INSTALLER, *target, '--uninstall')['status'], 'uninstalled')
        self.assertFalse(cli.exists())
        self.check('uninstall')
        if declared:
            # What stays is the user's own fixture and the data of the commands the user ran.
            leftovers = set(nfc_snapshot(self.vault)) - self.fixture
            self.assertEqual(leftovers, set().union(*COMMAND_WRITES.values()))
            self.assertTrue(self.delivered, 'the dispatcher never received product context')
        expected = DECLARED_GAPS if declared else KNOWN_GAPS
        self.assertEqual(self.gaps.keys(), expected.keys())
        for gap, rows in expected.items():
            with self.subTest(gap=gap):
                self.assertEqual(self.gaps[gap], rows)

    def test_custom_vault_lifecycle(self):
        self.lifecycle(declared=False)

    def test_declared_vault_reaches_goal_state(self):
        self.lifecycle(declared=True)


if __name__ == '__main__':
    unittest.main()
