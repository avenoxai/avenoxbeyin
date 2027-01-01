"""Kapı: link a project folder from inside it. Isolated homes and scratch vaults only; no real window
(the window test runs only with BEYIN_TEST_PENCERE=1) and never the user's client settings."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import (HANG_GUARD, ScratchDirectory, build_package, clean_environ, inherited_env, install, rewrite_zip,
                                run_as_python, run_python, snapshot)

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_kapi as kapi

# Client locations a developer's or agent's shell may carry; a test must never follow them.
CLIENT_ENV = ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME')
# Every flag a bridge from before Kapı parses: a Kapı command line must stay inside this set.
PRE_KAPI_FLAGS = {'--vault', '--state', '--harness', '--context-chars', '--event', '--native-event'}


def bridge_commands(path):
    if not path.is_file():
        return []

    def walk(value):
        if isinstance(value, dict):
            command = value.get('command')
            if isinstance(command, str) and 'beyin_v3_bridge.py' in bridge._decoded_command(command):
                yield command
            value = value.values()
        elif not isinstance(value, list):
            return
        for child in value:
            yield from walk(child)
    return list(walk(json.loads(path.read_text(encoding='utf-8'))))


def decoded(path):
    return '\n'.join(bridge._decoded_command(command) for command in bridge_commands(path))


def no_window(text):
    raise AssertionError('the window must not open here')


# On Windows, patch.dict can drop empty GIT_CONFIG_VALUE_n entries from the native
# environment. Pass the mapping explicitly so Git still sees each key's value.
def git_init(folder):
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', 'init', '-q', str(folder)], check=True, capture_output=True, env=inherited_env())
    return folder


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._git_tmp = ScratchDirectory(ignore_cleanup_errors=True)
        cls._git_template = git_init(Path(cls._git_tmp.name).resolve() / 'repo')

    @classmethod
    def tearDownClass(cls):
        cls._git_tmp.cleanup()
        super().tearDownClass()

    def copy_git(self, folder):
        if not getattr(Base, '_git_template', None):
            Base._git_tmp = ScratchDirectory(ignore_cleanup_errors=True)
            Base._git_template = git_init(Path(Base._git_tmp.name).resolve() / 'repo')
        shutil.copytree(Base._git_template, folder)
        return folder

    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        self.enterContext(clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1'))
        for key in CLIENT_ENV:
            os.environ.pop(key, None)
        # #1771. Ignore a stray .git above this fixture (e.g. /tmp/.git).
        has_git, above = kapi._has_git, self.root.parents
        self.enterContext(patch.object(kapi, '_has_git', lambda path: Path(path) not in above and has_git(path)))
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        self.vault, self.state = self.root / 'Beyin Kasası', self.root / 'state'
        self.vault.mkdir()
        self.code = self.root / 'kod'
        self.app = self.copy_git(self.code / 'Örnek app')
        (self.app / 'src' / 'iç').mkdir(parents=True)
        self.shown = []

    def entry(self, folder, project):
        return {'root': os.path.realpath(folder), 'project': project, 'fs_id': kapi.fs_id(folder),
                'id': 'prj_' + hashlib.sha256(project.encode()).hexdigest()[:24], 'summary': False, 'worktrees': True}

    def link(self, folder, answer='yes', **options):
        def confirm(text):
            self.shown.append(text)
            return answer
        return kapi.link(self.vault, self.state, folder, confirm=confirm, **options)

    def assert_refused(self, folder, code, confirm=no_window):
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, folder, confirm=confirm)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def git(self, repo, *arguments, check=True):
        return subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                               '-c', 'maintenance.auto=false', '-c', 'commit.gpgsign=false', *arguments],
                              check=check, capture_output=True, env=inherited_env())

    def worktree(self, folder, repo=None):
        repo = repo or self.app
        if self.git(repo, 'rev-parse', '-q', '--verify', 'HEAD', check=False).returncode:
            self.git(repo, 'commit', '-q', '--allow-empty', '-m', 'ilk')
        self.git(repo, 'worktree', 'add', '-q', '--detach', str(folder))
        (folder / 'src').mkdir()
        return folder

    def replace_app(self):
        self.app.rename(self.app.with_name('eski'))
        self.copy_git(self.app)


class FixtureTest(unittest.TestCase):
    def test_a_git_marker_above_the_temporary_root_stays_outside_the_tests(self):
        with ScratchDirectory(ignore_cleanup_errors=True) as shared:
            shared = Path(shared).resolve()
            (shared / '.git').mkdir()
            fixture = Base()
            self.addCleanup(fixture.doCleanups)
            with patch.object(tempfile, 'tempdir', str(shared)):
                fixture.setUp()
            self.assertEqual(fixture.root.parent, shared)
            self.assertEqual(Path(kapi._project_root(fixture.code)), fixture.code)
            self.assertEqual(Path(kapi._project_root(fixture.app / 'src')), fixture.app)


class ResolverTest(Base):
    def test_root_and_subfolders_resolve_to_the_link(self):
        links = [self.entry(self.app, 'Örnek app')]
        for folder in (self.app, self.app / 'src', self.app / 'src' / 'iç'):
            link, reason = kapi.match(folder, links)
            self.assertEqual((link['project'] if link else None, reason), ('Örnek app', 'linked'), folder)
        self.assertEqual(kapi.match(self.code, links), (None, 'none'))
        self.assertEqual(kapi.match(self.app, []), (None, 'none'))
        # At its new place the folder is not linked.
        moved = self.root / 'tasindi'
        self.app.rename(moved)
        for folder in (moved, moved / 'src'):
            self.assertEqual(kapi.match(folder, links), (None, 'none'))

    def test_a_checkout_of_its_own_inside_the_project_is_not_linked(self):
        # A submodule or a clone inside the project is another project: it inherits nothing.
        vendor = self.copy_git(self.app / 'vendor' / 'lib')
        (vendor / 'src').mkdir()
        worktree = self.app / 'wt'
        worktree.mkdir()
        (worktree / '.git').write_text('gitdir: /elsewhere/.git/worktrees/wt\n', encoding='utf-8')
        links = [self.entry(self.app, 'app')]
        for folder in (vendor, vendor / 'src', worktree):
            self.assertEqual(kapi.match(folder, links), (None, 'nested_git'), folder)
        self.assertEqual(kapi.match(self.app / 'vendor', links)[1], 'linked')

    def test_a_worktree_of_the_linked_repository_is_the_same_project(self):
        self.link(self.app)
        links = kapi.read_links(self.state)
        sibling = self.worktree(self.root / 'ağaçlar' / 'bir')
        for folder in (sibling, self.worktree(self.app / '.claude/worktrees/iki')):
            for current in (folder, folder / 'src'):
                self.assertEqual(kapi.match(current, links), (links[0], 'linked'))
                self.assertEqual(kapi.linked_root([current], self.vault, links), links[0])
            self.assertEqual(kapi.match(folder, [self.entry(self.vault, 'başka')]), (None, 'none'))
            result = kapi.link(self.vault, self.state, folder / 'src', confirm=no_window)
            self.assertEqual((result['status'], result['project']), ('already', self.app.name))
            self.assertIn(result['root'], kapi._lines('bagla', result)[0])
        self.assertEqual(kapi.read_links(self.state), links)
        own = self.entry(sibling, 'kendi')
        self.assertEqual(kapi.match(sibling / 'src', [*links, own]), (own, 'linked'))
        self.assertIsNone(kapi.match(self.copy_git(sibling / 'vendor'), links)[0])

    def test_a_grant_from_before_worktrees_were_in_the_window_does_not_reach_them(self):
        self.link(self.app)
        self.assertIn('git worktree', self.shown[0])
        registry = self.state / kapi.REGISTRY
        data = json.loads(registry.read_text(encoding='utf-8'))
        self.assertIs(data['links'][0].pop('worktrees'), True)
        folders = self.worktree(self.root / 'ağaç'), self.worktree(self.app / '.claude' / 'worktrees' / 'iki')
        for old in ({}, {'worktrees': 'evet'}):
            data['links'][0].update(old)
            registry.write_text(json.dumps(data), encoding='utf-8')
            links = kapi.read_links(self.state)
            for folder in folders:
                self.assertEqual(kapi.match(folder / 'src', links), (None, 'worktree'))
                self.assertIsNone(kapi.linked_root([folder], self.vault, links))
            self.assertEqual(kapi.linked_root([self.app / 'src'], self.vault, links), links[0])
        with self.assertRaisesRegex(kapi.KapiError, 'bu bağdan bir şey almaz'):
            kapi.link(self.vault, self.state, folders[1], confirm=no_window)
        result = kapi.status(self.vault, self.state, folders[0])
        self.assertIn('ayir, sonra bagla', '\n'.join(kapi._lines('durum', result)))
        # `ayir` there names no grant of that folder; in the project it does, and a new window covers both.
        self.assertEqual(kapi.unlink(self.state, folders[0])['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, self.app)['status'], 'unlinked')
        self.link(self.app)
        self.assertEqual(kapi.match(folders[0], kapi.read_links(self.state))[1], 'linked')

    def test_bagla_in_an_external_worktree_of_a_grant_from_before_worktrees_does_not_make_a_second_project(self):
        self.link(self.app)
        tree = self.worktree(self.root / 'ağaç')
        registry = self.state / kapi.REGISTRY
        data = json.loads(registry.read_text(encoding='utf-8'))
        data['links'][0].pop('worktrees')
        registry.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(kapi.match(tree, kapi.read_links(self.state)), (None, 'worktree'))
        shown = []
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, tree, confirm=lambda text: shown.append(text) or 'yes')
        self.assertEqual(caught.exception.code, 'nested')
        self.assertEqual(shown, [])
        self.assertIn('bu bağdan bir şey almaz', str(caught.exception))
        self.assertIn(self.app.name, str(caught.exception))
        self.assertIn(kapi.command_hint(self.vault, 'ayir', os.path.realpath(self.app)), str(caught.exception))
        self.assertEqual([link['project'] for link in kapi.read_links(self.state)], [self.app.name])

    def test_a_worktree_with_relative_pointers_is_the_same_project(self):
        # Git 2.48+ writes these with worktree.useRelativePaths; older versions read them.
        links = [self.entry(self.app, 'app')]
        folder = self.worktree(self.root / 'göreli')
        entry = Path((folder / '.git').read_text(encoding='utf-8')[len('gitdir: '):].strip())
        (folder / '.git').unlink()  # Git hides this file on Windows, and a hidden file cannot be opened for writing
        (folder / '.git').write_text('gitdir: ' + os.path.relpath(entry, folder) + '\n', encoding='utf-8')
        (entry / 'gitdir').write_text(os.path.relpath(folder / '.git', entry) + '\n', encoding='utf-8')
        self.assertEqual(kapi.match(folder, links)[1], 'linked')

    def test_only_a_pair_git_wrote_in_the_linked_repository_counts_as_its_worktree(self):
        links = [self.entry(self.app, 'app')]
        real = self.worktree(self.root / 'gerçek')
        pointer = (real / '.git').read_text(encoding='utf-8')
        entry = Path(pointer[len('gitdir: '):].strip())
        cases = {}
        # Any repository may carry a .git file that names someone else's worktree entry.
        cases['forged'] = self.root / 'sahte'
        cases['forged'].mkdir()
        (cases['forged'] / '.git').write_text(pointer, encoding='utf-8')
        cases['copied'] = self.root / 'kopya'
        shutil.copytree(real, cases['copied'])
        cases['clone'] = self.root / 'klon'
        subprocess.run(['git', 'clone', '-q', str(self.app), str(cases['clone'])],
                       check=True, capture_output=True, env=inherited_env())
        cases['clone worktree'] = self.worktree(self.root / 'klon ağacı', cases['clone'])
        cases['other'] = self.copy_git(self.root / 'başka')
        # A submodule's git folder is under the linked .git too, but it is another repository.
        module = self.app / '.git' / 'modules' / 'lib'
        module.mkdir(parents=True)
        cases['submodule'] = self.app / 'lib'
        cases['submodule'].mkdir()
        (cases['submodule'] / '.git').write_text('gitdir: ../.git/modules/lib\n', encoding='utf-8')
        cases['directory'] = self.root / 'klasör'
        cases['directory'].mkdir()
        (cases['directory'] / '.git').write_text('gitdir: ' + str(self.app / '.git') + '\n', encoding='utf-8')
        for name, folder in cases.items():
            self.assertIsNone(kapi.match(folder, links)[0], name)
            self.assertIsNone(kapi.linked_root([folder], self.vault, links), name)
        for name, text in (('empty', ''), ('two lines', pointer + 'x\n'), ('no prefix', str(entry)),
                           ('long', 'gitdir: ' + 'a' * 9000), ('nul', 'gitdir: \0')):
            (cases['forged'] / '.git').write_text(text, encoding='utf-8')
            self.assertIsNone(kapi.match(cases['forged'], links)[0], name)
        # Removed or pruned in the repository: the leftover folder is no longer its worktree.
        shutil.rmtree(entry)
        self.assertIsNone(kapi.match(real, links)[0])

    def test_a_pointer_to_a_network_path_is_never_looked_up(self):
        links = [self.entry(self.app, 'app')]
        folder = self.root / 'indirilen'
        entry = folder / 'x' / '.git' / 'worktrees' / 'y'
        entry.mkdir(parents=True)
        (entry / 'commondir').write_text('../..\n', encoding='utf-8')
        (entry / 'gitdir').write_text('//sunucu.invalid/pay/.git\n', encoding='utf-8')
        real, seen = kapi._real, []
        with patch.object(kapi, '_real', lambda path: seen.append(os.fspath(path)) or real(path)):
            for target in ('//sunucu.invalid/pay/.git/worktrees/y', r'\\sunucu.invalid\pay\.git\worktrees\y', 'x/.git/worktrees/y'):
                (folder / '.git').write_text('gitdir: ' + target + '\n', encoding='utf-8')
                self.assertEqual(kapi.match(folder, links), (None, 'none'), target)
        self.assertEqual([path for path in seen if 'sunucu' in path], [])

    def test_a_worktree_of_a_replaced_repository_is_stale(self):
        links = [self.entry(self.app, 'app')]
        folder = self.worktree(self.root / 'ağaç')
        self.app.rename(self.code / 'eski')
        shutil.copytree(self.code / 'eski', self.app)
        self.assertEqual(kapi.match(folder, links), (None, 'stale'))
        self.assertIsNone(kapi.linked_root([folder], self.vault, links))

    def test_another_spelling_of_a_linked_folder_is_not_measured_as_a_worktree(self):
        # A home kept in git (dotfiles): the linked folder has no checkout of its own, home has.
        if not (self.code / 'örnek APP').exists():
            self.skipTest('case-sensitive volume')
        git_init(self.home)
        plain = self.home / 'Notlar' / 'proje'
        plain.mkdir(parents=True)
        links = [self.entry(plain, 'proje')]
        for folder in (plain, self.home / 'notlar' / 'proje'):
            self.assertEqual(kapi.linked_root([folder], self.vault, links, home=self.home), links[0], folder)

    def test_a_worktree_as_wide_as_home_serves_nothing(self):
        links = [self.entry(self.app, 'app')]
        self.worktree(self.home)
        self.assertIsNone(kapi.linked_root([self.home / 'src'], self.vault, links, home=self.home))

    def test_a_replaced_folder_is_stale_and_never_falls_back_to_a_linked_parent(self):
        # A restore or a reused path must not inherit the old link, nor the parent's project.
        links = [self.entry(self.code, 'parent'), self.entry(self.app, 'app')]
        self.replace_app()
        (self.app / 'src').mkdir()
        self.assertNotEqual(kapi.fs_id(self.app), links[1]['fs_id'])
        for folder in (self.app, self.app / 'src'):
            self.assertEqual(kapi.match(folder, links), (None, 'stale'), folder)
        # The old checkout keeps its own git: not the parent's project either. A plain folder is.
        self.assertEqual(kapi.match(self.code / 'eski', links), (None, 'nested_git'))
        (self.code / 'düz').mkdir()
        self.assertEqual(kapi.match(self.code / 'düz', links)[0]['project'], 'parent')

    def test_remounted_volume_must_match_uuid_and_inode(self):
        entry = self.entry(self.app, 'app')
        device, inode = entry['fs_id']
        uuid, remounted = 'a' * 32, [device + 1, inode]
        for saved, found, identity, expected in (
                (uuid, uuid, remounted, 'linked'), (None, uuid, remounted, 'stale'),
                (uuid, 'b' * 32, [device, inode], 'stale'), (uuid, None, [device, inode], 'stale'),
                (uuid, uuid, [device, inode + 1], 'stale'), (None, None, None, 'stale')):
            link = dict(entry, volume_uuid=saved) if saved else entry
            with self.subTest(identity=identity, saved=saved, found=found), \
                    patch.object(kapi, 'fs_id', return_value=identity), \
                    patch.object(kapi, '_darwin_volume_uuid', return_value=found):
                self.assertEqual(kapi.match(self.app, [link])[1], expected)
        with patch.object(kapi, 'fs_id', return_value=None), self.assertRaises(kapi.KapiError):
            kapi.link(self.vault, self.state, self.app, confirm=no_window)

    def test_windows_volume_serial_of_another_python_keeps_the_link(self):
        short, full, inode = 0x9E8F1234, 0x5A1C77E09E8F1234, 281474976710700
        for saved, now, same in ((short, full, True), (full, short, True), (short, full + 1, False),
                                 (full, full ^ 1 << 40, False)):
            with self.subTest(saved=saved, now=now), patch.object(kapi, 'os', wraps=os) as windows:
                windows.name = 'nt'
                self.assertIs(kapi._same_identity(self.app, {'fs_id': [saved, inode]}, [now, inode]), same)
                self.assertFalse(kapi._same_identity(self.app, {'fs_id': [saved, inode]}, [now, inode + 1]))

    def test_case_spellings_follow_the_file_system(self):
        links = [self.entry(self.app, 'app')]
        alias = self.code / 'örnek APP'
        if alias.exists():
            # One folder reached through another spelling is the same link.
            self.assertEqual(kapi.match(alias / 'src', links)[1], 'linked')
        else:
            # A sibling that differs only in case is another folder: the parent decides, not the link.
            alias.mkdir()
            parent = [self.entry(self.code, 'parent')] + links
            self.assertEqual(kapi.match(alias, parent)[0]['project'], 'parent')
            self.assertEqual(kapi.match(alias, links), (None, 'none'))

    def test_linked_root_needs_one_answer_for_every_workspace_and_skips_vaults(self):
        other = git_init(self.code / 'other')
        links = [self.entry(self.app, 'app'), self.entry(other, 'other')]
        self.assertEqual(kapi.linked_root([self.app / 'src'], self.vault, links)['project'], 'app')
        self.assertEqual(kapi.linked_root([self.app, self.app / 'src'], self.vault, links)['project'], 'app')
        # A vault inside the project (its own hooks serve it), and a link that names the vault.
        inner = self.app / 'notlar'
        inner.mkdir()
        (inner / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        links.append(self.entry(self.vault, 'kasa'))
        for folders in ([self.app, other], [self.app, self.code], [None], [inner], [self.vault]):
            self.assertIsNone(kapi.linked_root(folders, self.vault, links), folders)

    def test_a_hand_edited_link_to_home_or_above_the_vault_serves_nothing(self):
        for folder in (self.home, self.root):
            links = [self.entry(folder, 'genis')]
            target = folder / 'alt'
            target.mkdir(exist_ok=True)
            with self.subTest(folder=folder):
                self.assertEqual(kapi.match(target, links)[1], 'linked')  # the walk itself finds it
                self.assertIsNone(kapi.linked_root([target], self.vault, links))

    def test_registry_problems_read_as_no_links(self):
        self.state.mkdir()
        path = self.state / kapi.REGISTRY
        for text in ('not json', '[]', '{"schema": 1, "links": {}}',
                     json.dumps({'schema': 1, 'links': [{'root': 'relative', 'project': 'x', 'fs_id': [1, 2]},
                                                        {'root': str(self.app), 'project': 'x', 'fs_id': [1, 0]},
                                                        {'root': str(self.app), 'project': '', 'fs_id': [1, 2]}]}),
                     '{"schema": 2, "links": []}'):
            with self.subTest(text=text[:30]):
                path.write_text(text, encoding='utf-8')
                self.assertEqual(kapi.read_links(self.state), [])
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.unlink(self.state, self.app)
        self.assertEqual(caught.exception.code, 'too_new')
        self.assertEqual(path.read_text(encoding='utf-8'), text)

    def test_concurrent_writers_lose_no_link(self):
        folders = [self.copy_git(self.code / ('p' + str(i))) for i in range(8)]

        def add(folder):
            entry = self.entry(folder, folder.name)
            kapi._change_links(self.state, lambda links: (links + [entry], None))
        with ThreadPoolExecutor(len(folders)) as pool:
            list(pool.map(add, folders))  # raises what a writer raised
        self.assertEqual(sorted(link['project'] for link in kapi.read_links(self.state)), sorted(f.name for f in folders))


class InstalledBase(Base):
    def setUp(self):
        super().setUp()
        result = install_here(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def cli(self, *arguments, code=0, cwd=None, vault=None, env=None, payload=None, process=False):
        run = run_python if process else run_here
        result = as_text(run((vault or self.vault) / 'beyin.py', arguments, cwd or self.app,
                             dict(self.env, **env or {}), payload))
        if code is not None:
            self.assertEqual(result.returncode, code, result.stderr)
        return result

    def task(self, name, title, project):
        path = self.vault / 'tasks' / (name + '.md')
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'---\nkind: task\nid: {name}\ntitle: "{title}"\nstatus: active\ndue_at: 2026-01-01\n'
                        f'project: "{project}"\nowner: user\n---\nGövde\n', encoding='utf-8', newline='\n')


class LinkTest(InstalledBase):
    def test_the_window_shows_folder_and_sharing_and_only_yes_links(self):
        before = snapshot(self.app)
        self.assertEqual(self.link(self.app / 'src', answer='no')['status'], 'declined')
        self.assertEqual(kapi.read_links(self.state), [])
        for expected in (str(self.app), 'Örnek app', 'hiçbir dosya yazılmaz', 'oturum özetleri', 'ayir',
                         'Proje özeti gelmez', 'bütün Beyin'):
            self.assertIn(expected, self.shown[0])
        result = self.link(self.app / 'src')
        self.assertEqual((result['status'], result['root'], result['project']), ('linked', str(self.app), 'Örnek app'))
        self.assertEqual([link['root'] for link in kapi.read_links(self.state)], [str(self.app)])
        self.assertEqual(kapi.link(self.vault, self.state, self.app, confirm=no_window)['status'], 'already')
        self.assertEqual(snapshot(self.app), before)  # nothing in the project, .git included

    def test_folders_that_cannot_be_a_project_are_refused_before_any_window(self):
        other_vault = self.root / 'Başka Kasa'
        (other_vault / 'iç').mkdir(parents=True)
        (other_vault / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        (self.vault / 'notes' / 'alt').mkdir(parents=True, exist_ok=True)
        for folder in (self.vault, self.vault / 'notes' / 'alt', self.root, self.home,
                       Path(self.root.anchor), other_vault / 'iç'):
            with self.subTest(folder=folder):
                self.assert_refused(folder, 'refused')
        self.assertFalse((self.state / kapi.REGISTRY).exists())

    def test_a_checkout_that_holds_the_vault_is_refused_from_any_subfolder(self):  # KR1 #8, KR2 #5
        # The checkout root was refused, then its src was linked instead; home is a checkout with dotfiles.
        for repo in (self.root / 'repo', self.home):
            with self.subTest(repo=repo.name):
                self.vault = repo / 'Beyin'
                self.vault.mkdir(parents=True)
                self.state = self.root / (repo.name + '-state')
                shutil.copytree(self._git_template / '.git', repo / '.git')
                (repo / 'src').mkdir()
                self.assert_refused(repo / 'src', 'refused')
                self.assertFalse((self.state / kapi.REGISTRY).exists())

    def test_a_dotfiles_checkout_in_home_never_widens_the_link(self):
        shutil.copytree(self._git_template / '.git', self.home / '.git')
        job = self.home / 'iş'
        job.mkdir()
        self.assertEqual(self.link(job)['root'], str(job))

    def test_no_window_or_no_state_write_tells_the_person_what_to_type(self):
        text = self.assert_refused(self.app, 'unavailable', confirm=lambda text: 'unavailable')
        for expected in ('Kendi terminalinde', str(self.vault / 'beyin.py'),
                         kapi.command_hint(self.vault, 'bagla', str(self.app))):
            self.assertIn(expected, text)
        with patch.object(kapi, '_state_writable', return_value=False):
            self.assert_refused(self.app, 'unavailable')
            for name in ('Ödeme Servisi', None):  # the line to type keeps the project name that was asked for
                with self.assertRaises(kapi.KapiError) as caught:
                    self.link(self.app, name=name)
                self.assertTrue(str(caught.exception).endswith(
                    kapi.command_hint(self.vault, 'bagla', str(self.app), *(('--ad', name) if name else ()))))
        self.assertEqual(kapi.read_links(self.state), [])

    def test_a_folder_or_link_changed_while_the_window_is_open_is_not_overwritten(self):  # KR2 #8
        def link_twice(text):
            self.link(self.app, name='B')
            return 'yes'
        self.assert_refused(self.app, 'changed', confirm=link_twice)
        self.assertEqual([link['project'] for link in kapi.read_links(self.state)], ['B'])
        kapi.unlink(self.state, self.app)

        def swap(text):
            self.replace_app()
            return 'yes'
        self.assert_refused(self.app, 'changed', confirm=swap)
        self.assertEqual(kapi.read_links(self.state), [])

    def test_two_folders_with_one_name_become_two_projects(self):  # KR1 #12
        twin = self.copy_git(self.root / 'müşteri b' / 'Örnek app')
        self.link(self.app)
        self.assertEqual(self.link(twin)['project'], 'Örnek app 2')
        # Turkish dotted and dotless i fold together, so İZMİR and izmir are one name.
        for name, project in (('Müşteri: işleri!', 'Müşteri işleri'), ('İZMİR', 'İZMİR'), ('izmir', 'izmir 2')):
            folder = self.root / ('a-' + project)
            folder.mkdir()
            self.assertEqual(self.link(folder, name=name)['project'], project)
        self.assertEqual(len({link['id'] for link in kapi.read_links(self.state)}), 5)

    def test_refusing_a_repository_inside_a_linked_folder_does_not_claim_it_is_served(self):
        parent = self.root / 'müşteri'
        repo = self.copy_git(parent / 'site')
        self.link(parent)
        text = self.assert_refused(repo, 'nested')
        self.assertIn('ayrı bir git deposu', text)
        self.assertNotIn('o projeye sayılır', text)
        # A worktree of another linked repository is not called a worktree of the folder around it.
        tree = self.worktree(parent / 'ağaç')
        self.link(self.app)
        registry = self.state / kapi.REGISTRY
        data = json.loads(registry.read_text(encoding='utf-8'))
        for entry in data['links']:
            entry.pop('worktrees', None)  # both grants from before 3.33.0
        registry.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaisesRegex(kapi.KapiError, 'ayrı bir git deposu'):
            kapi.link(self.vault, self.state, tree, confirm=no_window)
        # The same holds under a folder that was replaced, and the printed way out works.
        (repo / '.git').rename(self.root / 'eski-git')
        parent.rename(self.root / 'eski')
        repo.mkdir(parents=True)
        text = self.assert_refused(repo, 'nested')
        self.assertIn('artık başka bir klasör var', text)
        self.assertIn('ayir', text)
        self.assertEqual(kapi.unlink(self.state, parent, self.vault)['status'], 'unlinked')
        self.assertEqual(self.link(repo)['status'], 'linked')

    def test_links_never_nest_so_ayir_ends_what_it_names(self):  # KR1 #2
        # With a linked parent and child, ayir on the child left it served by the parent.
        parent = self.root / 'işler'
        child = parent / 'müşteri'
        (child / 'alt').mkdir(parents=True)
        self.link(parent)
        for folder in (child, child / 'alt'):
            self.assert_refused(folder, 'nested')
        kapi.unlink(self.state, parent)
        self.link(child)
        self.assert_refused(parent, 'nested')
        self.assertEqual(kapi.unlink(self.state, child / 'alt')['status'], 'unlinked')
        self.assertEqual(kapi.match(child, kapi.read_links(self.state)), (None, 'none'))

    def test_a_replaced_path_gets_a_new_link_and_a_new_project_identity(self):  # KR1 #6
        # The next project at the same path must not inherit the previous one's history.
        for unlinked in (True, False):
            with self.subTest(unlinked=unlinked):
                self.assertEqual(self.link(self.app)['status'], 'linked')
                old_id = kapi.read_links(self.state)[0]['id']
                if unlinked:
                    kapi.unlink(self.state, self.app)
                self.app.rename(self.root / f'eski-{unlinked}')
                self.copy_git(self.app)
                self.assertEqual(self.link(self.app)['status'], 'linked')
                self.assertEqual('daha önce başka bir klasöre bağlıydı' in self.shown[-1], not unlinked)
                link, = kapi.read_links(self.state)
                self.assertNotEqual(link['id'], old_id)
                self.assertEqual(link['fs_id'], kapi.fs_id(self.app))
                kapi.unlink(self.state, self.app)

    def test_same_place_does_not_merge_unicode_forms_on_its_own(self):  # KR1 #12
        # Some file systems keep an NFC and an NFD name as two folders; only the disk decides.
        nfc, nfd = (str(self.root / unicodedata.normalize(form, 'çalışma')) for form in ('NFC', 'NFD'))
        self.assertFalse(kapi._same_place(nfc, nfd))  # neither exists
        Path(nfc).mkdir()
        self.assertEqual(kapi._same_place(nfc, nfd), os.path.exists(nfd))
        # KR2 #12. Without the folder, only the exact recorded path removes a grant.
        self.link(Path(nfc))
        shutil.rmtree(nfc)
        self.assertEqual(kapi.unlink(self.state, nfd)['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, nfc)['status'], 'unlinked')

    def test_a_folder_named_in_finder_keeps_its_turkish_letters(self):
        # Finder stores ğ as g and a combining mark; the mark was dropped and the project got another name.
        for typed in ('Ödeme Çizgisi', 'İğne Şube', 'ığüşöç'):
            finder = unicodedata.normalize('NFD', typed)
            folder = self.copy_git(self.root / 'finder' / finder)
            with self.subTest(typed=typed):
                self.assertEqual(ascii(self.link(folder)['project']), ascii(typed))
                self.assertIn('proje adı: ' + typed + '\n', self.shown[-1])
                self.assertEqual(kapi._name(finder), typed)  # --ad pasted in this form too
                self.assertEqual(bridge.origin({'cwd': str(folder)}, 'claude', self.vault)['project'], typed)

    def test_confirmed_link_keeps_volume_uuid_in_registry_after_device_number_changes(self):
        uuid = 'a' * 32
        with patch.object(kapi, '_darwin_volume_uuid', return_value=uuid):
            self.link(self.app)
            entry, = kapi.read_links(self.state)
            self.assertEqual(entry['volume_uuid'], uuid)
            device, inode = entry['fs_id']
            with patch.object(kapi, 'fs_id', return_value=[device + 1, inode]):
                self.assertEqual(kapi.match(self.app, [entry]), (entry, 'linked'))
                self.assertEqual(kapi.link(self.vault, self.state, self.app, confirm=no_window)['status'], 'already')

    @unittest.skipIf(os.name == 'nt', 'Windows compares the volume serial')
    def test_a_linux_link_outlives_the_device_number_but_not_the_disk(self):
        with patch.object(kapi, '_linux_fsid', return_value=77), patch.object(kapi, '_darwin_volume_uuid', return_value=None):
            self.link(self.app)
        entry, = kapi.read_links(self.state)
        self.assertEqual(entry['volume_fsid'], 77)
        device, inode = entry['fs_id']
        for fsid, node, expected in ((77, inode, 'linked'), (78, inode, 'stale'), (77, inode + 1, 'stale')):
            with self.subTest(fsid=fsid, inode=node), patch.object(kapi, 'fs_id', return_value=[device ^ 1, node]), \
                    patch.object(kapi, '_linux_fsid', return_value=fsid):
                self.assertEqual(kapi.match(self.app, [entry])[1], expected)

    def test_unlink_from_a_subfolder_or_by_the_path_of_a_folder_that_is_gone(self):
        self.assertEqual(kapi.unlink(self.state, self.app, self.vault)['status'], 'not_linked')
        self.assertFalse((self.state / kapi.REGISTRY).exists())
        self.link(self.app)
        self.assertEqual(kapi.unlink(self.state, self.code)['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, self.app / 'src')['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])
        self.link(self.app)
        shutil.rmtree(self.app)
        self.assertEqual(kapi.unlink(self.state, self.app)['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_cli_bagla_refusal_and_json_stay_ascii(self):
        # A refused folder stops before the window.
        output = io.StringIO()
        with patch.object(kapi, 'ask_window', side_effect=AssertionError('no window')), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            code = kapi.main(['bagla', str(self.vault), '--json'], self.vault, self.state)
        self.assertEqual((code, json.loads(output.getvalue())['error']), (1, 'refused'))
        self.assertTrue(output.getvalue().isascii())


class BridgeKapiTest(InstalledBase):
    def setUp(self):
        super().setUp()
        for folder in ('.claude', '.codex', '.gemini'):
            (self.home / folder).mkdir()
        (self.app / 'README.md').write_text('# app\n', encoding='utf-8', newline='\n')
        self.git(self.app, 'add', '-A')
        self.git(self.app, 'commit', '-qm', 'ilk')
        self.other = self.root / 'kod' / 'bağsız'
        self.other.mkdir()

    def kur(self, *clients, options=(), **how):
        chosen = [part for client in clients for part in ('--istemci', client)]
        return self.cli('kapi', 'kur', *chosen, *options, **how)

    def kur_json(self, *clients, **how):
        return json.loads(self.kur(*clients, options=['--json'], **how).stdout)

    def bridge_install(self, harness, root, vault=None):
        self.cli('bridge', '--harness', harness, '--project-root', str(root), '--install', vault=vault)

    def hook_command(self, event='SessionStart', harness='claude'):
        settings = json.loads(bridge.global_hook_path(harness).read_text(encoding='utf-8'))
        return [h['command'] for g in settings['hooks'][event] for h in g['hooks']
                if 'beyin_v3_bridge.py' in bridge._decoded_command(h['command'])][0]

    def antigravity_command(self, event):
        config = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))
        return config['beyin-v3-bridge'][event][0]['command']

    def run_hook(self, command, payload, cwd, process=False):
        if process:  # as the client stores it, through a shell (PowerShell's encoded form on Windows)
            result = subprocess.run(command, shell=True, input=json.dumps(payload), env=self.env, capture_output=True,
                                    text=True, encoding='utf-8', cwd=cwd, timeout=HANG_GUARD)
        else:
            arguments = bridge.hook_arguments(command)
            script = next(i for i, value in enumerate(arguments) if value.endswith('beyin_v3_bridge.py'))
            result = as_text(run_here(arguments[script], arguments[script + 1:], cwd, self.env, payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def run_script(self, name, *arguments, payload=None, process=False):
        run = run_python if process else run_here
        result = as_text(run(self.vault / '.claude/scripts' / name, [
            '--vault', self.vault, '--state', self.state, *arguments], self.app, self.env, payload))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def drain(self, **options):
        self.run_script('beyin_v3_hook.py', '--harness', 'claude', '--drain-queue', **options)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def note(self, source, text, **options):
        self.cli('note-create', '--json', payload={'source': source, 'text': text}, **options)

    def start_text(self, folder, session):
        payload = dict(hook_event_name='SessionStart', session_id=session, event_id=session, cwd=str(folder),
                       source='startup')
        result = self.run_hook(self.hook_command(), payload, folder)
        return result['hookSpecificOutput']['additionalContext'] if result else ''

    def test_a_session_is_told_where_the_rules_of_its_project_are(self):
        # A rule saved for a project outside the vault reached no session of that project (#1516).
        self.kur('claude')
        self.link(self.app, name='Mavi Çizgi')
        rules = self.vault / '🏰 300-Projects/Mavi Çizgi/Kurallar.md'
        rules.parent.mkdir(parents=True)
        for header, told in (('', True), ('---\nvisibility: private\n---\n', False)):
            with self.subTest(header=header):
                rules.write_text(header + '- Fener mor olacak.\n', encoding='utf-8', newline='\n')
                self.cli('sync')
                text = self.start_text(self.app, 'kural' + str(told))
                self.assertIn('Beyin bridge active', text)
                self.assertEqual("note-read '🏰 300-Projects/Mavi Çizgi/Kurallar.md'" in text, told, text)
                self.assertNotIn('Fener mor', text)
        self.assertIn('Kurallar.md', self.shown[0])

    def test_bridge_rule_check_during_a_pending_commit(self):
        self.kur('claude', 'codex')
        self.link(self.app, name='Mavi Çizgi')
        rules = self.vault / '🏰 300-Projects/Mavi Çizgi/Kurallar.md'
        rules.parent.mkdir(parents=True)
        marker = self.state / 'bridge-busy.json'
        db = self.state / 'memory.sqlite3'
        connect = sqlite3.connect
        reader = self.enterContext(contextlib.closing(connect(db)))
        writer = self.enterContext(contextlib.closing(connect(db, timeout=0)))
        self.assertEqual(writer.execute('PRAGMA journal_mode=delete').fetchone(), ('delete',))

        def release():
            reader.rollback()
            writer.commit()

        def start(harness, session, lock):
            if lock:
                reader.execute('BEGIN')
                reader.execute('SELECT * FROM metadata LIMIT 1').fetchone()
                writer.execute("INSERT OR REPLACE INTO metadata VALUES ('probe', ?)", (session,))
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    writer.commit()
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertTrue(writer.in_transaction)

            def open_db(path, *args, **kwargs):
                # Release at the first read during startup, or keep the real lock but skip the sleeps.
                if str(path).endswith('memory.sqlite3?mode=ro'):
                    if lock == 'brief' and writer.in_transaction:
                        release()
                    kwargs['timeout'] = 0
                return connect(path, *args, **kwargs)

            payload = dict(hook_event_name='SessionStart', session_id=session, event_id=session,
                           cwd=str(self.app), source='startup')
            try:
                with patch.object(sqlite3, 'connect', open_db):
                    answer = self.run_hook(self.hook_command(harness=harness), payload, self.app)
            finally:
                release()
            return answer['hookSpecificOutput']['additionalContext']

        public = '- Fener mor olacak.\n'
        private = '---\nvisibility: private\n---\n' + public
        for case in ('missing', 'private', 'visible', 'newly-private'):
            if case != 'missing':
                rules.write_text(public if case == 'visible' else private, encoding='utf-8', newline='\n')
            if case != 'newly-private':  # the index still holds the visible version
                self.cli('sync')
            for harness in ('claude', 'codex'):
                for lock in ('held', 'brief', None):
                    with self.subTest(case=case, harness=harness, lock=lock):
                        marker.unlink(missing_ok=True)
                        text = start(harness, f'{case}-{harness}-{lock}', lock)
                        self.assertIn('Beyin bridge active', text)
                        self.assertEqual(text.count('Kurallar.md'), int(case == 'visible' and lock != 'held'))
                        self.assertNotIn('Fener mor', text)
                        self.assertNotIn('SQLITE', text)
                        self.assertEqual(marker.exists(), lock == 'held')
                        if marker.exists():
                            event = json.loads(marker.read_text(encoding='utf-8'))
                            self.assertEqual(set(event), {'at', 'error'})
                            self.assertIsInstance(event['at'], float)
                            self.assertEqual(event['error'], 'SQLITE_BUSY')
        marker.mkdir()  # the diagnostic cannot be written
        self.assertIn('Beyin bridge active', start('codex', 'no-marker', 'held'))
        self.assertTrue(marker.is_dir())
        self.assertEqual(writer.execute('PRAGMA integrity_check').fetchall(), [('ok',)])

    def receipt_in(self, folder, session_text, summary):
        session = session_text.split('Receipt session=')[1][:24]
        source = 'knowledge/concepts/' + summary[:6] + '.md'
        self.note(source, '# Not\n' + summary + '\n', cwd=folder)
        self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', summary[:6],
                 '--summary', summary, '--ref', source, '--json', cwd=folder)
        self.drain()

    def git_status(self, folder):
        return subprocess.check_output(['git', '-C', str(folder), 'status', '--porcelain', '--ignored'],
                                       env=inherited_env())

    def test_kur_installs_registry_only_hooks_and_a_skill_whose_description_names_no_path(self):
        self.kur('claude', 'codex', process=True)
        for harness in ('claude', 'codex'):
            for event in ('SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'):
                arguments = bridge.hook_arguments(self.hook_command(event, harness))
                flags = {value for value in arguments if value.startswith('--')}
                self.assertLessEqual(flags, PRE_KAPI_FLAGS, (harness, event))
                self.assertNotIn('--project-root', arguments)
            text = kapi.skill_path(harness).read_text(encoding='utf-8')
            description = text.split('---')[1]
            self.assertNotIn(str(self.vault), description)
            self.assertNotIn(str(self.home), description)
            self.assertIn('hafızamı burada kullan', description)
            self.assertIn('bu projenin son oturum özetini', description)
            # The last four: a session in no linked folder asks before it writes to the vault (#1529).
            for words in (str(self.vault / 'beyin.py'), kapi.SKILL_MARKER, 'zaten açık olan oturumlar da',
                          'kapi baglam', 'yazma izni vermez', 'Klasör bağlı değilse ya da sohbetin klasörü yoksa',
                          'yazmadan önce kullanıcıya sor', 'metni sohbette ver'):
                self.assertIn(words, text)
            self.assertNotIn(' durum --hepsi', text)
        self.assertFalse(kapi.skill_path('antigravity').exists())
        again = self.kur_json('claude', 'codex')
        self.assertEqual([(row['hooks'], row['skill']) for row in again['clients']], [('kept', 'kept')] * 2)

    def test_a_linked_folder_gets_its_project_and_the_project_stays_untouched(self):
        self.kur('claude')
        start = self.hook_command('SessionStart')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1',
                       cwd=str(self.app / 'src'), source='startup')
        self.assertEqual(self.run_hook(start, payload, self.app), {})  # not linked yet
        self.assertEqual(self.queued(), [])
        self.link(self.app / 'src')
        before = snapshot(self.app)
        text = self.run_hook(start, payload, self.app / 'src', process=True)['hookSpecificOutput']['additionalContext']
        for words in ('Linked folder', '"Örnek app"', 'ayir', str(self.vault / 'beyin.py'), "--project 'Örnek app'"):
            self.assertIn(words, text)
        self.assertLessEqual(len(text), 1500)
        edit = dict(payload, hook_event_name='PostToolUse', event_id='e-2', tool_name='Edit',
                    tool_input={'file_path': str(self.app / 'README.md')}, cwd=str(self.app))
        self.assertEqual(self.run_hook(self.hook_command('PostToolUse'), edit, self.app, process=True), {})
        stop = dict(payload, hook_event_name='Stop', event_id='e-3', cwd=str(self.app),
                    stop_hook_active=False)
        self.run_hook(self.hook_command('Stop'), stop, self.app, process=True)
        self.assertEqual(snapshot(self.app), before)
        self.assertEqual(self.git_status(self.app), b'')
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), ['SessionStart', 'Stop'])
        wanted = kapi.read_links(self.state)[0]['id']
        self.assertRegex(wanted, r'^prj_[0-9a-f]{24}$')
        self.assertEqual({(e['project'], e['project_id']) for e in events}, {('Örnek app', wanted)})
        # The checkpoint session is the project's, whether the event came from the root or src.
        self.assertEqual(len({e['session'] for e in events}), 1)
        self.assertNotIn(str(self.app), json.dumps(events, ensure_ascii=False))
        # A folder that is not linked, and a session that asked for no memory, get nothing.
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-2', cwd=str(self.other)), self.other), {})
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-3', no_memory=True), self.app), {})
        forged = dict(payload, session_id='s-4', cwd=str(self.other), beyin_kapi={'root': str(self.app), 'project': 'x'})
        self.assertEqual(self.run_hook(start, forged, self.other), {})
        self.assertEqual(len(self.queued()), 2)
        # ayir, run where the person is, ends it for new sessions.
        result = self.cli('ayir', cwd=self.app / 'src')
        self.assertIn('Kapı bağı kaldırıldı', result.stdout)
        self.assertIn('Denetlenen genel köprüler', result.stdout)
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-5'), self.app), {})

    def test_linked_note_and_recall_examples_work_with_the_granted_project_name(self):
        self.kur('claude')
        bridge.save_project_context(self.state, True)
        project = 'Müşteri Şifre Arşiv'
        self.link(self.app, name=project)
        first = self.start_text(self.app / 'src', 'first')
        example, _ = json.JSONDecoder().raw_decode(first.split('note-create with stdin JSON ', 1)[1])
        example.update(source='knowledge/concepts/liman.md', text='Liman turuncu olacak.')
        self.cli('note-create', '--json', payload=example)
        self.receipt_in(self.app, first, 'Önceki karar')
        text = self.start_text(self.app, 'second')
        self.assertLess(text.index('For recall'), text.index('Önceki karar'))  # instructions, then vault data
        line = text.split('For recall within this project: ', 1)[1].split('\n', 1)[0].removesuffix('.')
        # The note says "liman" and "turuncu"; the question says neither, only the second query does (#1353).
        arguments = shlex.split(line)
        self.assertEqual(arguments[:3], ['context', 'topic', '--also'])
        arguments[1], arguments[3] = 'iskele boyası', 'turuncu liman'
        self.assertEqual(arguments[-3:], ['--project', project, '--json'])
        found = json.loads(self.cli(*arguments).stdout)
        self.assertEqual([row['source'] for row in found['records']], ['knowledge/concepts/liman.md'])

    def test_linked_note_hint_fits_a_tight_budget_and_respects_the_receipt_gate(self):
        self.kur('claude')
        bridge.save_project_context(self.state, True)
        self.link(self.app)
        self.receipt_in(self.app, self.start_text(self.app, 'first'), 'Önceki karar')
        whole = self.start_text(self.app, 'second')
        full, count = re.subn(r'\nFor recall within this project: .* --json\.', '', whole)
        self.assertEqual(count, 1)
        self.assertIn('"metadata"', full)

        def at(limit):
            payload = dict(hook_event_name='SessionStart', session_id='third', cwd=str(self.app))
            answer = self.run_script('beyin_v3_bridge.py', '--harness', 'claude', '--context-chars', str(limit),
                                     payload=payload)
            text = json.loads(answer)['hookSpecificOutput']['additionalContext']
            self.assertLessEqual(len(text), limit)
            return text
        self.assertIn(' --also ', at(len(whole)))
        shorter = at(len(whole) - 1)  # the second query goes first, the line and the rest stay
        self.assertNotIn(' --also ', shorter)
        self.assertRegex(shorter, r'\nFor recall within this project: context "topic" --project .* --json\.\n')
        self.assertIn('Önceki karar', shorter)
        self.assertIn('"metadata"', at(len(full)))
        text = at(len(full) - 1)
        self.assertIn('metadata.project', text)
        self.assertIn('Önceki karar', text)
        # Without room for the summary too, the instructions still arrive.
        text = at(len(text) - 1)
        self.assertIn('metadata.project', text)
        self.assertNotIn('Önceki karar', text)
        (self.vault / '.beyin-parts.json').write_text('{"parts":{"jobs/receipt-gate":"off"}}', encoding='utf-8')
        disabled = self.start_text(self.app, 'fourth')
        self.assertIn('Linked folder', disabled)
        self.assertNotIn('note-create', disabled)
        self.assertNotIn('metadata', disabled)

    def test_a_linked_session_that_writes_through_the_cli_is_still_that_session(self):
        # From another subfolder of the project, and from the vault root: the agent runs `cd <vault>` first (#1738).
        self.kur('claude', 'antigravity')
        self.link(self.app)
        grant = kapi.read_links(self.state)[0]['id']
        for client in ('claude', 'antigravity'):
            for place, folder in (('proje', self.app / 'src'), ('kok', self.vault)):
                with self.subTest(client=client, place=place):
                    raw, source = client + '-' + place, 'notes/' + place + '-' + client + '-kaydi.md'
                    session = hashlib.sha256(json.dumps([grant, raw]).encode()).hexdigest()[:24]
                    if client == 'claude':
                        environment, name = {'CLAUDE_CODE_SESSION_ID': raw}, 'hook_event_name'
                        command = self.hook_command
                        payload = dict(session_id=raw, cwd=str(self.app))
                    else:
                        environment, name = {'ANTIGRAVITY_CONVERSATION_ID': raw}, 'hookEventName'
                        command = self.antigravity_command
                        payload = dict(conversationId=raw, fullyIdle=True, workspacePaths=[str(self.app)],
                                       lastUserInput='başla')
                    if place == 'kok':
                        start = dict(payload, **{name: 'SessionStart'})
                        self.assertIn(session, json.dumps(self.run_hook(command('SessionStart'), start, self.app)))
                    self.note(source, 'project work', cwd=folder, env=environment)
                    reminder = json.dumps(self.run_hook(command('Stop'), dict(payload, **{name: 'Stop'}), self.app))
                    self.assertIn('receipt', reminder)
                    self.assertIn(session, reminder)
                    if place == 'kok':
                        receipt = self.cli('receipt', '--harness', client, '--session', session, '--event-id', raw,
                                           '--summary', 'kökten', '--ref', source, '--json',
                                           cwd=folder, env=environment)
                        self.assertEqual(json.loads(receipt.stdout)['evidence']['status'], 'verified')
                        continue
                    observed = [e for e in self.queued() if e.get('observed') == 'cli' and e['harness'] == client]
                    self.assertEqual([(e['session'], e['project_id']) for e in observed], [(session, grant)])
                    if client == 'claude':
                        report = json.loads(self.cli('session-writes', '--session', raw, '--json').stdout)
                        self.assertEqual([entry['session'] for entry in report['writes']], [session])

    def test_the_next_session_gets_this_projects_receipt_and_no_other_projects_count(self):  # KR2 #2
        self.kur('claude')
        bridge.save_project_context(self.state, True)
        self.task('baska', 'Başka müşteri işi', 'Başka')
        self.task('gorev', 'AYNI_ADLI_GOREV', 'Örnek app')
        self.link(self.app)
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1', cwd=str(self.app / 'src'),
                       source='startup')
        text = self.run_hook(self.hook_command(), payload, self.app)['hookSpecificOutput']['additionalContext']
        session = text.split('Receipt session=')[1][:24]
        self.note('knowledge/concepts/app-karar.md', '# App kararı\nSQLite seçildi.\n', cwd=self.app / 'src',
                  process=True)
        self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', 'r-1',
                 '--summary', 'SQLite seçildi, şema yazıldı', '--ref', 'knowledge/concepts/app-karar.md', '--json',
                 cwd=self.app / 'src', process=True)
        stop = dict(payload, hook_event_name='Stop', event_id='e-2', cwd=str(self.app))
        self.run_hook(self.hook_command('Stop'), stop, self.app)
        self.drain(process=True)
        text = self.start_text(self.app, 's-2')
        self.assertIn('Son kayit: SQLite seçildi, şema yazıldı', text)
        self.assertNotIn('Başka müşteri', text)
        self.assertNotIn('disinda', text)  # another project's due count stays out of a linked folder
        # The block is the grant's own receipt, without a task of the same project name, and is sent whole.
        block = kapi.project_block(self.vault, self.state, kapi.read_links(self.state)[0])
        self.assertIn('SQLite seçildi', block)
        self.assertTrue(text.endswith('\n\n' + block), text[-300:])
        self.assertNotIn('AYNI_ADLI_GOREV', text)
        self.assertEqual(self.git_status(self.app), b'')

    def test_the_window_previews_the_project_block_when_project_context_is_on(self):  # KR2 #1, #2
        bridge.save_project_context(self.state, True)
        self.task('fatura', 'Fatura gönder', 'Örnek app')
        self.task('baska', 'Başka müşteri işi', 'Başka')
        self.cli('sync', '--json')
        self.link(self.app, answer='no')
        self.assertIn('yalnız bu bağın kendi özeti', self.shown[0])
        for absent in ('Fatura gönder', 'Başka müşteri', 'disinda'):
            self.assertNotIn(absent, self.shown[0])

    def test_durum_lists_links_this_folder_and_clients(self):  # KR2 #7
        self.kur('claude')
        self.link(self.app)
        # The project-facing durum names only this folder; the inventory is --hepsi.
        other = git_init(self.root / 'gizli müşteri')
        self.link(other)
        text = self.cli('durum', cwd=self.app / 'src').stdout
        self.assertNotIn(str(other), text)
        # Pi: the cut surfaces are named.
        for words in ('2 bağlı klasör', 'Bu klasör: bağlı', 'Pi', 'Köprü kurulu istemciler: Claude Code'):
            self.assertIn(words, text)
        everything = self.cli('durum', '--hepsi').stdout
        self.assertIn('Örnek app: ' + str(self.app) + ' (yerinde)', everything)
        self.assertIn(str(other), everything)
        for folder, state in ((self.other, 'none'), (self.app, 'linked'), (self.vault, 'vault')):
            answer = self.cli('durum', '--json', cwd=folder).stdout
            self.assertTrue(answer.isascii())
            data = json.loads(answer)
            self.assertEqual((data['here']['state'], data['clients']['claude'], data['delivery']),
                             (state, 'mine', 'unknown'))

    def test_piped_answers_are_utf8_under_a_legacy_windows_code_page(self):
        # A Windows pipe can still use cp1252 even for a Turkish user's files.
        self.kur('claude')
        bridge.save_project_context(self.state, True)
        self.link(self.app)
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Çiğdem siparişi ığdır şubesine geçti')
        for arguments, words in ((['kapi', 'baglam'], 'Çiğdem siparişi ığdır şubesine geçti'),
                                 (['kapi', 'baglam', str(self.other)], ''), (['durum'], 'Kapı'),
                                 (['durum', '--json'], ''), (['ayir', str(self.other)], ''),
                                 (['bagla', '--help'], ''), (['web', 'durum'], ''),
                                 (['bagla', str(self.root / 'ışık yok')], 'ışık yok')):
            expected = run_here(self.vault / 'beyin.py', arguments, self.app, self.env)
            self.assertIn(words, (expected.stdout + expected.stderr).decode('utf-8'))
            for code_page in ('cp1254', 'cp1252'):
                with self.subTest(arguments=arguments, code_page=code_page):
                    done = run_python(self.vault / 'beyin.py', arguments, self.app,
                                      dict(self.env, PYTHONIOENCODING=code_page))
                    self.assertEqual((done.returncode, done.stdout, done.stderr),
                                     (expected.returncode, expected.stdout, expected.stderr))

    def test_codex_uses_the_grant_until_unlinked(self):
        self.kur('codex')
        (self.vault / 'projects' / self.app.name).mkdir(parents=True, exist_ok=True)
        self.link(self.app, name='Fixture project')
        command = self.hook_command(harness='codex')
        payload = dict(hook_event_name='SessionStart', session_id='first', cwd=str(self.app))
        text = self.run_hook(command, payload, self.home, process=True)['hookSpecificOutput']['additionalContext']
        self.assertIn('Fixture project', text)
        self.assertNotIn('--project PROJECT', text)
        self.assertEqual(self.queued()[0]['project_id'], kapi.read_links(self.state)[0]['id'])
        self.cli('ayir', cwd=self.app / 'src')
        self.assertEqual(self.run_hook(command, dict(payload, session_id='next'), self.home), {})

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_opencode_plugin_serves_a_linked_project(self):
        from v3_bridge_test import OPENCODE_DRIVER
        self.kur('opencode')
        self.link(self.app)
        run = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_DRIVER,
                              str(bridge.global_opencode_plugin_path()), str(self.app), str(self.other)],
                             capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.home, timeout=HANG_GUARD)
        self.assertEqual(run.returncode, 0, run.stderr)
        output = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertIn('Linked folder', output['allowed'][0]['text'])
        self.assertEqual(output['blocked'], [])
        self.assertEqual({e['project_id'] for e in self.queued()}, {kapi.read_links(self.state)[0]['id']})

    def test_kaldir_removes_exactly_what_kur_wrote(self):  # KR1 #9
        settings = bridge.global_hook_path('claude')
        own = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo baska'}]}]}, 'theme': 'dark'}
        settings.write_text(json.dumps(own), encoding='utf-8')
        foreign = kapi.skill_path('codex')
        foreign.parent.mkdir(parents=True)
        foreign.write_text('kullanıcının kendi skill dosyası\n', encoding='utf-8')
        result = self.kur_json('claude', 'codex', code=None)
        self.assertEqual([row.get('skill') for row in result['clients']], ['written', 'foreign'])
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        self.link(self.app)
        # Asking for help, mistyping an option or naming one client removes nothing.
        for options, code in ((['--help'], 0), (['--bilinmeyen'], 2), (['--istemci', 'claude'], 2)):
            self.cli('kapi', 'kaldir', *options, code=code)
            self.assertEqual(len(kapi.read_links(self.state)), 1)
            self.assertTrue(kapi.skill_path('claude').exists())
            self.assertTrue(bridge_commands(bridge.global_hook_path('codex')))
        self.cli('kapi', 'kaldir', process=True)
        self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), own)
        self.assertEqual(bridge_commands(bridge.global_hook_path('codex')), [])
        self.assertFalse(kapi.skill_path('claude').exists())
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        self.assertFalse((self.state / kapi.REGISTRY).exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_an_edited_skill_and_a_bridge_with_its_own_roots_stay(self):
        roots = self.root / 'Projelerim'
        roots.mkdir()
        self.bridge_install('claude', roots)
        result = self.kur_json('claude', code=None)
        self.assertEqual(result['clients'][0]['hooks'], 'kept')
        # The bridge installed with roots now also serves a folder linked outside them.
        self.link(self.app)
        self.assertIn('Linked folder', self.start_text(self.app, 's-1'))
        skill = kapi.skill_path('claude')
        skill.write_text(skill.read_text(encoding='utf-8') + '\nbenim notum\n', encoding='utf-8')
        result = self.cli('kapi', 'kaldir', '--json')
        self.assertEqual(json.loads(result.stdout)['status'], 'uninstalled')
        self.assertIn('--project-root', bridge._decoded_command(self.hook_command()))
        self.assertIn('benim notum', skill.read_text(encoding='utf-8'))

    def test_another_vaults_bridge_is_left_alone(self):
        second = self.root / 'İkinci Kasa'
        second.mkdir()
        self.assertEqual(install_here(second, self.root / 'state-2', self.env, repeated=False).returncode, 0)
        roots = self.root / 'Projelerim'
        roots.mkdir()
        self.bridge_install('codex', roots, vault=second)
        before = bridge.global_hook_path('codex').read_bytes()
        result = self.kur_json('codex', code=None)
        self.assertEqual(result['clients'], [{'harness': 'codex', 'hooks': 'other'}])
        self.assertEqual(bridge.global_hook_path('codex').read_bytes(), before)
        self.assertFalse(kapi.skill_path('codex').exists())

    def test_reusing_a_bridge_pins_its_profile_without_owning_its_hooks(self):
        self.bridge_install('claude', self.other)
        settings = bridge.global_hook_path('claude')
        before = settings.read_bytes()
        self.kur('claude')
        self.link(self.app)
        self.assertEqual(len(kapi.read_links(self.state, self.vault, 'claude')), 1)
        skill = kapi.skill_path('claude')
        alternate = self.root / 'second-profile'
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(alternate)):
            result = kapi.install(self.vault, self.state, ['claude'])
            self.assertEqual(result['clients'][0]['hooks'], 'other_profile')
            self.assertFalse(alternate.exists())
            self.assertEqual(kapi.read_links(self.state, self.vault, 'claude'), [])
            kapi.uninstall(self.state, self.vault)
        self.assertTrue(skill.is_file())
        self.cli('kapi', 'kaldir')
        self.assertFalse(skill.exists())
        self.assertEqual(settings.read_bytes(), before)
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_busy_skill_can_be_removed_on_the_next_uninstall(self):
        self.kur('codex')
        skill = kapi.skill_path('codex')
        unlink = os.unlink

        def busy(path, *args, **kwargs):
            if Path(path) == skill:
                raise PermissionError('busy')
            return unlink(path, *args, **kwargs)

        with patch.object(os, 'unlink', busy):
            first = kapi.uninstall(self.state, self.vault)
        self.assertEqual(first['status'], 'partial')
        self.assertIn({'skill': str(skill), 'reason': 'unreadable'}, first['kept'])
        self.assertTrue(skill.exists())
        self.cli('kapi', 'kaldir')
        self.assertFalse(skill.exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_skill_refresh_can_retry_after_a_write_error(self):
        self.kur('claude')
        path = kapi.skill_path('claude')
        saved = path.read_bytes()
        write = kapi._write_bytes

        def busy(target, data):
            if Path(target) == path:
                raise PermissionError('busy')
            return write(target, data)

        with patch.object(kapi, 'skill_text', return_value='Updated fixture skill'):
            with patch.object(kapi, '_write_bytes', busy):
                result = kapi.install(self.vault, self.state, ['claude'])
                self.assertEqual(result['clients'][0]['skill'], 'error')
            self.assertEqual(path.read_bytes(), saved)
            result = kapi.install(self.vault, self.state, ['claude'])
        self.assertEqual(result['clients'][0]['skill'], 'written')
        self.assertEqual(path.read_text(encoding='utf-8'), 'Updated fixture skill')

    def test_uninstall_checks_both_records_before_removing_client_files(self):
        self.kur('claude')
        self.link(self.app)
        for name in (kapi.RECORD, kapi.REGISTRY):
            with self.subTest(name=name):
                file = self.state / name
                saved = file.read_bytes()
                newer = dict(json.loads(saved), schema=kapi.SCHEMA + 1)
                file.write_text(json.dumps(newer), encoding='utf-8')
                result = self.cli('kapi', 'kaldir', '--json', code=1)
                self.assertEqual(json.loads(result.stdout)['error'], 'too_new')
                self.assertEqual(json.loads(file.read_bytes()), newer)
                self.assertTrue(kapi.skill_path('claude').exists())
                self.assertTrue(bridge_commands(bridge.global_hook_path('claude')))
                file.write_bytes(saved)

    def test_antigravity_serves_a_linked_folder_only_when_every_workspace_agrees(self):  # KR1 #7
        self.kur('antigravity')
        self.assertFalse(bridge.global_gemini_md_path().exists())  # no pointer, no vault path in it
        self.link(self.app)
        start = self.antigravity_command('SessionStart')
        self.assertNotIn('--project-root', bridge.hook_arguments(start))
        base = dict(conversationId='agy-1', workspacePaths=[str(self.app / 'src')], lastUserInput='ilk',
                    hookEventName='SessionStart')
        opened = self.run_hook(start, base, self.home, process=True)
        self.assertIn('Linked folder', opened['injectSteps'][0]['ephemeralMessage'])
        mixed = dict(base, conversationId='agy-2', workspacePaths=[str(self.app), str(self.other)])
        self.assertEqual(self.run_hook(start, mixed, self.home), {})
        # A legacy root must cover every workspace too, not only the first one.
        roots = self.root / 'Projelerim'
        (roots / 'a').mkdir(parents=True)
        self.bridge_install('antigravity', roots)
        start = self.antigravity_command('SessionStart')
        legacy = dict(base, conversationId='agy-3', workspacePaths=[str(roots / 'a'), str(self.other)])
        self.assertEqual(self.run_hook(start, legacy, self.home), {})
        alone = dict(base, conversationId='agy-4', workspacePaths=[str(roots / 'a')])
        self.assertIn('injectSteps', self.run_hook(start, alone, self.home))

    def test_explicit_context_follows_two_independent_repositories(self):
        git_init(self.other)
        dirty = self.other / 'not-yayımlanmadı.md'
        dirty.write_bytes(b'uncommitted work')
        before_dirty = self.git_status(self.other)
        self.assertTrue(before_dirty)
        self.kur('claude')
        bridge.save_project_context(self.state, True)

        def context(*args, cwd):
            return json.loads(self.cli('kapi', 'baglam', *args, '--json', cwd=cwd, code=None).stdout)

        for folder, summary in ((self.app, 'MAGAZA kararı'), (self.other, 'ODEME kararı')):
            self.link(folder)
            self.assertEqual(context(cwd=folder)['status'], 'empty')
            self.receipt_in(folder, self.start_text(folder, summary[:5]), summary)

        # Refresh an existing installation with two populated grants.
        before = (self.state / kapi.REGISTRY).read_bytes()
        self.kur('claude')
        self.assertEqual((self.state / kapi.REGISTRY).read_bytes(), before)

        self.assertIn('MAGAZA', context(cwd=self.app / 'src')['context'])
        selected = context(str(self.other), cwd=self.vault)
        self.assertIn('ODEME', selected['context'])
        self.assertNotIn('MAGAZA', selected['context'])
        worktree = self.root / 'ikinci çalışma'
        subprocess.run(['git', '-C', str(self.app), 'worktree', 'add', '--detach', str(worktree)],
                       check=True, capture_output=True, env=inherited_env())
        self.assertIn('MAGAZA', context(cwd=worktree)['context'])
        # A session in the worktree leaves its own receipt; the project's next session anywhere sees it.
        first, second = (re.search(r'Receipt session=([0-9a-f]{24})', self.start_text(folder, session))[1]
                         for folder, session in ((self.app, 'ana'), (worktree, 'agac')))
        self.assertNotEqual(first, second)
        self.receipt_in(worktree, self.start_text(worktree, 'agac'), 'AGAC kararı')
        self.assertIn('AGAC', context(cwd=self.app)['context'])
        selected = context(cwd=self.other)
        self.assertNotIn('AGAC', selected['context'])
        self.cli('ayir', cwd=self.app / 'src')
        self.assertEqual(context(cwd=worktree)['error'], 'not_linked')
        self.assertEqual(context(cwd=self.app)['error'], 'not_linked')
        self.assertEqual(context(cwd=self.other), selected)
        bridge.save_project_context(self.state, False)
        self.assertEqual(context(cwd=self.other)['status'], 'disabled')
        self.assertEqual(self.git_status(self.other), before_dirty)
        self.assertEqual(dirty.read_bytes(), b'uncommitted work')
        for folder in (self.app, worktree):
            self.assertEqual(self.git_status(folder), b'')

    def test_the_grant_fixes_what_is_shared_until_the_person_links_again(self):  # KR1 #3
        # A link approved without the project block never receives it.
        self.kur('claude')
        self.link(self.app)
        self.assertFalse(kapi.read_links(self.state)[0]['summary'])
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Eski karar burada')
        bridge.save_project_context(self.state, True)
        self.assertNotIn('Project context', self.start_text(self.app, 's-2'))

    def test_a_relinked_grant_never_sees_the_previous_grants_receipt(self):  # KR2 #1
        # Receipt under grant A, unlink, replace the checkout, link again, resume the same client
        # session, then a fresh session.
        self.kur('claude')
        bridge.save_project_context(self.state, True)
        self.link(self.app)
        self.receipt_in(self.app, self.start_text(self.app, 'S'), 'MUSTERI_A_KARARI')
        self.assertIn('MUSTERI_A_KARARI', self.start_text(self.app, 'same-grant'))  # continuity inside a grant
        kapi.unlink(self.state, self.app)
        self.replace_app()
        self.link(self.app)
        stop = dict(hook_event_name='Stop', session_id='S', event_id='S-stop', cwd=str(self.app))
        self.run_hook(self.hook_command('Stop'), stop, self.app)
        self.drain()
        text = self.start_text(self.app, 'NEW')
        self.assertIn('Linked folder', text)
        self.assertNotIn('MUSTERI_A_KARARI', text)

    def test_a_long_turkish_name_keeps_the_startup_note(self):  # KR2 #13
        # Escaped, an 80-letter Ş name takes 480 characters and the whole note was dropped.
        self.kur('claude')
        self.link(self.app, name='Ş' * 80)
        text = self.start_text(self.app, 's-1')
        self.assertIn('Ş' * 80, text)
        self.assertLessEqual(len(text), 1500)

    def test_pi_does_not_serve_kapi_links_in_this_release(self):  # KR2 #6
        # Pi's own --beyin-project-root roots are a separate grant.
        self.link(self.app)
        payload = dict(hook_event_name='SessionStart', session_id='p-1', cwd=str(self.app))
        self.assertEqual(json.loads(self.run_script('beyin_v3_bridge.py', '--harness', 'pi', payload=payload)), {})

    def test_ayir_and_durum_say_when_a_bridge_root_still_serves_the_folder(self):  # KR1 #2
        roots = self.root / 'kod'
        self.bridge_install('claude', roots)
        self.link(self.app)
        text = self.cli('ayir', cwd=self.app / 'src').stdout
        for words in ('köprüsünün kendi proje kökü bu klasörü kapsıyor', 'beyin.py bridge --harness claude --uninstall',
                      str(roots)):
            self.assertIn(words, text)
        here = json.loads(self.cli('durum', '--json').stdout)['here']
        self.assertEqual(here['still_served_by'], [['claude', str(roots)]])
        self.assertIn('Beyin bridge active', self.start_text(self.app, 's-1'))  # what ayir said is true

    def test_a_deleted_bridge_root_does_not_silence_linked_folders(self):  # KR1 #11
        gone = self.root / 'silinecek'
        gone.mkdir()
        self.bridge_install('claude', gone)
        self.link(self.app)
        shutil.rmtree(gone)
        self.assertIn('Linked folder', self.start_text(self.app, 's-1'))

    def test_a_client_profile_of_its_own_is_never_guessed_or_replaced(self):  # KR1 #10, KR2 #11
        first, second = self.root / 'özel claude', self.root / 'profil B'
        first.mkdir()
        second.mkdir()
        own, other = ({'CLAUDE_CONFIG_DIR': str(folder)} for folder in (first, second))
        self.kur('claude', env=own)
        settings = first / 'settings.json'
        self.assertTrue(bridge_commands(settings))
        result = self.kur_json('claude', env=other, code=None)
        self.assertEqual(result['clients'][0]['hooks'], 'other_profile')
        self.assertFalse((second / 'settings.json').exists())
        # kaldir without the variable keeps the record and says so.
        text = self.cli('kapi', 'kaldir', code=1).stdout
        self.assertIn('kısmen kaldırıldı', text)
        self.assertIn('başka bir ayar klasörüyle', text)
        self.assertTrue(bridge_commands(settings))
        self.assertTrue((self.state / kapi.RECORD).exists())
        self.cli('kapi', 'kaldir', env=own)
        self.assertEqual(bridge_commands(settings), [])
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_non_canonical_config_dir_spelling_uninstalls_skill_cleanly(self):
        profile = self.root / 'OzelClaude'
        sibling = self.root / 'yan'
        profile.mkdir()
        sibling.mkdir()
        non_canonical = str(sibling / '..' / 'OzelClaude')
        canonical = str(profile.resolve())
        self.kur('claude', env={'CLAUDE_CONFIG_DIR': non_canonical})
        skill_file = profile / 'skills' / kapi.SKILL / 'SKILL.md'
        self.assertTrue(skill_file.is_file())
        result = json.loads(self.cli('kapi', 'kaldir', '--json', env={'CLAUDE_CONFIG_DIR': canonical}).stdout)
        self.assertEqual(result['status'], 'uninstalled')
        self.assertEqual(result['hooks'], ['claude'])
        self.assertEqual(len(result['skills']), 1)
        self.assertEqual(result['kept'], [])
        self.assertFalse(skill_file.exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_skill_recorded_under_a_linked_config_folder_is_still_ours(self):
        # Until 3.42.4 the record kept the folder as the user spelled it.
        real, link = self.root / 'dotfiles claude', self.root / 'bağ claude'
        real.mkdir()
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            self.skipTest('no symlinks here')
        own, record = {'CLAUDE_CONFIG_DIR': str(link)}, self.state / kapi.RECORD
        skill = real / 'skills' / kapi.SKILL / 'SKILL.md'
        self.kur('claude', env=own)
        for again in (True, False):
            with self.subTest(again=again):
                skill.write_text('eski sürümün metni', encoding='utf-8')
                data = json.loads(record.read_text(encoding='utf-8'))
                data['skills'] = {str(link / 'skills' / kapi.SKILL / 'SKILL.md'): kapi._sha(skill.read_bytes())}
                record.write_text(json.dumps(data), encoding='utf-8')
                if again:
                    self.assertEqual(self.kur_json('claude', env=own)['clients'][0]['skill'], 'written')
                    self.assertEqual(len(json.loads(record.read_text(encoding='utf-8'))['skills']), 1)
        self.cli('kapi', 'kaldir', env=own)
        self.assertFalse(skill.exists())
        self.assertFalse(record.exists())

    def test_unreadable_client_settings_stay_recorded(self):
        self.kur('claude')
        settings = bridge.global_hook_path('claude')
        good = settings.read_bytes()
        settings.write_text('{ bozuk', encoding='utf-8')
        result = self.cli('kapi', 'kaldir', '--json', code=1)
        self.assertEqual(json.loads(result.stdout)['status'], 'partial')
        self.assertTrue((self.state / kapi.RECORD).exists())  # the entry was not verified, so it stays
        settings.write_bytes(good)
        self.cli('kapi', 'kaldir')
        self.assertEqual(bridge_commands(settings), [])
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_copied_vault_changes_nothing_until_the_original_is_gone(self):  # KR1 #5, KR2 #4
        # The copy keeps the original's state pin; it must not repoint or remove its hooks, links and skill.
        self.kur('claude')
        self.link(self.app)
        files = bridge.global_hook_path('claude'), self.state / kapi.REGISTRY, kapi.skill_path('claude')
        before = [path.read_bytes() for path in files]
        copy = self.root / 'Kopya Kasa'
        shutil.copytree(self.vault, copy, symlinks=True)
        copied_status = json.loads(self.cli('durum', '--json', vault=copy, code=None).stdout)
        self.assertEqual(copied_status['status'], 'other_vault')
        self.assertEqual(copied_status['clients']['claude'], 'other')
        copied_human = self.cli('durum', vault=copy, code=None).stdout
        self.assertNotIn('bridge --install', copied_human)
        for arguments in (('kapi', 'kur', '--istemci', 'claude'), ('kapi', 'kaldir'), ('ayir',)):
            result = self.cli(*arguments, vault=copy, code=1)
            self.assertIn('başka bir kasaya ait', result.stderr)
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(copy, self.state, self.other, confirm=no_window)
        self.assertEqual(caught.exception.code, 'other_vault')
        self.assertEqual([path.read_bytes() for path in files], before)
        # A move (the original folder is gone) refreshes the hooks and the skill.
        shutil.rmtree(self.vault)
        self.assertIn('Kapı ile kurduysan beyin.py kapi kur', self.cli('durum', vault=copy, code=None).stdout)
        self.kur('claude', vault=copy)
        self.assertIn(str(copy / 'beyin.py'), kapi.skill_path('claude').read_text(encoding='utf-8'))
        self.assertIn(str(copy), decoded(bridge.global_hook_path('claude')))

    def test_a_moved_state_folder_does_not_make_the_bridge_another_vaults(self):
        self.kur('claude', 'opencode')
        self.link(self.app)
        explicit = ('bridge', '--harness', 'codex', '--project-root', self.other, '--install')
        self.cli(*explicit)
        moved = self.root / 'taşınan state'
        shutil.copytree(self.state, moved)
        done = install_here(self.vault, moved, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        stale = json.loads(self.cli('doctor', '--json').stdout)['global_bridge_paths']['stale']
        self.assertEqual({(row['harness'], row['reason']) for row in stale},
                         {(name, 'other_state') for name in ('claude', 'codex', 'opencode')})
        self.assertEqual(json.loads(self.cli('durum', '--json').stdout)['clients']['claude'], 'other_script')
        shutil.rmtree(self.state)
        self.kur('claude', 'opencode')
        self.cli(*explicit)
        self.assertEqual(json.loads(self.cli('doctor', '--json').stdout)['global_bridge_paths']['status'], 'ok')
        self.assertIn('Beyin bridge active', self.start_text(self.app, 'after-the-state-moved'))
        # An uninstall before that repair leaves no hook behind either.
        again = self.root / 'yine taşınan state'
        shutil.copytree(moved, again)
        self.assertEqual(install_here(self.vault, again, self.env).returncode, 0)
        self.cli('kapi', 'kaldir')
        self.assertEqual(bridge_commands(bridge.global_hook_path('claude')), [])

    def test_a_bridge_running_another_script_is_reported_not_promised(self):  # KR2 #9
        # A bridge installed from a source checkout never reads links; kur said "kept".
        roots = self.root / 'Projelerim'
        roots.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', [roots])  # the repo's script, not the vault's
        result = self.kur_json('claude', code=1)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['clients'], [{'harness': 'claude', 'hooks': 'other_script'}])
        self.assertFalse(kapi.skill_path('claude').exists())
        self.assertEqual(json.loads(self.cli('durum', '--json').stdout)['clients']['claude'], 'other_script')
        self.link(self.app)
        self.assertEqual(self.start_text(self.app, 'linked-only'), '')
        self.assertIn('Beyin bridge active', self.start_text(roots, 'explicit-root'))

    def test_a_removed_python_is_named_and_not_called_installed(self):
        gone = self.root / 'silinen venv/bin/python3'

        def by_the_removed_python(*arguments):
            done = run_as_python(gone, self.vault / 'beyin.py', arguments, self.app, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)
        by_the_removed_python('kapi', 'kur', '--istemci', 'claude', '--istemci', 'opencode')
        shown = json.loads(self.cli('durum', '--json').stdout)['clients']
        self.assertEqual((shown['claude'], shown['opencode']), ('python_missing', 'python_missing'))
        text = self.cli('durum').stdout
        self.assertIn('Köprü komutundaki Python artık yok: Claude Code, OpenCode.', text)
        self.assertNotIn('Köprü kurulu istemciler: Claude Code', text)
        self.kur('claude', 'opencode')  # the repair the text names
        shown = json.loads(self.cli('durum', '--json').stdout)['clients']
        self.assertEqual((shown['claude'], shown['opencode']), ('mine', 'mine'))
        # kur does not rewrite a bridge with project roots of its own, so it must not call it kept.
        by_the_removed_python('bridge', '--harness', 'codex', '--project-root', self.other, '--install')
        result = self.kur_json('codex', code=1)
        self.assertEqual(result['clients'], [{'harness': 'codex', 'hooks': 'python_missing'}])


class KurHumanErrorTest(unittest.TestCase):
    def test_only_a_windows_owner_mismatch_names_the_owner_fix(self):
        for error, owner in (('Windows replacement has a different owner than the source; source preserved.', True),
                             ('Windows replacement has different access metadata; source preserved', False)):
            with self.subTest(error=error):
                result = {'clients': [{'harness': 'claude', 'hooks': 'error', 'error': error}]}
                text = '\n'.join(kapi._lines('kur', result))
                self.assertIn('kancalar yazılamadı', text)
                self.assertEqual('icacls "<dosya>" /setowner <kullanıcı>' in text, owner)
                self.assertEqual('icacls' in text, owner)


class WindowProviderTest(unittest.TestCase):
    def test_linux_uses_only_the_system_dialog_helpers(self):  # KR1 #4
        # An executable on the caller's PATH must never answer for the person.
        folder = self.enterContext(ScratchDirectory())
        fake = Path(folder) / 'zenity'
        fake.write_bytes(b'#!/bin/sh\nexit 0\n')
        fake.chmod(0o755)
        with patch.object(kapi, '_run', return_value=subprocess.CompletedProcess([], 3, b'', b'')) as run, \
                patch.object(kapi.sys, 'platform', 'linux'), patch.object(kapi.os, 'name', 'posix'), \
                patch.dict(os.environ, DISPLAY=':0', PATH=folder), patch.object(kapi.os.path, 'isfile', return_value=False):
            self.assertEqual(kapi.ask_window('metin'), 'unavailable')
        run.assert_called_once()  # Tk only

    def test_linux_confirmation_defaults_to_decline(self):
        for tool, code, output, answer in (
                ('zenity', 0, b'', 'yes'), ('zenity', 1, b'', 'no'),
                ('kdialog', 0, b'no\n', 'no'), ('kdialog', 0, b'yes\n', 'yes'),
                ('kdialog', 1, b'', 'no'), ('kdialog', 0, b'', 'no')):
            with self.subTest(tool=tool, code=code, output=output):
                executable = '/usr/bin/' + tool
                results = [subprocess.CompletedProcess([], 3, b'', b''),
                           subprocess.CompletedProcess([], code, output, b'')]
                with patch.object(kapi.sys, 'platform', 'linux'), patch.object(kapi.os, 'name', 'posix'), \
                        patch.object(kapi.os, 'path', posixpath), patch.dict(os.environ, DISPLAY=':0'), \
                        patch.object(kapi.os.path, 'isfile', side_effect=lambda p: p == executable), \
                        patch.object(kapi.os, 'access', return_value=True), patch.object(kapi, '_run', side_effect=results) as run:
                    self.assertEqual(kapi.ask_window('İzin metni'), answer)
                argv = run.call_args.args[0]
                self.assertEqual(argv[0], executable)
                if tool == 'zenity':
                    self.assertIn('--default-cancel', argv)
                else:
                    self.assertEqual(argv[argv.index('--default') + 1], kapi.NO)
                    self.assertEqual(argv[argv.index('--menu') + 1:],
                                     ['İzin metni', 'no', kapi.NO, 'yes', kapi.YES])


class UpdateNoticeTest(InstalledBase):
    def setUp(self):
        Base.setUp(self)
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_an_unevaluable_bridge_condition_leaves_the_update_successful(self):  # KR1 #13
        import beyin_v3_update as updater
        steps = [{'id': 'kopru', 'text': 'Köprü notu', 'condition': 'bridge_installed'},
                 {'id': 'hep', 'text': 'Her zaman', 'condition': 'always'}]

        def add_steps(files):
            files['after-update.json'] = json.dumps(steps).encode()
            manifest = json.loads(files['manifest.json'])
            manifest['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
            files['manifest.json'] = json.dumps(manifest).encode()
        package = build_package(self.root / 'release.zip', '3.0.1', self.env)
        package = rewrite_zip(package, self.root / 'steps.zip', add_steps)
        with patch.dict(sys.modules, {'beyin_v3_bridge': None}):  # the import fails, as for a bare loader
            result = updater.update(self.vault, self.state, package)
        self.assertEqual(result['status'], 'updated')
        self.assertEqual([step['id'] for step in result['after_update_steps']], ['hep'])
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')


@unittest.skipUnless(os.environ.get('BEYIN_TEST_PENCERE') == '1', 'opens a real window; set BEYIN_TEST_PENCERE=1')
class RealWindowTest(unittest.TestCase):
    def test_the_real_window_answers(self):
        # Click "Vazgeç": the answer must be "no". Nothing is linked by this test.
        self.assertEqual(kapi.ask_window('Test penceresi: lütfen Vazgeç düğmesine bas.\nHiçbir şey bağlanmaz.'), 'no')


class KapiTargetTildeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(ignore_cleanup_errors=True))).resolve()
        self.home = self.root / 'home'
        self.cwd = self.root / 'workdir'
        self.vault = self.root / 'Beyin Vault'
        self.state = self.root / 'state'
        self.project = self.home / 'proje-tilde'
        for folder in (self.home, self.cwd, self.vault, self.state, self.project):
            folder.mkdir(parents=True)
        self.enterContext(clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1'))
        for key in CLIENT_ENV:
            os.environ.pop(key, None)
        has_git, above = kapi._has_git, self.root.parents
        self.enterContext(patch.object(kapi, '_has_git', lambda path: Path(path) not in above and has_git(path)))

        real_link = kapi.link
        self.enterContext(patch.object(kapi, 'link', lambda *given: real_link(*given, confirm=lambda _text: 'yes')))
        self.enterContext(contextlib.chdir(self.cwd))

    def run_cli(self, *argv, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(kapi.main([*argv, '--json'], self.vault, self.state), code, err.getvalue())
        self.assertFalse((self.cwd / '~').exists())
        return json.loads(out.getvalue())

    def test_link_status_context_and_unlink_expand_tilde_target(self):
        root = os.path.realpath(self.project)
        self.assertEqual(self.run_cli('bagla', '~/proje-tilde')['root'], root)
        self.assertEqual(self.run_cli('durum', '~/proje-tilde')['here']['root'], root)
        self.assertEqual(self.run_cli('kapi', 'baglam', '~/proje-tilde')['project'], 'proje-tilde')
        self.assertEqual(self.run_cli('ayir', '~/proje-tilde')['status'], 'unlinked')

        self.run_cli('bagla', '~/proje-tilde')
        self.project.rmdir()
        self.assertEqual(self.run_cli('ayir', '~/proje-tilde')['root'], root)

    def test_negative_controls_missing_and_home_refused(self):
        missing = self.run_cli('bagla', '~/olmayan-proje', code=1)
        self.assertEqual(missing['error'], 'missing')
        self.assertIn(os.path.realpath(self.home / 'olmayan-proje'), missing['message'])
        self.assertEqual(self.run_cli('bagla', '~', code=1)['error'], 'refused')

    def test_without_a_folder_the_current_one_is_used(self):
        self.assertEqual(self.run_cli('bagla')['root'], os.path.realpath(self.cwd))


if __name__ == '__main__':
    unittest.main()
