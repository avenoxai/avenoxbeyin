"""Exercise the optional video-motoru preflight helper with simulated tools."""
import importlib.util
import io
import json
import os
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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

    def test_all_tools_present_exits_zero(self):
        code, output = self.run_main(["--json"])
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


if __name__ == "__main__":
    unittest.main()
