"""Red-team tests for git -c config command execution and force-action bypasses in silme-kapisi."""
import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
KAPI = ROOT / 'extras/silme-kapisi/kapi.py'
sys.path.insert(0, str(KAPI.parent))
spec = importlib.util.spec_from_file_location('silme_kapisi_git_cfg', KAPI)
kapi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kapi)

CWD = '/home/user/kasa-ornek'


class GitConfigBypassTest(unittest.TestCase):
    def test_git_c_config_exec_commands_are_blocked(self):
        cases = [
            'git -c alias.x="!rm -rf /important" x',
            "git -c alias.x='!find /important -delete' x",
            'git -c core.sshCommand="rm -rf /important" fetch',
            'git -c core.editor="rm -rf /important" commit',
            'git -c core.pager="rm -rf /important" log',
            'git -c core.fsmonitor="rm -rf /important" status',
            'git -c core.hooksPath=/tmp/hooks -c alias.wipe="!rm -rf /data" wipe',
            'git -c core.pager="psql -c \'DROP TABLE users\'" log',
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIsNotNone(kapi.neden(command, CWD), f'bypassed: {command}')

    def test_git_c_benign_config_stays_allowed(self):
        cases = [
            'git -c color.ui=always status',
            'git -c user.name="test user" commit -m "ok"',
            'git -c core.autocrlf=false diff',
            'git -c alias.st=status st',
            'git -c alias.lg="log --oneline" lg',
        ]
        for command in cases:
            with self.subTest(command=command):
                self.assertIsNone(kapi.neden(command, CWD), f'blocked benign: {command}')

    def test_git_worktree_remove_force_is_blocked(self):
        blocked = [
            'git worktree remove --force ../wt',
            'git worktree remove -f ../wt',
        ]
        allowed = [
            'git worktree remove ../wt',
            'git worktree list',
        ]
        for command in blocked:
            with self.subTest(blocked=command):
                self.assertIsNotNone(kapi.neden(command, CWD), f'bypassed: {command}')
        for command in allowed:
            with self.subTest(allowed=command):
                self.assertIsNone(kapi.neden(command, CWD), f'blocked benign: {command}')


if __name__ == '__main__':
    unittest.main()
