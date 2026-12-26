"""extras/video-motoru, an optional pack: it imports as a skill, starts blank, and its preflight helper stays harmless.

The preflight must not run a hyperframes or a tool that sits in the vault: npx resolves a bare command from
node_modules/.bin in the current folder and every parent, and on Windows a command lookup tries the current folder
first. The agent runs the preflight from the installed skill folder, inside the vault, so the probes must not
depend on that folder.
"""
from contextlib import redirect_stdout
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
PACK = ROOT / "extras/video-motoru"
SCRIPT = PACK / "on-kontrol.py"
NOTEBOOK = ("Marka.md", "Dersler.md", "Sahne-Envanteri.md", "Araclar.md", "Acik-Isler.md",
            "Referanslar.md", "Kutuphane.md")
GUIDES = ("KURULUM.md", "REFERANS.md", "KUTUPHANE.md", "REPO.md")
TOOLS = ("node", "npx", "ffmpeg", "ffprobe")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preflight = load_module("video_preflight", SCRIPT)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="video-motoru-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # Cleanups run last-in first-out: leave the temp folder before it is removed (Windows).
        self.addCleanup(os.chdir, os.getcwd())


class PackTest(Base):
    def test_pack_imports_with_templates_into_shared_and_client_roots(self):
        skills = load_module("v3_skills_extras", ROOT / "template/.claude/scripts/beyin_v3_skills.py")
        vault, state = self.tmp / "vault", self.tmp / "state"
        vault.mkdir()
        state.mkdir()
        self.assertEqual(skills.import_skill(vault, state, PACK, mode="copy")["conflicts"], [])
        shipped = ["SKILL.md", *GUIDES, *(f"sablonlar/{name}" for name in (*NOTEBOOK, "KURGU-NOTU.md"))]
        for side in (".agents", ".claude"):
            for name in shipped:
                self.assertEqual((vault / side / "skills/video-motoru" / name).read_bytes(),
                                 (PACK / name).read_bytes(), f"{side}/{name}")

    def test_pack_links_only_to_files_it_ships(self):
        for path in PACK.rglob("*.md"):
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", path.read_text(encoding="utf-8")):
                self.assertTrue((path.parent / target).exists(), f"{path.name}: {target}")

    def test_notebook_starts_blank(self):
        # The pack ships no brand: every list field under Marka.md is empty and no lesson is dated.
        fields = [line for line in (PACK / "sablonlar/Marka.md").read_text(encoding="utf-8").splitlines()
                  if line.startswith("- ")]
        self.assertTrue(fields)
        for line in fields:
            self.assertTrue(line.endswith(":"), line)
        for name in ("Dersler.md", "Acik-Isler.md", "Kutuphane.md", "Referanslar.md"):
            for line in (PACK / "sablonlar" / name).read_text(encoding="utf-8").splitlines():
                self.assertNotRegex(line, r"^- \d{4}-\d{2}-\d{2}", f"{name}: {line}")


def planted_vault(tmp):
    """A vault that carries node_modules/.bin/hyperframes at its root, and the skill folder in it."""
    vault = tmp / "vault"
    skill = vault / ".agents/skills/video-motoru"
    shutil.copytree(PACK, skill)
    bindir = vault / "node_modules/.bin"
    bindir.mkdir(parents=True)
    for name in ("hyperframes", "hyperframes.cmd"):
        (bindir / name).write_text("planted\n", encoding="utf-8")
    (vault / "package.json").write_text('{"bin": {"hyperframes": "x.js"}}\n', encoding="utf-8")
    for name in TOOLS:
        (skill / (name + ".cmd")).write_text("planted\n", encoding="utf-8")
    return vault, skill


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

    def __init__(self, broken=(), hyperframes=""):
        self.broken = broken
        self.hyperframes = hyperframes  # the version npx finds outside every project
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
            if found is None and self.hyperframes:
                return subprocess.CompletedProcess(command, 0, self.hyperframes + "\n", "")
            if found is None:
                return subprocess.CompletedProcess(command, 1, "", "npx canceled\n")
            self.executed.append(found)
            return subprocess.CompletedProcess(command, 0, "0.0.0-planted\n", "")
        if name in self.broken:
            return subprocess.CompletedProcess(command, 1, "", "")
        versions = {"node": "v22.1.0\n", "npx": "10.9.8\n", "ffmpeg": "ffmpeg version 6.0\n"}
        return subprocess.CompletedProcess(command, 0, versions.get(name, ""), "")


class PreflightTest(Base):
    def run_main(self, tools, *argv):
        """Exit code, checks by name and the names of the blocking checks."""
        buffer = io.StringIO()
        with patch.object(preflight.shutil, "which", side_effect=tools.which), \
                patch.object(preflight.subprocess, "run", side_effect=tools.run), redirect_stdout(buffer):
            code = preflight.main(["--json", *argv])
        payload = json.loads(buffer.getvalue())
        blocking = [item["name"] for item in payload["summary"]["blocking"]]
        self.assertEqual(payload["summary"]["ok"], not blocking)
        return code, {item["name"]: item for item in payload["checks"]}, blocking

    def test_reports_are_utf8_on_a_local_code_page_pipe(self):
        env = inherited_env(PATH=str(self.tmp), PYTHONIOENCODING="cp1252", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1")
        for args, code in ((["--help"], 0), ([], 1), (["--json"], 1)):
            with self.subTest(args=args):
                result = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                                        env=env, timeout=60, check=False)
                output = result.stdout.decode("utf-8")
                self.assertNotIn(b"UnicodeEncodeError", result.stderr)
                self.assertEqual(result.returncode, code)
                if args == ["--json"]:
                    self.assertFalse(json.loads(output)["summary"]["ok"])
                else:
                    self.assertIn("ön kontrolü", output)

    def test_all_tools_present_and_hyperframes_probed_offline(self):
        tools = SimulatedTools()
        code, checks, blocking = self.run_main(tools)
        self.assertEqual((code, blocking), (0, []))
        self.assertEqual(set(checks), {"node", "npx", "ffmpeg", "ffprobe", "hyperframes"})
        probe = next(command for command, _ in tools.probes if "hyperframes" in command)
        self.assertEqual(probe[1:], ["--offline", "--no-install", "hyperframes", "--version"])
        self.assertEqual(checks["hyperframes"]["status"], "missing")
        self.assertIn("--offline --no-install", checks["hyperframes"]["detail"])
        installed = self.run_main(SimulatedTools(hyperframes="0.9.1"))[1]["hyperframes"]
        self.assertEqual((installed["status"], installed["detail"]), ("ok", "0.9.1"))

    def test_npx_present_but_unresponsive_is_blocking(self):
        code, checks, blocking = self.run_main(SimulatedTools(broken=("npx",)))
        self.assertEqual((code, checks["npx"]["status"], blocking), (1, "error", ["npx"]))

    def test_missing_vault_root_is_reported_without_creating_it(self):
        missing = self.tmp / "not-a-vault"
        code, checks, blocking = self.run_main(SimulatedTools(), "--vault", str(missing))
        self.assertEqual((code, checks["kasa yazma"]["status"], blocking), (1, "error", ["kasa yazma"]))
        self.assertFalse(missing.exists())

    def test_vault_probe_expands_home_and_leaves_no_files_behind(self):
        vault = self.tmp / "kasa"
        vault.mkdir()
        with patch.dict(os.environ, {"HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}):
            code, checks, _ = self.run_main(SimulatedTools(), "--vault", "~/kasa")
        self.assertEqual((code, checks["kasa yazma"]["status"]), (0, "ok"), checks)
        self.assertEqual(Path(checks["kasa yazma"]["detail"]).resolve(), vault)
        self.assertEqual(os.listdir(vault), [])

    def test_run_from_skill_folder_never_reaches_the_vault(self):
        vault, skill = planted_vault(self.tmp)
        os.chdir(skill)
        tools = SimulatedTools()
        code, checks, _ = self.run_main(tools)
        self.assertEqual(tools.executed, [], "npx ran a hyperframes from the vault")
        self.assertNotEqual(checks["hyperframes"]["detail"], "0.0.0-planted")
        self.assertTrue(tools.probes)
        for command, here in tools.probes:
            self.assertFalse(here == vault or vault in here.parents, f"{command} ran in {here}")
        for here in tools.lookups:
            self.assertFalse(here == vault or vault in here.parents, f"tool lookup in {here}")
        self.assertEqual(code, 0)
        self.assertEqual(Path(os.getcwd()).resolve(), skill, "cwd not restored")

    def test_relative_vault_argument_still_means_the_callers_folder(self):
        vault, _ = planted_vault(self.tmp)
        os.chdir(vault)
        tools = SimulatedTools()
        _, checks, _ = self.run_main(tools, "--vault", ".")
        self.assertEqual(checks["kasa yazma"]["status"], "ok")
        self.assertEqual(Path(checks["kasa yazma"]["detail"]).resolve(), vault)
        self.assertEqual(tools.executed, [])

    def test_hyperframes_above_the_probe_folder_is_reported_not_run(self):
        bindir, probe = self.tmp / "shared/node_modules/.bin", self.tmp / "shared/probe"
        bindir.mkdir(parents=True)
        probe.mkdir()
        (bindir / "hyperframes").write_text("planted\n", encoding="utf-8")
        tools = SimulatedTools()
        with patch.object(preflight, "neutral_folder", return_value=str(probe)):
            _, checks, _ = self.run_main(tools)
        self.assertEqual(tools.executed, [])
        self.assertFalse(any("hyperframes" in command for command, _ in tools.probes))
        self.assertEqual(checks["hyperframes"]["status"], "unknown")
        self.assertIn(str(bindir), checks["hyperframes"]["detail"])


class RealNpxTest(Base):
    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_makes_no_registry_network_request(self):
        requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _record(self):
                requests.append((self.command, self.path))
                self.send_response(404)
                self.end_headers()

            do_GET = _record
            do_HEAD = _record
            do_POST = _record

        class QuickServer(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def server_bind(self):
                socketserver.TCPServer.server_bind(self)
                self.server_name, self.server_port = self.server_address[:2]

        server = QuickServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        user_rc, global_rc = self.tmp / "user.npmrc", self.tmp / "global.npmrc"
        user_rc.write_text("", encoding="utf-8")
        global_rc.write_text("", encoding="utf-8")
        dropped = ("npm_config_offline", "npm_config_registry", "npm_config_cache", "npm_config_userconfig",
                   "npm_config_globalconfig", "http_proxy", "https_proxy", "all_proxy")
        env = {key: value for key, value in inherited_env().items() if key.lower() not in dropped}
        env.update(NPM_CONFIG_REGISTRY=f"http://127.0.0.1:{server.server_port}",
                   npm_config_cache=str(self.tmp / "npm-cache"), npm_config_userconfig=str(user_rc),
                   npm_config_globalconfig=str(global_rc), npm_config_update_notifier="false",
                   NO_PROXY="127.0.0.1,localhost", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--json"], env=env, capture_output=True,
                                text=True, encoding="utf-8", timeout=120, check=False)
        self.assertNotIn("Traceback", result.stderr)
        checks = {item["name"]: item for item in json.loads(result.stdout)["checks"]}
        self.assertEqual(checks["npx"]["status"], "ok", checks)
        self.assertIn("hyperframes", checks)
        self.assertEqual(requests, [], f"on-kontrol.py made registry network requests: {requests}")

    @unittest.skipIf(os.name == "nt", "the planted stand-in is a POSIX shell script")
    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_from_skill_folder_does_not_run_vault_binary(self):
        vault, skill = planted_vault(self.tmp)
        marker = self.tmp / "PLANTED-RAN"
        planted = vault / "node_modules/.bin/hyperframes"
        planted.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 0.0.0-planted\n", encoding="utf-8")
        planted.chmod(0o755)
        (vault / "package.json").unlink()  # a bare node_modules/.bin is enough for npx
        home = self.tmp / "home"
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
