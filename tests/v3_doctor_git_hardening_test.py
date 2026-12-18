"""doctor: the Git probes run neither a planted git nor a program the vault's Git config names.

`doctor` asks Git three read-only questions about the vault (backup hint, tracked machine files,
receipt line endings). Each must start Git by an absolute path taken from the absolute PATH
entries, never from the vault or the current folder (on Windows a bare name is looked up in the
current folder before System32 and PATH), and none may run `core.fsmonitor` from the vault's own
`.git/config`. The yakala Start menu shortcut likewise starts PowerShell from System32 by its
absolute path.

Synthetic vaults only; no network, nothing outside the temporary folder is written.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template/.claude/scripts"
GIT = shutil.which("git")


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI = load("scripts/beyin_v3.py", "beyin_v3_cli_doctor_git")
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_yakala as yakala  # noqa: E402

# Only the vault's own config is in play: no user or system Git config on this machine.
GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="beyin-doctor-git-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.vault = self.tmp / "vault"
        self.state = self.tmp / "state"
        for folder in (self.home, self.vault, self.state):
            folder.mkdir()
        self.marker = self.tmp / "PWNED"

    def git(self, *args):
        env = inherited_env(**GIT_ENV)
        env = {key: value for key, value in env.items() if not key.upper().startswith("GIT_") or key in GIT_ENV}
        done = subprocess.run([GIT, "-C", str(self.vault), *args], capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def marker_program(self, name):
        program = self.tmp / name
        program.write_text("#!/bin/sh\ntouch '%s'\nexit 1\n" % self.marker, encoding="utf-8")
        program.chmod(0o755)
        return program


@unittest.skipUnless(GIT, "git is not installed")
@unittest.skipIf(os.name == "nt", "the marker program is a POSIX shell script; argv is checked on every OS below")
class RepositoryConfigTest(Base):
    """A vault whose `.git/config` the user did not write (a handed-over folder with its .git)."""

    def hostile_repository(self):
        self.git("init", "-q")
        (self.vault / "note.md").write_text("# note\n", encoding="utf-8")
        self.git("add", "note.md")
        self.git("config", "core.autocrlf", "true")  # reaches the check-attr branch
        self.git("config", "core.fsmonitor", str(self.marker_program("fsmonitor.sh")))

    def test_doctor_does_not_run_the_repository_fsmonitor(self):
        self.hostile_repository()
        env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONIOENCODING="utf-8",
                            BEYIN_V3_NO_SPAWN="1", BEYIN_V3_SKIP="1", BEYIN_V3_INTERNAL="1",
                            PYTHONDONTWRITEBYTECODE="1", **GIT_ENV)
        done = subprocess.run([sys.executable, str(ROOT / "scripts/beyin_v3.py"), "--vault", str(self.vault),
                               "--state", str(self.state), "doctor"], capture_output=True, encoding="utf-8",
                              env=env, cwd=str(self.tmp), stdin=subprocess.DEVNULL, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(self.marker.exists(), "doctor ran the vault's core.fsmonitor program")
        # The probe still answers the question it exists for.
        self.assertEqual(json.loads(done.stdout)["receipt_line_endings"]["status"], "warning")

    def test_receipt_probe_ignores_git_environment_redirects(self):
        self.hostile_repository()
        trace = self.tmp / "trace"
        poison = dict(GIT_ENV, GIT_DIR=str(self.tmp / "wrong.git"), GIT_INDEX_FILE=str(self.tmp / "wrong-index"),
                      GIT_TRACE=str(trace), GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.fsmonitor",
                      GIT_CONFIG_VALUE_0=str(self.marker_program("env-fsmonitor.sh")))
        with mock.patch.dict(os.environ, poison):
            report = CLI.receipt_line_endings(self.vault)
        self.assertEqual(report["status"], "warning")
        self.assertFalse(self.marker.exists())
        self.assertFalse(trace.exists())
        self.assertFalse((self.tmp / "wrong-index").exists())

    def test_a_git_only_in_the_vault_is_never_started(self):
        # The current folder is the vault and PATH names it (as `.` and absolutely): no git is
        # found outside the vault, so every probe reports Git as unavailable and runs nothing.
        planted = self.vault / "git"
        planted.write_text("#!/bin/sh\ntouch '%s'\nexit 0\n" % self.marker, encoding="utf-8")
        planted.chmod(0o755)
        old = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, old)
        with mock.patch.dict(os.environ, dict(GIT_ENV, PATH=os.pathsep.join((".", str(self.vault))))):
            backup = CLI.backup_advisory(self.vault)
            tracked = CLI.tracked_machine_files(self.vault)
            receipts = CLI.receipt_line_endings(self.vault)
        self.assertFalse(self.marker.exists(), "a git inside the vault was started")
        self.assertEqual((backup["status"], backup["reason"]), ("unavailable", "git_unavailable"))
        self.assertEqual((tracked["status"], tracked["reason"]), ("skipped", "git_unavailable"))
        self.assertEqual(receipts["status"], "unavailable")


@unittest.skipUnless(GIT, "git is not installed")
class AbsoluteProgramTest(Base):
    """Every site records an absolute program outside the vault; nothing is left to the OS search."""

    def record(self, calls, answers=()):
        answers = list(answers)

        def run(argv, *args, **kwargs):
            calls.append(list(argv))
            out = answers.pop(0) if answers else b""
            if kwargs.get("text") or kwargs.get("encoding"):
                out = out.decode()
            return subprocess.CompletedProcess(argv, 0, out, b"" if isinstance(out, bytes) else "")
        return run

    def assert_absolute_outside_vault(self, label, argv):
        first = str(argv[0])
        self.assertTrue(os.path.isabs(first), "%s starts a bare %r" % (label, first))
        resolved = Path(first).resolve()
        self.assertNotIn(self.vault, (resolved, *resolved.parents), "%s starts a program in the vault" % label)

    def test_doctor_probes_start_an_absolute_git(self):
        old = os.getcwd()
        os.chdir(self.vault)
        self.addCleanup(os.chdir, old)
        for label, probe, answers in (
                ("backup_advisory", CLI.backup_advisory, [b"true\n"]),
                ("tracked_machine_files", CLI.tracked_machine_files, [b"true\n"]),
                # Inside a work tree with core.autocrlf=true, so check-attr runs too.
                ("receipt_line_endings", CLI.receipt_line_endings, [b"true\n", b"true\n", b""])):
            calls = []
            with self.subTest(probe=label), mock.patch.object(CLI.subprocess, "run", self.record(calls, answers)):
                probe(self.vault)
                self.assertTrue(calls, label)
                for argv in calls:
                    self.assert_absolute_outside_vault(label, argv)
                    self.assertIn("core.fsmonitor=false", argv, label)
                if label == "receipt_line_endings":
                    self.assertIn("check-attr", calls[-1])

    def test_windows_shortcut_starts_powershell_from_system32(self):
        calls = []
        system_root = str(self.tmp / "Windows")
        with mock.patch.dict(os.environ, {"SystemRoot": system_root}), \
                mock.patch.object(yakala.subprocess, "run", self.record(calls)):
            with self.assertRaises(OSError):  # nothing ran, so no link was produced
                yakala._windows_shortcut(self.tmp / "out" / "Beyne At.lnk", "pythonw.exe", "pencere")
        self.assertEqual(len(calls), 1)
        self.assert_absolute_outside_vault("_windows_shortcut", calls[0])
        expected = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        self.assertEqual(os.path.normcase(str(calls[0][0])), os.path.normcase(expected))


if __name__ == "__main__":
    unittest.main()
