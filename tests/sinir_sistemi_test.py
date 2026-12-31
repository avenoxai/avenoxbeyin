"""Synthetic unit tests for extras/sinir-sistemi/sinir_sistemi.py."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "extras" / "sinir-sistemi" / "sinir_sistemi.py"


def load_module():
    spec = importlib.util.spec_from_file_location("sinir_sistemi", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class SinirSistemiTest(unittest.TestCase):
    def test_scan_vault_health_detects_broken_links_and_drives(self) -> None:
        mod = load_module()
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            (vault / "AGENTS.md").write_text("# Agents\n\n## Ortak Kural\n", encoding="utf-8")
            comp = vault / "🔮 850-Companion"
            comp.mkdir(parents=True)
            (comp / "Core.md").write_text("# Core\n\n## Ortak Kural\n", encoding="utf-8")
            (vault / "not-a.md").write_text("Mevcut not [[Core]] ve kirik [[olmayan-not]]\n", encoding="utf-8")
            (vault / "not-b.md").write_text("Sabit yol C:\\ornek\\gizli.txt burada.\n", encoding="utf-8")

            paths = {
                "home": vault / "_empty_home",
                "vault": vault,
                "gemini_config": vault / "_empty_home" / ".gemini" / "config",
                "antigravity_dir": vault / "_empty_home" / ".gemini" / "antigravity",
                "brain_dir": vault / "_empty_home" / ".gemini" / "antigravity" / "brain",
                "agents_skills": vault / "_empty_home" / ".agents" / "skills",
                "claude_dir": vault / "_empty_home" / ".claude",
                "codex_dir": vault / "_empty_home" / ".codex",
            }
            rules = mod.scan_rules(paths)
            health = mod.scan_vault_health(paths, rules)

            self.assertGreaterEqual(health["total_notes"], 4)
            self.assertEqual(health["broken_links_total"], 1)
            self.assertEqual(health["broken_links"][0]["target"], "olmayan-not")
            self.assertEqual(health["hardcoded_drives_total"], 1)
            self.assertTrue(any(t["type"] == "Tekrar Başlık" for t in health["tensions"]))

    def test_cli_out_dir_does_not_write_inside_vault(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            vault = base / "vault"
            out_dir = base / "out"
            vault.mkdir()
            (vault / "AGENTS.md").write_text("# Sentetik Kasa\n", encoding="utf-8")

            res = subprocess.run(
                [sys.executable, str(SCRIPT_PATH), "--vault", str(vault), "--out-dir", str(out_dir), "--days", "7"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertTrue((out_dir / "Sinir-Sistemi.md").is_file())
            self.assertTrue((out_dir / "sinir-sistemi.html").is_file())
            self.assertFalse((vault / "🔮 850-Companion" / "Sinir-Sistemi.md").exists())
            self.assertFalse((vault / "scripts" / "sinir-sistemi.html").exists())


if __name__ == "__main__":
    unittest.main()
