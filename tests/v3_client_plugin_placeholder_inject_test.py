"""Regression tests for client adapter plugin code injection and CWD exe planting."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"


def _load(name):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


opencode = _load("beyin_v3_opencode")
omp = _load("beyin_v3_omp")
pi = _load("beyin_v3_pi")

NODE = shutil.which("node")


def _extract_const_json(source, name):
    match = re.search(rf"const {name} = (?:process\.env\.[A-Z_]+ \|\| )?(.+)", source)
    assert match is not None, f"missing const {name}"
    return json.loads(match.group(1).strip())


class ClientPluginPlaceholderInjectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-plugin-inject-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()

    def test_opencode_executable_placeholders_stay_literal(self):
        fake_python = str(self.base / "__WRITE_TOOLS__" / "__TIMEOUT__" / "python.exe")
        vault = self.base / "vault"
        vault.mkdir()
        with patch.object(sys, "executable", fake_python):
            files = opencode.plan_plugin(vault, self.base / "state")
        source = files[".opencode/plugins/beyin-v3.js"].decode("utf-8")
        self.assertEqual(_extract_const_json(source, "PYTHON"), fake_python)
        expected_tools = list(opencode.WRITE_TOOLS)
        tools_match = re.search(r"const WRITE_TOOLS = new Set\((\[.*?\])\)", source)
        self.assertIsNotNone(tools_match)
        self.assertEqual(json.loads(tools_match.group(1)), expected_tools)
        if NODE:
            check = subprocess.run([NODE, "--input-type=module", "--check"],
                                   input=source, text=True, encoding="utf-8",
                                   capture_output=True, timeout=15)
            self.assertEqual(check.returncode, 0, check.stderr)

    def test_omp_executable_and_vault_placeholders_stay_literal(self):
        fake_python = str(self.base / "__VAULT__" / "__WRITE_TOOLS__" / "__TIMEOUT__" / "python.exe")
        vault = self.base / "__WRITE_TOOLS__" / "__TIMEOUT__" / "vault"
        vault.mkdir(parents=True)
        with patch.object(sys, "executable", fake_python):
            files = omp.plan_plugin(vault, self.base / "state")
        source = files[".omp/hooks/pre/beyin-v3.ts"].decode("utf-8")
        self.assertEqual(_extract_const_json(source, "PYTHON"), fake_python)
        self.assertEqual(_extract_const_json(source, "VAULT"), str(vault.resolve()))
        tools_match = re.search(r"const WRITE_TOOLS = new Set\((\[.*?\])\)", source)
        self.assertIsNotNone(tools_match)
        self.assertEqual(json.loads(tools_match.group(1)), list(omp.WRITE_TOOLS))

    def test_pi_executable_and_vault_placeholders_stay_literal(self):
        fake_python = str(self.base / "__VAULT__" / "__TIMEOUT__" / "python.exe")
        vault = self.base / "__TIMEOUT__" / "vault"
        vault.mkdir(parents=True)
        with patch.object(sys, "executable", fake_python):
            files = pi.plan_plugin(vault, self.base / "state")
        source = files[".pi/extensions/beyin-v3.ts"].decode("utf-8")
        self.assertEqual(_extract_const_json(source, "PYTHON"), fake_python)
        self.assertEqual(_extract_const_json(source, "VAULT"), str(vault.resolve()))
        timeout_match = re.search(r"const TIMEOUT = (\d+)", source)
        self.assertIsNotNone(timeout_match)
        self.assertEqual(timeout_match.group(1), "20000" if os.name == "nt" else "6000")

    def test_generated_plugins_disable_cwd_exe_lookup_in_child_env(self):
        vault = self.base / "plain-vault"
        vault.mkdir()
        state = self.base / "state"
        expected = 'NoDefaultCurrentDirectoryInExePath: "1"'
        for mod, rel in (
            (opencode, ".opencode/plugins/beyin-v3.js"),
            (omp, ".omp/hooks/pre/beyin-v3.ts"),
            (pi, ".pi/extensions/beyin-v3.ts"),
        ):
            with self.subTest(module=mod.__name__):
                source = mod.plan_plugin(vault, state)[rel].decode("utf-8")
                self.assertIn(expected, source)


if __name__ == "__main__":
    unittest.main()
