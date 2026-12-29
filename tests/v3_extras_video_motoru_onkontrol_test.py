import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT

SCRIPT = ROOT / "extras/video-motoru/on-kontrol.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(module)
    return module


class NodeVersionTest(unittest.TestCase):
    def setUp(self):
        self.on_kontrol = load_module("on_kontrol", SCRIPT)

    def check_version(self, code, output):
        report = []
        with patch.object(self.on_kontrol.shutil, "which", return_value="node"), \
                patch.object(self.on_kontrol, "run", return_value=(code, output)), \
                patch.object(self.on_kontrol.platform, "system", return_value="Linux"):
            self.on_kontrol.check_node(report)
        self.assertEqual([item["name"] for item in report], ["node"])
        self.assertTrue(report[0]["required"])
        return report[0]

    def test_a_failed_version_command_reports_an_error_and_keeps_the_diagnostic(self):
        diagnostic = "node: error while loading shared libraries: libnode.so"
        item = self.check_version(127, diagnostic + "\n")
        self.assertEqual(item["status"], "error")
        self.assertEqual(item["detail"], diagnostic)
        self.assertTrue(item["fix"])

    def test_an_unavailable_version_command_is_not_an_outdated_version(self):
        item = self.check_version(None, "")
        self.assertEqual(item["status"], "error")
        self.assertTrue(item["detail"])
        self.assertNotIn("None", item["detail"])

    def test_a_failed_version_command_without_output_reports_its_exit_code(self):
        item = self.check_version(127, "")
        self.assertEqual(item["status"], "error")
        self.assertIn("127", item["detail"])

    def test_successful_version_commands_still_respect_the_minimum_version(self):
        minimum = self.on_kontrol.MIN_NODE
        for major, expected in ((minimum - 1, "outdated"), (minimum, "ok")):
            with self.subTest(major=major):
                version = f"v{major}.0.0"
                item = self.check_version(0, version + "\n")
                self.assertEqual(item["status"], expected)
                self.assertEqual(item["detail"], version)


class VaultProbeTest(unittest.TestCase):
    """on-kontrol.py --vault: kasa yazılabilir mi, yoksa silinemeyen geçici dosya mı."""

    def setUp(self):
        self.on_kontrol = load_module("on_kontrol", SCRIPT)

    def test_a_writable_vault_is_reported_ok_and_leaves_nothing_behind(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            self.on_kontrol.check_vault_write(report, tmp)
            self.assertEqual([item["name"] for item in report], ["kasa yazma"])
            self.assertEqual(report[0]["status"], "ok")
            self.assertTrue(report[0]["required"])
            self.assertEqual(os.listdir(tmp), [])

    def test_a_probe_file_that_cannot_be_deleted_is_a_warning_not_an_unwritable_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            with patch("os.unlink", side_effect=PermissionError(13, "Permission denied")):
                self.on_kontrol.check_vault_write(report, tmp)
            yazma = [item for item in report if item["name"] == "kasa yazma"]
            self.assertEqual(len(yazma), 1)
            self.assertEqual(yazma[0]["status"], "ok")
            self.assertTrue(self.on_kontrol.summarize(report)["ok"])
            uyarilar = [item for item in report if item["name"] != "kasa yazma"]
            self.assertEqual(len(uyarilar), 1)
            self.assertFalse(uyarilar[0]["required"])
            self.assertIn(".on-kontrol-", uyarilar[0]["detail"])
            self.assertTrue(uyarilar[0]["fix"])

    def test_a_vault_that_cannot_be_written_is_still_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            with patch("tempfile.mkstemp", side_effect=PermissionError(13, "Permission denied")):
                self.on_kontrol.check_vault_write(report, tmp)
            yazma = [item for item in report if item["name"] == "kasa yazma"]
            self.assertEqual(len(yazma), 1)
            self.assertEqual(yazma[0]["status"], "error")
            self.assertTrue(yazma[0]["required"])
            self.assertFalse(self.on_kontrol.summarize(report)["ok"])


if __name__ == "__main__":
    unittest.main()
