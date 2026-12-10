"""Extras find their helper programs (ffmpeg, ffprobe, agy, codex, node, npm) on PATH only.

shutil.which looks in the current folder first on Windows (and follows a relative or empty PATH
entry everywhere). The extras are run from the vault root or a project folder, so a program
planted there must never be the one that runs. Each test plants a tool in the working folder,
puts a harmless copy of the same tool in an absolute PATH folder, runs the extra's own command
and checks that only the PATH copy ran.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from v3_package_helpers import inherited_env, isolated_path  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
KULAK = ROOT / "extras/kulak-goz/kulak_goz.py"
KAPAK = ROOT / "extras/kapak-uretimi/uret.py"
THREEJS = ROOT / "extras/threejs-motoru/arac/kontrol.py"
WINDOWS = os.name == "nt"


def write_tool(folder, name, output, marker=None):
    """A runnable stand-in for `name`: a .cmd file on Windows, a shell script elsewhere."""
    folder.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        path = folder / (name + ".cmd")
        lines = ["@echo off"]
        if marker:
            lines.append(f'echo {name}>>"{marker}"')
        lines.append(f"echo {output}")
        path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    else:
        path = folder / name
        lines = ["#!/bin/sh"]
        if marker:
            lines.append(f"echo {name} >> '{marker}'")
        lines.append(f"echo '{output}'")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        path.chmod(0o755)
    return path


class PlantedToolTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.cwd = base / "kasa"      # the folder the user runs the extra from (vault root)
        self.safe = base / "araclar"  # an absolute PATH folder with the real tools
        self.marker = base / "PWNED"
        self.cwd.mkdir()

    def plant(self, *names):
        for name in names:
            write_tool(self.cwd, name, f"{name} version planted", self.marker)

    def install(self, outputs):
        for name, output in outputs.items():
            write_tool(self.safe, name, output)

    def path_value(self):
        # "." and an empty entry are relative and mean the current folder; the absolute PATH
        # folder must still win, and the current folder must not be searched on Windows either.
        return os.pathsep.join([".", "", str(self.safe), isolated_path()])

    def run_extra(self, argv):
        env = inherited_env(PATH=self.path_value(), PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
                            NODE_PATH="")
        for name in ("KAPAK_CODEX_BIN", "KAPAK_AGY_BIN", "OPENAI_API_KEY"):
            env.pop(name, None)
        return subprocess.run([sys.executable, *argv], cwd=self.cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", env=env, timeout=180, check=False)

    def planted_ran(self):
        return self.marker.read_text(encoding="utf-8", errors="replace").split() if self.marker.exists() else []

    def test_kulak_goz_kontrol_runs_only_path_tools(self):
        tools = ("ffmpeg", "ffprobe", "agy")
        self.plant(*tools)
        self.install({name: f"{name} version safe" for name in tools})
        result = self.run_extra([str(KULAK), "kontrol", "--json"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a tool planted in the working folder ran")
        rows = {row["ad"]: row for row in json.loads(result.stdout)["kontroller"]}
        for name in tools:
            self.assertIn("safe", rows[name]["ayrinti"], rows[name])

    def test_kapak_kontrol_runs_only_path_tools(self):
        tools = ("codex", "agy", "ffmpeg")
        self.plant(*tools)
        self.install({name: f"{name} version safe" for name in tools})
        result = self.run_extra([str(KAPAK), "kontrol", "--json"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a tool planted in the working folder ran")
        checks = {row["name"]: row for row in json.loads(result.stdout)["checks"]}
        self.assertIn("safe", checks["codex"]["detail"], checks["codex"])

    def test_kapak_bare_codex_bin_name_is_looked_up_on_path(self):
        # `--codex-bin codex` names a program, not a file in the current folder.
        self.plant("codex")
        self.install({"codex": "codex version safe"})
        result = self.run_extra([str(KAPAK), "kontrol", "--json", "--codex-bin", "codex"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a codex planted in the working folder ran")
        checks = {row["name"]: row for row in json.loads(result.stdout)["checks"]}
        self.assertIn("safe", checks["codex"]["detail"], checks["codex"])

    def test_kapak_jpg_converter_is_absolute_path_tool(self):
        self.plant("ffmpeg")
        self.install({"ffmpeg": "ffmpeg version safe"})
        probe = ("import importlib.util, json, sys\n"
                 "spec = importlib.util.spec_from_file_location('kapak_uret', sys.argv[1])\n"
                 "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
                 "print(json.dumps(mod.donusturucu()))\n")
        result = self.run_extra(["-c", probe, str(KAPAK)])
        self.assertNotIn("Traceback", result.stderr)
        tool, binary = json.loads(result.stdout)
        self.assertEqual(tool, "ffmpeg")
        self.assertTrue(os.path.isabs(binary), binary)
        self.assertEqual(Path(binary).resolve().parent, self.safe)

    def test_threejs_kontrol_runs_only_path_tools(self):
        self.plant("node", "npm", "chromium")
        self.install({"node": "v20.1.0", "npm": "10.0.0-safe"})
        result = self.run_extra([str(THREEJS), "--json"])
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a tool planted in the working folder ran")
        checks = {item["ad"]: item for item in json.loads(result.stdout)["kontroller"]}
        self.assertEqual(checks["node"]["ayrinti"], "v20.1.0")
        self.assertEqual(checks["npm"]["ayrinti"], "10.0.0-safe")
        browser = checks["tarayici"].get("yol") or ""
        if browser:
            self.assertTrue(os.path.isabs(browser), browser)
            self.assertNotEqual(Path(browser).resolve().parent, self.cwd, browser)


if __name__ == "__main__":
    unittest.main()
