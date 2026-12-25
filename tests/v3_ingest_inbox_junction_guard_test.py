"""Tests for beyin_v3_ingest_server inbox NTFS junction / symlink guard."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import beyin_v3_ingest_server as ingest  # noqa: E402


def _make_dir_link(link_path: Path, target_path: Path) -> None:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"mklink /J failed: {proc.stdout} {proc.stderr}")
    else:
        os.symlink(target_path, link_path, target_is_directory=True)


class IngestInboxJunctionGuardTest(unittest.TestCase):
    def test_save_capture_refuses_in_vault_junction_to_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "kasa-ornek"
            scripts_dir = vault / ".claude" / "scripts"
            scripts_dir.mkdir(parents=True)
            inbox_link = vault / "000-Inbox"
            _make_dir_link(inbox_link, scripts_dir)

            with self.assertRaises(ValueError):
                ingest.save_capture(vault, {"title": "Probe", "text": "hello"})

            written = [p for p in scripts_dir.iterdir() if p.suffix == ".md"]
            self.assertEqual(written, [], f"Capture escaped into scripts dir: {written}")

    def test_find_inbox_dir_skips_junction_candidate_to_protected_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "kasa-ornek"
            protected = vault / ".obsidian"
            protected.mkdir(parents=True)
            real_inbox = vault / "Inbox"
            real_inbox.mkdir(parents=True)
            bad_candidate = vault / "000-Inbox"
            _make_dir_link(bad_candidate, protected)

            chosen = ingest._find_inbox_dir(vault)
            self.assertEqual(chosen.resolve(), real_inbox.resolve())

    def test_find_inbox_dir_rejects_outside_junction_when_no_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "kasa-ornek"
            outside = Path(tmp) / "outside"
            vault.mkdir()
            outside.mkdir()
            bad_inbox = vault / "000-Inbox"
            _make_dir_link(bad_inbox, outside)

            with self.assertRaises(ValueError):
                ingest._find_inbox_dir(vault)


if __name__ == "__main__":
    unittest.main()
