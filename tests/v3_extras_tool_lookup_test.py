"""Extras find their helper programs (ffmpeg, ffprobe, agy, codex, node, npm) on PATH only.

shutil.which looks in the current folder first on Windows (and follows a relative or empty PATH
entry everywhere). The extras are run from the vault root or a project folder, so a program
planted there must never be the one that runs. Each test plants a tool in the working folder,
puts a harmless copy of the same tool in an absolute PATH folder, runs the extra's own command
and checks that only the PATH copy ran.

The same holds one step later: an npm launcher found on PATH (codex, agy, npm) starts a bare
`node`, and that node must not come from the working folder either. Stopping a process on
Windows names taskkill by its System32 path for the same reason.
"""
import importlib.util
import json
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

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


def write_npm_shim(folder, name):
    """What `npm install -g` puts on PATH: a launcher that starts a bare `node`.

    Windows: npm's cmd-shim template. With no node.exe next to it, cmd.exe resolves `node` and
    looks in its current folder first unless NoDefaultCurrentDirectoryInExePath is set.
    Elsewhere: the `#!/usr/bin/env node` launcher, where a relative or empty PATH entry also
    means the current folder."""
    folder.mkdir(parents=True, exist_ok=True)
    if WINDOWS:
        path = folder / (name + ".cmd")
        lines = ["@ECHO off", "GOTO start", ":find_dp0", "SET dp0=%~dp0", "EXIT /b", ":start", "SETLOCAL",
                 "CALL :find_dp0", 'IF EXIST "%dp0%\\node.exe" (', '  SET "_prog=%dp0%\\node.exe"', ") ELSE (",
                 '  SET "_prog=node"', "  SET PATHEXT=%PATHEXT:;.JS;=;%", ")",
                 'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
                 f'"%dp0%\\node_modules\\{name}\\bin\\{name}.js" %*']
        path.write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
    else:
        path = folder / name
        path.write_text("#!/usr/bin/env node\nrequire('./cli.js');\n", encoding="utf-8")
        path.chmod(0o755)
    return path


def load_kapak():
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True  # never leave __pycache__ inside the pack
    try:
        spec = importlib.util.spec_from_file_location("kapak_uret_tool_lookup", KAPAK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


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

    def path_value(self, *extra):
        # "." and an empty entry are relative and mean the current folder; the absolute PATH
        # folder must still win, and the current folder must not be searched on Windows either.
        return os.pathsep.join([".", "", str(self.safe), *map(str, extra), isolated_path()])

    def run_extra(self, argv, extra_path=()):
        env = inherited_env(PATH=self.path_value(*extra_path), PYTHONIOENCODING="utf-8",
                            PYTHONDONTWRITEBYTECODE="1", NODE_PATH="")
        for name in ("KAPAK_CODEX_BIN", "KAPAK_AGY_BIN", "OPENAI_API_KEY", "NoDefaultCurrentDirectoryInExePath"):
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

    def npm_layout(self, *names):
        """npm launchers for `names` in one PATH folder, the real node in another, a node in the cwd."""
        npm_dir, node_dir = self.cwd.parent / "npm", self.cwd.parent / "nodejs"
        for name in names:
            write_npm_shim(npm_dir, name)
        write_tool(node_dir, "node", "1.0.0 safe")
        self.plant("node")
        return [npm_dir, node_dir]

    def test_kapak_kontrol_npm_codex_launcher_starts_node_from_path(self):
        # The lookup finds the npm launcher on PATH; the node it starts must not come from the cwd.
        extra = self.npm_layout("codex")
        result = self.run_extra([str(KAPAK), "kontrol", "--json"], extra_path=extra)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a node planted in the working folder ran")
        checks = {row["name"]: row for row in json.loads(result.stdout)["checks"]}
        self.assertIn("safe", checks["codex"]["detail"], checks["codex"])

    def test_kulak_goz_kontrol_npm_agy_launcher_starts_node_from_path(self):
        self.install({"ffmpeg": "ffmpeg version safe", "ffprobe": "ffprobe version safe"})
        extra = self.npm_layout("agy")
        result = self.run_extra([str(KULAK), "kontrol", "--json"], extra_path=extra)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a node planted in the working folder ran")
        rows = {row["ad"]: row for row in json.loads(result.stdout)["kontroller"]}
        self.assertIn("safe", rows["agy"]["ayrinti"], rows["agy"])

    def test_threejs_kontrol_npm_launcher_starts_node_from_path(self):
        extra = self.npm_layout("npm")
        result = self.run_extra([str(THREEJS), "--json"], extra_path=extra)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(self.planted_ran(), [], "a node planted in the working folder ran")
        checks = {item["ad"]: item for item in json.loads(result.stdout)["kontroller"]}
        self.assertIn("safe", checks["npm"]["ayrinti"], checks["npm"])

    @unittest.skipUnless(WINDOWS, "cmd.exe's current-folder lookup exists only on Windows")
    def test_kapak_child_from_inside_a_planted_folder_does_not_start_its_node(self):
        # Callers that must run Codex inside a job folder (cwd given) still get a node from PATH.
        extra = self.npm_layout("codex")
        env = inherited_env(PATH=self.path_value(*extra))
        env.pop("NoDefaultCurrentDirectoryInExePath", None)
        kapak = load_kapak()
        with mock.patch.dict(os.environ, env, clear=True):
            code, text = kapak.kos_agac([str(extra[0] / "codex.cmd"), "--version"], 60, cwd=str(self.cwd))
        self.assertEqual(self.planted_ran(), [], text)
        self.assertEqual(code, 0, text)
        self.assertIn("safe", text)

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


class KapakAgyEnvTest(unittest.TestCase):
    """agy jobs get a small environment (allowlist) and, on top of it, the child PATH rule: no
    relative or empty entries, and on Windows no current-folder lookup for the bare `node` an npm
    launcher starts."""

    def test_agy_environment_keeps_allowlist_and_drops_relative_path_entries(self):
        kapak = load_kapak()
        safe = str(Path(tempfile.gettempdir()).resolve())
        environ = inherited_env(PATH=os.pathsep.join([".", "", "rel" + os.sep + "bin", safe]),
                                GH_TOKEN="x", OPENAI_API_KEY="x", GEMINI_API_KEY="x")
        environ.pop("NoDefaultCurrentDirectoryInExePath", None)
        with mock.patch.dict(os.environ, environ, clear=True):
            env = kapak.agy_ortami()
        path_key = next(k for k in env if k.upper() == "PATH")
        self.assertEqual(env[path_key].split(os.pathsep), [safe])
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertEqual(env.get("GEMINI_API_KEY"), "x")
        extra = set(env) - {"NoDefaultCurrentDirectoryInExePath"}
        self.assertTrue(all(k.upper() in kapak.AGY_ORTAM_ADLARI or k.upper().startswith(kapak.AGY_ORTAM_ONEKLERI)
                            for k in extra), sorted(extra))
        if WINDOWS:
            self.assertEqual(env.get("NoDefaultCurrentDirectoryInExePath"), "1")


class _WindowsOs:
    """The module's `os` as Windows would show it, for the one call under test."""
    name = "nt"
    path = ntpath

    def __init__(self, real, environ):
        self._real, self.environ = real, environ

    def __getattr__(self, attr):
        return getattr(self._real, attr)


class _Running:
    pid = 4242

    def poll(self):
        return None

    def kill(self):
        pass


class KapakStopTest(unittest.TestCase):
    """Stopping a Codex or agy process on Windows runs taskkill. A bare `taskkill` is looked up
    in the current folder before System32, so the program must be named by its full path."""

    def stop_argv(self, environ):
        kapak = load_kapak()
        calls = []
        fake_subprocess = types.SimpleNamespace(run=lambda argv, *a, **k: calls.append(list(argv)))
        with mock.patch.object(kapak, "os", _WindowsOs(os, environ)), \
                mock.patch.object(kapak, "subprocess", fake_subprocess):
            kapak.surec_oldur(_Running())
        self.assertEqual(len(calls), 1, calls)
        return calls[0]

    def test_taskkill_is_named_by_its_system32_path(self):
        argv = self.stop_argv({"SystemRoot": "D:\\Win"})
        self.assertEqual(argv[0], "D:\\Win\\System32\\taskkill.exe")
        self.assertEqual(argv[1:4], ["/F", "/T", "/PID"])

    def test_taskkill_without_systemroot_uses_default_windows_folder(self):
        argv = self.stop_argv({})
        self.assertEqual(argv[0], "C:\\Windows\\System32\\taskkill.exe")

    @unittest.skipUnless(WINDOWS, "taskkill exists only on Windows")
    def test_taskkill_path_stops_a_real_process_tree(self):
        kapak = load_kapak()
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], **kapak._ayri_grup())
        try:
            kapak.surec_oldur(proc)
            self.assertIsNotNone(proc.wait(timeout=60))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    unittest.main()
