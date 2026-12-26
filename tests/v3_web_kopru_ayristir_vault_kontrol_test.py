"""Regression tests for fail-closed --vault validation in `ayristir` and
runtime-state / secret-list / companion-error checks in `kontrol`.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "extras/web-kopru/web_kopru.py"


def links_supported() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / "a", Path(tmp) / "b")
            return True
        except (OSError, NotImplementedError):
            return False


LINKS = links_supported()


def make_vault(base: Path) -> Path:
    vault = base / "vault"
    comp = vault / "🔮 850-Companion"
    comp.mkdir(parents=True, exist_ok=True)
    (comp / "Core.md").write_text("# Core\nDemo.\n", encoding="utf-8")
    return vault


class WebKopruAyristirVaultKontrolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="wk-vk-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.vault = make_vault(self.base)
        self.home = self.base / "home"
        self.home.mkdir()

    def run_cli(self, *args):
        env = inherited_env(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            XDG_STATE_HOME=str(self.home / ".local/state"),
            LOCALAPPDATA=str(self.home / "AppData/Local"),
        )
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SCRIPT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=30,
        )

    def test_ayristir_rejects_missing_or_file_explicit_vault(self):
        note = self.base / "note.md"
        note.write_text(
            "[BEYIN-NOTU]\n"
            "tarih: 2026-12-26\n"
            "proje: Demo\n"
            "tur: karar\n"
            "baslik: Test\n"
            "ozet:\n"
            "- Gizli deger: CORP-CUSTOM-9999\n"
            "[/BEYIN-NOTU]\n",
            encoding="utf-8",
        )
        missing = self.base / "does-not-exist"
        res_missing = self.run_cli("ayristir", "--file", str(note), "--vault", str(missing), "--json")
        self.assertEqual(res_missing.returncode, 1, res_missing.stdout + res_missing.stderr)
        self.assertEqual(json.loads(res_missing.stdout)["error"], "invalid_vault")

        as_file = self.base / "not-a-dir.txt"
        as_file.write_text("x", encoding="utf-8")
        res_file = self.run_cli("ayristir", "--file", str(note), "--vault", str(as_file), "--json")
        self.assertEqual(res_file.returncode, 1, res_file.stdout + res_file.stderr)
        self.assertEqual(json.loads(res_file.stdout)["error"], "invalid_vault")

    @unittest.skipUnless(LINKS, "symlinks unavailable")
    def test_ayristir_rejects_symlink_explicit_vault(self):
        note = self.base / "note.md"
        note.write_text("[BEYIN-NOTU]\ntarih: 2026-12-26\nproje: Demo\n[/BEYIN-NOTU]\n", encoding="utf-8")
        link = self.base / "vault-link"
        os.symlink(self.vault, link, target_is_directory=True)
        res = self.run_cli("ayristir", "--file", str(note), "--vault", str(link), "--json")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        self.assertEqual(json.loads(res.stdout)["error"], "invalid_vault")

    def test_kontrol_detects_invalid_pin_and_invalid_secret_list(self):
        # Corrupt runtime pin
        (self.vault / ".beyin-runtime.json").write_text("{broken", encoding="utf-8")
        bad_pin = self.run_cli("kontrol", "--vault", str(self.vault), "--json")
        self.assertEqual(bad_pin.returncode, 1, bad_pin.stdout + bad_pin.stderr)
        info_pin = json.loads(bad_pin.stdout)
        self.assertEqual(info_pin["status"], "needs_attention")
        self.assertEqual(info_pin["state"], "runtime_pin_invalid")

        # Valid pin pointing to a state with an invalid secret-patterns.txt (< 4 chars)
        state = self.base / "custom-state"
        state.mkdir()
        (state / "secret-patterns.txt").write_text("abc\n", encoding="utf-8")
        (self.vault / ".beyin-runtime.json").write_text(
            json.dumps({"state": str(state.resolve()), "schema": 1}), encoding="utf-8"
        )
        bad_list = self.run_cli("kontrol", "--vault", str(self.vault), "--json")
        self.assertEqual(bad_list.returncode, 1, bad_list.stdout + bad_list.stderr)
        info_list = json.loads(bad_list.stdout)
        self.assertEqual(info_list["status"], "needs_attention")
        self.assertEqual(info_list["state"], "secret_patterns_invalid")

        # Unresolved custom pin requires --state; providing valid --state passes kontrol
        (self.vault / ".beyin-runtime.json").write_text(
            json.dumps({"state": str((self.base / "missing-state").resolve()), "schema": 1}),
            encoding="utf-8",
        )
        unresolved = self.run_cli("kontrol", "--vault", str(self.vault), "--json")
        self.assertEqual(unresolved.returncode, 1, unresolved.stdout + unresolved.stderr)
        self.assertEqual(json.loads(unresolved.stdout)["state"], "runtime_state_not_found_use_state")

        good_state = self.base / "good-state"
        good_state.mkdir()
        (good_state / "secret-patterns.txt").write_text("CORP-CUSTOM-9999\n", encoding="utf-8")
        resolved = self.run_cli("kontrol", "--vault", str(self.vault), "--state", str(good_state), "--json")
        self.assertEqual(resolved.returncode, 0, resolved.stdout + resolved.stderr)
        info_ok = json.loads(resolved.stdout)
        self.assertEqual(info_ok["status"], "ok")
        self.assertEqual(info_ok["state"], "ok")

    def test_kontrol_reports_ambiguous_companion_error(self):
        preferred = self.vault / "🔮 850-Companion"
        preferred.rename(self.vault / "A 850-Companion")
        (self.vault / "B 850-Companion").mkdir()
        res = self.run_cli("kontrol", "--vault", str(self.vault), "--json")
        self.assertEqual(res.returncode, 1, res.stdout + res.stderr)
        info = json.loads(res.stdout)
        self.assertEqual(info["status"], "needs_attention")
        self.assertFalse(info["companion_found"])
        self.assertEqual(info["companion_error"], "ambiguous_companion")


if __name__ == "__main__":
    unittest.main()
