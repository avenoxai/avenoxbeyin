"""Regression tests for panel.load_cli() symlink/junction/hardlink safety."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
PANEL_DIR = REPO_ROOT / "extras" / "kullanim-paneli"


def _make_dir_link(link_path: Path, target_path: Path) -> bool:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
        )
        return res.returncode == 0
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True)
    else:
        try:
            os.unlink(link_path)
        except OSError:
            pass


class PanelLoadCliJunctionRceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-panel-cli-rce-")
        self.base = Path(self._tmp.name)
        self.links: list[Path] = []
        if str(PANEL_DIR) not in sys.path:
            sys.path.insert(0, str(PANEL_DIR))
        import panel  # noqa: PLC0415
        self.panel = panel

    def tearDown(self) -> None:
        for link in reversed(self.links):
            _remove_dir_link(link)
        self._tmp.cleanup()

    def test_rejects_junction_scripts_dir_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        evil = self.base / "evil"
        marker = self.base / "pwned.txt"
        vault.mkdir()
        evil.mkdir()
        (evil / "beyin_v3_cli.py").write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n", encoding="utf-8"
        )
        link = vault / ".claude" / "scripts"
        if not _make_dir_link(link, evil):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        mod = self.panel.load_cli(vault)
        self.assertFalse(marker.exists(), "Evil beyin_v3_cli.py must not execute via junction")
        if mod is not None:
            self.assertNotEqual(
                Path(mod.__file__).resolve(), (evil / "beyin_v3_cli.py").resolve()
            )

    def test_rejects_junction_dot_claude_dir_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        evil_claude = self.base / "evil_claude"
        marker = self.base / "pwned_parent.txt"
        vault.mkdir()
        (evil_claude / "scripts").mkdir(parents=True)
        (evil_claude / "scripts" / "beyin_v3_cli.py").write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n", encoding="utf-8"
        )
        link = vault / ".claude"
        if not _make_dir_link(link, evil_claude):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        mod = self.panel.load_cli(vault)
        self.assertFalse(marker.exists(), "Evil beyin_v3_cli.py must not execute via .claude junction")
        if mod is not None:
            self.assertNotEqual(
                Path(mod.__file__).resolve(),
                (evil_claude / "scripts" / "beyin_v3_cli.py").resolve(),
            )

    def test_rejects_hardlinked_cli_file_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        outside = self.base / "outside_cli.py"
        marker = self.base / "pwned_hardlink.txt"
        scripts.mkdir(parents=True)
        outside.write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n", encoding="utf-8"
        )
        try:
            os.link(outside, scripts / "beyin_v3_cli.py")
        except OSError:
            self.skipTest("Hardlinks unavailable on this filesystem")

        mod = self.panel.load_cli(vault)
        self.assertFalse(marker.exists(), "Hardlinked beyin_v3_cli.py must not execute")
        if mod is not None:
            self.assertNotEqual(
                Path(mod.__file__).resolve(), (scripts / "beyin_v3_cli.py").resolve()
            )

    def test_loads_regular_single_link_vault_cli(self) -> None:
        vault = self.base / "kasa-ornek"
        scripts = vault / ".claude" / "scripts"
        scripts.mkdir(parents=True)
        target = scripts / "beyin_v3_cli.py"
        target.write_text("SAFE_MARKER = 42\n", encoding="utf-8")

        mod = self.panel.load_cli(vault)
        self.assertIsNotNone(mod)
        self.assertEqual(getattr(mod, "SAFE_MARKER", None), 42)

    def test_loads_repo_cli_when_vault_is_none(self) -> None:
        mod = self.panel.load_cli(None)
        self.assertIsNotNone(mod)
        self.assertEqual(Path(mod.__file__).resolve(), (REPO_ROOT / "scripts" / "beyin_v3.py").resolve())


if __name__ == "__main__":
    unittest.main()
