"""Regression tests for safe, isolated Jev client loading in extras/ruya/research/ranking.py."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"


def _load_ranking():
    if str(RESEARCH_DIR) not in sys.path:
        sys.path.insert(0, str(RESEARCH_DIR))
    import ranking
    return ranking


def _make_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    res = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


class RankingClientLoadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-ranking-client-")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.orig_sys_path = list(sys.path)
        self.orig_module = sys.modules.get("beyin_v3_jev_client")

    def tearDown(self):
        sys.path[:] = self.orig_sys_path
        if self.orig_module is None:
            sys.modules.pop("beyin_v3_jev_client", None)
        else:
            sys.modules["beyin_v3_jev_client"] = self.orig_module

    def _write_client(self, scripts_dir: Path, body: str) -> Path:
        scripts_dir.mkdir(parents=True, exist_ok=True)
        target = scripts_dir / "beyin_v3_jev_client.py"
        target.write_text(body, encoding="utf-8")
        return target

    def test_valid_client_loads_without_polluting_sys_path_or_modules(self):
        ranking = _load_ranking()
        vault = self.base / "kasa-ornek"
        self._write_client(vault / ".claude" / "scripts", "MARKER = 'vault-a'\n")
        before_path = list(sys.path)
        sys.modules.pop("beyin_v3_jev_client", None)

        mod = ranking._get_client(vault)
        self.assertEqual(mod.MARKER, "vault-a")
        self.assertEqual(list(sys.path), before_path)
        self.assertNotIn("beyin_v3_jev_client", sys.modules)

    def test_rejects_windows_junction_for_scripts_dir(self):
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test")
        ranking = _load_ranking()
        vault = self.base / "kasa-ornek"
        (vault / ".claude").mkdir(parents=True)
        evil = self.base / "dis-hedef"
        marker = self.base / "pwned.txt"
        self._write_client(
            evil,
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('rce', encoding='utf-8')\n",
        )
        link = vault / ".claude" / "scripts"
        if not _make_junction(link, evil):
            self.skipTest("mklink /J unavailable in this environment")
        self.addCleanup(lambda: subprocess.run(["cmd.exe", "/c", "rmdir", str(link)], capture_output=True))

        with self.assertRaises(ValueError):
            ranking._get_client(vault)
        self.assertFalse(marker.exists())

    def test_rejects_hardlinked_client_file(self):
        ranking = _load_ranking()
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        scripts.mkdir(parents=True)
        outside = self.base / "outside.py"
        marker = self.base / "hardlink-pwned.txt"
        outside.write_text(
            f"from pathlib import Path\nPath({str(marker)!r}).write_text('rce', encoding='utf-8')\n",
            encoding="utf-8",
        )
        target = scripts / "beyin_v3_jev_client.py"
        try:
            os.link(outside, target)
        except OSError as exc:
            self.skipTest(f"hardlink unavailable: {exc}")

        with self.assertRaises(ValueError):
            ranking._get_client(vault)
        self.assertFalse(marker.exists())

    def test_does_not_reuse_cached_module_across_vaults(self):
        ranking = _load_ranking()
        vault_a = self.base / "kasa-a"
        vault_b = self.base / "kasa-b"
        self._write_client(vault_a / ".claude" / "scripts", "VALUE = 'A'\n")
        self._write_client(vault_b / ".claude" / "scripts", "VALUE = 'B'\n")
        sys.modules.pop("beyin_v3_jev_client", None)

        mod_a = ranking._get_client(vault_a)
        mod_b = ranking._get_client(vault_b)
        self.assertEqual(mod_a.VALUE, "A")
        self.assertEqual(mod_b.VALUE, "B")


if __name__ == "__main__":
    unittest.main()
