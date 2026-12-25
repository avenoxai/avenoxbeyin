"""Local Git probes in devices and receipt-forget must strip inherited GIT_* env overrides."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))

import beyin_v3_devices as devices
import beyin_v3_receipt_forget as receipt_forget
from v3_package_helpers import inherited_env

GIT = shutil.which("git")


class GitEnvHardeningTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="beyin-git-env-hardening-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault = self.tmp / "vault"
        self.vault.mkdir()
        self.marker = self.tmp / "MARKER"

    def _poisoned_env(self):
        return {
            "GIT_EXEC_PATH": str(self.tmp / "fake-exec"),
            "GIT_EXTERNAL_DIFF": str(self.tmp / "fake-diff"),
            "GIT_TEMPLATE_DIR": str(self.tmp / "fake-template"),
            "GIT_SSH_COMMAND": "echo ssh-pwned",
            "GIT_SSH": str(self.tmp / "fake-ssh"),
            "GIT_CONFIG_GLOBAL": str(self.tmp / "fake-global-config"),
            "GIT_CONFIG_SYSTEM": str(self.tmp / "fake-system-config"),
            "GIT_CONFIG_PARAMETERS": "'core.fsmonitor=true'",
            "GIT_CONFIG_KEY_0": "core.fsmonitor",
            "GIT_CONFIG_VALUE_0": "echo injected",
            "GIT_PAGER": "echo pager",
            "GIT_EDITOR": "echo editor",
            "GIT_ASKPASS": "echo askpass",
        }

    def test_devices_local_only_strips_all_inherited_git_env(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(kwargs["env"])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(devices, "find_git", return_value="C:\\git\\git.exe" if os.name == "nt" else "/usr/bin/git"), \
                mock.patch.object(devices.subprocess, "run", fake_run), \
                mock.patch.dict(os.environ, self._poisoned_env()):
            devices._git(self.vault, "rev-parse", "--is-inside-work-tree", local_only=True)

        env = calls[0]
        for key in self._poisoned_env():
            if key == "GIT_CONFIG_GLOBAL":
                self.assertEqual(env.get(key), os.devnull, key + " not neutralized")
            else:
                self.assertNotIn(key, env, key + " leaked into local_only git call")
        self.assertEqual(env.get("GIT_CONFIG_NOSYSTEM"), "1")
        self.assertEqual(env.get("GIT_OPTIONAL_LOCKS"), "0")
        self.assertEqual(env.get("GIT_NO_LAZY_FETCH"), "1")
        self.assertEqual(env.get("GIT_ALLOW_PROTOCOL"), "")

    def test_devices_non_local_strips_exec_extdiff_and_template_env(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(kwargs["env"])
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(devices, "find_git", return_value="C:\\git\\git.exe" if os.name == "nt" else "/usr/bin/git"), \
                mock.patch.object(devices.subprocess, "run", fake_run), \
                mock.patch.dict(os.environ, self._poisoned_env()):
            devices._git(self.vault, "status", "--porcelain", local_only=False)

        env = calls[0]
        for key in (
            "GIT_EXEC_PATH",
            "GIT_EXTERNAL_DIFF",
            "GIT_TEMPLATE_DIR",
            "GIT_CONFIG_PARAMETERS",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
        ):
            self.assertNotIn(key, env, key + " leaked into git call")
        # Transport/credential/global config remain available for remote fetch/push.
        self.assertIn("GIT_SSH_COMMAND", env)
        self.assertIn("GIT_CONFIG_GLOBAL", env)

    def test_receipt_forget_evidence_strips_all_inherited_git_env(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(kwargs["env"])
            return subprocess.CompletedProcess(argv, 0, b"false\n", b"")

        with mock.patch.object(devices, "find_git", return_value="C:\\git\\git.exe" if os.name == "nt" else "/usr/bin/git"), \
                mock.patch.object(receipt_forget.subprocess, "run", fake_run), \
                mock.patch.dict(os.environ, self._poisoned_env()):
            result = receipt_forget._evidence(self.vault, "receipts/x.md")

        self.assertEqual(result, {"status": "not_in_worktree_or_unavailable"})
        env = calls[0]
        for key in self._poisoned_env():
            if key == "GIT_CONFIG_GLOBAL":
                self.assertEqual(env.get(key), os.devnull, key + " not neutralized")
            else:
                self.assertNotIn(key, env, key + " leaked into receipt_forget._evidence")
        self.assertEqual(env.get("GIT_CONFIG_NOSYSTEM"), "1")
        self.assertEqual(env.get("GIT_NO_LAZY_FETCH"), "1")
        self.assertEqual(env.get("GIT_ALLOW_PROTOCOL"), "")

    @unittest.skipUnless(GIT, "git required")
    def test_real_git_ignores_planted_git_exec_path_in_local_probes(self):
        env_init = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run([GIT, "-C", str(self.vault), "init", "-q", "-b", "main"], check=True, env=env_init)
        fake_exec = self.tmp / "fake-exec"
        fake_exec.mkdir()
        if os.name == "nt":
            # Git for Windows runs executables in GIT_EXEC_PATH; test with a fake git-stash
            # helper or verify GIT_CONFIG_GLOBAL alias/safe.directory doesn't execute.
            fake_config = self.tmp / "fake-global-config"
            fake_config.write_text(
                '[beyin]\n\tinjected = yes\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(fake_config), "GIT_EXEC_PATH": str(fake_exec)}):
                done = devices._git(self.vault, "config", "--get", "beyin.injected", local_only=True)
            self.assertNotEqual(done.returncode, 0, "local_only git read injected GIT_CONFIG_GLOBAL")
            self.assertEqual(done.stdout.strip(), "")
            self.assertFalse(self.marker.exists())
        else:
            helper = fake_exec / "git-rev-parse"
            helper.write_text('#!/bin/sh\necho pwn > "' + str(self.marker) + '"\nexit 0\n', encoding="utf-8")
            helper.chmod(0o755)
            with mock.patch.dict(os.environ, {"GIT_EXEC_PATH": str(fake_exec)}):
                devices._git(self.vault, "rev-parse", "--is-inside-work-tree", local_only=True)
                receipt_forget._evidence(self.vault, "receipts/x.md")
            self.assertFalse(self.marker.exists(), "planted GIT_EXEC_PATH helper ran")


if __name__ == "__main__":
    unittest.main()
