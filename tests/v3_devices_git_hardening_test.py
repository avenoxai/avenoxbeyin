"""devices: the read-only Git probes run neither a planted git nor the repository's own programs."""
import json, os
from pathlib import Path
import subprocess, sys, tempfile, unittest
from v3_devices_test import Base as DeviceCase, GIT, CLI, git, devices
from v3_package_helpers import inherited_env
PY = sys.executable.replace("\\", "/")

class Base(DeviceCase):
    def setUp(self):
        super().setUp()
        self.vault, self.state = self.machine()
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
        for label, path in (("dot", os.pathsep.join([".", real])), ("empty", os.pathsep.join(["", real])),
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

@unittest.skipUnless(GIT, "git required")
class RepositoryConfigTest(Base):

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
        note.write_bytes(b"bbbb\n")
        os.utime(note, (1_600_000_000, 1_600_000_000))

    def test_detect_and_plan_run_no_repository_program_and_write_no_index(self):
        for payload in ("fsmonitor", "filter"):
            for args in (("devices", "--detect"), ("devices", "--plan", "--level", "computers")):
                with self.subTest(payload=payload, command=" ".join(args)), \
                        tempfile.TemporaryDirectory(prefix="case-", dir=self.tmp) as case:
                    self.vault, self.state = Path(case) / "vault", Path(case) / "state"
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
        self.assertTrue(devices.detect(self.vault, self.state)["computers"]["in_progress_conflict"])
