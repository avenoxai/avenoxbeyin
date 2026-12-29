"""Global bridge writers: hooks left behind by a removed vault fail open, GEMINI.md is never torn.

Every client settings file lives in an isolated home; nothing touches the user's own settings."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unicodedata
import unittest
from unittest.mock import patch

from v3_bridge_test import BridgeFixture, SCRIPTS, bridge
from v3_in_process import install_here, run_here
import beyin_v3_kapi as kapi
import beyin_v3_writelog as writelog


class GlobalBridgeWritersTest(BridgeFixture):
    def setUp(self):
        super().setUp()
        self.elsewhere = self.root / 'elsewhere'
        self.elsewhere.mkdir()

    def install_from_vault(self, harness):
        script = self.vault / '.claude/scripts/beyin_v3_bridge.py'
        args = ['--vault', self.vault, '--state', self.state, '--harness', harness,
                '--project-root', self.project, '--install']
        result = run_here(script, args, self.root, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def bridge_commands(self, harness):
        data = json.loads(bridge.global_hook_path(harness, home=self.home).read_text(encoding='utf-8'))
        events = data.get('beyin-v3-bridge' if harness == 'antigravity' else 'hooks', {})
        found = []
        for event, groups in events.items():
            for group in groups:
                for handler in group.get('hooks', [group]):
                    if 'beyin_v3_bridge.py' in bridge._decoded_command(handler.get('command')):
                        found.append((event, handler['command']))
        self.assertTrue(found, harness)
        return found

    def run_hook(self, command, payload):
        # The client runs the handler's command through its shell, in whatever folder the session is.
        return subprocess.run(command, shell=True, input=json.dumps(payload), capture_output=True, text=True,
                              encoding='utf-8', errors='replace', env=self.env, cwd=self.elsewhere, timeout=120)

    def test_hooks_of_a_removed_vault_exit_zero_and_quietly(self):
        shutil.copytree(SCRIPTS, self.vault / '.claude/scripts',
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        payloads = {
            'claude': {'session_id': 's1', 'cwd': str(self.elsewhere), 'hook_event_name': 'Stop',
                       'transcript_path': str(self.elsewhere / 't.jsonl'), 'stop_hook_active': False},
            'codex': {'session_id': 's1', 'cwd': str(self.elsewhere), 'hook_event_name': 'Stop'},
            'antigravity': {'conversationId': 'c1', 'hookEventName': 'Stop', 'fullyIdle': True,
                            'workspacePaths': [str(self.elsewhere)]},
        }
        commands = {}
        for harness in payloads:
            self.install_from_vault(harness)
            commands[harness] = self.bridge_commands(harness)
            # The installed command is still read back as this state's bridge with its root.
            self.assertEqual(bridge.bridge_owner(harness, self.state, home=self.home)['state'], 'mine')
            if harness != 'antigravity':
                self.assertEqual(bridge.bridge_roots(harness, self.state, self.vault, home=self.home),
                                 [self.project.resolve()])
        for installed in (True, False):
            if not installed:
                shutil.rmtree(self.vault / '.claude/scripts')
            for harness, found in commands.items():
                for event, command in found:
                    with self.subTest(installed=installed, client=harness, event=event):
                        result = self.run_hook(command, payloads[harness])
                        self.assertEqual(result.returncode, 0, result.stderr)
                        if installed:
                            self.assertIsInstance(json.loads(result.stdout), dict)
                        else:
                            self.assertNotIn(str(self.vault), result.stderr)
                            self.assertFalse(result.stdout.strip())

    def test_hook_arguments_read_the_guarded_command_as_its_bridge_argv(self):
        argv = [sys.executable, str(self.vault / ".claude/scripts/O'Brien ‘x’/beyin_v3_bridge.py"),
                '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude',
                '--project-root', str(self.project), '--event', 'Stop']
        self.assertEqual(bridge.hook_arguments(bridge.shell_command(argv)), argv)

    def gemini_files(self):
        target = bridge.global_gemini_md_path(home=self.home)
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    @unittest.skipIf(os.name == 'nt', 'RLIMIT_FSIZE is POSIX only; the staged write is shared with Windows')
    def test_a_failed_gemini_md_write_leaves_the_users_file_whole(self):
        import resource
        target = self.gemini_files()
        user = ('# My global Gemini rules\n\n' + ''.join(f'- personal rule {i}: keep this\n' for i in range(4000)))
        target.write_text(user, encoding='utf-8')
        original = target.read_bytes()
        limit = len(original) + 16  # the .bak copy fits, the file with the pointer block does not

        def limit_file_size():
            resource.setrlimit(resource.RLIMIT_FSIZE, (limit, resource.RLIM_INFINITY))

        result = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_bridge.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), '--harness', 'antigravity',
                                 '--project-root', str(self.project), '--install'],
                                capture_output=True, text=True, env=self.env, timeout=120,
                                preexec_fn=limit_file_size)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        # Either the old text or the complete new one, never a cut-off file.
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(sorted(p.name for p in target.parent.iterdir() if p.name.startswith('.beyin-')), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX modes and symlinks')
    def test_gemini_md_keeps_its_mode_symlink_and_hard_links(self):
        target = self.gemini_files()
        dotfiles = self.root / 'dotfiles'
        dotfiles.mkdir()
        real = dotfiles / 'GEMINI.md'
        real.write_text('# Linked rules\n', encoding='utf-8')
        os.chmod(real, 0o640)
        target.symlink_to(real)
        bridge.update_gemini_md(home=self.home)
        self.assertTrue(target.is_symlink())
        self.assertIn('beyin-v3-bridge:start', real.read_text(encoding='utf-8'))
        self.assertTrue(real.read_text(encoding='utf-8').startswith('# Linked rules\n'))
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o640)
        self.assertEqual(sorted(p.name for p in dotfiles.iterdir()), ['GEMINI.md'])

        target.unlink()
        target.write_text('# Shared rules\n', encoding='utf-8')
        other = self.root / 'GEMINI-link.md'
        os.link(target, other)
        inode = target.stat().st_ino
        bridge.update_gemini_md(home=self.home)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(other.read_bytes(), target.read_bytes())
        self.assertIn('beyin-v3-bridge:start', other.read_text(encoding='utf-8'))
        bridge.remove_gemini_md(home=self.home)
        self.assertEqual(target.stat().st_ino, inode)
        self.assertEqual(other.read_text(encoding='utf-8'), '# Shared rules\n')


class BridgeRootRefusalTest(BridgeFixture):
    home_dir = 'u/home'
    vault_dir = 'v/Brain Space'

    def setUp(self):
        super().setUp()
        self.home_parent, self.vault_parent = self.home.parent, self.vault.parent
        self.settings = self.home / '.claude' / 'settings.json'

    def test_spelling_variant_of_vault_parent_is_refused(self):
        vault_parent = self.vault_parent.with_name('V')
        if not os.path.exists(vault_parent):
            self.skipTest('case-sensitive filesystem')
        self.assertEqual(bridge.refused_root(vault_parent, self.vault, home=self.home), 'contains the vault')
        home_parent = self.home_parent.with_name('U')
        self.assertEqual(bridge.refused_root(home_parent, self.vault, home=self.home),
                         'home directory or one of its parents')

    def test_mount_point_is_refused(self):
        with patch.object(bridge.os.path, 'ismount', return_value=True):
            self.assertEqual(bridge.refused_root(self.project, self.vault, home=self.home),
                             'filesystem root or mount point')

    def test_broad_roots_refuse_the_whole_install(self):
        for roots in ([self.home], [self.home_parent], [self.vault_parent], [self.vault],
                      [self.project, self.home], [Path(self.root.anchor)]):
            with self.subTest(roots=roots):
                reason = 'too broad.*contains the vault' if self.vault in roots else 'too broad'
                with self.assertRaisesRegex(ValueError, reason):
                    bridge.install_bridge(self.vault, self.state, 'claude', roots, home=self.home)
                self.assertFalse(self.settings.exists())

    def test_install_accepts_project(self):
        bridge.install_bridge(self.vault, self.state, 'claude', [self.project], home=self.home)
        self.assertTrue(self.settings.exists())

    def test_installed_print_config_refuses_home(self):
        installed = install_here(self.vault, self.state, self.env, repeated=False)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        args = ['--harness', 'claude', '--project-root', self.home]
        result = run_here(self.vault / 'beyin.py', ['bridge', *args, '--print-config'], self.project, self.env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'too broad', result.stdout + result.stderr)
        project = self.home / 'Projeler' / 'Örnek'
        project.mkdir(parents=True)
        args.extend(['--vault', self.vault, '--state', self.state, '--event', 'SessionStart'])
        payload = dict(self.payload, cwd=str(project), source='startup')
        result = run_here(self.vault / '.claude/scripts/beyin_v3_bridge.py', args, project, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)['hookSpecificOutput']['additionalContext'])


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
        with patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}):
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
        with patch.dict(os.environ, {'HOME': str(self.home), 'USERPROFILE': str(self.home)}):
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
        turkish = [unicodedata.normalize(form, 'Çalışmalarım') for form in ('NFD', 'NFC')]
        tried = 0
        for name, typed_name in (('Projeler', 'projeler'), turkish):
            disk, typed = self.root / name, self.root / typed_name
            (disk / 'app' / 'src').mkdir(parents=True)
            (disk / 'app' / '.git').mkdir()
            if not bridge._same_directory(disk, typed):
                continue
            tried += 1
            with self.subTest(disk=ascii(name), typed=ascii(typed_name)):
                self.assertTrue(bridge.eligible(disk, self.vault, [typed]))
                self.assertEqual(self.keys(disk / 'app', [typed]), self.keys(disk / 'app', [disk]))
                self.assertEqual(bridge.repo_root(disk / 'app' / 'src', [typed / 'app']), disk / 'app')
                self.assertEqual(self.keys(disk / 'app' / 'src', [typed / 'app'])[0], ident(disk / 'app'))
                self.assertIsNone(bridge.repo_root(disk / 'app' / 'src', [typed]))
                self.assertFalse(bridge.eligible(self.plain, self.vault, [typed]))
        if not tried:
            self.skipTest('this volume tells letter case and Unicode forms apart')

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_the_home_folder_in_another_spelling_is_not_served(self):
        home, typed = self.root / 'Ev', self.root / 'ev'
        (home / 'gizli').mkdir(parents=True)
        real = kapi.fs_id
        with patch.object(kapi, 'fs_id', lambda path: real(home if Path(path) == typed else path)):
            self.assertTrue(bridge.eligible(home / 'gizli', self.vault, [typed]))
            for where in (home, home / 'alt'):
                with patch.object(bridge.Path, 'home', return_value=where):
                    self.assertFalse(bridge.eligible(home / 'gizli', self.vault, [typed]))

    def test_a_volume_without_file_identity_never_widens_a_root(self):
        with patch.object(kapi, 'fs_id', return_value=[1, 1]):
            self.assertFalse(bridge.eligible(self.plain, self.vault, [self.repo]))
            self.assertIsNone(bridge.repo_root(self.plain / 'sub', [self.repo]))

    @unittest.skipIf(os.name == 'nt', 'Windows paths compare without letter case already')
    def test_two_folders_that_read_alike_are_one_root_only_by_a_usable_identity(self):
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
                    with patch('os.stat', stat):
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


if __name__ == '__main__':
    unittest.main()
