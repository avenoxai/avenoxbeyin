"""The installer and what is already there: V2 files, the user's own runners and hooks, no install record."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import subprocess
import sys
import time
import types
import unittest
from unittest.mock import patch
import zipfile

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
# V2 was never tagged; it was installed by cloning main. These are the untouched upstream bytes
# main had on 2026-08-29 (git blobs b0759bac and 43e46f14), not the final V2 ones.
V2_ON_2026_08_29 = FIXTURES / 'legacy-v2/2026-08-29'
OLDER_V2_FILES = {COMPILE: V2_ON_2026_08_29 / 'compile.py',
                  '.claude/skills/beyin-doktor/SKILL.md': V2_ON_2026_08_29 / 'beyin-doktor.md',
                  '.agents/skills/beyin-doktor/SKILL.md': V2_ON_2026_08_29 / 'beyin-doktor.md'}
# #1588: a cloud copy of the vault keeps its own registration, whose state another shell resolves.
CLOUDS = ['[ "$CLAUDE_CODE_REMOTE" = "true" ] || exit 0; python3 .claude/scripts/beyin_v3_hook.py '
          '--vault "$CLAUDE_PROJECT_DIR" ' + flag + value + ' --harness claude'
          for value in ('"$HOME/.local/state/beyin-v3/cloud"', '~/beyin-cloud', '%LOCALAPPDATA%/beyin-cloud')
          for flag in ('--state ', '--state=')]
# Digests of the V2 hooks every V3 release retires. The installer recognizes an untouched V2
# hook only by these bytes, so editing template/.claude/hooks turns every stock V2 vault into
# "Customized legacy runner requires review" (#155). Fix the V3 engine instead.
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
# The V2 runners are recognized the same way (install_v3 legacy_hashes): every release from v3.0.0 to
# v3.11.0 shipped these bytes. flush.py changed twice on purpose; the bytes it had before are in
# install_v3.V2_STOCK_RUNNER_HASHES.
RELEASED_V2_RUNNERS = {
    'compile.py': '23af64eb892283b907de63fcb9241208a3edf13b4f2e41ff4cecb2a1a8570150',
    'flush.py': '1b54fd3dfdb4735843d8d7e735a44b9630c95f02508a0bc97b917f4ea9bfec8b',
}
PREVIOUS_RELEASED_FLUSH = ('f36f8eb4da19222c7a70ea2659b140595834ce7a52483a6549bcab869e2fb404',
                           'b6aac4849b79bcd314b922fbd38549d78016266818caf424efb13577322a2fa7')


def load_installer():
    spec = importlib.util.spec_from_file_location('beyin_legacy_installer', INSTALLER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def first_parent_versions(paths):
    """{path: {blob id: bytes}} for every version each repository path had on HEAD's first-parent
    history, which is main's in a clone of main; None where that history is not here (CI checks
    out depth 1)."""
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
    """The bytes of a hook file with these commands, {event: [command]}."""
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
        cls.installer = load_installer()

    def setUp(self):
        self.tmp = ScratchDirectory(prefix='v3-install-legacy-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / 'home'
        self.env = isolated_env(self.home)
        self.new_vault()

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
        """The installer's JSON answer, or its error; a real process only where asked."""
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
        # V2's install.ps1 copied .claude\skills\* into .agents\skills instead of linking it, so its doctor sits
        # at both roots; from v3.0.2 on that is the Windows edition, which the repository still ships.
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

    def test_a_release_package_replaces_them_and_brings_the_hermes_patches(self):
        release = self.base / 'extracted'
        with zipfile.ZipFile(build_package(self.base / 'release.zip', '3.0.1', self.env)) as archive:
            # Released updaters accept only this key (#73) and no member outside their own list.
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

        helper = '.claude/scripts/beyin_v3_hermes_compat.py'
        source, assets = ROOT / 'template/.claude/hermes-compat', self.vault / '.claude/hermes-compat'
        catalog = runpy.run_path(str(self.vault / helper))
        versions = set(catalog['RELEASES'].values())
        self.assertTrue(versions)
        self.assertEqual(versions, set(catalog['DIGESTS']))
        self.assertEqual({path.name for path in assets.iterdir()},
                         {'LICENSE', *(f'hermes-agent-{version}.patch' for version in versions)})
        self.assertEqual((assets / 'LICENSE').read_bytes(), (source / 'LICENSE').read_bytes())
        for version in versions:
            with self.subTest(version=version):
                data = (assets / f'hermes-agent-{version}.patch').read_bytes()
                self.assertEqual(data, (source / f'hermes-agent-{version}.patch').read_bytes())
                self.assertEqual(hashlib.sha256(data).hexdigest(), catalog['DIGESTS'][version])
        self.new_vault('without')
        install(run_here, '--exclude-component', 'adapters/hermes')
        self.assertFalse((self.vault / '.claude/hermes-compat').exists())
        self.assertFalse((self.vault / helper).exists())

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
        # A checkout has no release manifest: the version comes from its VERSION file.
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
    """A runner the user changed is retired or kept only by its own name."""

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
                self.assertEqual(plan['status'], 'plan')
                self.assertEqual(plan[sections[-1]], [FLUSH])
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
    """What a V2 writer leaves in .state: one that may still run stops the install, a dead one is reported."""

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


class HookOwnershipTest(InstallCase):
    """A hook file can hold the user's handlers next to Beyin's; one that only looks like Beyin's stays."""

    def setUp(self):
        super().setUp()
        guards = [self.home / '.claude/hooks/session-start.sh', self.home / '.codex/hooks/session-end.sh']
        for guard in guards:
            guard.parent.mkdir(parents=True)
            guard.write_bytes(b'#!/bin/sh\nexit 0\n')
        script = "& 'C:/tools/log_beyin_v3_hook.py.ps1'; exit $LASTEXITCODE"
        # The user's own handlers: each shares a file or folder name with a Beyin runner.
        self.user = {
            'SessionStart': f'"{guards[0]}"',
            'Stop': 'python3 /opt/tools/log_beyin_v3_hook.py.sh --notify',
            'SessionEnd': f'"{guards[1]}"',
            'PreCompact': '"$HOME/.claude/hooks/pre-compact.sh"',
            'UserPromptSubmit': 'powershell.exe -NoProfile -EncodedCommand '
                                + base64.b64encode(script.encode('utf-16le')).decode(),
        }
        old = self.base / 'gone' / 'Old Vault'
        # Beyin's handlers: V2 runners of this vault, and stale ones of a vault moved away from here.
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
            with self.subTest(file=name):
                self.assertEqual((self.vault / name).read_bytes(), original[name])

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
    """Install decides some handlers with the disk; uninstall puts them back whatever the disk says by then."""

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


class ElevatedShellTest(InstallCase):
    """The installer warns, and never refuses, in an elevated Windows shell (#1367).

    GitHub's Windows runners are elevated, so nothing here assumes the real answer on Windows."""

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

        def shell(answer):
            return types.SimpleNamespace(windll=types.SimpleNamespace(
                shell32=types.SimpleNamespace(IsUserAnAdmin=answer)))

        def broken():
            raise OSError('refused')

        def unexpected():
            raise ValueError('Procedure called with not enough arguments')

        for name, fake, expected in (('posix', shell(lambda: 1), False), ('nt', shell(lambda: 1), True),
                                     ('nt', shell(lambda: 0), False), ('nt', shell(broken), False),
                                     ('nt', shell(unexpected), False),
                                     ('nt', types.SimpleNamespace(), False)):
            with self.subTest(name=name, expected=expected), \
                    patch.dict(sys.modules, ctypes=fake), patch.object(self.installer.os, 'name', name):
                found = detect()
            self.assertIs(found, expected)


if __name__ == '__main__':
    unittest.main()
