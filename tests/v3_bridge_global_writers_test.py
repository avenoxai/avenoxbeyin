"""Global bridge writers: hooks left behind by a removed vault fail open, GEMINI.md is never torn.

Every client settings file lives in an isolated home; nothing touches the user's own settings."""
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest

from v3_bridge_test import BridgeFixture, SCRIPTS, bridge
from v3_in_process import run_here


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


if __name__ == '__main__':
    unittest.main()
