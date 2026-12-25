"""Regression tests for Windows NTFS junction escapes in beyin_v3_triage."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_triage


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )
    else:
        link.symlink_to(target, target_is_directory=True)


def _remove_dir_link(link: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], check=False, capture_output=True)
    elif link.is_symlink():
        link.unlink()


class TriageJunctionEscapeTest(unittest.TestCase):
    def test_scan_companion_skips_junction_companion_and_presence(self):
        with tempfile.TemporaryDirectory(prefix="kasa-ornek-triage-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            outside_comp = base / "outside-comp"
            outside_pres = base / "outside-pres"
            vault.mkdir()
            outside_comp.mkdir()
            outside_pres.mkdir()

            (outside_comp / "Kurallar.md").write_text("- secret rule 1\n- secret rule 2\n", encoding="utf-8")
            (outside_comp / "Threads.md").write_text("## Active Threads\n### Secret Thread\n", encoding="utf-8")
            (outside_comp / "Last-Session.md").write_text("## 2026-12-20 10:00\n", encoding="utf-8")
            (outside_pres / "dev.json").write_text('{"heartbeat": 9999999999}', encoding="utf-8")

            comp_junc = vault / "850-Companion"
            pres_junc = vault / ".presence"
            _make_dir_link(comp_junc, outside_comp)
            _make_dir_link(pres_junc, outside_pres)
            try:
                info = beyin_v3_triage.scan_companion(vault, now=9999999999)
            finally:
                _remove_dir_link(comp_junc)
                _remove_dir_link(pres_junc)

            self.assertEqual(info["rules_count"], 0)
            self.assertEqual(info["active_threads"], 0)
            self.assertIsNone(info["last_session"])
            self.assertEqual(info["active_presence"], 0)

    def test_scan_companion_reads_regular_companion_and_presence(self):
        with tempfile.TemporaryDirectory(prefix="kasa-ornek-triage-ok-") as tmp:
            vault = Path(tmp) / "kasa-ornek"
            comp = vault / "850-Companion"
            pres = vault / ".presence"
            comp.mkdir(parents=True)
            pres.mkdir(parents=True)

            (comp / "Kurallar.md").write_text("- real rule 1\n", encoding="utf-8")
            (comp / "Threads.md").write_text("## Active Threads\n### Real Thread\n", encoding="utf-8")
            (comp / "Last-Session.md").write_text("## 2026-12-21 12:30\n", encoding="utf-8")
            (pres / "dev.json").write_text('{"heartbeat": 9999999999}', encoding="utf-8")

            info = beyin_v3_triage.scan_companion(vault, now=9999999999)
            self.assertEqual(info["rules_count"], 1)
            self.assertEqual(info["active_threads"], 1)
            self.assertEqual(info["last_session"], "2026-12-21 12:30")
            self.assertEqual(info["active_presence"], 1)


if __name__ == "__main__":
    unittest.main()
