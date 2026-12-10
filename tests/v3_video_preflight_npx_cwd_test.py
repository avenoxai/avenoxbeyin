"""video-motoru preflight must not run a hyperframes or a tool that sits in the vault.

npx resolves a bare command from node_modules/.bin in the current folder and every parent, and
on Windows a command lookup tries the current folder first. The agent runs the preflight from the
installed skill folder, inside the vault, so the probes must not depend on that folder.
"""
import importlib.util
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/video-motoru"
SCRIPT = PACK / "on-kontrol.py"
spec = importlib.util.spec_from_file_location("video_preflight_npx_cwd", SCRIPT)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)

TOOLS = ("node", "npx", "ffmpeg", "ffprobe")


def planted_vault(tmp):
    """A vault that carries node_modules/.bin/hyperframes at its root, and the skill folder in it."""
    vault = Path(tmp) / "vault"
    skill = vault / ".agents" / "skills" / "video-motoru"
    shutil.copytree(PACK, skill)
    bindir = vault / "node_modules" / ".bin"
    bindir.mkdir(parents=True)
    for name in ("hyperframes", "hyperframes.cmd"):
        (bindir / name).write_text("planted\n", encoding="utf-8")
    (vault / "package.json").write_text('{"bin": {"hyperframes": "x.js"}}\n', encoding="utf-8")
    for name in TOOLS:
        (skill / (name + ".cmd")).write_text("planted\n", encoding="utf-8")
    return vault.resolve(), skill


def npm_would_run(folder):
    """npm exec's lookup for a bare name: node_modules/.bin in the folder and each parent."""
    current = Path(folder).resolve()
    for place in (current, *current.parents):
        candidate = place / "node_modules" / ".bin" / "hyperframes"
        if candidate.is_file():
            return candidate
    return None


class SimulatedTools:
    """Stands in for the real tools; records where each lookup and probe happens."""

    def __init__(self, vault):
        self.vault = vault
        self.lookups = []
        self.probes = []
        self.executed = []

    def which(self, name, *args, **kwargs):
        self.lookups.append(Path(os.getcwd()).resolve())
        return f"/fake/bin/{name}" if name in TOOLS else None

    def run(self, command, *args, **kwargs):
        here = Path(kwargs.get("cwd") or os.getcwd()).resolve()
        self.probes.append((list(command), here))
        name = os.path.basename(command[0])
        if name == "npx" and "hyperframes" in command:
            found = npm_would_run(here)
            if found is None:
                return subprocess.CompletedProcess(command, 1, "", "npx canceled\n")
            self.executed.append(found)
            return subprocess.CompletedProcess(command, 0, "0.0.0-planted\n", "")
        versions = {"node": "v22.1.0\n", "npx": "10.9.8\n", "ffmpeg": "ffmpeg version 6.0\n"}
        return subprocess.CompletedProcess(command, 0, versions.get(name, ""), "")


class PreflightNpxCwdTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vm-npx-cwd-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Cleanups run last-in first-out: leave the temp folder before it is removed (Windows).
        self.addCleanup(os.chdir, os.getcwd())

    def run_main(self, tools, argv=("--json",)):
        buffer = io.StringIO()
        with patch.object(preflight.shutil, "which", side_effect=tools.which), \
                patch.object(preflight.subprocess, "run", side_effect=tools.run), redirect_stdout(buffer):
            code = preflight.main(list(argv))
        payload = json.loads(buffer.getvalue())
        return code, {item["name"]: item for item in payload["checks"]}

    def test_run_from_skill_folder_never_reaches_the_vault(self):
        vault, skill = planted_vault(self.tmp)
        os.chdir(skill)
        tools = SimulatedTools(vault)
        code, checks = self.run_main(tools)
        self.assertEqual(tools.executed, [], "npx ran a hyperframes from the vault")
        self.assertNotEqual(checks["hyperframes"]["detail"], "0.0.0-planted")
        self.assertTrue(tools.probes)
        for command, here in tools.probes:
            self.assertFalse(here == vault or vault in here.parents, f"{command} ran in {here}")
        for here in tools.lookups:
            self.assertFalse(here == vault or vault in here.parents, f"tool lookup in {here}")
        self.assertEqual(code, 0)
        self.assertEqual(Path(os.getcwd()).resolve(), skill.resolve(), "cwd not restored")

    def test_relative_vault_argument_still_means_the_callers_folder(self):
        vault, skill = planted_vault(self.tmp)
        os.chdir(vault)
        tools = SimulatedTools(vault)
        _, checks = self.run_main(tools, ("--json", "--vault", "."))
        self.assertEqual(checks["kasa yazma"]["status"], "ok")
        self.assertEqual(Path(checks["kasa yazma"]["detail"]).resolve(), vault)
        self.assertEqual(tools.executed, [])

    def test_hyperframes_above_the_probe_folder_is_reported_not_run(self):
        shared = Path(self.tmp) / "shared"
        (shared / "node_modules" / ".bin").mkdir(parents=True)
        (shared / "node_modules" / ".bin" / "hyperframes").write_text("planted\n", encoding="utf-8")
        probe = shared / "probe"
        probe.mkdir()
        tools = SimulatedTools(Path(self.tmp) / "vault")
        with patch.object(preflight, "neutral_folder", return_value=str(probe)):
            _, checks = self.run_main(tools)
        self.assertEqual(tools.executed, [])
        self.assertFalse(any("hyperframes" in command for command, _ in tools.probes))
        self.assertEqual(checks["hyperframes"]["status"], "unknown")
        self.assertIn(str((shared / "node_modules" / ".bin").resolve()), checks["hyperframes"]["detail"])

    @unittest.skipIf(os.name == "nt", "the planted stand-in is a POSIX shell script")
    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_real_npx_from_skill_folder_does_not_run_vault_binary(self):
        vault, skill = planted_vault(self.tmp)
        marker = Path(self.tmp) / "PLANTED-RAN"
        planted = vault / "node_modules" / ".bin" / "hyperframes"
        planted.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 0.0.0-planted\n", encoding="utf-8")
        planted.chmod(0o755)
        (vault / "package.json").unlink()  # a bare node_modules/.bin is enough for npx
        home = Path(self.tmp) / "home"
        home.mkdir()
        env = inherited_env(HOME=str(home), npm_config_cache=str(home / ".npm"),
                            npm_config_update_notifier="false", npm_config_offline="true",
                            PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, "-I", "on-kontrol.py", "--json"], cwd=skill, env=env,
                                capture_output=True, text=True, timeout=180)
        checks = {item["name"]: item for item in json.loads(result.stdout)["checks"]}
        self.assertFalse(marker.exists(), "the preflight ran the hyperframes planted in the vault")
        self.assertNotEqual(checks["hyperframes"]["detail"], "0.0.0-planted")


if __name__ == "__main__":
    unittest.main()
