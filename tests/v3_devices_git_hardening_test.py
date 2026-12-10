"""devices: the read-only Git probes run neither a planted git nor the repository's own programs.

`devices --detect` and `devices --plan` are documented as inspection only. They must not run a
`git` found through the current directory or a relative PATH entry (on Windows the vault folder is
the usual current directory), and they must not run commands that the vault's own `.git/config`
names (`core.fsmonitor`, clean filters), nor rewrite `.git/index`.

Synthetic vaults only; no network, nothing outside the temporary folder is written.
"""
import json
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
from v3_package_helpers import inherited_env

CLI = ROOT / "scripts/beyin_v3.py"
GIT = shutil.which("git")
PY = sys.executable.replace("\\", "/")


def git(folder, *args):
    env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run([GIT, "-C", str(folder), *args], capture_output=True, text=True, env=env)
    if done.returncode != 0:
        raise AssertionError("git " + " ".join(args) + ": " + done.stderr)
    return done.stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        # TemporaryDirectory clears read-only flags before deleting, so the read-only Git objects
        # these tests create are removed on Windows too instead of being left behind.
        tmp = tempfile.TemporaryDirectory(prefix="beyin-devices-git-", ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        for folder in (self.home, self.vault, self.state):
            folder.mkdir()
        self.marker = self.tmp / "PWNED"

    def run_cli(self, *args, cwd=None, path=None):
        extra = dict(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                     GIT_CONFIG_NOSYSTEM="1", PYTHONIOENCODING="utf-8", BEYIN_V3_NO_SPAWN="1")
        if path is not None:
            extra["PATH"] = path
        done = subprocess.run([sys.executable, str(CLI), "--vault", str(self.vault), "--state", str(self.state),
                               *args], capture_output=True, encoding="utf-8", env=inherited_env(**extra),
                              cwd=str(cwd or self.tmp), stdin=subprocess.DEVNULL, timeout=300)
        return done.returncode, done.stdout, done.stderr


@unittest.skipUnless(GIT, "git required")
class PlantedGitTest(Base):
    """A `git` in the vault folder must never stand in for the real one."""

    def plant(self, folder):
        if os.name == "nt":
            planted = folder / "git.bat"
            planted.write_text('@echo off\r\necho planted> "' + str(self.marker) + '"\r\nexit /b 1\r\n',
                               encoding="utf-8")
        else:
            planted = folder / "git"
            planted.write_text('#!/bin/sh\necho planted > "' + str(self.marker) + '"\nexit 1\n', encoding="utf-8")
            planted.chmod(0o755)
        return planted

    def test_detect_from_the_vault_folder_ignores_a_git_planted_there(self):
        git(self.vault, "init", "-q", "-b", "main")
        self.plant(self.vault)
        real = os.pathsep.join([str(Path(GIT).resolve().parent), os.environ.get("PATH", "")])
        # Windows searches the current directory by itself; elsewhere a relative PATH entry
        # ('.' or an empty one) does the same, and an absolute entry may name the vault itself.
        for label, path in (("dot", os.pathsep.join([".", real])),
                            ("empty", os.pathsep.join(["", real])),
                            ("vault entry", os.pathsep.join([str(self.vault), real]))):
            for args in (("devices", "--detect"), ("devices", "--plan", "--level", "computers")):
                with self.subTest(path=label, command=" ".join(args)):
                    self.marker.unlink(missing_ok=True)
                    code, out, err = self.run_cli(*args, cwd=self.vault, path=path)
                    self.assertEqual(code, 0, err)
                    self.assertFalse(self.marker.exists(), "planted git ran")
                    if args[1] == "--detect":
                        found = json.loads(out)
                        self.assertTrue(found["git"]["repository"], "the real git on PATH must still be used")

    def test_resolver_skips_relative_entries_and_the_vault(self):
        planted = self.plant(self.vault)
        real = Path(GIT).resolve()
        here = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, here)
        for path in (os.pathsep.join([".", str(real.parent)]), os.pathsep.join([str(self.vault), str(real.parent)])):
            with self.subTest(path=path), mock.patch.dict(os.environ, {"PATH": path}):
                found = devices.find_git(self.vault)
                self.assertIsNotNone(found)
                self.assertTrue(os.path.isabs(found))
                self.assertNotEqual(Path(found).resolve(), planted.resolve())
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([".", "", str(self.vault)])}):
            self.assertIsNone(devices.find_git(self.vault))


@unittest.skipUnless(GIT, "git required")
class RepositoryConfigTest(Base):
    """Repository-local programs must not run from the read-only probes."""

    def hostile_repo(self, payload):
        git(self.vault, "init", "-q", "-b", "main")
        note = self.vault / "note.md"
        note.write_bytes(b"aaaa\n")
        git(self.vault, "add", "note.md")
        git(self.vault, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "init")
        touch = '"' + PY + '" -c "open(r\'' + str(self.marker).replace("\\", "/") + '\', \'a\').close()"'
        if payload == "fsmonitor":
            git(self.vault, "config", "core.fsmonitor", touch)
        else:
            git(self.vault, "config", "filter.x.clean", touch)
            info = self.vault / ".git" / "info"
            info.mkdir(exist_ok=True)
            (info / "attributes").write_text("*.md filter=x\n", encoding="utf-8")
        # Same size, different bytes and an older stamp: Git has to read the file to compare it.
        note.write_bytes(b"bbbb\n")
        os.utime(note, (1_600_000_000, 1_600_000_000))

    def test_detect_and_plan_run_no_repository_program_and_write_no_index(self):
        for payload in ("fsmonitor", "filter"):
            for args in (("devices", "--detect"), ("devices", "--plan", "--level", "computers")):
                # Each case gets its own vault and state. Git leaves its object files read-only and
                # Windows refuses to delete a read-only file, so a plain shutil.rmtree of the previous
                # repository fails there; TemporaryDirectory clears the flag before it deletes.
                with self.subTest(payload=payload, command=" ".join(args)), \
                        tempfile.TemporaryDirectory(prefix="case-", dir=self.tmp) as case:
                    self.vault = Path(case) / "vault"
                    self.state = Path(case) / "state"
                    self.vault.mkdir()
                    self.state.mkdir()
                    self.hostile_repo(payload)
                    self.marker.unlink(missing_ok=True)
                    index = (self.vault / ".git" / "index").read_bytes()
                    code, out, err = self.run_cli(*args)
                    self.assertEqual(code, 0, err)
                    self.assertFalse(self.marker.exists(), payload + " command ran")
                    self.assertEqual((self.vault / ".git" / "index").read_bytes(), index, "index rewritten")
                    if args[1] == "--detect":
                        self.assertTrue(json.loads(out)["computers"]["repository"])

    def test_unresolved_conflicts_are_still_reported_without_reading_the_work_tree(self):
        git(self.vault, "init", "-q", "-b", "main")
        ident = ("-c", "user.email=t@example.invalid", "-c", "user.name=t")
        (self.vault / "shared.md").write_text("base\n", encoding="utf-8")
        git(self.vault, "add", "shared.md")
        git(self.vault, *ident, "commit", "-qm", "base")
        git(self.vault, "checkout", "-q", "-b", "other")
        (self.vault / "shared.md").write_text("other\n", encoding="utf-8")
        git(self.vault, *ident, "commit", "-qam", "other")
        git(self.vault, "checkout", "-q", "main")
        (self.vault / "shared.md").write_text("main\n", encoding="utf-8")
        git(self.vault, *ident, "commit", "-qam", "main")
        env = inherited_env(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        subprocess.run([GIT, "-C", str(self.vault), *ident, "merge", "-q", "other"], capture_output=True, env=env)
        self.assertEqual(devices._unmerged_files(self.vault), ["shared.md"])
        found = devices.detect(self.vault, self.state)
        self.assertTrue(found["computers"]["in_progress_conflict"])


if __name__ == "__main__":
    unittest.main()
