"""Real Windows NTFS junction (`mklink /J`) containment tests for extras/hivemind."""
import argparse
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HIVEMIND_DIR = ROOT / "extras" / "hivemind"
if str(HIVEMIND_DIR) not in sys.path:
    sys.path.insert(0, str(HIVEMIND_DIR))

import hivemind


def _make_junction(link: Path, target: Path) -> None:
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )


def _remove_junction(link: Path) -> None:
    if link.exists() or os.path.lexists(link):
        subprocess.run(
            ["cmd", "/c", "rmdir", str(link)],
            check=False,
            capture_output=True,
            text=True,
        )


@unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
class HivemindJunctionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-hm-junc-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.vault = self.base / "kasa-ornek"
        (self.vault / ".agents").mkdir(parents=True)
        (self.vault / "beyin.py").write_text("# synthetic marker\n", encoding="utf-8")
        self.vault_target = self.vault / "nested-kovan"
        self.vault_target.mkdir()
        self.outside_drafts = self.base / "outside-drafts"
        self.outside_drafts.mkdir()
        self.kovan_junc = self.base / "kovan-junc"
        _make_junction(self.kovan_junc, self.vault_target)
        self.addCleanup(_remove_junction, self.kovan_junc)

    def test_komut_kur_refuses_junction_pointing_into_vault(self) -> None:
        args = argparse.Namespace(ad="user", kovan=str(self.kovan_junc), adres=str(self.base / "remote.git"))
        with self.assertRaises(hivemind.Hata):
            hivemind.komut_kur(args)
        self.assertFalse(
            (self.vault_target / "HEAD").exists(),
            "komut_kur initialized a bare git repo inside the vault through an NTFS junction!",
        )

    def test_taslak_klasoru_refuses_junction(self) -> None:
        kovan = self.base / "kovan-real"
        kovan.mkdir()
        taslak_junc = kovan / hivemind.TASLAKLAR
        _make_junction(taslak_junc, self.outside_drafts)
        self.addCleanup(_remove_junction, taslak_junc)
        with self.assertRaises(hivemind.Hata):
            hivemind.taslak_klasoru(kovan)

    def test_kovan_yolu_refuses_junction(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), self.assertRaises(hivemind.Hata):
            hivemind.kovan_yolu(self.kovan_junc)
        self.assertIn("bağlantı", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
