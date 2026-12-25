"""Regression tests for ruya.py DUR kill-switch, load() and _adapter() reparse/hardlink guards."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
RUYA_DIR = REPO / "extras" / "ruya"
if str(RUYA_DIR) not in sys.path:
    sys.path.insert(0, str(RUYA_DIR))

import ruya  # type: ignore


class RuyaCliStopReparseGuardTest(unittest.TestCase):
    def test_load_rejects_hardlink(self):
        with tempfile.TemporaryDirectory(prefix="avx-ruya-hl-") as tmp:
            base = Path(tmp)
            orig = base / "orig.json"
            orig.write_text('{"ok": true}', encoding="utf-8")
            linked = base / "input.json"
            try:
                os.link(orig, linked)
            except OSError as exc:
                self.skipTest(f"hardlink unavailable: {exc}")
            with self.assertRaises(ValueError):
                ruya.load(linked)

    def test_load_rejects_reparse_file(self):
        with tempfile.TemporaryDirectory(prefix="avx-ruya-rp-") as tmp:
            target = Path(tmp) / "input.json"
            target.write_text('{"ok": true}', encoding="utf-8")
            real_lstat = os.lstat

            def fake_lstat(p, *a, **kw):
                st = real_lstat(p, *a, **kw)
                if Path(p) == target:
                    return types.SimpleNamespace(
                        st_mode=st.st_mode,
                        st_nlink=st.st_nlink,
                        st_size=st.st_size,
                        st_reparse_tag=0xA0000003,
                    )
                return st

            with mock.patch("os.lstat", side_effect=fake_lstat):
                with self.assertRaises(ValueError):
                    ruya.load(target)

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_adapter_rejects_junction_auto_dir_without_execution(self):
        with tempfile.TemporaryDirectory(prefix="avx-ruya-junc-") as tmp:
            base = Path(tmp)
            research = base / "research"
            research.mkdir()
            outside = base / "outside-auto"
            outside.mkdir()
            marker = base / "pwned.txt"
            (outside / "notes_auto.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('exec')\n",
                encoding="utf-8",
            )
            link_auto = base / "auto-link"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_auto), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f"mklink /J unavailable: {res.stderr}")
            try:
                cfg = {
                    "research_dir": str(research),
                    "auto_dir": str(link_auto),
                    "trial": str(base / "trial"),
                }
                with self.assertRaises(ValueError):
                    ruya._adapter(cfg)
                self.assertFalse(marker.exists(), "junction notes_auto.py must never execute")
            finally:
                if link_auto.exists():
                    subprocess.run(["cmd", "/c", "rmdir", str(link_auto)], capture_output=True)

    def test_adapter_rejects_hardlinked_notes_auto_without_execution(self):
        with tempfile.TemporaryDirectory(prefix="avx-ruya-ahl-") as tmp:
            base = Path(tmp)
            research = base / "research"
            auto = base / "auto"
            research.mkdir()
            auto.mkdir()
            marker = base / "pwned.txt"
            outside = base / "real_notes_auto.py"
            outside.write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('exec')\n",
                encoding="utf-8",
            )
            linked = auto / "notes_auto.py"
            try:
                os.link(outside, linked)
            except OSError as exc:
                self.skipTest(f"hardlink unavailable: {exc}")
            cfg = {"research_dir": str(research), "auto_dir": str(auto), "trial": str(base / "trial")}
            with self.assertRaises(ValueError):
                ruya._adapter(cfg)
            self.assertFalse(marker.exists(), "hardlinked notes_auto.py must never execute")

    def test_automatic_blocks_broken_dur_entry_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="avx-ruya-dur-") as tmp:
            base = Path(tmp)
            private = base / "private"
            auto = base / "auto"
            project = base / "project"
            for d in (private, auto, project):
                d.mkdir()
            weekly_dir = private / "weekly-2026-12-20"
            weekly_dir.mkdir()
            packet_path = weekly_dir / "packet.json"
            cfg = {
                "version": ruya.VERSION,
                "weekly": True,
                "astra": True,
                "private": str(private),
                "auto_dir": str(auto),
                "project": str(project),
                "skill": str(Path(ruya.__file__).resolve().parent),
                "vault": str(base / "kasa-ornek"),
                "state": str(base / "state"),
                "trial": str(base / "trial"),
                "research_dir": str(base / "research"),
            }
            cfg_path = base / "settings.json"
            cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
            packet = {
                "automation": {
                    "version": ruya.VERSION,
                    "settings": ruya.review.settings_digest(cfg),
                    "at": "2026-12-20T09:00:00+00:00",
                    "messages": [],
                    "notes": [],
                }
            }
            packet_raw = json.dumps(packet).encode("utf-8")
            packet_path.write_bytes(packet_raw)
            status = {
                "status": "ok",
                "mode": "weekly",
                "version": ruya.VERSION,
                "scheduled_for": "2026-12-20",
                "start": "2026-12-20T09:00:00+00:00",
                "period_end": "2026-12-20",
                "counts": {
                    "selected_messages": 0,
                    "selected_notes": 0,
                    "packet_sha256": hashlib.sha256(packet_raw).hexdigest(),
                },
            }
            (weekly_dir / "status.json").write_text(json.dumps(status), encoding="utf-8")
            args = types.SimpleNamespace(
                input=packet_path,
                state=private / "history",
                project=project,
            )
            dur = private / "DUR"
            orig_exists = Path.exists
            orig_lexists = os.path.lexists

            def patched_exists(self):
                if self == dur:
                    return False
                return orig_exists(self)

            def patched_lexists(p):
                if Path(p) == dur:
                    return True
                return orig_lexists(p)

            with (
                mock.patch.dict(os.environ, {"RUYA_CONFIG": str(cfg_path)}),
                mock.patch.object(Path, "exists", patched_exists),
                mock.patch("os.path.lexists", side_effect=patched_lexists),
            ):
                with self.assertRaises(PermissionError):
                    ruya._automatic(args, packet, {})


if __name__ == "__main__":
    unittest.main()
