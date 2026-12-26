"""Kapı: link a project folder from inside it. Isolated homes and scratch vaults only; no real window
(the window test runs only with BEYIN_TEST_PENCERE=1) and never the user's client settings."""
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import HANG_GUARD, ScratchDirectory, clean_environ, install, run_as_python, snapshot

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
    """Every Beyin bridge command in a client settings file, decoded (Windows hides the script name
    inside PowerShell's -EncodedCommand)."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    found = []

    def walk(value):
        if isinstance(value, dict):
            command = value.get('command')
            if isinstance(command, str) and 'beyin_v3_bridge.py' in bridge._decoded_command(command):
                found.append(command)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(data)
    return found


def decoded(path):
    return '\n'.join(bridge._decoded_command(command) for command in bridge_commands(path))


def no_window(text):
    raise AssertionError('the window must not open here')


def git_init(folder):
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', 'init', '-q', str(folder)], check=True, capture_output=True)
    return folder


def case_insensitive(folder):
    probe = folder / 'KapiCaseProbe'
    probe.mkdir()
    try:
        return (folder / 'kapicaseprobe').exists()
    finally:
        probe.rmdir()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = ScratchDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        # In this process (Path.home(), the client settings paths) and in every child.
        environ = clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1')
        environ.start()
        self.addCleanup(environ.stop)
        for key in CLIENT_ENV:
            os.environ.pop(key, None)
        # The folders above this root belong to the machine: a stray /tmp/.git there must not
        # become the project root of a plain test folder (#1771).
        has_git, above = kapi._has_git, self.root.parents
        bounded = patch.object(kapi, '_has_git', lambda folder: Path(folder) not in above and has_git(folder))
        bounded.start()
        self.addCleanup(bounded.stop)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def entry(self, folder, project):
        return {'root': os.path.realpath(folder), 'project': project, 'fs_id': kapi.fs_id(folder),
                'id': 'prj_' + hashlib.sha256(project.encode()).hexdigest()[:24], 'summary': False, 'worktrees': True}


class FixtureTest(unittest.TestCase):
    def test_installer_scan_restarts_when_git_removes_its_lock(self):
        from v3_package_helpers import _tree
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / '.git'
            folder.mkdir()
            lock = folder / 'maintenance.lock'
            lock.touch()
            original = os.lstat

            def metadata(path, *args, **kwargs):
                if path == str(lock):
                    lock.unlink()
                    (folder / 'done').touch()
                return original(path, *args, **kwargs)

            with patch.object(os, 'lstat', metadata):
                scanned = _tree(root)
            self.assertEqual(scanned, _tree(root))
            self.assertIn(str(folder / 'done'), scanned)

    def test_a_git_marker_above_the_temporary_root_stays_outside_the_tests(self):
        with ScratchDirectory(ignore_cleanup_errors=True) as shared:
            shared = Path(shared).resolve()
            (shared / '.git').mkdir()
            fixture = Base()
            try:
                with patch.object(tempfile, 'tempdir', str(shared)):
                    fixture.setUp()
                self.assertEqual(fixture.root.parent, shared)
                plain, app = fixture.root / 'plain', git_init(fixture.root / 'app')
                plain.mkdir()
                (app / 'src').mkdir()
                self.assertEqual(Path(kapi._project_root(plain)), plain)
                self.assertEqual(Path(kapi._project_root(app / 'src')), app)
            finally:
                fixture.doCleanups()
            # The product still climbs to the marker once the fixture is gone.
            (shared / 'plain').mkdir()
            self.assertEqual(Path(kapi._project_root(shared / 'plain')), shared)


class ResolverTest(Base):
    """match() and linked_root(): the rules the bridge applies on every event, on plain folders."""

    def setUp(self):
        super().setUp()
        self.vault = self.root / 'Kasa'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.code = self.root / 'kod'
        self.app = git_init(self.code / 'Örnek app')
        (self.app / 'src' / 'iç').mkdir(parents=True)

    def test_root_and_subfolders_resolve_to_the_link(self):
        links = [self.entry(self.app, 'Örnek app')]
        for folder in (self.app, self.app / 'src', self.app / 'src' / 'iç'):
            link, reason = kapi.match(folder, links)
            self.assertEqual((link['project'] if link else None, reason), ('Örnek app', 'linked'), folder)
        self.assertEqual(kapi.match(self.code, links), (None, 'none'))
        self.assertEqual(kapi.match(self.app, []), (None, 'none'))

    def test_a_checkout_of_its_own_inside_the_project_is_not_linked(self):
        # A submodule or a clone inside the project is another project: it inherits nothing.
        vendor = git_init(self.app / 'vendor' / 'lib')
        (vendor / 'src').mkdir()
        worktree = self.app / 'wt'
        worktree.mkdir()
        (worktree / '.git').write_text('gitdir: /elsewhere/.git/worktrees/wt\n', encoding='utf-8')
        links = [self.entry(self.app, 'app')]
        for folder in (vendor, vendor / 'src', worktree):
            self.assertEqual(kapi.match(folder, links), (None, 'nested_git'), folder)
        self.assertEqual(kapi.match(self.app / 'vendor', links)[1], 'linked')

    def worktree(self, folder, repo=None):
        repo = repo or self.app
        git = ['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false']
        if subprocess.run([*git, 'rev-parse', '-q', '--verify', 'HEAD'], capture_output=True).returncode:
            subprocess.run([*git, 'commit', '-q', '--allow-empty', '-m', 'ilk'], check=True, capture_output=True)
        subprocess.run([*git, 'worktree', 'add', '-q', '--detach', str(folder)], check=True, capture_output=True)
        (folder / 'src').mkdir()
        return folder

    def test_a_worktree_of_the_linked_repository_is_the_same_project(self):
        # Beside the project (git worktree add ../x) and inside it (Claude Code: .claude/worktrees/x).
        links = [self.entry(self.app, 'app')]
        for folder in (self.worktree(self.root / 'ağaçlar' / 'bir'), self.worktree(self.app / '.claude' / 'worktrees' / 'iki')):
            for current in (folder, folder / 'src'):
                link, reason = kapi.match(current, links)
                self.assertEqual((link['id'] if link else None, reason), (links[0]['id'], 'linked'), current)
                self.assertEqual(kapi.linked_root([current], self.vault, links), links[0])
            self.assertEqual(kapi.match(folder, [self.entry(self.vault, 'başka')]), (None, 'none'))
        # A link of the worktree's own still decides, and so does a checkout inside the worktree.
        own = self.entry(self.root / 'ağaçlar' / 'bir', 'kendi')
        self.assertEqual(kapi.match(self.root / 'ağaçlar' / 'bir' / 'src', [*links, own]), (own, 'linked'))
        inner = git_init(self.root / 'ağaçlar' / 'bir' / 'vendor')
        self.assertIsNone(kapi.match(inner, links)[0])

    def test_linking_a_served_worktree_does_not_mint_a_second_project(self):
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        for folder in (self.worktree(self.root / 'ağaç'), self.worktree(self.app / '.claude' / 'worktrees' / 'iki')):
            result = kapi.link(self.vault, self.state, folder / 'src', confirm=lambda text: self.fail('pencere açılmamalı'))
            self.assertEqual((result['status'], result['project']), ('already', self.app.name))
            self.assertIn(result['root'], kapi._lines('bagla', result)[0])  # `ayir` here would end that grant
        self.assertEqual(len(kapi.read_links(self.state)), 1)

    def test_a_grant_from_before_worktrees_were_in_the_window_does_not_reach_them(self):
        shown = []
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: shown.append(text) or 'yes')
        self.assertIn('git worktree', shown[0])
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
            kapi.link(self.vault, self.state, folders[1], confirm=lambda text: self.fail('pencere açılmamalı'))
        result = kapi.status(self.vault, self.state, folders[0])
        self.assertIn('ayir, sonra bagla', '\n'.join(kapi._lines('durum', result)))
        # `ayir` there names no grant of that folder; in the project it does, and a new window covers both.
        self.assertEqual(kapi.unlink(self.state, folders[0])['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, self.app)['status'], 'unlinked')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertEqual(kapi.match(folders[0], kapi.read_links(self.state))[1], 'linked')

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
        # A clone and a separate repository, with the linked one as origin or without.
        cases['clone'] = self.root / 'klon'
        subprocess.run(['git', 'clone', '-q', str(self.app), str(cases['clone'])], check=True, capture_output=True)
        cases['clone worktree'] = self.worktree(self.root / 'klon ağacı', cases['clone'])
        cases['other'] = git_init(self.root / 'başka')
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
        for name, text in (('empty', ''), ('two lines', pointer + 'x\n'), ('no prefix', str(entry)), ('long', 'gitdir: ' + 'a' * 9000),
                           ('nul', 'gitdir: \0')):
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
        if not case_insensitive(self.root):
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
        # A2: a restore or a reused path must not inherit the old link, nor the parent's project.
        parent = self.code
        links = [self.entry(parent, 'parent'), self.entry(self.app, 'app')]
        self.app.rename(self.code / 'eski')
        git_init(self.app)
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
        uuid = 'a' * 32
        entry['volume_uuid'] = uuid
        with patch.object(kapi, 'fs_id', return_value=[device + 1, inode]), \
                patch.object(kapi, '_darwin_volume_uuid', return_value=uuid):
            self.assertEqual(kapi.match(self.app, [entry])[1], 'linked')
            legacy = dict(entry)
            del legacy['volume_uuid']
            self.assertEqual(kapi.match(self.app, [legacy])[1], 'stale')
        for other in ('b' * 32, None):
            with patch.object(kapi, '_darwin_volume_uuid', return_value=other):
                self.assertEqual(kapi.match(self.app, [entry])[1], 'stale')
        with patch.object(kapi, '_darwin_volume_uuid', return_value=uuid):
            self.assertFalse(kapi._same_identity(self.app, entry, [device, inode + 1]))

    def test_a_moved_folder_is_not_linked_at_its_new_place(self):
        links = [self.entry(self.app, 'app')]
        moved = self.root / 'tasindi'
        self.app.rename(moved)
        self.assertEqual(kapi.match(moved, links), (None, 'none'))
        self.assertEqual(kapi.match(moved / 'src', links), (None, 'none'))

    def test_an_unknown_identity_never_counts_as_the_same_folder(self):
        links = [self.entry(self.app, 'app')]
        with patch.object(kapi, 'fs_id', return_value=None):
            self.assertEqual(kapi.match(self.app / 'src', links), (None, 'stale'))
        with patch.object(kapi, 'fs_id', return_value=None):
            with self.assertRaises(kapi.KapiError):
                kapi.link(self.vault, self.state, self.app, confirm=no_window)

    def test_case_spellings_follow_the_file_system(self):
        links = [self.entry(self.app, 'app')]
        alias = self.code / 'örnek APP'
        if case_insensitive(self.root):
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
        self.assertIsNone(kapi.linked_root([self.app, other], self.vault, links))
        self.assertIsNone(kapi.linked_root([self.app, self.code], self.vault, links))
        self.assertIsNone(kapi.linked_root([None], self.vault, links))
        # A vault inside the project (its own hooks serve it), and a link that names the vault.
        inner = self.app / 'notlar'
        inner.mkdir()
        (inner / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(kapi.linked_root([inner], self.vault, links))
        self.assertIsNone(kapi.linked_root([self.vault], self.vault, links + [self.entry(self.vault, 'kasa')]))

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
        for text in ('not json', '[]', '{"schema": 2, "links": []}', '{"schema": 1, "links": {}}',
                     json.dumps({'schema': 1, 'links': [{'root': 'relative', 'project': 'x', 'fs_id': [1, 2]},
                                                        {'root': str(self.app), 'project': 'x', 'fs_id': [1, 0]},
                                                        {'root': str(self.app), 'project': '', 'fs_id': [1, 2]}]})):
            with self.subTest(text=text[:30]):
                path.write_text(text, encoding='utf-8')
                self.assertEqual(kapi.read_links(self.state), [])
        path.write_text('{"schema": 2, "links": []}', encoding='utf-8')
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.unlink(self.state, self.app)
        self.assertEqual(caught.exception.code, 'too_new')
        self.assertEqual(path.read_text(encoding='utf-8'), '{"schema": 2, "links": []}')

    def test_concurrent_writers_lose_no_link(self):
        folders = [git_init(self.code / ('p' + str(i))) for i in range(8)]
        errors = []

        def add(folder):
            try:
                entry = self.entry(folder, folder.name)
                kapi._change_links(self.state, lambda links: (links + [entry], None))
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)
        threads = [threading.Thread(target=add, args=(folder,)) for folder in folders]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(link['project'] for link in kapi.read_links(self.state)), sorted(f.name for f in folders))


class LinkTest(Base):
    """bagla and ayir in an installed scratch vault, with the window replaced by a recorded answer."""

    def setUp(self):
        super().setUp()
        self.vault = self.root / 'Beyin Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state'
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.app = git_init(self.root / 'kod' / 'Örnek app')
        (self.app / 'src').mkdir()
        self.shown = []

    def answer(self, value):
        def confirm(text):
            self.shown.append(text)
            return value
        return confirm

    def test_the_window_shows_folder_and_sharing_and_only_yes_links(self):
        before = snapshot(self.app)
        result = kapi.link(self.vault, self.state, self.app / 'src', confirm=self.answer('no'))
        self.assertEqual(result['status'], 'declined')
        self.assertEqual(kapi.read_links(self.state), [])
        text = self.shown[0]
        for expected in (str(self.app), 'Örnek app', 'hiçbir dosya yazılmaz', 'oturum özetleri', 'ayir',
                         'Proje özeti gelmez', 'bütün Beyin'):
            self.assertIn(expected, text)
        result = kapi.link(self.vault, self.state, self.app / 'src', confirm=self.answer('yes'))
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
                with self.assertRaises(kapi.KapiError) as caught:
                    kapi.link(self.vault, self.state, folder, confirm=no_window)
                self.assertEqual(caught.exception.code, 'refused')
        self.assertFalse((self.state / kapi.REGISTRY).exists())

    def test_a_dotfiles_checkout_in_home_never_widens_the_link(self):
        git_init(self.home)
        job = self.home / 'iş'
        job.mkdir()
        result = kapi.link(self.vault, self.state, job, confirm=self.answer('yes'))
        self.assertEqual(result['root'], str(job))

    def test_no_window_or_no_state_write_tells_the_person_what_to_type(self):
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, self.app, confirm=self.answer('unavailable'))
        self.assertEqual(caught.exception.code, 'unavailable')
        self.assertIn('Kendi terminalinde', str(caught.exception))
        self.assertIn(str(self.vault / 'beyin.py'), str(caught.exception))
        self.assertIn(kapi.command_hint(self.vault, 'bagla', str(self.app)), str(caught.exception))
        with patch.object(kapi, '_state_writable', return_value=False):
            with self.assertRaises(kapi.KapiError) as caught:
                kapi.link(self.vault, self.state, self.app, confirm=no_window)
        self.assertEqual(caught.exception.code, 'unavailable')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_a_folder_replaced_while_the_window_is_open_is_not_linked(self):
        def swap(text):
            self.app.rename(self.app.with_name('eski'))
            self.app.mkdir()
            return 'yes'
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, self.app, confirm=swap)
        self.assertEqual(caught.exception.code, 'changed')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_two_folders_with_one_name_become_two_projects(self):
        twin = git_init(self.root / 'müşteri b' / 'Örnek app')
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        result = kapi.link(self.vault, self.state, twin, confirm=self.answer('yes'))
        self.assertEqual(result['project'], 'Örnek app 2')
        other = self.root / 'diğer'
        other.mkdir()
        self.assertEqual(kapi.link(self.vault, self.state, other, name='Müşteri: işleri!',
                                   confirm=self.answer('yes'))['project'], 'Müşteri işleri')
        # Turkish dotted and dotless i fold together, so İZMİR and izmir are one name (KR1 #12).
        for folder, name in ((self.root / 'a1', 'İZMİR'), (self.root / 'a2', 'izmir')):
            folder.mkdir()
            last = kapi.link(self.vault, self.state, folder, name=name, confirm=self.answer('yes'))
        self.assertEqual(last['project'], 'izmir 2')
        self.assertEqual(len({link['id'] for link in kapi.read_links(self.state)}), 5)

    def test_refusing_a_repository_inside_a_linked_folder_does_not_claim_it_is_served(self):
        parent = self.root / 'müşteri'
        repo = git_init(parent / 'site')
        kapi.link(self.vault, self.state, parent, confirm=self.answer('yes'))
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, repo, confirm=no_window)
        self.assertEqual(caught.exception.code, 'nested')
        self.assertIn('ayrı bir git deposu', str(caught.exception))
        self.assertNotIn('o projeye sayılır', str(caught.exception))
        # A worktree of another linked repository is not called a worktree of the folder around it.
        tree = ResolverTest.worktree(self, parent / 'ağaç')
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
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
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, repo, confirm=no_window)
        self.assertIn('artık başka bir klasör var', str(caught.exception))
        self.assertIn('ayir', str(caught.exception))
        self.assertEqual(kapi.unlink(self.state, parent, self.vault)['status'], 'unlinked')
        self.assertEqual(kapi.link(self.vault, self.state, repo, confirm=self.answer('yes'))['status'], 'linked')

    def test_links_never_nest_so_ayir_ends_what_it_names(self):
        # KR1 #2: with a linked parent and child, ayir on the child left it served by the parent.
        parent = self.root / 'işler'
        child = parent / 'müşteri'
        child.mkdir(parents=True)
        kapi.link(self.vault, self.state, parent, confirm=self.answer('yes'))
        for folder in (child, child / 'alt'):
            folder.mkdir(exist_ok=True)
            with self.assertRaises(kapi.KapiError) as caught:
                kapi.link(self.vault, self.state, folder, confirm=no_window)
            self.assertEqual(caught.exception.code, 'nested')
        kapi.unlink(self.state, parent)
        kapi.link(self.vault, self.state, child, confirm=self.answer('yes'))
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, parent, confirm=no_window)
        self.assertEqual(caught.exception.code, 'nested')
        self.assertEqual(kapi.unlink(self.state, child / 'alt')['status'], 'unlinked')
        self.assertEqual(kapi.match(child, kapi.read_links(self.state)), (None, 'none'))

    def test_a_checkout_holding_the_vault_is_refused_from_any_subfolder(self):
        # KR1 #8: the checkout root was refused, then its src was linked instead.
        repo = git_init(self.root / 'repo')
        (repo / 'src').mkdir()
        inner = repo / 'Beyin'
        inner.mkdir()
        inner_state = self.root / 'state-inner'
        self.assertEqual(install(inner, inner_state, self.env).returncode, 0)
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(inner, inner_state, repo / 'src', confirm=no_window)
        self.assertEqual(caught.exception.code, 'refused')
        self.assertFalse((inner_state / kapi.REGISTRY).exists())

    def test_a_relinked_path_starts_a_new_project_identity(self):
        # KR1 #6: the next project at the same path must not inherit the previous one's history.
        first = kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        old_id = kapi.read_links(self.state)[0]['id']
        kapi.unlink(self.state, self.app)
        self.app.rename(self.app.with_name('eski'))
        git_init(self.app)
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(first['status'], 'linked')
        self.assertNotEqual(kapi.read_links(self.state)[0]['id'], old_id)

    def test_same_place_does_not_merge_unicode_forms_on_its_own(self):
        # KR1 #12: some file systems keep an NFC and an NFD name as two folders; only the disk decides.
        import unicodedata
        nfc, nfd = (str(self.root / unicodedata.normalize(form, 'çalışma')) for form in ('NFC', 'NFD'))
        self.assertFalse(kapi._same_place(nfc, nfd))  # neither exists
        Path(nfc).mkdir()
        self.assertEqual(kapi._same_place(nfc, nfd), os.path.exists(nfd))

    def test_a_folder_named_in_finder_keeps_its_turkish_letters(self):
        # Finder stores ğ as g and a combining mark; the mark was dropped and the project got another name.
        import unicodedata
        for typed in ('Ödeme Çizgisi', 'İğne Şube', 'ığüşöç'):
            finder = unicodedata.normalize('NFD', typed)
            folder = git_init(self.root / 'finder' / finder)
            with self.subTest(typed=typed):
                result = kapi.link(self.vault, self.state, folder, confirm=self.answer('yes'))
                self.assertEqual(ascii(result['project']), ascii(typed))
                self.assertIn('proje adı: ' + typed + '\n', self.shown[-1])
                self.assertEqual(kapi._name(finder), typed)  # --ad pasted in this form too
                self.assertEqual(bridge.origin({'cwd': str(folder)}, 'claude', self.vault)['project'], typed)

    def test_confirmed_link_keeps_volume_uuid_in_registry_after_device_number_changes(self):
        uuid = 'a' * 32
        with patch.object(kapi, '_darwin_volume_uuid', return_value=uuid):
            kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
            entry, = kapi.read_links(self.state)
            self.assertEqual(entry['volume_uuid'], uuid)
            device, inode = entry['fs_id']
            with patch.object(kapi, 'fs_id', return_value=[device + 1, inode]):
                self.assertEqual(kapi.match(self.app, [entry]), (entry, 'linked'))
                self.assertEqual(kapi.link(self.vault, self.state, self.app,
                                           confirm=no_window)['status'], 'already')

    def test_relinking_a_replaced_path_says_so_and_replaces_the_old_link(self):
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.app.rename(self.app.with_name('eski'))
        git_init(self.app)
        result = kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(result['status'], 'linked')
        self.assertIn('daha önce başka bir klasöre bağlıydı', self.shown[-1])
        links = kapi.read_links(self.state)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]['fs_id'], kapi.fs_id(self.app))

    def test_the_window_previews_the_project_block_when_project_context_is_on(self):
        bridge.save_project_context(self.state, True)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        for name, project in (('Fatura gönder', 'Örnek app'), ('Başka müşteri işi', 'Başka')):
            (tasks / (name + '.md')).write_text(
                '---\n' + '\n'.join(k + ': ' + json.dumps(v, ensure_ascii=False) for k, v in dict(
                    kind='task', id=name, title=name, status='active', due_at='2026-01-01', project=project,
                    owner='user').items()) + '\n---\nGövde\n', encoding='utf-8', newline='\n')
        sync = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'sync', '--json'], env=self.env,
                              capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('no'))
        # KR2 #1/#2: a grant carries only what is recorded under its own id; no task is matched by
        # name, so nothing can appear later that the window did not describe.
        self.assertIn('yalnız bu bağın kendi özeti', self.shown[0])
        for absent in ('Fatura gönder', 'Başka müşteri', 'disinda'):
            self.assertNotIn(absent, self.shown[0])

    def test_unlink_from_a_subfolder_or_by_the_path_of_a_folder_that_is_gone(self):
        self.assertEqual(kapi.unlink(self.state, self.app, self.vault)['status'], 'not_linked')
        self.assertFalse((self.state / kapi.REGISTRY).exists())
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(kapi.unlink(self.state, self.root / 'kod')['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, self.app / 'src')['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        shutil.rmtree(self.app)
        self.assertEqual(kapi.unlink(self.state, self.app)['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_cli_bagla_refusal_and_json_stay_ascii(self):
        # The CLI entry, without a window: a refused folder stops before it.
        with patch.object(kapi, 'ask_window', side_effect=AssertionError('no window')), \
                patch('sys.stdout') as out, patch('sys.stderr'):
            code = kapi.main(['bagla', str(self.vault), '--json'], self.vault, self.state)
        self.assertEqual(code, 1)
        printed = ''.join(call.args[0] for call in out.write.call_args_list)
        self.assertTrue(printed.isascii())
        self.assertEqual(json.loads(printed)['error'], 'refused')


class BridgeKapiTest(Base):
    """kapi kur in an isolated home, then the installed hook commands, as a client runs them."""

    def setUp(self):
        super().setUp()
        for folder in ('.claude', '.codex', '.gemini'):
            (self.home / folder).mkdir()
        self.vault = self.root / 'Beyin Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state'
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.app = git_init(self.root / 'kod' / 'Örnek app')
        (self.app / 'src').mkdir()
        (self.app / 'README.md').write_text('# app\n', encoding='utf-8', newline='\n')
        subprocess.run(['git', '-C', str(self.app), 'add', '-A'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.app), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                        'commit', '-qm', 'ilk'], check=True, capture_output=True)
        self.other = self.root / 'kod' / 'bağsız'
        self.other.mkdir()

    def cli(self, *arguments, cwd=None):
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], env=self.env,
                                capture_output=True, text=True, encoding='utf-8', cwd=cwd or self.app, timeout=120,
                                stdin=subprocess.DEVNULL)
        return result

    def bridge_install(self, harness, root, vault=None):
        # The installed CLI of the vault, as a person runs it: the hook runs that vault's bridge.
        result = subprocess.run([sys.executable, str((vault or self.vault) / 'beyin.py'), 'bridge', '--harness', harness,
                                 '--project-root', str(root), '--install'], env=self.env, capture_output=True,
                                text=True, encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)

    def hook_command(self, event='SessionStart', harness='claude'):
        settings = json.loads(bridge.global_hook_path(harness).read_text(encoding='utf-8'))
        groups = settings['hooks'][event]
        return [h['command'] for g in groups for h in g['hooks']
                if 'beyin_v3_bridge.py' in bridge._decoded_command(h['command'])][0]

    def run_hook(self, command, payload, cwd):
        # The command exactly as the client stores it, through a shell (PowerShell's encoded form on Windows).
        result = subprocess.run(command, shell=True, input=json.dumps(payload), env=self.env, capture_output=True,
                                text=True, encoding='utf-8', cwd=cwd, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_kur_installs_registry_only_hooks_and_a_skill_whose_description_names_no_path(self):
        result = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex')
        self.assertEqual(result.returncode, 0, result.stderr)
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
            self.assertIn(str(self.vault / 'beyin.py'), text)
            self.assertIn(kapi.SKILL_MARKER, text)
            self.assertIn('zaten açık olan oturumlar da', text)
        self.assertFalse(kapi.skill_path('antigravity').exists())
        again = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex', '--json')
        self.assertEqual([(row['hooks'], row['skill']) for row in json.loads(again.stdout)['clients']],
                         [('kept', 'kept'), ('kept', 'kept')])

    def test_a_linked_folder_gets_its_project_and_the_project_stays_untouched(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        start = self.hook_command('SessionStart')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1',
                       cwd=str(self.app / 'src'), source='startup')
        self.assertEqual(self.run_hook(start, payload, self.app), {})  # not linked yet
        self.assertEqual(self.queued(), [])
        kapi.link(self.vault, self.state, self.app / 'src', confirm=lambda text: 'yes')
        before = snapshot(self.app)
        text = self.run_hook(start, payload, self.app / 'src')['hookSpecificOutput']['additionalContext']
        self.assertIn('Linked folder', text)
        self.assertIn('"Örnek app"', text)  # the name as written, not escaped
        self.assertIn('ayir', text)
        self.assertIn(str(self.vault / 'beyin.py'), text)
        self.assertTrue(text.endswith('context "topic" --also "same topic in synonyms and English" --project \'Örnek app\' --json.'), text)
        self.assertLessEqual(len(text), 1500)
        edit = dict(payload, hook_event_name='PostToolUse', event_id='e-2', tool_name='Edit',
                    tool_input={'file_path': str(self.app / 'README.md')}, cwd=str(self.app))
        self.assertEqual(self.run_hook(self.hook_command('PostToolUse'), edit, self.app), {})
        stop = dict(payload, hook_event_name='Stop', event_id='e-3', cwd=str(self.app),
                    stop_hook_active=False)
        self.run_hook(self.hook_command('Stop'), stop, self.app)
        self.assertEqual(snapshot(self.app), before)
        status = subprocess.run(['git', '-C', str(self.app), 'status', '--porcelain', '--ignored'],
                                capture_output=True, text=True, check=True)
        self.assertEqual(status.stdout, '')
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
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Kapı bağı kaldırıldı', result.stdout)
        self.assertIn('Denetlenen genel köprüler', result.stdout)
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-5'), self.app), {})

    def test_linked_note_example_is_retrievable_by_the_granted_project_name(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        project = 'Mavi Çizgi 2'
        kapi.link(self.vault, self.state, self.app, name=project, confirm=lambda text: 'yes')
        text = self.start_text(self.app / 'src', 'note-example')
        example, _ = json.JSONDecoder().raw_decode(text.split('note-create with stdin JSON ', 1)[1])
        example.update(source='knowledge/concepts/deniz.md', text='Deniz feneri mor olacak.')
        created = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'],
                                 input=json.dumps(example), cwd=self.app, env=self.env,
                                 capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(created.returncode, 0, created.stderr)
        result = self.cli('context', 'Deniz feneri', '--project', project, '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(example['source'], [r['source'] for r in json.loads(result.stdout)['records']])

    def test_linked_recall_line_works_as_printed_and_stays_above_the_project_summary(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        project = 'Müşteri Şifre Arşiv'
        kapi.link(self.vault, self.state, self.app, name=project, confirm=lambda text: 'yes')
        self.receipt_in(self.app, self.start_text(self.app, 'first'), 'Önceki karar')
        note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'],
                              input=json.dumps({'source': 'knowledge/concepts/liman.md', 'text': 'Liman turuncu olacak.',
                                                'metadata': {'project': project}}), cwd=self.app, env=self.env,
                              capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(note.returncode, 0, note.stderr)
        text = self.start_text(self.app, 'second')
        self.assertLess(text.index('For recall'), text.index('Önceki karar'))  # instructions, then vault data
        line = text.split('For recall within this project: ', 1)[1].split('\n', 1)[0].removesuffix('.')
        # The note says "liman" and "turuncu"; the question says neither, only the second query does (#1353).
        arguments = shlex.split(line)
        self.assertEqual(arguments[:3], ['context', 'topic', '--also'])
        arguments[1], arguments[3] = 'iskele boyası', 'turuncu liman'
        self.assertEqual(arguments[-3:], ['--project', project, '--json'])
        result = self.cli(*arguments)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([row['source'] for row in json.loads(result.stdout)['records']], ['knowledge/concepts/liman.md'])

    def test_linked_note_hint_fits_a_tight_budget_and_respects_the_receipt_gate(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.receipt_in(self.app, self.start_text(self.app, 'first'), 'Önceki karar')
        whole = full = self.start_text(self.app, 'second')
        full, count = re.subn(r'\nFor recall within this project: .* --json\.', '', full)
        self.assertEqual(count, 1)
        self.assertIn('"metadata"', full)

        def at(limit):
            payload = dict(hook_event_name='SessionStart', session_id='third', cwd=str(self.app))
            result = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_bridge.py'),
                                     '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                                     '--context-chars', str(limit)], input=json.dumps(payload), env=self.env,
                                    cwd=self.app, capture_output=True, text=True, encoding='utf-8', timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = json.loads(result.stdout)['hookSpecificOutput']['additionalContext']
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

    def test_linked_cli_write_reaches_stop_from_another_subfolder(self):
        setup = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'antigravity')
        self.assertEqual(setup.returncode, 0, setup.stderr)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        grant = kapi.read_links(self.state)[0]['id']
        for client, variable in [('claude', 'CLAUDE_CODE_SESSION_ID'), ('antigravity', 'ANTIGRAVITY_CONVERSATION_ID')]:
            with self.subTest(client=client):
                raw = client + '-session'
                note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'],
                                      input=json.dumps({'source': 'notes/project-' + client + '-record.md', 'text': 'project work'}),
                                      cwd=self.app / 'src', env=dict(self.env, **{variable: raw}),
                                      capture_output=True, text=True, timeout=120)
                self.assertEqual(note.returncode, 0, note.stderr)
                if client == 'claude':
                    command = self.hook_command('Stop')
                    payload = dict(hook_event_name='Stop', session_id=raw, cwd=str(self.app))
                else:
                    config = json.loads(bridge.global_hook_path(client).read_text(encoding='utf-8'))
                    command = config['beyin-v3-bridge']['Stop'][0]['command']
                    payload = dict(hookEventName='Stop', conversationId=raw, fullyIdle=True, workspacePaths=[str(self.app)])
                reminder = self.run_hook(command, payload, self.app)
                self.assertIn('receipt', json.dumps(reminder))
                observed = [e for e in self.queued() if e.get('observed') == 'cli' and e['harness'] == client]
                session = hashlib.sha256(json.dumps([grant, raw]).encode()).hexdigest()[:24]
                self.assertEqual([(e['session'], e['project_id']) for e in observed], [(session, grant)])
                if client == 'claude':
                    report = self.cli('session-writes', '--session', raw, '--json', cwd=self.app)
                    self.assertEqual(report.returncode, 0, report.stderr)
                    writes = json.loads(report.stdout)['writes']
                    self.assertEqual([entry['session'] for entry in writes], [session])

    def test_linked_session_that_writes_from_the_vault_root_is_still_that_session(self):
        # #1738: the agent runs `cd <vault>` first, for the grant's namespace and for both clients.
        setup = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'antigravity')
        self.assertEqual(setup.returncode, 0, setup.stderr)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        grant = kapi.read_links(self.state)[0]['id']
        config = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))['beyin-v3-bridge']
        for client, variable in [('claude', 'CLAUDE_CODE_SESSION_ID'), ('antigravity', 'ANTIGRAVITY_CONVERSATION_ID')]:
            with self.subTest(client=client):
                raw, source = client + '-root', 'notes/kok-' + client + '-kaydi.md'
                if client == 'claude':
                    start, stop = self.hook_command('SessionStart'), self.hook_command('Stop')
                    payload = dict(session_id=raw, cwd=str(self.app / 'src'))
                else:
                    start, stop = config['SessionStart'][0]['command'], config['Stop'][0]['command']
                    payload = dict(conversationId=raw, fullyIdle=True, workspacePaths=[str(self.app)],
                                   lastUserInput='başla')
                name = 'hook_event_name' if client == 'claude' else 'hookEventName'
                opened = json.dumps(self.run_hook(start, dict(payload, **{name: 'SessionStart'}), self.app))
                session = hashlib.sha256(json.dumps([grant, raw]).encode()).hexdigest()[:24]
                self.assertIn(session, opened)
                environment = dict(self.env, **{variable: raw})
                note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'],
                                      input=json.dumps({'source': source, 'text': 'project work'}), cwd=self.vault,
                                      env=environment, capture_output=True, text=True, encoding='utf-8', timeout=120)
                self.assertEqual(note.returncode, 0, note.stderr)
                reminder = self.run_hook(stop, dict(payload, **{name: 'Stop'}), self.app)
                self.assertIn(session, json.dumps(reminder))
                receipt = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'receipt', '--harness', client,
                                          '--session', session, '--event-id', 'kok-' + client, '--summary', 'kökten',
                                          '--ref', source, '--json'], cwd=self.vault, env=environment,
                                         capture_output=True, text=True, encoding='utf-8', timeout=120)
                self.assertEqual(receipt.returncode, 0, receipt.stderr)
                self.assertEqual(json.loads(receipt.stdout)['evidence']['status'], 'verified')

    def test_the_next_session_gets_this_projects_receipt_and_no_other_projects_count(self):
        # The user story end to end: link, work, leave a receipt from a subfolder, open a new session.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        (tasks / 'baska.md').write_text('---\nkind: task\nid: baska\ntitle: "Başka müşteri işi"\nstatus: active\n'
                                        'due_at: 2026-01-01\nproject: "Başka"\nowner: user\n---\nGövde\n',
                                        encoding='utf-8', newline='\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1', cwd=str(self.app / 'src'),
                       source='startup')
        text = self.run_hook(self.hook_command(), payload, self.app)['hookSpecificOutput']['additionalContext']
        session = text.split('Receipt session=')[1][:24]
        note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'], env=self.env,
                              input=json.dumps({'source': 'knowledge/concepts/app-karar.md',
                                                'text': '# App kararı\nSQLite seçildi.\n'}),
                              capture_output=True, text=True, encoding='utf-8', cwd=self.app / 'src', timeout=120)
        self.assertEqual(note.returncode, 0, note.stderr)
        receipt = self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', 'r-1',
                           '--summary', 'SQLite seçildi, şema yazıldı', '--ref', 'knowledge/concepts/app-karar.md',
                           '--json', cwd=self.app / 'src')
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.run_hook(self.hook_command('Stop'), dict(payload, hook_event_name='Stop', event_id='e-2', cwd=str(self.app)),
                      self.app)
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                str(self.vault), '--state', str(self.state), '--harness', 'claude', '--drain-queue'],
                               env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(drain.returncode, 0, drain.stderr)
        text = self.run_hook(self.hook_command(), dict(payload, session_id='s-2', event_id='e-3', cwd=str(self.app)),
                             self.app)['hookSpecificOutput']['additionalContext']
        self.assertIn('Son kayit: SQLite seçildi, şema yazıldı', text)
        self.assertNotIn('Başka müşteri', text)
        self.assertNotIn('disinda', text)  # another project's due count stays out of a linked folder
        self.assertEqual(subprocess.run(['git', '-C', str(self.app), 'status', '--porcelain', '--ignored'],
                                        capture_output=True, text=True, check=True).stdout, '')

    def test_durum_lists_links_this_folder_and_clients(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        # KR2 #7: the project-facing durum names only this folder; the inventory is --hepsi.
        other = git_init(self.root / 'gizli müşteri')
        kapi.link(self.vault, self.state, other, confirm=lambda text: 'yes')
        result = self.cli('durum', cwd=self.app / 'src')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(str(other), result.stdout)
        self.assertIn('2 bağlı klasör', result.stdout)
        self.assertIn('Bu klasör: bağlı', result.stdout)
        self.assertIn('Pi', result.stdout)  # the cut surfaces are named
        everything = self.cli('durum', '--hepsi', cwd=self.app)
        self.assertIn('Örnek app: ' + str(self.app) + ' (yerinde)', everything.stdout)
        self.assertIn(str(other), everything.stdout)
        self.assertNotIn(' durum --hepsi', kapi.skill_text(self.vault))
        self.assertIn('Köprü kurulu istemciler: Claude Code', result.stdout)
        data = json.loads(self.cli('durum', '--json', cwd=self.other).stdout)
        self.assertEqual(data['here']['state'], 'none')
        self.assertEqual(data['clients']['claude'], 'mine')
        self.assertEqual(data['delivery'], 'unknown')
        self.assertTrue(self.cli('durum', '--json').stdout.isascii())

    def test_piped_answers_are_utf8_under_a_legacy_windows_code_page(self):
        # Until 3.15 Python gives a Windows pipe the ANSI code page: cp1254 on a Turkish system, cp1252,
        # which has no ş, ı or ğ, on an English one. The beyin-bagla skill has the agent read these
        # answers through such a pipe, without --human.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Çiğdem siparişi ığdır şubesine geçti')

        def run(code_page, *arguments):
            done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], cwd=self.app,
                                  env=dict(self.env, PYTHONIOENCODING=code_page), stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=120)
            return done.returncode, done.stdout, done.stderr

        self.assertIn('Çiğdem siparişi ığdır şubesine geçti', run('utf-8', 'kapi', 'baglam')[1].decode('utf-8'))
        for arguments in (('kapi', 'baglam'), ('kapi', 'baglam', str(self.other)), ('durum',), ('durum', '--json'),
                          ('ayir', str(self.other)), ('bagla', '--help'), ('web', 'durum')):
            expected = run('utf-8', *arguments)
            for code_page in ('cp1254', 'cp1252'):
                with self.subTest(arguments=arguments, code_page=code_page):
                    self.assertEqual(run(code_page, *arguments), expected)

    def test_codex_uses_the_grant_until_unlinked(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'codex').returncode, 0)
        (self.vault / 'projects' / self.app.name).mkdir(parents=True, exist_ok=True)
        kapi.link(self.vault, self.state, self.app, name='Fixture project', confirm=lambda text: 'yes')
        command = self.hook_command(harness='codex')
        payload = dict(hook_event_name='SessionStart', session_id='first', cwd=str(self.app))
        text = self.run_hook(command, payload, self.home)['hookSpecificOutput']['additionalContext']
        self.assertIn('Fixture project', text)
        self.assertNotIn('--project PROJECT', text)
        self.assertEqual(self.queued()[0]['project_id'], kapi.read_links(self.state)[0]['id'])
        self.assertEqual(self.cli('ayir', cwd=self.app / 'src').returncode, 0)
        self.assertEqual(self.run_hook(command, dict(payload, session_id='next'), self.home), {})

    @unittest.skipUnless(shutil.which('node'), 'node is required to execute the OpenCode plugin')
    def test_opencode_plugin_serves_a_linked_project(self):
        from v3_bridge_test import OPENCODE_DRIVER
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'opencode').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        run = subprocess.run([shutil.which('node'), '--input-type=module', '-e', OPENCODE_DRIVER,
                              str(bridge.global_opencode_plugin_path()), str(self.app), str(self.other)],
                             capture_output=True, text=True, encoding='utf-8', env=self.env, cwd=self.home, timeout=HANG_GUARD)
        self.assertEqual(run.returncode, 0, run.stderr)
        output = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertIn('Linked folder', output['allowed'][0]['text'])
        self.assertEqual(output['blocked'], [])
        self.assertEqual({e['project_id'] for e in self.queued()}, {kapi.read_links(self.state)[0]['id']})

    def test_kaldir_removes_exactly_what_kur_wrote(self):
        settings = bridge.global_hook_path('claude')
        settings.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo baska'}]}]},
                                        'theme': 'dark'}), encoding='utf-8')
        foreign = kapi.skill_path('codex')
        foreign.parent.mkdir(parents=True)
        foreign.write_text('kullanıcının kendi skill dosyası\n', encoding='utf-8')
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex', '--json').stdout)
        self.assertEqual([row.get('skill') for row in result['clients']], ['written', 'foreign'])
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        # Asking for help or mistyping an option removes nothing.
        self.assertEqual(self.cli('kapi', 'kaldir', '--help').returncode, 0)
        self.assertEqual(self.cli('kapi', 'kaldir', '--bilinmeyen').returncode, 2)
        self.assertEqual(len(kapi.read_links(self.state)), 1)
        self.assertTrue(kapi.skill_path('claude').exists())
        result = self.cli('kapi', 'kaldir')
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(data, {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo baska'}]}]},
                                'theme': 'dark'})
        self.assertEqual(bridge_commands(bridge.global_hook_path('codex')), [])
        self.assertFalse(kapi.skill_path('claude').exists())
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        self.assertFalse((self.state / kapi.REGISTRY).exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_an_edited_skill_and_a_bridge_with_its_own_roots_stay(self):
        roots = self.root / 'Projelerim'
        roots.mkdir()
        self.bridge_install('claude', roots)
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'claude', '--json').stdout)
        self.assertEqual(result['clients'][0]['hooks'], 'kept')
        # The bridge installed with roots now also serves a folder linked outside them.
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', cwd=str(self.app), source='startup')
        self.assertIn('Linked folder', self.run_hook(self.hook_command(), payload, self.app)
                      ['hookSpecificOutput']['additionalContext'])
        skill = kapi.skill_path('claude')
        skill.write_text(skill.read_text(encoding='utf-8') + '\nbenim notum\n', encoding='utf-8')
        result = self.cli('kapi', 'kaldir', '--json')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'uninstalled')
        self.assertIn('--project-root', bridge._decoded_command(self.hook_command()))
        self.assertIn('benim notum', skill.read_text(encoding='utf-8'))

    def test_another_vaults_bridge_is_left_alone(self):
        second = self.root / 'İkinci Kasa'
        second.mkdir()
        second_state = self.root / 'state-2'
        self.assertEqual(install(second, second_state, self.env).returncode, 0)
        roots = self.root / 'Projelerim'
        roots.mkdir()
        self.bridge_install('codex', roots, vault=second)
        before = bridge.global_hook_path('codex').read_bytes()
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'codex', '--json').stdout)
        self.assertEqual(result['clients'], [{'harness': 'codex', 'hooks': 'other'}])
        self.assertEqual(bridge.global_hook_path('codex').read_bytes(), before)
        self.assertFalse(kapi.skill_path('codex').exists())

    def test_reusing_a_bridge_pins_its_profile_without_owning_its_hooks(self):
        self.bridge_install('claude', self.other)
        settings = bridge.global_hook_path('claude')
        before = settings.read_bytes()
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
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
        self.assertEqual(self.cli('kapi', 'kaldir').returncode, 0)
        self.assertFalse(skill.exists())
        self.assertEqual(settings.read_bytes(), before)
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_busy_skill_can_be_removed_on_the_next_uninstall(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'codex').returncode, 0)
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
        self.assertEqual(self.cli('kapi', 'kaldir').returncode, 0)
        self.assertFalse(skill.exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_installed_skill_asks_before_an_unlinked_session_writes_to_the_vault(self):
        # A session with no folder learned the vault command from this global skill and answered a
        # request for a handoff note by writing cards, notes and a receipt into the vault (#1529).
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        text = kapi.skill_path('claude').read_text(encoding='utf-8')
        self.assertIn('yazma izni vermez', text)
        self.assertIn('Klasör bağlı değilse ya da sohbetin klasörü yoksa', text)
        self.assertIn('yazmadan önce kullanıcıya sor', text)
        self.assertIn('metni sohbette ver', text)

    def test_skill_refresh_can_retry_after_a_write_error(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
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
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        for name in (kapi.RECORD, kapi.REGISTRY):
            with self.subTest(name=name):
                file = self.state / name
                saved = file.read_bytes()
                newer = dict(json.loads(saved), schema=kapi.SCHEMA + 1)
                file.write_text(json.dumps(newer), encoding='utf-8')
                result = self.cli('kapi', 'kaldir', '--json')
                self.assertEqual(result.returncode, 1)
                self.assertEqual(json.loads(result.stdout)['error'], 'too_new')
                self.assertEqual(json.loads(file.read_bytes()), newer)
                self.assertTrue(kapi.skill_path('claude').exists())
                self.assertTrue(bridge_commands(bridge.global_hook_path('claude')))
                file.write_bytes(saved)

    def test_antigravity_serves_a_linked_folder_only_when_every_workspace_agrees(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'antigravity').returncode, 0)
        self.assertFalse(bridge.global_gemini_md_path().exists())  # no pointer, no vault path in it
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        config = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))['beyin-v3-bridge']
        start = config['SessionStart'][0]['command']
        self.assertNotIn('--project-root', bridge.hook_arguments(start))
        base = dict(conversationId='agy-1', workspacePaths=[str(self.app / 'src')], lastUserInput='ilk',
                    hookEventName='SessionStart')
        self.assertIn('Linked folder', self.run_hook(start, base, self.home)['injectSteps'][0]['ephemeralMessage'])
        mixed = dict(base, conversationId='agy-2', workspacePaths=[str(self.app), str(self.other)])
        self.assertEqual(self.run_hook(start, mixed, self.home), {})
        # KR1 #7: a legacy root must cover every workspace too, not only the first one.
        roots = self.root / 'Projelerim'
        (roots / 'a').mkdir(parents=True)
        self.bridge_install('antigravity', roots)
        start = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))[
            'beyin-v3-bridge']['SessionStart'][0]['command']
        legacy = dict(base, conversationId='agy-3', workspacePaths=[str(roots / 'a'), str(self.other)])
        self.assertEqual(self.run_hook(start, legacy, self.home), {})
        alone = dict(base, conversationId='agy-4', workspacePaths=[str(roots / 'a')])
        self.assertIn('injectSteps', self.run_hook(start, alone, self.home))

    def receipt_in(self, folder, session_text, summary):
        session = session_text.split('Receipt session=')[1][:24]
        note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'], env=self.env,
                              input=json.dumps({'source': 'knowledge/concepts/' + summary[:6] + '.md',
                                                'text': '# Not\n' + summary + '\n'}),
                              capture_output=True, text=True, encoding='utf-8', cwd=folder, timeout=120)
        self.assertEqual(note.returncode, 0, note.stderr)
        result = self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', summary[:6],
                          '--summary', summary, '--ref', 'knowledge/concepts/' + summary[:6] + '.md', '--json', cwd=folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                str(self.vault), '--state', str(self.state), '--harness', 'claude', '--drain-queue'],
                               env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(drain.returncode, 0, drain.stderr)

    def start_text(self, folder, session):
        payload = dict(hook_event_name='SessionStart', session_id=session, event_id=session, cwd=str(folder),
                       source='startup')
        result = self.run_hook(self.hook_command(), payload, folder)
        return result['hookSpecificOutput']['additionalContext'] if result else ''

    def test_explicit_context_follows_two_independent_repositories(self):
        git_init(self.other)
        dirty = self.other / 'not-yayımlanmadı.md'
        dirty.write_bytes(b'uncommitted work')
        git_status = ['git', '-C', str(self.other), 'status', '--porcelain']
        before_dirty = subprocess.check_output(git_status)
        self.assertTrue(before_dirty)
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        installed_skill = kapi.skill_path('claude').read_text(encoding='utf-8')
        self.assertIn('kapi baglam', installed_skill)
        self.assertIn('bu projenin son oturum özetini', installed_skill.split('---')[1])
        bridge.save_project_context(self.state, True)
        for folder, summary in ((self.app, 'MAGAZA kararı'), (self.other, 'ODEME kararı')):
            kapi.link(self.vault, self.state, folder, confirm=lambda text: 'yes')
            empty = self.cli('kapi', 'baglam', '--json', cwd=folder)
            self.assertEqual(json.loads(empty.stdout)['status'], 'empty', empty.stderr)
            self.receipt_in(folder, self.start_text(folder, summary[:5]), summary)

        # Refresh an existing installation with two populated grants.
        before = (self.state / kapi.REGISTRY).read_bytes()
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        self.assertEqual((self.state / kapi.REGISTRY).read_bytes(), before)

        def context(*args, cwd=None):
            result = self.cli('kapi', 'baglam', *args, '--json', cwd=cwd)
            return json.loads(result.stdout)

        self.assertIn('MAGAZA', context(cwd=self.app / 'src')['context'])
        selected = context(str(self.other), cwd=self.vault)
        self.assertIn('ODEME', selected['context'])
        self.assertNotIn('MAGAZA', selected['context'])
        worktree = self.root / 'ikinci çalışma'
        subprocess.run(['git', '-C', str(self.app), 'worktree', 'add', '--detach', str(worktree)],
                       check=True, capture_output=True)
        self.assertIn('MAGAZA', context(cwd=worktree)['context'])
        # A session in the worktree leaves its own receipt; the project's next session anywhere sees it.
        first, second = (re.search(r'Receipt session=([0-9a-f]{24})', self.start_text(folder, session))[1]
                         for folder, session in ((self.app, 'ana'), (worktree, 'agac')))
        self.assertNotEqual(first, second)
        self.receipt_in(worktree, self.start_text(worktree, 'agac'), 'AGAC kararı')
        self.assertIn('AGAC', context(cwd=self.app)['context'])
        self.assertNotIn('AGAC', context(cwd=self.other)['context'])
        selected = context(cwd=self.other)
        self.assertEqual(self.cli('ayir', cwd=self.app / 'src').returncode, 0)
        self.assertEqual(context(cwd=worktree)['error'], 'not_linked')
        self.assertEqual(context(cwd=self.app)['error'], 'not_linked')
        self.assertEqual(context(cwd=self.other), selected)
        bridge.save_project_context(self.state, False)
        self.assertEqual(context(cwd=self.other)['status'], 'disabled')
        self.assertEqual(subprocess.check_output(git_status), before_dirty)
        self.assertEqual(dirty.read_bytes(), b'uncommitted work')
        for folder in (self.app, worktree):
            self.assertEqual(subprocess.check_output(['git', '-C', str(folder), 'status', '--porcelain']), b'')

    def test_the_grant_fixes_what_is_shared_until_the_person_links_again(self):
        # KR1 #3: a link approved without the project block never receives it.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertFalse(kapi.read_links(self.state)[0]['summary'])
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Eski karar burada')
        bridge.save_project_context(self.state, True)
        self.assertNotIn('Project context', self.start_text(self.app, 's-2'))

    def test_a_relinked_grant_never_sees_the_previous_grants_receipt(self):
        # KR2 #1, the reviewer's sequence on the installed hook: receipt under grant A, unlink,
        # replace the checkout, link again, resume the same client session, then a fresh session.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.receipt_in(self.app, self.start_text(self.app, 'S'), 'MUSTERI_A_KARARI')
        self.assertIn('MUSTERI_A_KARARI', self.start_text(self.app, 'same-grant'))  # continuity inside a grant
        kapi.unlink(self.state, self.app)
        self.app.rename(self.app.with_name('müşteri a'))
        git_init(self.app)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        stop = dict(hook_event_name='Stop', session_id='S', event_id='S-stop', cwd=str(self.app))
        self.run_hook(self.hook_command('Stop'), stop, self.app)
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                str(self.vault), '--state', str(self.state), '--harness', 'claude', '--drain-queue'],
                               env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(drain.returncode, 0, drain.stderr)
        text = self.start_text(self.app, 'NEW')
        self.assertIn('Linked folder', text)
        self.assertNotIn('MUSTERI_A_KARARI', text)

    def test_the_project_block_is_the_grants_own_receipt_and_is_sent_whole(self):
        # KR2 #2: delivery re-ran a selector with a smaller budget and showed a task the window had
        # omitted. Now the block has no tasks, is rendered once at one cap, and is sent whole or not.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        (tasks / 'gorev.md').write_text('---\nkind: task\nid: gorev\ntitle: "AYNI_ADLI_GOREV"\nstatus: active\n'
                                        'due_at: 2026-01-01\nproject: "Örnek app"\nowner: user\n---\nGövde\n',
                                        encoding='utf-8', newline='\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Kendi özetim')
        link = kapi.read_links(self.state)[0]
        block = kapi.project_block(self.vault, self.state, link)
        self.assertIn('Kendi özetim', block)
        text = self.start_text(self.app, 's-2')
        self.assertTrue(text.endswith('\n\n' + block), text[-300:])
        self.assertNotIn('AYNI_ADLI_GOREV', text)

    def test_a_long_turkish_name_keeps_the_startup_note(self):
        # KR2 #13: an 80-letter Ş name was escaped to 480 characters and the whole note was dropped.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, name='Ş' * 80, confirm=lambda text: 'yes')
        text = self.start_text(self.app, 's-1')
        self.assertIn('Ş' * 80, text)
        self.assertLessEqual(len(text), 1500)

    def test_pi_does_not_serve_kapi_links_in_this_release(self):
        # KR2 #6: the Pi route is cut; its own --beyin-project-root roots are a separate grant.
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        payload = dict(hook_event_name='SessionStart', session_id='p-1', cwd=str(self.app))
        result = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_bridge.py'), '--vault',
                                 str(self.vault), '--state', str(self.state), '--harness', 'pi'],
                                input=json.dumps(payload), env=self.env, capture_output=True, text=True,
                                encoding='utf-8', cwd=self.app, timeout=HANG_GUARD)
        self.assertEqual((result.returncode, json.loads(result.stdout)), (0, {}))

    def test_ayir_and_durum_say_when_a_bridge_root_still_serves_the_folder(self):
        # KR1 #2, the other half: an existing --project-root keeps serving the folder after ayir.
        roots = self.root / 'kod'
        self.bridge_install('claude', roots)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        result = self.cli('ayir', cwd=self.app / 'src')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('köprüsünün kendi proje kökü bu klasörü kapsıyor', result.stdout)
        self.assertIn('beyin.py bridge --harness claude --uninstall', result.stdout)
        self.assertIn(str(roots), result.stdout)
        self.assertEqual(json.loads(self.cli('durum', '--json').stdout)['here']['still_served_by'], [['claude', str(roots)]])
        self.assertIn('Beyin bridge active', self.start_text(self.app, 's-1'))  # what ayir said is true

    def test_a_deleted_bridge_root_does_not_silence_linked_folders(self):
        # KR1 #11
        gone = self.root / 'silinecek'
        gone.mkdir()
        self.bridge_install('claude', gone)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        shutil.rmtree(gone)
        self.assertIn('Linked folder', self.start_text(self.app, 's-1'))

    def test_kaldir_takes_no_client_option_and_removes_nothing_when_asked_wrong(self):
        # KR1 #9: `kapi kaldir --istemci claude` parsed and removed every client and every link.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertEqual(self.cli('kapi', 'kaldir', '--istemci', 'claude').returncode, 2)
        self.assertEqual(len(kapi.read_links(self.state)), 1)
        self.assertTrue(bridge_commands(bridge.global_hook_path('codex')))

    def test_kaldir_never_guesses_another_client_config_folder(self):
        # KR1 #10: kur with CLAUDE_CONFIG_DIR, kaldir without it must keep the record and say so.
        custom = self.root / 'özel claude'
        custom.mkdir()
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(custom)):
            env = dict(self.env, CLAUDE_CONFIG_DIR=str(custom))
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                    env=env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stderr)
        settings = custom / 'settings.json'
        self.assertTrue(bridge_commands(settings))
        result = self.cli('kapi', 'kaldir')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('kısmen kaldırıldı', result.stdout)
        self.assertIn('başka bir ayar klasörüyle', result.stdout)
        self.assertTrue(bridge_commands(settings))
        self.assertTrue((self.state / kapi.RECORD).exists())
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'kapi', 'kaldir'],
                                env=dict(self.env, CLAUDE_CONFIG_DIR=str(custom)), capture_output=True, text=True,
                                encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(bridge_commands(settings), [])
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_copied_vault_cannot_take_over_the_originals_kapi(self):
        # KR1 #5: a copy that keeps the original's state pin must not repoint its hooks and skill.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        before = bridge.global_hook_path('claude').read_bytes()
        copy = self.root / 'Kopya Kasa'
        shutil.copytree(self.vault, copy, symlinks=True)
        result = subprocess.run([sys.executable, str(copy / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 1)
        self.assertIn('başka bir kasaya ait', result.stderr)
        self.assertEqual(bridge.global_hook_path('claude').read_bytes(), before)
        self.assertNotIn(str(copy), kapi.skill_path('claude').read_text(encoding='utf-8'))
        # A move (the original folder is gone) refreshes the hooks and the skill.
        shutil.rmtree(self.vault)
        result = subprocess.run([sys.executable, str(copy / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(copy / 'beyin.py'), kapi.skill_path('claude').read_text(encoding='utf-8'))
        self.assertIn(str(copy), decoded(bridge.global_hook_path('claude')))

    def test_a_copied_vault_changes_nothing_through_any_command(self):
        # KR2 #4: kur from a copy was refused, but kaldir (and ayir, bagla) from it went through.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        before = (bridge.global_hook_path('claude').read_bytes(), (self.state / kapi.REGISTRY).read_bytes())
        copy = self.root / 'Kopya Kasa'
        shutil.copytree(self.vault, copy, symlinks=True)
        for arguments in (('kapi', 'kaldir'), ('ayir',)):
            result = subprocess.run([sys.executable, str(copy / 'beyin.py'), *arguments], env=self.env, cwd=self.app,
                                    capture_output=True, text=True, encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 1, arguments)
            self.assertIn('başka bir kasaya ait', result.stderr)
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(copy, self.state, self.other, confirm=no_window)
        self.assertEqual(caught.exception.code, 'other_vault')
        self.assertEqual((bridge.global_hook_path('claude').read_bytes(), (self.state / kapi.REGISTRY).read_bytes()), before)

    def test_a_home_checkout_that_tracks_the_vault_is_refused(self):
        # KR2 #5: the dotfiles fallback won even when that repository holds the vault.
        home_vault = self.home / 'kasa'
        home_vault.mkdir()
        home_state = self.root / 'state-home'
        self.assertEqual(install(home_vault, home_state, self.env).returncode, 0)
        git_init(self.home)
        job = self.home / 'iş'
        job.mkdir()
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(home_vault, home_state, job, confirm=no_window)
        self.assertEqual(caught.exception.code, 'refused')

    def test_a_second_client_profile_is_refused_and_unreadable_settings_stay_recorded(self):
        # KR2 #8
        first, second = self.root / 'profil A', self.root / 'profil B'
        first.mkdir()
        second.mkdir()

        def run(profile, *arguments):
            return subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments],
                                  env=dict(self.env, CLAUDE_CONFIG_DIR=str(profile)), capture_output=True, text=True,
                                  encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(run(first, 'kapi', 'kur', '--istemci', 'claude').returncode, 0)
        result = json.loads(run(second, 'kapi', 'kur', '--istemci', 'claude', '--json').stdout)
        self.assertEqual(result['clients'][0]['hooks'], 'other_profile')
        self.assertFalse((second / 'settings.json').exists())
        settings = first / 'settings.json'
        good = settings.read_bytes()
        settings.write_text('{ bozuk', encoding='utf-8')
        result = run(first, 'kapi', 'kaldir', '--json')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout)['status'], 'partial')
        self.assertTrue((self.state / kapi.RECORD).exists())  # the entry was not verified, so it stays
        settings.write_bytes(good)
        self.assertEqual(run(first, 'kapi', 'kaldir').returncode, 0)
        self.assertEqual(bridge_commands(settings), [])
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_bridge_running_another_script_is_reported_not_promised(self):
        # KR2 #9: a bridge installed from a source checkout never reads links; kur said "kept".
        roots = self.root / 'Projelerim'
        roots.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', [roots])  # the repo's script, not the vault's
        run = self.cli('kapi', 'kur', '--istemci', 'claude', '--json')
        result = json.loads(run.stdout)
        self.assertEqual((run.returncode, result['status']), (1, 'unavailable'))
        self.assertEqual(result['clients'], [{'harness': 'claude', 'hooks': 'other_script'}])
        self.assertFalse(kapi.skill_path('claude').exists())
        self.assertEqual(json.loads(self.cli('durum', '--json').stdout)['clients']['claude'], 'other_script')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertEqual(self.start_text(self.app, 'linked-only'), '')
        self.assertIn('Beyin bridge active', self.start_text(roots, 'explicit-root'))

    def test_a_removed_python_is_named_and_not_called_installed(self):
        gone = self.root / 'silinen venv/bin/python3'

        def by_the_removed_python(*arguments):
            done = run_as_python(gone, self.vault / 'beyin.py', arguments, self.app, self.env)
            self.assertEqual(done.returncode, 0, done.stderr)
        clients = ['--istemci', 'claude', '--istemci', 'opencode']
        by_the_removed_python('kapi', 'kur', *clients)
        shown = json.loads(self.cli('durum', '--json').stdout)['clients']
        self.assertEqual((shown['claude'], shown['opencode']), ('python_missing', 'python_missing'))
        text = self.cli('durum').stdout
        self.assertIn('Köprü komutundaki Python artık yok: Claude Code, OpenCode.', text)
        self.assertNotIn('Köprü kurulu istemciler: Claude Code', text)
        self.assertEqual(self.cli('kapi', 'kur', *clients).returncode, 0)  # the repair the text names
        shown = json.loads(self.cli('durum', '--json').stdout)['clients']
        self.assertEqual((shown['claude'], shown['opencode']), ('mine', 'mine'))
        # kur does not rewrite a bridge with project roots of its own, so it must not call it kept.
        by_the_removed_python('bridge', '--harness', 'codex', '--project-root', self.other, '--install')
        run = self.cli('kapi', 'kur', '--istemci', 'codex', '--json')
        self.assertEqual((run.returncode, json.loads(run.stdout)['clients']),
                         (1, [{'harness': 'codex', 'hooks': 'python_missing'}]))

    def test_two_windows_for_one_folder_cannot_overwrite_each_other(self):
        # KR2 #11
        def inner(text):
            kapi.link(self.vault, self.state, self.app, name='B', confirm=lambda text: 'yes')
            return 'yes'
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, self.app, name='A', confirm=inner)
        self.assertEqual(caught.exception.code, 'changed')
        self.assertEqual([link['project'] for link in kapi.read_links(self.state)], ['B'])

    def test_unlinking_a_missing_folder_needs_the_recorded_spelling(self):
        # KR2 #12: without the folder, only the exact recorded path removes a grant.
        import unicodedata
        nfc = self.root / unicodedata.normalize('NFC', 'çalış')
        nfc.mkdir()
        kapi.link(self.vault, self.state, nfc, confirm=lambda text: 'yes')
        shutil.rmtree(nfc)
        other_form = str(self.root / unicodedata.normalize('NFD', 'çalış'))
        self.assertEqual(kapi.unlink(self.state, other_form)['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, nfc)['status'], 'unlinked')


class PipedOutputTest(Base):
    def test_piped_text_is_utf8_whatever_the_code_page(self):
        vault = self.root / 'Beyin'
        vault.mkdir()
        installed = install(vault, self.root / 'state', self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        env = dict(self.env, PYTHONIOENCODING='cp1252')
        for arguments, stream in ((['durum'], 'stdout'), (['bagla', str(self.root / 'ışık yok')], 'stderr')):
            with self.subTest(command=arguments[0]):
                result = subprocess.run([sys.executable, str(vault / 'beyin.py'), *arguments], env=env,
                                        capture_output=True, cwd=str(vault), timeout=120, stdin=subprocess.DEVNULL)
                text = getattr(result, stream).decode('utf-8')
                self.assertIn('Kapı' if stream == 'stdout' else 'ışık yok', text)


class KurHumanErrorTest(unittest.TestCase):
    def lines(self, error):
        result = {'clients': [{'harness': 'claude', 'hooks': 'error', 'error': error}]}
        return '\n'.join(kapi._lines('kur', result))

    def test_windows_owner_mismatch_names_the_cause_and_the_fix(self):
        text = self.lines('Windows replacement has a different owner than the source; source preserved.')
        self.assertIn('kancalar yazılamadı', text)
        self.assertIn('icacls "<dosya>" /setowner <kullanıcı>', text)

    def test_other_errors_are_not_given_the_owner_hint(self):
        text = self.lines('Windows replacement has different access metadata; source preserved')
        self.assertIn('kancalar yazılamadı', text)
        self.assertNotIn('icacls', text)


class WindowProviderTest(unittest.TestCase):
    def test_linux_uses_only_the_system_dialog_helpers(self):
        # KR1 #4: a zenity found through the caller's PATH (a project's bin folder) could answer
        # without showing anything. Nothing is run for real here.
        calls = []

        def fake_run(argv, **options):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 3 if len(calls) == 1 else 0, b'', b'')
        with ScratchDirectory() as folder:
            fake = Path(folder) / 'zenity'
            fake.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
            fake.chmod(0o755)
            with patch.object(kapi, '_run', side_effect=fake_run), patch.object(kapi.sys, 'platform', 'linux'), \
                    patch.object(kapi.os, 'name', 'posix'), \
                    patch.dict(os.environ, DISPLAY=':0', PATH=folder + os.pathsep + os.environ.get('PATH', '')), \
                    patch.object(kapi.os.path, 'isfile', side_effect=lambda path: False):
                self.assertEqual(kapi.ask_window('metin'), 'unavailable')
        self.assertEqual(len(calls), 1)  # only the Tk child; the PATH zenity never ran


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


class UpdateNoticeTest(unittest.TestCase):
    """KR1 #13 in the offline update style: a notice condition that cannot be evaluated after the
    journal is applied must not turn the finished update into an error."""

    def test_an_unevaluable_bridge_condition_leaves_the_update_successful(self):
        import importlib.util
        from v3_package_helpers import build_package, isolated_env, rewrite_zip
        spec = importlib.util.spec_from_file_location('beyin_v3_update_kapi_subject', SCRIPTS / 'beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        with ScratchDirectory(ignore_cleanup_errors=True) as folder:
            base = Path(folder).resolve()
            vault, state = base / 'Vault', base / 'state'
            vault.mkdir()
            env = isolated_env(base / 'home')
            self.assertEqual(install(vault, state, env).returncode, 0)
            package = build_package(base / 'release.zip', '3.0.1', env)
            steps = [{'id': 'kopru', 'text': 'Köprü notu', 'condition': 'bridge_installed'},
                     {'id': 'hep', 'text': 'Her zaman', 'condition': 'always'}]

            def add_steps(files):
                files['after-update.json'] = json.dumps(steps).encode()
                manifest = json.loads(files['manifest.json'])
                manifest['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
                files['manifest.json'] = json.dumps(manifest).encode()
            package = rewrite_zip(package, base / 'steps.zip', add_steps)
            with patch.dict(sys.modules, {'beyin_v3_bridge': None}):  # the import fails, as for a bare loader
                result = updater.update(vault, state, package)
            self.assertEqual(result['status'], 'updated')
            self.assertEqual([step['id'] for step in result['after_update_steps']], ['hep'])
            self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')


@unittest.skipUnless(os.environ.get('BEYIN_TEST_PENCERE') == '1', 'opens a real window; set BEYIN_TEST_PENCERE=1')
class RealWindowTest(unittest.TestCase):
    def test_the_real_window_answers(self):
        # Click "Vazgeç": the answer must be "no". Nothing is linked by this test.
        self.assertEqual(kapi.ask_window('Test penceresi: lütfen Vazgeç düğmesine bas.\nHiçbir şey bağlanmaz.'), 'no')


if __name__ == '__main__':
    unittest.main()
