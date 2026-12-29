import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import graf_kontrol


class GrafKontrolTurkishITest(unittest.TestCase):
    def test_turkish_i_wikilinks_resolve_and_clear_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            (vault / "knowledge").mkdir(parents=True)
            (vault / "knowledge" / "İstanbul.md").write_text("# İstanbul\n", encoding="utf-8")
            (vault / "knowledge" / "Iğdır.md").write_text("# Iğdır\n", encoding="utf-8")
            (vault / "knowledge" / "a.md").write_text(
                "[[istanbul]] [[İSTANBUL]] [[ığdır]] [[IĞDIR]]\n", encoding="utf-8"
            )

            total, broken, orphans = graf_kontrol.tara(vault)
            self.assertEqual(total, 3)
            self.assertEqual(broken, [])
            self.assertEqual(orphans, [])

    def test_missing_turkish_target_still_reported_via_cli(self):
        script = SCRIPTS / "graf_kontrol.py"
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            (vault / "knowledge").mkdir(parents=True)
            (vault / "knowledge" / "İstanbul.md").write_text("# İstanbul\n", encoding="utf-8")
            (vault / "knowledge" / "a.md").write_text(
                "[[istanbul]] [[olmayan-istanbul]]\n", encoding="utf-8"
            )

            proc = subprocess.run(
                [sys.executable, str(script), "--tam"],
                cwd=str(vault),
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("kirik baglanti: 1", proc.stdout)
            self.assertIn("[[olmayan-istanbul]]", proc.stdout)
            self.assertNotIn("[[istanbul]]", proc.stdout)


if __name__ == "__main__":
    unittest.main()
