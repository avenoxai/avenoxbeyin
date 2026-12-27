"""Exercise the optional video-motoru preflight helper with simulated tools."""
import io
import json
import os
from contextlib import chdir, redirect_stdout
from pathlib import Path
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, inherited_env
from v3_update_test import load

SCRIPT = ROOT / "extras/video-motoru/on-kontrol.py"
preflight = load(SCRIPT, "video_preflight")
TOOLS = {"node": "v22.1.0", "npx": "10.9.8", "ffmpeg": "ffmpeg version 6.0", "ffprobe": "6.0"}


class ProbeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.probes, self.lookups, self.asked = [], [], []

    def probe(self, *args, npx=True, cached=True, code=0, blocking=()):
        def which(name):
            self.lookups.append(Path.cwd().resolve())
            self.asked.append(name)
            return f"/fake/bin/{name}" if name in TOOLS else None

        def run(command, real=subprocess.run, **options):
            if isinstance(command, str):  # Python itself asks Windows for its version with "ver"
                return real(command, **options)
            self.probes.append((command, Path(options.get('cwd') or '.').resolve()))
            name = Path(command[0]).name
            if "hyperframes" in command:
                version = "1.0.0" if cached else ""
            else:
                version = "" if name == 'npx' and not npx else TOOLS[name]
            return subprocess.CompletedProcess(command, int(not version), version, "")

        buffer = io.StringIO()
        with (patch.object(shutil, "which", which), patch.object(subprocess, "run", run), redirect_stdout(buffer)):
            self.assertEqual(preflight.main(["--json", *args]), code)
        payload = json.loads(buffer.getvalue())
        self.assertEqual(payload["summary"]["ok"], code == 0)
        self.assertEqual([x["name"] for x in payload["summary"]["blocking"]], list(blocking))
        return {item["name"]: item for item in payload["checks"]}


def planted_vault(tmp):
    """A vault that carries node_modules/.bin/hyperframes at its root, and the skill folder in it."""
    vault = Path(tmp) / "vault"
    skill = vault / ".agents" / "skills" / "video-motoru"
    shutil.copytree(SCRIPT.parent, skill)
    bindir = vault / "node_modules" / ".bin"
    bindir.mkdir(parents=True)
    for name in ("hyperframes", "hyperframes.cmd"):
        (bindir / name).write_text("planted\n", encoding="utf-8")
    (vault / "package.json").write_text('{"bin": {"hyperframes": "x.js"}}\n', encoding="utf-8")
    for name in TOOLS:
        (skill / (name + ".cmd")).write_text("planted\n", encoding="utf-8")
    return vault.resolve(), skill


class PreflightNpxCwdTest(ProbeCase):
    def test_run_from_skill_or_vault_never_uses_it_for_tool_lookup(self):
        vault, skill = planted_vault(self.tmp)
        for folder in (skill, vault):
            with self.subTest(folder=folder), chdir(folder):
                check = self.probe("--vault", ".", cached=False)
                self.assertEqual(Path.cwd().resolve(), folder)
                self.assertEqual(check["kasa yazma"]["status"], "ok")
                self.assertEqual(Path(check["kasa yazma"]["detail"]).resolve(), folder)
                self.assertTrue(self.probes and self.lookups)
                for here in self.lookups + [cwd for _, cwd in self.probes]:
                    self.assertFalse(here.is_relative_to(vault), here)

    def test_hyperframes_above_the_probe_folder_is_reported_not_run(self):
        shared = self.tmp / "shared"
        folder = shared / "node_modules/.bin"
        folder.mkdir(parents=True)
        (folder / "hyperframes").write_bytes(b"planted\n")
        probe = shared / "probe"
        probe.mkdir()
        with patch.object(preflight, "neutral_folder", return_value=str(probe)):
            check = self.probe()["hyperframes"]
        self.assertFalse(any("hyperframes" in command for command, _ in self.probes))
        self.assertEqual(check["status"], "unknown")
        self.assertIn(str(folder), check["detail"])


class PreflightTest(ProbeCase):
    def test_responding_tools_and_blocking_npx_failure(self):
        self.assertEqual(set(self.probe()), set(TOOLS) | {"hyperframes"})
        self.assertEqual(self.asked.count("npx"), 1)  # one lookup for both probes
        self.assertEqual(self.probe(npx=False, code=1, blocking=("npx",))["npx"]["status"], "error")

    def test_vault_probe_expands_home_and_leaves_no_files_or_folders(self):
        vault = self.tmp / "kasa"
        with patch.dict(os.environ, HOME=str(self.tmp), USERPROFILE=str(self.tmp)):
            self.assertEqual(self.probe("--vault", "~/kasa", code=1, blocking=("kasa yazma",))["kasa yazma"]["status"], "error")
            self.assertFalse(vault.exists())
            vault.mkdir()
            check = self.probe("--vault", "~/kasa")["kasa yazma"]
            self.assertEqual((check["status"], Path(check["detail"]).resolve()), ("ok", vault))
            self.assertEqual(list(vault.iterdir()), [])

    def test_hyperframes_is_optional_and_offline(self):
        check = self.probe(cached=False)["hyperframes"]
        probe, = [cmd for cmd, _ in self.probes if "hyperframes" in cmd]
        self.assertEqual(probe[1:], ["--offline", "--no-install", "hyperframes", "--version"])
        self.assertEqual(check["status"], "missing")
        self.assertIn("--offline --no-install", check["detail"])

    def test_local_code_page_pipe_gets_utf8_output(self):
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

    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_real_npx_cli_makes_no_registry_network_request(self):
        vault, skill = planted_vault(self.tmp)
        marker = self.tmp / 'PLANTED-RAN'
        if os.name != 'nt':
            planted = vault / 'node_modules/.bin/hyperframes'
            planted.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 0.0.0-planted\n", encoding='utf-8')
            planted.chmod(0o755)
            (vault / 'package.json').unlink()
        requests = []

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                requests.append(self.client_address)

        server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        user, system = self.tmp / "user.npmrc", self.tmp / "global.npmrc"
        user.touch()
        system.touch()
        env = {key: value for key, value in inherited_env().items()
               if not key.lower().startswith("npm_config_") and not key.lower().endswith("_proxy")}
        env.update(NPM_CONFIG_REGISTRY=f"http://127.0.0.1:{server.server_address[1]}", npm_config_cache=str(self.tmp / "cache"),
                   npm_config_userconfig=str(user), npm_config_globalconfig=str(system), npm_config_update_notifier="false",
                   NO_PROXY="127.0.0.1,localhost", PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-I", "-B", "on-kontrol.py", "--json"], cwd=skill, env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.assertNotIn("Traceback", result.stderr)
        payload = json.loads(result.stdout)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertEqual(checks["npx"]["status"], "ok", payload)
        self.assertFalse(marker.exists())
        self.assertNotEqual(checks["hyperframes"]["detail"], "0.0.0-planted")
        self.assertEqual(requests, [], f"on-kontrol.py made registry network requests: {requests}")


if __name__ == "__main__":
    unittest.main()
