"""The installer and what is already there: V2 files, the user's own runners and hooks, no install record."""
import base64
import hashlib
from contextlib import redirect_stderr, redirect_stdout
import io
from itertools import product
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import zipfile

from v3_line_endings_test import module, remember_conversions
from v3_in_process import beyin_here, install_here, run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, build_package, clean_environ, inherited_env,
                                isolated_env, run_installer, run_python, snapshot)

FIXTURES = Path(__file__).resolve().parent / 'fixtures/v3'
RELEASED = FIXTURES / 'released-skills'
TAGS = ('v3.0.0', 'v3.0.1', 'v3.0.2')
SOURCE_VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8-sig').strip()
_major, _minor, _patch = map(int, SOURCE_VERSION.split('.'))
UPGRADE_VERSION = f'{_major}.{_minor}.{_patch + 1}'
SKILLS = ('beyin', 'beyin-doktor', 'beyin-guncelle')
ROOTS = ('.agents', '.claude')
FLUSH, COMPILE, SESSION_END = '.claude/scripts/flush.py', '.claude/scripts/compile.py', '.claude/hooks/session-end.sh'
ACCEPT, KEEP = '--accept-customized-legacy', '--keep-customized-legacy'
RETIRED = b'BEYIN_V3_LEGACY_RETIRED'
CUSTOM_RUNNER = b'# kullanicinin kendi flush surumu\nprint("synthetic customized legacy runner")\n'
CUSTOM_HOOK = b'#!/bin/sh\n# kullanicinin kendi session-end kancasi\nexit 0\n'
HOOK_FILES = ('.claude/settings.local.json', '.claude/settings.json', '.codex/hooks.json')
# Untouched main from 2026-08-29, blobs b0759bac and 43e46f14. V2 had no tags.
V2_ON_2026_08_29 = FIXTURES / 'legacy-v2/2026-08-29'
OLDER_V2_FILES = {COMPILE: V2_ON_2026_08_29 / 'compile.py',
                  '.claude/skills/beyin-doktor/SKILL.md': V2_ON_2026_08_29 / 'beyin-doktor.md',
                  '.agents/skills/beyin-doktor/SKILL.md': V2_ON_2026_08_29 / 'beyin-doktor.md'}
# Recognized by hash alone. Editing template hooks breaks stock V2 upgrades (#155).
RELEASED_V2_HOOKS = {
    'session-start.sh': '92dd2ce61777cc80034894fc8e0e053cebcec3bfc3c2455e5c1783b7bbae4088',
    'session-start.ps1': 'c90f93b3bd21deae6289504646b56b0aeb91a5ba38401b8188053d73eb1edcee',
    'session-end.sh': '3f079c8b64a907fc81b58187d32317b1db182e14190d600498d6cd48b1fbb92a',
    'session-end.ps1': '8fbf8f92572d01eb5b71582ae4e05df392c0aa69e60cfc57d5f3686c5251471c',
    'pre-compact.sh': '19e39f72f431203374fe3f26b94c4ceae0f031949617d8a5bfdcb9b93964ffd8',
    'pre-compact.ps1': '1af3b730efbe4148444cf9e6ea0421ca03b49d8588a43c7ed1760c1c5712c835',
    'prompt-counter.sh': '3494e2a7282c0278372496c08a51c0e605879d16146ffe184a71e218721a40c0',
    'prompt-counter.ps1': 'bcb6375090dcbf716c62e0232f61772a69d83ced289ad5ed7d37126246237cde',
}
# Runner hashes in v3.0.0 through v3.11.0, including both earlier flush.py revisions.
RELEASED_V2_RUNNERS = {
    'compile.py': '23af64eb892283b907de63fcb9241208a3edf13b4f2e41ff4cecb2a1a8570150',
    'flush.py': '1b54fd3dfdb4735843d8d7e735a44b9630c95f02508a0bc97b917f4ea9bfec8b',
}
PREVIOUS_RELEASED_FLUSH = ('f36f8eb4da19222c7a70ea2659b140595834ce7a52483a6549bcab869e2fb404',
                           'b6aac4849b79bcd314b922fbd38549d78016266818caf424efb13577322a2fa7')

def first_parent_versions(paths):
    git = shutil.which('git')
    if git is None:
        return None
    env = inherited_env(GIT_NO_LAZY_FETCH='1')  # a partial clone must not reach the network

    def run(*args):
        return subprocess.run([git, '-C', str(ROOT), *args], capture_output=True, check=True,
                              env=env, timeout=120).stdout
    try:
        # An export unpacked inside another checkout would read that repository's history.
        if not Path(run('rev-parse', '--show-toplevel').decode('utf-8').strip()).samefile(ROOT):
            return None
        if run('rev-parse', '--is-shallow-repository').strip() != b'false':
            return None
        versions = {path: {} for path in paths}
        for commit in run('rev-list', '--first-parent', 'HEAD', '--', *paths).decode('ascii').split():
            for line in run('ls-tree', '-r', commit, '--', *paths).decode('utf-8').splitlines():
                meta, path = line.split('\t', 1)
                blob = meta.split()[2]
                if blob not in versions[path]:
                    versions[path][blob] = run('cat-file', 'blob', blob)
        return versions
    except (OSError, ValueError, subprocess.SubprocessError):
        return None

def skill_file(root, name):
    return root + '/skills/' + name + '/SKILL.md'

def shipped_skill(name):
    return (ROOT / 'template/.agents/skills' / name / 'SKILL.md').read_bytes()

def in_project(path):
    return '"$CLAUDE_PROJECT_DIR/' + path + '"'

def hook_file(events):
    hooks = {event: [{'hooks': [{'type': 'command', 'command': command} for command in commands]}]
             for event, commands in events.items()}
    return (json.dumps({'permissions': {'allow': ['Bash(ls)']}, 'hooks': hooks}, indent=2) + '\n').encode()

def all_commands(path):
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    return [handler.get('command') for groups in data.get('hooks', {}).values()
            for group in groups for handler in group.get('hooks', [])]

class InstallCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)
        cls.installer = module(INSTALLER, 'beyin_legacy_installer')

    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.new_vault()
        self.enterContext(clean_environ(**self.env))

    def new_vault(self, label='vault'):
        self.vault = self.base / ('Örnek Beyin ' + label)
        self.vault.mkdir()
        self.state = self.base / ('state-' + label)

    def seed(self, name, data):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def cli(self, *args, code=0, process=False):
        if process:
            done = run_installer(self.vault, self.state, self.env, *args, text=True)
        else:
            done = install_here(self.vault, self.state, self.env, *args, text=True, repeated=False)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        if code:
            self.assertEqual(done.stdout, '')
        return json.loads(done.stderr if code else done.stdout)

    def plan(self, **options):
        return self.installer.install(self.vault, self.state, plan_only=True, **options)['planned']

    def record(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))

    def assert_plan_refused(self, message, **options):
        with self.assertRaises(ValueError) as raised:
            self.plan(**options)
        self.assertIn(message, str(raised.exception))

class StockFilesTest(InstallCase):
    def test_bom_stamp_is_replaced_and_another_version_is_still_a_conflict(self):
        BOM = b'\xef\xbb\xbf'  # Notepad, PowerShell 5.1 (#2209)
        self.cli('--version', '3.90.0')
        stamp = self.vault / '.beyin-version'
        for old, new, end in (('3.90.0', '3.91.0', b'\n'), ('3.91.0', '3.92.0', b'\r\n')):
            stamp.write_bytes(BOM + old.encode() + end)
            self.cli('--version', new)
            self.assertEqual(stamp.read_bytes(), new.encode() + b'\n')
        stamp.write_bytes(BOM + b'3.89.0\n')
        error = self.cli('--version', '3.93.0', code=1)
        self.assertIn('managed file changed .beyin-version', error['message'])
        self.assertEqual(stamp.read_bytes(), BOM + b'3.89.0\n')

    def test_plan_names_every_runner_retired_by_install(self):
        names = ['.claude/hooks/' + name for name in RELEASED_V2_HOOKS]
        names += ['.claude/scripts/' + name for name in RELEASED_V2_RUNNERS]
        for name in names:
            self.seed(name, (ROOT / 'template' / name).read_bytes())
        plan = self.cli('--plan')
        self.cli()
        retired = [name for name in names if RETIRED in (self.vault / name).read_bytes()]
        self.assertTrue(any(name.endswith('.sh') for name in retired))
        self.assertEqual(plan['retire'], sorted(retired))
        self.assertTrue(set(retired).isdisjoint(plan['write']))
        self.assertEqual(self.record()['version'], SOURCE_VERSION)
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), SOURCE_VERSION)

    def test_templates_keep_the_released_v2_bytes(self):
        for folder, digests in (('hooks', RELEASED_V2_HOOKS), ('scripts', RELEASED_V2_RUNNERS)):
            for name, expected in digests.items():
                with self.subTest(name=name):
                    data = (ROOT / 'template/.claude' / folder / name).read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), expected)
        for digest in PREVIOUS_RELEASED_FLUSH:
            with self.subTest(digest):
                self.assertIn(digest, self.installer.V2_STOCK_RUNNER_HASHES[FLUSH])
                self.assertTrue(self.installer.stock_legacy_runner(FLUSH, digest, RELEASED_V2_RUNNERS['flush.py']))

    def test_every_released_skill_is_replaced_without_a_manifest(self):
        cases = {tag: {skill_file(root, name): (RELEASED / tag / (name + '.md')).read_bytes()
                       for name in SKILLS for root in ROOTS} for tag in TAGS}
        # Windows V2 copied the doctor to both roots.
        doctors = {'stock': (RELEASED / 'stock-claude-doctor.md', ROOTS[1:]),
                   'copied on Windows': (RELEASED / 'stock-claude-doctor.md', ROOTS),
                   'Windows edition': (RELEASED / 'windows-doctor.md', ROOTS),
                   'Windows edition today': (ROOT / 'scripts/skill.beyin-doktor.windows.md', ROOTS)}
        for label, (source, roots) in doctors.items():
            cases[label] = {skill_file(root, 'beyin-doktor'): source.read_bytes() for root in roots}
        for label, files in cases.items():
            with self.subTest(label):
                self.new_vault(label)
                for name, data in files.items():
                    self.seed(name, data)
                planned = self.plan()
                for name in files:
                    self.assertEqual(planned[name], shipped_skill(name.split('/')[2]), name)

    def test_the_released_package_replaces_stock_skills_at_both_roots(self):
        release = self.base / 'extracted'
        with zipfile.ZipFile(build_package(self.base / 'release.zip', '3.0.1', self.env)) as archive:
            # Released updaters (#40, #73) accept only this key and no member outside their own list.
            self.assertEqual(set(json.loads(archive.read('manifest.json'))['legacy_skill_hashes']),
                             {'.claude/skills/beyin-doktor/SKILL.md'})
            self.assertFalse(any('hermes-compat/' in name for name in archive.namelist()))
            archive.extractall(release)

        def install(run, *args):
            done = run(release / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                       release, self.env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            return json.loads(done.stdout)

        for tag in TAGS:
            with self.subTest(tag=tag):
                self.new_vault('package-' + tag)
                seeded = {}
                for name in SKILLS:
                    for root in ROOTS:
                        data = (RELEASED / tag / (name + '.md')).read_bytes()
                        seeded[skill_file(root, name)] = self.seed(skill_file(root, name), data)
                self.assertLessEqual(set(seeded), set(install(run_here, '--plan')['write']))
        install(run_python)
        for name, path in seeded.items():
            self.assertEqual(path.read_bytes(), shipped_skill(name.split('/')[2]), name)

    def test_a_skill_with_the_users_text_is_a_conflict(self):
        doctor = '.claude/skills/beyin-doktor/SKILL.md'
        subset = {doctor: self.installer.default_skill_hashes()[doctor]}  # all that an older package names
        for root in ROOTS:
            for name in SKILLS:
                released = (RELEASED / 'v3.0.2' / (name + '.md')).read_bytes()
                for data, options in ((b'Kullanicinin kendi ' + name.encode() + b' skilli.\n', {}),
                                      (released + b'\nUser customization.\n', {'legacy_skill_hashes': subset})):
                    with self.subTest(root=root, skill=name, options=list(options)):
                        path = self.seed(skill_file(root, name), data)
                        before = snapshot(self.vault)
                        with self.assertRaises(ValueError) as raised:
                            self.plan(**options)
                        self.assertEqual(str(raised.exception), 'Unmanaged file conflict ' + skill_file(root, name))
                        self.assertEqual(snapshot(self.vault), before)
                        path.unlink()

    def test_untouched_files_of_an_older_v2_install_retire_without_review(self):
        seeded = {name: self.seed(name, source.read_bytes()) for name, source in OLDER_V2_FILES.items()}
        self.cli()
        self.assertIn(RETIRED, seeded[COMPILE].read_bytes())
        for root in ROOTS:
            self.assertEqual(seeded[skill_file(root, 'beyin-doktor')].read_bytes(), shipped_skill('beyin-doktor'), root)
        record = self.record()
        for name, source in OLDER_V2_FILES.items():
            self.assertEqual(base64.b64decode(record['files'][name]['original']), source.read_bytes(), name)
        self.assertEqual(record['version'], SOURCE_VERSION)
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), SOURCE_VERSION)
        self.cli('--uninstall', process=True)
        for name, source in OLDER_V2_FILES.items():
            self.assertEqual(seeded[name].read_bytes(), source.read_bytes(), name)

    def test_one_byte_on_top_of_an_older_v2_file_still_needs_review(self):
        for name, message in ((COMPILE, 'Customized legacy runner requires review '),
                              ('.claude/skills/beyin-doktor/SKILL.md', 'Unmanaged file conflict ')):
            with self.subTest(path=name):
                path = self.seed(name, OLDER_V2_FILES[name].read_bytes() + b'\n')
                before = snapshot(self.vault)
                with self.assertRaises(ValueError) as raised:
                    self.plan()
                self.assertEqual(str(raised.exception), message + name)
                self.assertEqual(snapshot(self.vault), before)
                path.unlink()

    def test_every_version_main_ever_shipped_retires_without_review(self):
        # V1 and V2 were installed by cloning main, so any of these bytes can sit untouched in a vault (#155).
        doctor = '.claude/skills/beyin-doktor/SKILL.md'
        versions = first_parent_versions(['template/' + name for name in self.installer.LEGACY_RUNNERS + (doctor,)])
        if versions is None:
            self.skipTest('needs the full git history of main; CI checks out depth 1')
        for path, found in sorted(versions.items()):
            name = path[len('template/'):]
            self.assertTrue(found, path)
            targets = ([skill_file(root, 'beyin-doktor') for root in self.installer.SKILL_ROOTS]
                       if name == doctor else [name])
            for blob, data in sorted(found.items()):
                for target in targets:
                    with self.subTest(path=target, blob=blob, sha256=hashlib.sha256(data).hexdigest()):
                        seeded = self.seed(target, data)
                        try:
                            planned = self.plan()[target]
                        finally:
                            seeded.unlink()
                        if name == doctor:
                            self.assertEqual(planned, shipped_skill('beyin-doktor'))
                        else:
                            self.assertIn(RETIRED, planned)

    def test_runner_already_retired_on_another_machine_needs_no_review(self):
        # A synced vault carries the stubs of the first machine, which this machine has no record of.
        seeded = {}
        for name in self.installer.LEGACY_RUNNERS:
            stub = self.installer.RETIRED_STUB + (b'raise SystemExit(0)\n' if name.endswith('.py') else b'exit 0\n')
            if name.endswith('.sh'):
                stub = b'#!/bin/sh\n' + stub
            seeded[name] = (self.seed(name, stub.replace(b'\n', b'\r\n') if name.endswith('.ps1') else stub), stub)
        self.cli()
        for name, (path, stub) in seeded.items():
            self.assertTrue(self.installer.line_endings_only(stub, path.read_bytes()), name)

class CustomizedRunnerTest(InstallCase):
    def test_an_option_covers_only_the_legacy_runner_it_names(self):
        self.seed('notes/rapor.md', b'Kullanici notu.\n')
        for option, flag in (('accept_customized', ACCEPT), ('keep_customized', KEEP)):
            for name in ('notes/rapor.md', '.claude/skills/beyin/SKILL.md', '../escape.py',
                         '.claude/scripts/beyin_v3_cli.py'):
                with self.subTest(option=option, path=name):
                    self.assert_plan_refused('unsupported legacy managed path', **{option: (name,)})
            self.cli(flag, 'notes/rapor.md', code=1)
        runners = [self.seed(name, CUSTOM_RUNNER) for name in (FLUSH, COMPILE)]
        for option in ('accept_customized', 'keep_customized'):
            with self.subTest(option=option):
                self.assert_plan_refused('Customized legacy runner requires review ' + COMPILE, **{option: (FLUSH,)})
        self.assert_plan_refused('both kept and retired', accept_customized=(FLUSH,), keep_customized=(FLUSH,))
        self.cli(ACCEPT, FLUSH, KEEP, FLUSH, code=1)
        self.assertEqual([path.read_bytes() for path in runners], [CUSTOM_RUNNER, CUSTOM_RUNNER])
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_plan_reports_the_runner_and_writes_nothing(self):
        self.seed(FLUSH, CUSTOM_RUNNER)
        self.state.mkdir()
        before = snapshot(self.vault), snapshot(self.state)
        for flag, sections in ((ACCEPT, ['preserve', 'retire']), (KEEP, ['keep'])):
            with self.subTest(flag=flag):
                plan = self.cli('--plan', flag, FLUSH)
                self.assertEqual((plan['status'], plan[sections[-1]]), ('plan', [FLUSH]))
                self.assertEqual([section for section in ('keep', 'preserve', 'retire', 'write')
                                  if FLUSH in plan.get(section, ())], sections)
                self.assertIn('beyin.py', plan['write'])
                self.assertEqual((snapshot(self.vault), snapshot(self.state)), before)

    def test_a_retired_runner_cannot_be_kept_and_uninstall_brings_it_back(self):
        self.assert_plan_refused('kept legacy runner not found ' + FLUSH, keep_customized=(FLUSH,))
        runner = self.seed(FLUSH, CUSTOM_RUNNER)
        self.assert_plan_refused('Customized legacy runner requires review ' + FLUSH)
        self.cli(ACCEPT, FLUSH)
        self.assertIn(RETIRED, runner.read_bytes())
        self.assert_plan_refused('legacy runner already retired', keep_customized=(FLUSH,))
        self.cli(KEEP, FLUSH, code=1)
        self.assertIn(RETIRED, runner.read_bytes())
        self.assertNotIn('kept_legacy', self.record())
        self.cli('--uninstall')
        self.assertEqual(runner.read_bytes(), CUSTOM_RUNNER)

    def test_kept_runners_survive_install_update_and_uninstall(self):
        kept = {FLUSH: CUSTOM_RUNNER, SESSION_END: CUSTOM_HOOK}
        paths = {name: self.seed(name, data) for name, data in kept.items()}
        entries = [in_project(SESSION_END), in_project('.claude/hooks/session-start.sh'), 'synthetic-custom-command']
        for name in HOOK_FILES:
            self.seed(name, hook_file({'SessionEnd': entries}))

        def assert_kept():
            for name, path in paths.items():
                self.assertEqual(path.read_bytes(), kept[name], name)
            for name in HOOK_FILES:
                with self.subTest(settings=name):
                    commands = all_commands(self.vault / name)
                    self.assertIn(entries[0], commands)
                    self.assertIn(entries[2], commands)

        done = self.cli(KEEP, FLUSH.replace('/', '\\'), KEEP, SESSION_END, process=True)
        assert_kept()
        self.assertEqual(sorted(done['kept_legacy']), sorted(kept))
        self.assertEqual(sorted(self.record()['kept_legacy']), sorted(kept))
        self.assertFalse(set(kept) & set(self.record()['files']))
        for name in HOOK_FILES:
            self.assertNotIn(entries[1], all_commands(self.vault / name))
        doctor = run_python(self.vault / 'beyin.py', ['doctor'], self.vault, self.env)
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertEqual(sorted(json.loads(doctor.stdout)['kept_legacy_runners']), sorted(kept))

        package = build_package(self.base / 'upgrade.zip', UPGRADE_VERSION, self.env)
        update = beyin_here(self.vault, self.env, 'update', '--package', package)
        self.assertEqual(update.returncode, 0, update.stderr)
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), UPGRADE_VERSION)
        self.assertEqual(sorted(self.record()['kept_legacy']), sorted(kept))
        assert_kept()
        self.cli('--uninstall')
        assert_kept()

    def test_accepting_a_previously_kept_runner_retires_it_and_ends_the_keep(self):
        runner, hook = self.seed(FLUSH, CUSTOM_RUNNER), self.seed(SESSION_END, CUSTOM_HOOK)
        settings = self.seed('.claude/settings.json', hook_file({'SessionEnd': [in_project(SESSION_END)]}))
        self.cli(KEEP, FLUSH, KEEP, SESSION_END)
        self.assertEqual(self.cli(ACCEPT, SESSION_END)['kept_legacy'], [FLUSH])
        self.assertIn(RETIRED, hook.read_bytes())
        self.assertNotIn('session-end.sh', settings.read_text(encoding='utf-8'))
        self.assertEqual(runner.read_bytes(), CUSTOM_RUNNER)
        self.assertEqual(self.record()['kept_legacy'], [FLUSH])
        self.assertIn(SESSION_END, self.record()['files'])
        self.cli(ACCEPT, FLUSH)
        self.assertIn(RETIRED, runner.read_bytes())
        self.assertNotIn('kept_legacy', self.record())
        doctor = beyin_here(self.vault, self.env, 'doctor')
        self.assertEqual(json.loads(doctor.stdout)['kept_legacy_runners'], [])
        self.cli('--uninstall')
        self.assertEqual((runner.read_bytes(), hook.read_bytes()), (CUSTOM_RUNNER, CUSTOM_HOOK))
        self.assertIn('session-end.sh', settings.read_text(encoding='utf-8'))

    def test_editing_or_removing_the_kept_hook_entry_is_no_reinstall_or_update_conflict(self):
        self.seed(SESSION_END, CUSTOM_HOOK)
        name = '.claude/settings.local.json'
        settings = self.seed(name, hook_file({'SessionEnd': [in_project(SESSION_END)]}))
        self.cli(KEEP, SESSION_END)

        def edit(change):
            data = json.loads(settings.read_text(encoding='utf-8'))
            for groups in data['hooks'].values():
                for group in groups:
                    change(group['hooks'], 'session-end.sh' in json.dumps(group))
            settings.write_text(json.dumps(data), encoding='utf-8')

        edit(lambda handlers, kept: [handler.update(timeout=30) for handler in handlers if kept])
        self.cli()
        self.assertIn('"timeout": 30', settings.read_text(encoding='utf-8'))
        edit(lambda handlers, kept: handlers.clear() if kept else None)
        package = build_package(self.base / 'upgrade.zip', UPGRADE_VERSION, self.env)
        update = beyin_here(self.vault, self.env, 'update', '--package', package)
        self.assertEqual(update.returncode, 0, update.stderr)
        self.assertNotIn('session-end.sh', settings.read_text(encoding='utf-8'))
        # Now V3's own entries.
        edit(lambda handlers, kept: [handler.update(timeout=99) for handler in handlers])
        self.assertIn(b'"timeout": 99', self.plan()[name])
        edit(lambda handlers, kept: [handler.update(timeout='invalid') for handler in handlers])
        self.assert_plan_refused('Reinstall conflict: managed file changed ' + name)

    def test_keeping_a_claude_hook_keeps_only_entries_for_that_exact_path(self):
        self.seed(SESSION_END, CUSTOM_HOOK)
        self.seed('.codex/hooks.json', hook_file({'SessionEnd': [
            in_project(root + '/hooks/session-end.sh') for root in ('.claude', '.codex', '.agents')]}))
        groups = json.loads(self.plan(keep_customized=(SESSION_END,))['.codex/hooks.json'])['hooks'].values()
        commands = [handler['command'] for group in sum(groups, []) for handler in group['hooks']]
        self.assertEqual([command for command in commands if 'session-end.sh' in command], [in_project(SESSION_END)])

class RunningV2Test(InstallCase):
    def sentinel(self, age):
        """The record stock V2 flush leaves when it dies mid-summary, started age seconds ago, with its lock."""
        self.seed('.claude/scripts/.state/flush-example.lock', b'')
        record = {'session_id': 'example', 'ts': int(time.time()) - age, 'status': 'inflight'}
        return self.seed('.claude/scripts/.state/flush-example.json', json.dumps(record).encode('utf-8'))

    def lock_directory(self, days):
        """What a V2 prompt-counter hook killed while it held its lock leaves behind."""
        path = self.vault / '.claude/scripts/.state' / ('prompt_count.' + 'a' * 64 + '.lock')
        path.mkdir(parents=True, exist_ok=True)
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_a_dead_writer_is_reported_and_left_as_it_is(self):
        self.seed(FLUSH, CUSTOM_RUNNER)
        sentinel, lock = self.sentinel(age=7200), self.lock_directory(days=9)
        record, stamp = sentinel.read_bytes(), lock.lstat().st_mtime_ns
        done = self.cli(KEEP, FLUSH)
        receipt = json.loads((self.state / 'v2-migration.json').read_text(encoding='utf-8'))
        for report in (done, receipt):
            self.assertEqual(report['orphaned_legacy_state'], ['.claude/scripts/.state/flush-example.json'])
            self.assertEqual(report['stale_legacy_locks'], [lock.relative_to(self.vault).as_posix()])
        self.assertEqual(sentinel.read_bytes(), record)
        self.assertTrue(lock.is_dir())
        self.assertEqual(lock.lstat().st_mtime_ns, stamp)

    def assert_stopped(self, message, *args, **options):
        before = snapshot(self.vault)
        error = self.cli(*args, code=1, **options)
        self.assertEqual(error['error'], 'RuntimeError')
        self.assertRegex(error['message'], message)
        self.assertNotIn(str(self.base), error['message'])
        self.assertEqual(snapshot(self.vault), before)
        self.assertFalse((self.state / 'v2-migration.json').exists())

    def test_install_stops_on_a_recent_flush_sentinel_even_with_its_lock_free(self):
        # A flush still running on another machine that syncs this vault looks exactly like this here.
        self.seed(FLUSH, CUSTOM_RUNNER)
        self.sentinel(age=30)
        self.assert_stopped(r'\.claude/scripts/\.state/flush-example\.json; its lock is free here.*'
                            r'60 minutes old.*Rerun once it is older, or reconcile', KEEP, FLUSH, process=True)

    def test_install_stops_on_a_young_prompt_counter_lock_directory(self):
        lock = self.lock_directory(days=0)
        self.assert_stopped(r'legacy writer lock directory in \.claude/scripts/\.state/prompt_count\.a{64}\.lock'
                            r' is less than 8 days old.*so rerun\..*remove that empty directory and rerun')
        self.assertTrue(lock.is_dir())

# #1588: a cloud copy of the vault keeps its own registration, whose state another shell resolves.
CLOUDS = ['[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0; python3 .claude/scripts/beyin_v3_hook.py '
          '--vault "$CLAUDE_PROJECT_DIR" ' + flag + value + ' --harness claude'
          for value in ('"$HOME/.local/state/beyin-v3/cloud"', '~/beyin-cloud', '%LOCALAPPDATA%/beyin-cloud')
          for flag in ('--state ', '--state=')]

class HookOwnershipTest(InstallCase):
    def setUp(self):
        super().setUp()
        guards = [self.home / '.claude/hooks/session-start.sh', self.home / '.codex/hooks/session-end.sh']
        for guard in guards:
            guard.parent.mkdir(parents=True)
            guard.write_bytes(b'#!/bin/sh\nexit 0\n')
        script = "& 'C:/tools/log_beyin_v3_hook.py.ps1'; exit $LASTEXITCODE"
        self.user = {
            'SessionStart': f'"{guards[0]}"',
            'Stop': 'python3 /opt/tools/log_beyin_v3_hook.py.sh --notify',
            'SessionEnd': f'"{guards[1]}"',
            'PreCompact': '"$HOME/.claude/hooks/pre-compact.sh"',
            'UserPromptSubmit': 'powershell.exe -NoProfile -EncodedCommand '
                                + base64.b64encode(script.encode('utf-16le')).decode(),
        }
        old = self.base / 'gone' / 'Old Vault'
        self.ours = {
            'SessionStart': in_project('.claude/hooks/session-start.sh'),
            'UserPromptSubmit': shlex.quote(str(self.vault / '.codex/hooks/prompt-counter.sh')),
            'SessionEnd': shlex.quote(str(old / '.codex/hooks/session-end.sh')),
            'Stop': self.installer.commands([sys.executable, old / '.claude/scripts/beyin_v3_hook.py', '--vault', old,
                                             '--state', self.base / 'gone' / 'state', '--harness', 'claude'])[0],
        }
        self.foreign = {str(old / '.codex/hooks/session-end.sh'), str(old / '.claude/scripts/beyin_v3_hook.py')}
        self.events = {event: [commands[event] for commands in (self.user, self.ours) if event in commands]
                       for event in sorted(self.user)}
        for name in HOOK_FILES:
            self.seed(name, hook_file(self.events))

    def test_install_retires_only_beyins_handlers_and_uninstall_restores_the_files(self):
        self.seed('.claude/settings.json',
                  hook_file(dict(self.events, PreCompact=[self.user['PreCompact'], *CLOUDS])))
        original = {name: (self.vault / name).read_bytes() for name in HOOK_FILES}
        for step in ('install', 'again'):
            result = self.cli(process=step == 'install')
            for name in HOOK_FILES:
                kept = [*self.user.values(), *(CLOUDS if name == '.claude/settings.json' else ())]
                commands = all_commands(self.vault / name)
                with self.subTest(step=step, file=name):
                    self.assertEqual([command for command in kept if command not in commands], [])
                    self.assertEqual([command for command in self.ours.values() if command in commands], [])
            if step == 'install':
                reported = {(row['file'], row['path']) for row in result['retired_foreign_hooks']}
                for name in HOOK_FILES:
                    for path in self.foreign:
                        self.assertIn((name, path.replace('\\', '/')), reported)
                self.assertFalse([path for _, path in reported if 'log_beyin' in path or str(self.home) in path])
        self.cli('--uninstall', process=True)
        for name in HOOK_FILES:
            self.assertEqual((self.vault / name).read_bytes(), original[name], name)

    def test_a_hook_pasted_without_its_inner_list_survives_an_update(self):
        self.cli()
        mine = [{'type': 'command', 'command': 'echo benim'}, {'matcher': 'Write', 'hooks': []}]
        for name in HOOK_FILES:
            path = self.vault / name
            data = json.loads(path.read_text(encoding='utf-8'))
            data['hooks']['PreToolUse'] = mine
            path.write_text(json.dumps(data), encoding='utf-8')
        self.cli()
        for name in HOOK_FILES:
            with self.subTest(file=name):
                self.assertEqual(json.loads((self.vault / name).read_text(encoding='utf-8'))['hooks']['PreToolUse'], mine)

    def test_shared_claude_settings_with_no_hook_to_retire_keep_their_bytes(self):
        path = self.vault / '.claude/settings.json'
        mine = (b'{ "permissions": {"allow": ["Bash(ls)"]},\r\n'
                b'  "hooks": {"Stop": [{"hooks": [{"type":"command","command":"echo bitti"}]}]}}\r\n')
        path.write_bytes(mine)
        for step in ((), (), ('--uninstall',)):
            self.cli(*step)
            self.assertEqual(path.read_bytes(), mine, step)

    def test_what_the_user_changes_after_the_install_survives_the_next_one(self):
        self.cli()
        shared, own, codex = (self.vault / name for name in ('.claude/settings.json', '.claude/settings.local.json',
                                                             '.codex/hooks.json'))
        data = {path: json.loads(path.read_text(encoding='utf-8')) for path in (shared, own, codex)}
        data[shared]['hooks']['PreCompact'][0]['hooks'].extend(
            {'type': 'command', 'command': cloud} for cloud in CLOUDS)
        edited = self.user['SessionStart'] + ' --strict'
        for group in data[own]['hooks']['SessionStart']:
            for handler in group['hooks']:
                if handler['command'] == self.user['SessionStart']:
                    handler['command'] = edited
        handler = data[codex]['hooks']['SessionStart'][-1]['hooks'][0]
        self.assertNotIn('additionalContextLimit', handler)
        handler['additionalContextLimit'] = 4500
        for path, value in data.items():
            path.write_text(json.dumps(value), encoding='utf-8')
        self.cli()
        self.assertLessEqual(set(CLOUDS), set(all_commands(shared)))
        self.assertNotIn(self.ours['Stop'], all_commands(shared))
        self.assertIn(edited, all_commands(own))
        self.assertNotIn(self.user['SessionStart'], all_commands(own))
        hooks = json.loads(codex.read_text(encoding='utf-8'))['hooks']
        self.assertEqual([(event, handler['additionalContextLimit']) for event, groups in hooks.items()
                          for group in groups for handler in group['hooks'] if 'additionalContextLimit' in handler],
                         [('SessionStart', 4500)])

class UninstallReadsTheRecordTest(InstallCase):
    def test_runner_files_that_come_or_go_before_uninstall_change_nothing(self):
        absent = self.base / 'Volumes/Disk/tools/.codex/hooks/session-start.sh'  # retired: a volume not mounted now
        present = self.base / 'tools/.codex/hooks/session-end.sh'  # kept
        present.parent.mkdir(parents=True)
        present.write_bytes(b'#!/bin/sh\nexit 0\n')
        retired, kept, own = (shlex.quote(str(path)) for path in (absent, present, self.base / 'bin/own-start.sh'))
        codex = self.seed('.codex/hooks.json', hook_file({'SessionStart': [retired], 'SessionEnd': [kept]}))
        settings = self.seed('.claude/settings.json', hook_file({'SessionStart': [own, retired]}))
        original = codex.read_bytes()
        self.cli()
        self.assertNotIn(retired, all_commands(codex) + all_commands(settings))
        self.assertIn(kept, all_commands(codex))
        data = json.loads(settings.read_text(encoding='utf-8'))
        added = ['/opt/user-added.sh', *CLOUDS]
        data['hooks']['Notification'] = [{'hooks': [{'type': 'command', 'command': command} for command in added]}]
        settings.write_text(json.dumps(data, indent=2), encoding='utf-8')
        absent.parent.mkdir(parents=True)
        absent.write_bytes(b'#!/bin/sh\nexit 0\n')
        present.unlink()
        self.cli('--uninstall')
        self.assertEqual(codex.read_bytes(), original)
        self.assertLessEqual({own, retired, *added}, set(all_commands(settings)))

    def test_vault_alias_removed_before_uninstall_is_restored(self):
        alias = self.base / 'alias'
        try:
            os.symlink(self.vault, alias, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        command = shlex.quote(str(alias / '.claude/hooks/session-start.sh'))
        settings = self.seed('.claude/settings.local.json', hook_file({'SessionStart': [command]}))
        original = settings.read_bytes()
        self.cli()
        self.assertNotIn(command, all_commands(settings))
        alias.unlink()
        self.cli('--uninstall')
        self.assertEqual(settings.read_bytes(), original)


_INSTALL_PS1 = ROOT / 'scripts/install.ps1'
_SESSION_START_PS1 = ROOT / 'template/.claude/hooks/session-start.ps1'
_LAST_SESSION_SEED = ROOT / 'template/🔮 850-Companion/Last-Session.md'
_V2_CARD_HEADING = '## Session: YYYY-MM-DD: <etiket>'
_V3_ONLY = ('note-read', 'note-edit', 'daily/v3/', 'knowledge/v3/outcomes.md', '<session_id[:8]>')
_PLACEHOLDERS = {'{{OS_NAME}}': 'AylinOS', '{{USER_NAME}}': 'Aylin', '{{USER_BIO}}': 'Urun tasarimcisi',
                 '{{COMPANION}}': 'Echo', '{{TODAY}}': '2026-12-19'}
_POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


class InstallPs1V2LayoutTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))

    @unittest.skipUnless(os.name == 'nt' and _POWERSHELL, 'Windows PowerShell required')
    def test_v2_layout_and_router_preserve_line_endings(self):
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                self.check_layout(newline)

    def check_layout(self, newline):
        vault = self.base / ('LF' if newline == '\n' else 'CRLF')
        shutil.copytree(ROOT / 'template', vault)
        shutil.copy2(ROOT / 'scripts/skill.beyin-doktor.windows.md', vault / '.claude/skills/beyin-doktor/SKILL.md')
        for path in vault.rglob('*'):
            if path.is_file() and path.suffix in ('.md', '.json'):
                text = path.read_text(encoding='utf-8')
                if '{{' in text:
                    for key, value in _PLACEHOLDERS.items():
                        text = text.replace(key, value)
                    path.write_text(text, encoding='utf-8', newline=newline)
        runner = self.base / ('run-' + vault.name + '.ps1')
        script = "param([string]$installer, [string]$target)\n. $installer -PreflightOnly\nSync-BeyinV2VaultLayout -VaultPath $target\n"
        runner.write_bytes(b'\xef\xbb\xbf' + script.encode('utf-8'))
        result = subprocess.run([_POWERSHELL, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(runner),
                                 str(_INSTALL_PS1), str(vault)],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agent_skills = sorted(p.name for p in (vault / '.agents/skills').iterdir() if p.is_dir())
        self.assertEqual(agent_skills, ['beyin-doktor', 'gecmis-import'])
        self.assertIn('Get-BeyinPython', (vault / '.agents/skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8'))
        self.assertEqual(sorted(p.name for p in (vault / '.claude/scripts').glob('beyin_v3*.py')), [])
        for r in ('flush.py', 'compile.py', 'render_codex_hooks.py', 'render_antigravity_hooks.py'):
            self.assertTrue((vault / '.claude/scripts' / r).is_file(), r)
        data = (vault / 'CLAUDE.md').read_bytes()
        self.assertEqual(data, (vault / 'AGENTS.md').read_bytes())
        if newline == '\r\n':
            self.assertIn(b'\r\n', data)
            self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
        claude_md = data.decode('utf-8')
        for needed in ('daily/YYYY-MM-DD.md', 'flush.py', 'compile.py', _V2_CARD_HEADING, '## Previous Sessions'):
            self.assertIn(needed, claude_md)
        for missing in _V3_ONLY + ('## YYYY-MM-DD HH:MM',):
            self.assertNotIn(missing, claude_md)
        self.assertNotRegex(claude_md, r'\{\{[A-Z_]+\}\}')

    def test_install_ps1_stays_windows_powershell_51_loadable(self):
        source = _INSTALL_PS1.read_text(encoding='utf-8')
        self.assertFalse(_INSTALL_PS1.read_bytes().startswith(b'\xef\xbb\xbf'))
        self.assertNotRegex(source, r'(?im)^\s*#requires\s+-Version\s+7')
        sync = source[source.index('function Sync-BeyinV2VaultLayout'):source.index('if ($PreflightOnly) { return }')]
        self.assertTrue(sync.isascii())

    def test_frozen_v2_session_start_reads_the_card_heading_install_ps1_writes(self):
        protocol = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m[1], 16)), _INSTALL_PS1.read_text(encoding='utf-8'))
        self.assertIn('`' + _V2_CARD_HEADING + '`', protocol)
        self.assertNotIn('`## YYYY-MM-DD HH:MM', protocol)
        self.assertIn("'^## Session:'", _SESSION_START_PS1.read_text(encoding='utf-8'))
        self.assertTrue(_LAST_SESSION_SEED.read_text(encoding='utf-8').startswith(
            '# Last Session\n\n## Session: {{TODAY}}: '))
        bash = shutil.which('bash')
        if os.name == 'nt' or not bash:
            self.skipTest('POSIX bash needed to run session-start.sh')
        vault = self.base / 'vault-sh'
        hooks = vault / '.claude/hooks'
        memory = vault / '🔮 850-Companion'
        hooks.mkdir(parents=True)
        (vault / '.claude/scripts/.state').mkdir(parents=True)
        memory.mkdir(parents=True)
        for name in ('lib.sh', 'session-start.sh'):
            shutil.copy2(ROOT / 'template/.claude/hooks' / name, hooks / name)
        card = _V2_CARD_HEADING.replace('YYYY-MM-DD', '2026-12-19').replace('<etiket>', 'kurulum-sonrasi')
        (memory / 'Last-Session.md').write_text(
            '# Last Session\n\n' + card + '\nV2_PROTOCOL_CARD_BODY\n\n'
            '## Session: 2026-12-18: Genesis\nGENESIS_BODY\n\n'
            '## Previous Sessions\nPREVIOUS_SECRET\n', encoding='utf-8', newline='\n')
        env = dict(os.environ, CLAUDE_PROJECT_DIR=str(vault))
        env.pop('BEYIN_INVOKED_BY', None)
        result = subprocess.run([bash, str(hooks / 'session-start.sh')],
                                input='{"session_id":"t-1652","transcript_path":"/tmp/t.jsonl"}\n',
                                capture_output=True, text=True, encoding='utf-8', env=env, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        context = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
        self.assertIn('[Hafıza: Son Oturum]', context)
        self.assertIn('V2_PROTOCOL_CARD_BODY', context)
        self.assertIn('GENESIS_BODY', context)
        self.assertNotIn('PREVIOUS_SECRET', context)

    def test_template_texts_name_both_v2_and_v3_layouts(self):
        router = (ROOT / 'template/CLAUDE.md').read_text(encoding='utf-8')
        row = next(line for line in router.splitlines() if line.startswith('| Geçmiş oturum kaydı |'))
        self.assertIn('`daily/v3/`', row)
        self.assertIn('`daily/YYYY-MM-DD.md`', row)
        for name in ('CLAUDE.md', 'knowledge/index.md', 'knowledge/log.md'):
            text = (ROOT / 'template' / name).read_text(encoding='utf-8')
            if name.startswith('knowledge/'):
                for term in ('V2', 'V3', 'compile.py'):
                    self.assertIn(term, text)
            for forbidden in ('\u2014', '\u2013', '\u00e2'):
                self.assertNotIn(forbidden, text)


class ElevatedShellTest(InstallCase):
    def run_main(self, elevated, *args):
        out, err = io.StringIO(), io.StringIO()
        previous = os.umask(0o077)
        os.umask(previous)
        argv = ['install_v3.py', '--vault', str(self.vault), '--state', str(self.state), *args]
        try:
            with patch.object(self.installer, 'elevated_windows', return_value=elevated), \
                    clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1',
                                  BEYIN_UPDATES_OFF='1'), \
                    patch.object(sys, 'argv', argv), redirect_stdout(out), redirect_stderr(err):
                code = self.installer.main()
        finally:
            os.umask(previous)
        self.assertEqual((code, err.getvalue()), (0, ''))
        return json.loads(out.getvalue())

    def test_only_an_elevated_install_warns_and_it_still_installs(self):
        self.assertIn('yönetici', self.run_main(True, '--plan')['elevated_shell_warning'])
        self.assertNotIn('elevated_shell_warning', self.run_main(False, '--plan'))
        self.assertFalse(self.state.exists())
        result = self.run_main(True)
        self.assertEqual(result['status'], 'installed')
        self.assertIn('WinError 5', result['elevated_shell_warning'])
        self.assertTrue((self.state / 'v3-install.json').is_file())
        self.assertNotIn('elevated_shell_warning', self.run_main(False))
        self.assertNotIn('elevated_shell_warning', self.run_main(True, '--uninstall'))

    def test_detection_never_stops_the_installer(self):
        detect = self.installer.elevated_windows
        self.assertIsInstance(detect(), bool)
        for platform, answer, expected in (('posix', 1, False), ('nt', 1, True), ('nt', 0, False),
                                           ('nt', OSError(), False), ('nt', ValueError(), False), ('nt', None, False)):
            fake = Mock() if answer is not None else object()
            if answer is not None:
                fake.windll.shell32.IsUserAnAdmin.side_effect = [answer]
            with self.subTest(platform=platform, answer=answer), patch.dict(sys.modules, ctypes=fake), \
                    patch.object(self.installer.os, 'name', platform):
                self.assertIs(detect(), expected)


class InstallPathsTest(InstallCase):
    def command(self, vault, state, *options):
        args = ['--vault', vault, '--state', state, *options]
        done = run_python(INSTALLER, args, self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_reconcile_hooks_survives_cp1252_pipe_with_turkish_vault_path(self):
        self.env.update(PYTHONUTF8='0', PYTHONIOENCODING='cp1252')
        vault, state, pinned = (self.base / (name + '-Şule') for name in ('kasa', 'state', 'ozel'))
        vault.mkdir()
        pinned.mkdir()
        self.command(vault, state)
        runtime = vault / '.beyin-runtime.json'
        data = json.loads(runtime.read_text(encoding='utf-8-sig'))
        runtime.write_text(json.dumps(dict(data, state=str(pinned)), ensure_ascii=False), encoding='utf-8')
        result = self.command(vault, state, '--reconcile-hooks')
        self.assertIn('status', result)
        self.assertIn('Şule', json.dumps(result, ensure_ascii=False))

    def test_quoted_tilde_vault_and_state_open_in_the_home_folder(self):
        vault = self.home / 'kasa-Şule'
        vault.mkdir()
        self.env['PYTHONUTF8'] = '1'
        self.command('~/kasa-Şule', '~/durum')
        pin = json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(pin['state']), self.home / 'durum')
        self.assertEqual(list(self.vault.iterdir()), [])
        for name in ('.omp/hooks/pre/beyin-v3.ts', '.pi/extensions/beyin-v3.ts'):
            self.assertIn(json.dumps(str(vault)), (vault / name).read_text(encoding='utf-8'), name)


_SYM_ROOTS = ('.claude', '.kiro')


class SymlinkMirrorUninstallTest(InstallCase):
    def setUp(self):
        super().setUp()
        self.installer.install(self.vault, self.state)
        self.links = []
        self.manifest = self.state / 'v3-install.json'
        for root, skill in product(_SYM_ROOTS, SKILLS):
            mirror = self.vault / root / 'skills' / skill
            shutil.rmtree(mirror)
            canonical = self.vault / '.agents/skills' / skill
            try:
                mirror.symlink_to(os.path.relpath(canonical, mirror.parent), target_is_directory=True)
            except OSError:
                if os.name != 'nt':
                    raise
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(mirror), str(canonical)],
                               check=True, capture_output=True)
            self.links.append(mirror)

    def damage(self, stale):
        record = self.record()
        for link in self.links:
            key = (link / 'SKILL.md').relative_to(self.vault).as_posix()
            if stale:
                record['files'][key].update(installed_hash='0' * 64, installed_content='')
            else:
                del record['files'][key]
        self.manifest.write_text(json.dumps(record), encoding='utf-8')

    def uninstall(self):
        result = self.installer.install(self.vault, self.state, uninstall=True)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertFalse(self.manifest.exists())
        self.assertFalse(any(os.path.lexists(link) for link in self.links))
        self.assertFalse((self.vault / '.agents/skills/beyin/SKILL.md').exists())

    def test_uninstall_with_stale_mirror_records(self):
        self.damage(True)
        self.uninstall()

    def test_uninstall_with_resolved_only_records(self):
        self.damage(False)
        self.uninstall()

    def test_recover_finishes_a_partially_removed_mirror_set(self):
        updater = module(ROOT / 'template/.claude/scripts/beyin_v3_update.py', 'mirror_recovery')
        held = self.links[1].parent.resolve() / self.links[1].name
        def guard(original):
            def call(path, *args, **kwargs):
                if path == held:
                    raise PermissionError('mirror busy')
                return original(path, *args, **kwargs)
            return call
        with patch.object(Path, 'unlink', guard(Path.unlink)), patch.object(Path, 'rmdir', guard(Path.rmdir)):
            with self.assertRaisesRegex(PermissionError, 'mirror busy'):
                self.installer.install(self.vault, self.state, uninstall=True)
        self.assertTrue((self.state / 'update-journal.json').is_file())
        updater.recover(self.vault.resolve(), self.state.resolve())
        self.assertFalse(any(os.path.lexists(link) for link in self.links))
        self.assertFalse((self.state / 'v3-install.json').exists())

    def test_reinstall_renews_mirror_records(self):
        self.damage(True)
        self.installer.install(self.vault, self.state)
        files = self.record()['files']
        for root, skill in product(_SYM_ROOTS, SKILLS):
            for field in ('installed_hash', 'installed_content'):
                self.assertEqual(files[f'{root}/skills/{skill}/SKILL.md'][field],
                                 files[f'.agents/skills/{skill}/SKILL.md'][field])
        self.uninstall()

    def test_uninstall_with_embedded_skill_mirrors(self):
        for root, skill in product(_SYM_ROOTS, ('beyin-kontrol', 'veri-cek')):
            mirror = self.vault / root / 'skills' / skill
            shutil.rmtree(mirror)
            canonical = self.vault / '.agents/skills' / skill
            try:
                mirror.symlink_to(os.path.relpath(canonical, mirror.parent), target_is_directory=True)
            except OSError:
                if os.name != 'nt':
                    raise
                subprocess.run(['cmd', '/c', 'mklink', '/J', str(mirror), str(canonical)],
                               check=True, capture_output=True)
            self.links.append(mirror)
        self.uninstall()
        self.assertFalse((self.state / 'update-journal.json').exists())
        for skill in ('beyin-kontrol', 'veri-cek'):
            self.assertFalse((self.vault / '.agents/skills' / skill / 'SKILL.md').exists())


class LinkedSkillsRootTest(InstallCase):
    def setUp(self):
        super().setUp()
        (self.vault / '.agents/skills').mkdir(parents=True)
        (self.vault / '.claude').mkdir()
        self.enterContext(patch.object(self.installer, 'EMBEDDED_SKILLS', self.installer.EMBEDDED_SKILLS))

    def link(self, name, target):
        try:
            (self.vault / name).symlink_to(Path(target), target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')

    def next_release(self):
        self.installer.EMBEDDED_SKILLS = tuple((name, text + 'Yeni satır.\n')
                                               for name, text in self.installer.EMBEDDED_SKILLS)
        return {name: text for name, text in self.installer.EMBEDDED_SKILLS}

    def text(self, name, root='.agents'):
        return (self.vault / root / 'skills' / name / 'SKILL.md').read_text(encoding='utf-8')

    def test_update_refreshes_the_skills_the_installer_carries(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        result = self.installer.install(self.vault, self.state)
        self.assertNotIn('kept_user_skills', result['skills'])
        for root in ('.agents', '.claude', '.kiro'):
            self.assertEqual({name: self.text(name, root) for name in expected}, expected, root)
        self.installer.install(self.vault, self.state, uninstall=True)
        self.assertEqual(list((self.vault / '.agents/skills').iterdir()), [])
        self.assertTrue((self.vault / '.claude/skills').is_symlink())

    def test_update_refreshes_a_folder_both_clients_link_to(self):
        (self.vault / '.agents/skills').rmdir()
        (self.vault / 'Skills').mkdir()
        self.link('.agents/skills', '../Skills')
        self.link('.claude/skills', '../Skills')
        self.installer.install(self.vault, self.state)
        expected = self.next_release()
        self.installer.install(self.vault, self.state)
        self.assertEqual({name: self.text(name) for name in expected}, expected)

    def test_text_the_user_changed_stops_the_update_like_in_an_unlinked_vault(self):
        self.link('.claude/skills', '../.agents/skills')
        self.installer.install(self.vault, self.state)
        edited = self.text('veri-cek') + 'Benim satırım.\n'
        (self.vault / '.claude/skills/veri-cek/SKILL.md').write_text(edited, encoding='utf-8', newline='\n')
        self.next_release()
        with self.assertRaisesRegex(ValueError, r'managed file changed \.agents/skills/veri-cek/SKILL\.md.*skills-local'):
            self.installer.install(self.vault, self.state)
        self.assertEqual(self.text('veri-cek'), edited)

    def test_a_link_to_another_skill_or_out_of_the_vault_is_still_the_users(self):
        carried, self.installer.EMBEDDED_SKILLS = self.installer.EMBEDDED_SKILLS, ()
        self.installer.install(self.vault, self.state)
        outside = self.base / 'disari'
        outside.mkdir()
        self.link('.claude/skills/veri-cek', '../../.agents/skills/beyin')
        self.link('.claude/skills/beyin-kontrol', outside)
        before = self.text('beyin')
        self.installer.EMBEDDED_SKILLS = carried
        result = self.installer.install(self.vault, self.state)
        self.assertEqual(result['skills']['kept_user_skills'], ['beyin-kontrol', 'veri-cek'])
        self.assertEqual(self.text('beyin'), before)
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_managed_file_linked_out_of_the_vault_is_named(self):
        outside = self.base / 'dotfiles'
        outside.mkdir()
        (outside / 'CLAUDE.md').write_text('# Benim kurallarım\n', encoding='utf-8')
        entry = module(ROOT / 'scripts/beyin_entry.py', 'beyin_linked_out_entry')
        for name, target in (('CLAUDE.md', outside / 'CLAUDE.md'), ('.kiro', outside)):
            with self.subTest(name=name):
                link = self.vault / name
                try:
                    link.symlink_to(target, target_is_directory=target.is_dir())
                except OSError:
                    self.skipTest('symlinks unavailable')
                before = sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob('*'))
                with self.assertRaisesRegex(ValueError, r'escapes vault: ' + name.replace('.', r'\.') + r'\S* leads outside') as stopped:
                    self.installer.install(self.vault, self.state, plan_only=True)
                self.assertEqual(sorted(p.relative_to(self.base).as_posix() for p in self.base.rglob('*')), before)
                shown = entry.update_conflict_text(str(stopped.exception))
                self.assertIn('kasada hiçbir dosya değişmedi', shown)
                self.assertIn(name, shown)
                link.unlink()
        self.assertEqual((outside / 'CLAUDE.md').read_text(encoding='utf-8'), '# Benim kurallarım\n')


if __name__ == '__main__':
    unittest.main()
