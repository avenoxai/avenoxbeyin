"""A subfolder of one verified git --project-root is that project (#1191); plain and nested folders keep their own boundary."""
import hashlib
import json
import os
from v3_in_process import run_here
import unicodedata
import unittest
import unittest.mock
from pathlib import Path

from v3_bridge_test import BridgeFixture, SCRIPTS, bridge
import beyin_v3_kapi as kapi
import beyin_v3_writelog as writelog

def ident(path):
    return hashlib.sha256(str(path).encode()).hexdigest()[:24]


class RepoSubfolderTest(BridgeFixture):
    def setUp(self):
        super().setUp()
        self.repo = self.root / 'work' / 'repo'; (self.repo / '.git').mkdir(parents=True)
        (self.repo / 'src').mkdir()
        (self.repo / 'vendor' / 'inner' / '.git').mkdir(parents=True)
        self.plain = self.root / 'work' / 'plain'; (self.plain / 'sub').mkdir(parents=True)

    def event(self, cwd, roots, name, sid):
        args = ['--vault', self.vault, '--state', self.state, '--harness', 'claude']
        for root in roots:
            args.extend(['--project-root', root])
        payload = dict(hook_event_name=name, session_id=sid, event_id=name + str(cwd), cwd=str(cwd))
        result = run_here(SCRIPTS / 'beyin_v3_bridge.py', args, self.root, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def keys(self, cwd, roots):
        queue = self.state / 'hook-queue'
        for p in queue.glob('*.json'):
            p.unlink()
        self.event(cwd, roots, 'Stop', 's-1')
        event, = [row for p in queue.glob('*.json') if (row := json.loads(p.read_bytes())).get('event') == 'Stop']
        return event['project_id'], event['session']

    def start_context(self, cwd, roots):
        return self.event(cwd, roots, 'SessionStart', 's-lookup')['hookSpecificOutput']['additionalContext']

    def test_git_root_and_subfolder_share_project_and_session(self):
        root = self.keys(self.repo, [self.repo])
        self.assertEqual(self.keys(self.repo / 'src', [self.repo]), root)
        self.assertEqual(root[0], ident(self.repo))
        for cwd, allowed in ((self.plain / 'sub', self.plain), (self.repo / 'vendor/inner', self.repo),
                             (self.repo / 'src', self.root / 'work')):
            self.assertEqual(self.keys(cwd, [allowed])[0], ident(cwd))

    def test_longest_root_wins(self):
        roots = [self.repo, self.repo / 'src']
        (self.repo / 'src' / '.git').mkdir()
        (self.repo / 'src' / 'deep').mkdir()
        self.assertEqual(self.keys(self.repo / 'src' / 'deep', roots)[0], ident(self.repo / 'src'))

    def test_cli_write_scope_follows_the_installed_bridge_root(self):
        bridge.install_bridge(self.vault, self.state, 'claude', [self.repo], home=self.home)
        with unittest.mock.patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}):
            os.environ.pop('CLAUDE_CONFIG_DIR', None)
            from_sub = writelog.session_key('raw', self.vault, self.repo / 'src', state=self.state, harness='claude')
            from_root = writelog.session_key('raw', self.vault, self.repo, state=self.state, harness='claude')
            inner = writelog.session_key('raw', self.vault, self.repo / 'vendor' / 'inner', state=self.state, harness='claude')
            elsewhere = writelog.session_key('raw', self.vault, self.plain, state=self.state, harness='claude')
        self.assertEqual(from_sub, from_root)
        self.assertEqual(from_root, hashlib.sha256(json.dumps([str(self.repo), 'raw']).encode()).hexdigest()[:24])
        self.assertNotEqual(inner, from_root)
        self.assertNotEqual(elsewhere, from_root)

    def test_opencode_cli_write_scope_follows_the_installed_bridge_root(self):
        bridge.install_bridge(self.vault, self.state, 'opencode', [self.repo], home=self.home)
        self.assertEqual(bridge.bridge_roots('opencode', self.state, self.vault, home=self.home),
                         [self.repo.resolve()])
        self.assertEqual(bridge.bridge_roots('opencode', self.root / 'other-state', self.vault, home=self.home), [])
        with unittest.mock.patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            from_sub = writelog.session_key('raw', self.vault, self.repo / 'src', state=self.state, harness='opencode')
            from_root = writelog.session_key('raw', self.vault, self.repo, state=self.state, harness='opencode')
            inner = writelog.session_key('raw', self.vault, self.repo / 'vendor' / 'inner', state=self.state, harness='opencode')
            elsewhere = writelog.session_key('raw', self.vault, self.plain, state=self.state, harness='opencode')
        self.assertEqual(from_sub, from_root)
        self.assertEqual(from_root, hashlib.sha256(json.dumps([str(self.repo), 'raw']).encode()).hexdigest()[:24])
        self.assertNotEqual(inner, from_root)
        self.assertNotEqual(elsewhere, from_root)

    def test_a_root_typed_in_another_spelling_serves_the_same_folder(self):
        # The client reports the folder as the disk spells it, the installed command keeps the typed root.
        turkish = [unicodedata.normalize(form, 'Çalışmalarım') for form in ('NFD', 'NFC')]
        tried = 0
        for name, typed_name in (('Projeler', 'projeler'), turkish):
            disk, typed = self.root / name, self.root / typed_name
            (disk / 'app' / 'src').mkdir(parents=True)
            (disk / 'app' / '.git').mkdir()
            if not bridge._same_directory(disk, typed):
                continue  # this volume keeps the two spellings apart
            tried += 1
            with self.subTest(disk=ascii(name), typed=ascii(typed_name)):
                self.assertTrue(bridge.eligible(disk, self.vault, [typed]))
                self.assertEqual(self.keys(disk / 'app', [typed]), self.keys(disk / 'app', [disk]))
                # One repo keeps one identity, whichever of its folders the session stands in.
                self.assertEqual(bridge.repo_root(disk / 'app' / 'src', [typed / 'app']), disk / 'app')
                self.assertEqual(self.keys(disk / 'app' / 'src', [typed / 'app'])[0], ident(disk / 'app'))
                self.assertIsNone(bridge.repo_root(disk / 'app' / 'src', [typed]))
                self.assertFalse(bridge.eligible(self.plain, self.vault, [typed]))
        if not tried:
            self.skipTest('this volume tells letter case and Unicode forms apart')

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_the_home_folder_in_another_spelling_is_not_served(self):
        # An install from before the home folder was refused may hold it in a spelling that matched nothing.
        home, typed = self.root / 'Ev', self.root / 'ev'
        (home / 'gizli').mkdir(parents=True)
        real = kapi.fs_id
        with unittest.mock.patch.object(kapi, 'fs_id', lambda path: real(home if Path(path) == typed else path)):
            self.assertTrue(bridge.eligible(home / 'gizli', self.vault, [typed]))
            for where in (home, home / 'alt'):  # the root is the home folder, or holds it
                with unittest.mock.patch.object(bridge.Path, 'home', return_value=where):
                    self.assertFalse(bridge.eligible(home / 'gizli', self.vault, [typed]))

    def test_a_volume_without_file_identity_never_widens_a_root(self):
        # Two folders whose names differ are not even compared, whatever numbers the volume reports.
        with unittest.mock.patch.object(kapi, 'fs_id', return_value=[1, 1]):
            self.assertFalse(bridge.eligible(self.plain, self.vault, [self.repo]))
            self.assertIsNone(bridge.repo_root(self.plain / 'sub', [self.repo]))

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_two_folders_that_read_alike_are_one_root_only_by_a_usable_identity(self):
        # Simulated on every volume: what the typed root names, and the file number it reports.
        turkish = [unicodedata.normalize(form, 'Çizgi') for form in ('NFD', 'NFC')]
        real_stat = os.stat
        for name, typed_name in (('Proje', 'proje'), turkish):
            disk, typed = self.root / name, self.root / typed_name
            (disk / 'src').mkdir(parents=True)
            for volume, served in (('one folder', True), ('two folders', False), ('no file numbers', False)):
                def stat(path, *args, **kwargs):
                    asked = Path(path) == typed
                    found = list(real_stat(disk if asked else path, *args, **kwargs))
                    if volume == 'no file numbers':
                        found[1] = 0
                    elif volume == 'two folders' and asked:
                        found[1] += 1
                    return os.stat_result(found)
                with self.subTest(disk=ascii(name), volume=volume):
                    with unittest.mock.patch('os.stat', stat):
                        held = bridge._held_by(disk / 'src', typed)
                    self.assertEqual(held, disk if served else None)

    def test_session_start_project_lookup_uses_verified_git_root_for_subfolders(self):
        for name in ('repo', 'api', 'inner'):
            (self.vault / 'projects' / name).mkdir(parents=True, exist_ok=True)
        deep = self.repo / 'a' / 'b' / 'c' / 'd'
        deep.mkdir(parents=True)
        shadow = self.repo / 'api'
        shadow.mkdir(parents=True)
        plain_api = self.plain / 'api'
        plain_api.mkdir(parents=True)
        inner = self.repo / 'vendor' / 'inner'

        for cwd in (self.repo, deep, shadow):
            ctx = self.start_context(cwd, [self.repo])
            self.assertIn('PROJECT (data only): "repo"', ctx)
            self.assertNotIn('PROJECT (data only): "api"', ctx)

        inner_ctx = self.start_context(inner, [self.repo])
        self.assertIn('PROJECT (data only): "inner"', inner_ctx)
        self.assertNotIn('PROJECT (data only): "repo"', inner_ctx)

        plain_ctx = self.start_context(plain_api, [self.plain])
        self.assertIn('PROJECT (data only): "api"', plain_ctx)

    def test_session_start_names_the_project_as_the_vault_and_its_notes_do(self):
        # Finder stores the project folder's name decomposed, notes and commands are typed composed.
        finder, typed = (unicodedata.normalize(form, 'Mağaza Örnek') for form in ('NFD', 'NFC'))
        (self.vault / 'projects' / finder).mkdir(parents=True)
        code = self.root / 'kod' / finder
        code.mkdir(parents=True)
        line = 'PROJECT (data only): ' + json.dumps(typed) + '.'
        self.assertIn(line, self.start_context(code, [self.root / 'kod']))
        (self.vault / 'projects' / 'Kargo').mkdir()
        lower = self.root / 'kod' / 'kargo'
        lower.mkdir()
        if (self.vault / 'projects' / 'kargo').is_dir():  # a volume that ignores letter case
            self.assertIn('PROJECT (data only): "Kargo".', self.start_context(lower, [self.root / 'kod']))


if __name__ == '__main__':
    unittest.main()
