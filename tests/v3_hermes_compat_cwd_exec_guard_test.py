"""Security regression tests for beyin_v3_hermes_compat CWD binary planting guards."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hermes_compat as compat


class HermesCompatCwdExecGuardTests(unittest.TestCase):
    def test_git_sets_no_default_cwd_in_exe_path_and_does_not_use_cwd_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "checkout"
            root.mkdir()
            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                captured["env"] = kwargs.get("env", {})
                return subprocess.CompletedProcess(cmd, 0, stdout=b"ok", stderr=b"")

            with mock.patch.object(compat.subprocess, "run", side_effect=fake_run):
                compat.git(root, "status")
            self.assertEqual(captured["env"].get("NoDefaultCurrentDirectoryInExePath"), "1")
            if os.name == "nt":
                self.assertTrue(Path(captured["cmd"][0]).is_absolute())

    def test_find_executable_skips_relative_and_cwd_path_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd_dir = root / "cwd"
            cwd_dir.mkdir()
            good_dir = root / "bin"
            good_dir.mkdir()
            ext = ".exe" if os.name == "nt" else ""
            bad_node = cwd_dir / ("node" + ext)
            good_node = good_dir / ("node" + ext)
            for candidate in (bad_node, good_node):
                candidate.write_bytes(b"stub")
                if os.name != "nt":
                    candidate.chmod(0o755)
            prev_cwd = os.getcwd()
            os.chdir(cwd_dir)
            try:
                fake_path = os.pathsep.join([".", str(cwd_dir), str(good_dir)])
                with mock.patch.dict(os.environ, {"PATH": fake_path}, clear=False):
                    found = compat._find_executable("node")
                self.assertEqual(Path(found).resolve(), good_node.resolve())
            finally:
                os.chdir(prev_cwd)

    def test_find_executable_ignores_node_in_cwd_when_absent_from_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd_dir = root / "cwd"
            cwd_dir.mkdir()
            empty_dir = root / "empty"
            empty_dir.mkdir()
            ext = ".exe" if os.name == "nt" else ""
            bad_node = cwd_dir / ("node" + ext)
            bad_node.write_bytes(b"stub")
            if os.name != "nt":
                bad_node.chmod(0o755)
            prev_cwd = os.getcwd()
            os.chdir(cwd_dir)
            try:
                with mock.patch.dict(os.environ, {"PATH": str(empty_dir)}, clear=False):
                    self.assertIsNone(compat._find_executable("node"))
            finally:
                os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main()
