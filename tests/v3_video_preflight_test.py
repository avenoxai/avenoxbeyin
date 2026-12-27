"""Exercise the optional video-motoru preflight helper with simulated tools."""
import http.server
import importlib.util
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, call, patch

from tests.v3_package_helpers import inherited_env

SCRIPT = Path(__file__).resolve().parents[1] / "extras/video-motoru/on-kontrol.py"
spec = importlib.util.spec_from_file_location("video_preflight", SCRIPT)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)

TOOLS = ("node", "npx", "ffmpeg", "ffprobe")


def fake_which(name):
    return f"/fake/bin/{name}" if name in TOOLS else None


def fake_run(command, timeout=20):
    name = os.path.basename(command[0])
    if name == "node":
        return 0, "v22.1.0\n"
    if name == "npx":
        return (0, "1.0.0\n") if "--no-install" in command else (0, "10.9.8\n")
    if name == "ffmpeg":
        return 0, "ffmpeg version 6.0\n"
    return 1, ""


class PreflightTest(unittest.TestCase):
    def run_main(self, argv, which=fake_which, run=fake_run):
        buffer = io.StringIO()
        with patch.object(preflight.shutil, "which", side_effect=which), \
                patch.object(preflight, "run", side_effect=run):
            with redirect_stdout(buffer):
                code = preflight.main(argv)
        return code, buffer.getvalue()

    def test_local_code_page_pipe_gets_utf8_output(self):
        with tempfile.TemporaryDirectory() as empty:
            env = inherited_env(PATH=empty, PYTHONIOENCODING="cp1252", PYTHONUTF8="0", PYTHONDONTWRITEBYTECODE="1")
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

    def test_all_tools_present_one_npx_lookup_for_both_probes(self):
        lookup = Mock(side_effect=fake_which)
        code, output = self.run_main(["--json"], which=lookup)
        self.assertEqual(lookup.call_args_list.count(call("npx")), 1)
        payload = json.loads(output)
        self.assertEqual(code, 0)
        self.assertTrue(payload["summary"]["ok"])
        self.assertEqual(payload["summary"]["blocking"], [])
        self.assertEqual({item["name"] for item in payload["checks"]},
                         {"node", "npx", "ffmpeg", "ffprobe", "hyperframes"})

    def test_npx_present_but_unresponsive_is_blocking(self):
        def failing_npx(command, timeout=20):
            if os.path.basename(command[0]) == "npx" and "--no-install" not in command:
                return 1, ""
            return fake_run(command, timeout)

        code, output = self.run_main(["--json"], run=failing_npx)
        payload = json.loads(output)
        npx = next(item for item in payload["checks"] if item["name"] == "npx")
        self.assertEqual(npx["status"], "error")
        self.assertEqual(code, 1)
        self.assertIn("npx", [item["name"] for item in payload["summary"]["blocking"]])

    def test_missing_vault_root_is_reported_without_creating_it(self):
        with tempfile.TemporaryDirectory() as parent:
            missing = os.path.join(parent, "not-a-vault")
            report = []
            preflight.check_vault_write(report, missing)
            self.assertEqual(report[0]["status"], "error")
            self.assertFalse(os.path.exists(missing))

    def test_vault_probe_leaves_no_files_behind(self):
        with tempfile.TemporaryDirectory() as vault:
            report = []
            preflight.check_vault_write(report, vault)
            self.assertEqual(report[0]["status"], "ok")
            self.assertEqual(os.listdir(vault), [])

    def test_vault_tilde_expands_home(self):
        with tempfile.TemporaryDirectory() as home:
            vault = Path(home) / "kasa"
            vault.mkdir()
            with patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
                code, output = self.run_main(["--vault", "~/kasa", "--json"])
            payload = json.loads(output)
            kasa = next(item for item in payload["checks"] if item["name"] == "kasa yazma")
            self.assertEqual(code, 0, payload)
            self.assertEqual(kasa["status"], "ok")
            self.assertEqual(Path(kasa["detail"]).resolve(), vault.resolve())
            self.assertEqual(os.listdir(vault), [])

    def test_hyperframes_probe_passes_offline_and_no_install_to_npx(self):
        commands = []

        def recording_run(command, timeout=20):
            commands.append(list(command))
            if os.path.basename(command[0]) == "npx" and "hyperframes" in command:
                return 1, "not cached\n"
            return fake_run(command, timeout)

        code, output = self.run_main(["--json"], run=recording_run)
        payload = json.loads(output)
        self.assertEqual(code, 0)
        probe = next(cmd for cmd in commands if "hyperframes" in cmd)
        self.assertEqual(probe[1:], ["--offline", "--no-install", "hyperframes", "--version"])
        hyper = next(item for item in payload["checks"] if item["name"] == "hyperframes")
        self.assertEqual(hyper["status"], "missing")
        self.assertIn("--offline --no-install", hyper["detail"])

    @unittest.skipUnless(shutil.which("npx"), "needs the real npx")
    def test_real_npx_cli_makes_no_registry_network_request(self):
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
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        with tempfile.TemporaryDirectory() as tmp:
            user_rc = Path(tmp) / "user.npmrc"
            global_rc = Path(tmp) / "global.npmrc"
            user_rc.write_text("", encoding="utf-8")
            global_rc.write_text("", encoding="utf-8")
            env = {
                k: v for k, v in inherited_env().items()
                if k.lower() not in (
                    "npm_config_offline", "npm_config_registry", "npm_config_cache",
                    "npm_config_userconfig", "npm_config_globalconfig",
                    "http_proxy", "https_proxy", "all_proxy",
                )
            }
            env.update(
                NPM_CONFIG_REGISTRY=f"http://127.0.0.1:{server.server_port}",
                npm_config_cache=str(Path(tmp) / "npm-cache"),
                npm_config_userconfig=str(user_rc),
                npm_config_globalconfig=str(global_rc),
                npm_config_update_notifier="false",
                NO_PROXY="127.0.0.1,localhost",
                PYTHONDONTWRITEBYTECODE="1",
                PYTHONIOENCODING="utf-8",
            )
            result = subprocess.run(
                [sys.executable, "-B", str(SCRIPT), "--json"],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=120, check=False,
            )
        self.assertNotIn("Traceback", result.stderr)
        payload = json.loads(result.stdout)
        checks = {item["name"]: item for item in payload["checks"]}
        self.assertEqual(checks["npx"]["status"], "ok", payload)
        self.assertIn("hyperframes", checks)
        self.assertEqual(requests, [], f"on-kontrol.py made registry network requests: {requests}")


if __name__ == "__main__":
    unittest.main()
