"""Regression tests for delivery.py DUR kill-switch, trial.db reparse/hardlink, and policy file guards."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import delivery  # type: ignore


def _make_trial_db(home: Path, vault: Path, state: Path) -> None:
    db = home / "trial.db"
    now = time.time()
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        c.execute("CREATE TABLE delivery_log (at REAL, kind TEXT, data TEXT)")
        c.execute("CREATE TABLE cards (id TEXT PRIMARY KEY, state TEXT, body TEXT, snapshot TEXT, created REAL, shown REAL, due REAL)")
        meta = {
            "mode": "live",
            "version": "0.3.0",
            "start": now - 60,
            "end": now + 3600,
            "bind": [str(vault), str(state)],
            "render_pending": False,
        }
        c.executemany("INSERT INTO meta VALUES (?, ?)", [(k, json.dumps(v)) for k, v in meta.items()])
        c.execute(
            "INSERT INTO cards VALUES (?, 'ready', ?, 's1', ?, NULL, NULL)",
            ("0123456789abcdef", json.dumps({"kind": "finding", "title": "Ornek kart", "important": 0}), now - 10),
        )
    c.close()


def _fake_cfg(vault: Path, state: Path, home: Path):
    mod = types.ModuleType("ruya_settings")
    mapping = {"vault": vault, "state": state, "trial": home}
    mod.path = lambda k: mapping[k]
    mod.permitted = lambda *a, **kw: True
    return mod


class DeliveryStopJunctionTest(unittest.TestCase):
    def test_broken_dur_entry_stops_delivery_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="avx-del-dur-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            state = base / "state"
            home = base / "trial"
            for d in (vault, state, home):
                d.mkdir()
            _make_trial_db(home, vault, state)
            cfg = _fake_cfg(vault, state, home)
            dur = home / "DUR"

            def fake_lexists(p):
                if Path(p) == dur:
                    return True
                return os.path.lexists.__wrapped__(p) if hasattr(os.path.lexists, "__wrapped__") else False

            # Simulate dangling symlink / broken reparse point: exists() is False, lexists() is True.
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
                mock.patch.dict(sys.modules, {"ruya_settings": cfg}),
                mock.patch.object(Path, "exists", patched_exists),
                mock.patch("os.path.lexists", side_effect=patched_lexists),
                mock.patch.object(delivery, "_ruya3_guard", return_value=lambda p, s: True),
            ):
                out = delivery.take(vault, state, home, "codex")
            self.assertEqual(out, "", "dangling/broken DUR must stop delivery")

    def test_hardlinked_trial_db_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="avx-del-hl-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            state = base / "state"
            home = base / "trial"
            for d in (vault, state, home):
                d.mkdir()
            _make_trial_db(home, vault, state)
            other = base / "trial_alias.db"
            try:
                os.link(home / "trial.db", other)
            except OSError as exc:
                self.skipTest(f"hardlink unavailable: {exc}")
            cfg = _fake_cfg(vault, state, home)
            with (
                mock.patch.dict(sys.modules, {"ruya_settings": cfg}),
                mock.patch.object(delivery, "_ruya3_guard", return_value=lambda p, s: True),
            ):
                out = delivery.take(vault, state, home, "codex")
            self.assertEqual(out, "", "hardlinked trial.db must be refused")

    def test_policy_hardlink_is_rejected_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="avx-del-pol-") as tmp:
            base = Path(tmp)
            vault = base / "kasa-ornek"
            vault.mkdir()
            secret = base / "outside-secret.json"
            secret.write_text('{"secret":"synthetic"}', encoding="utf-8")
            policy = vault / ".beyin-remote.json"
            try:
                os.link(secret, policy)
            except OSError as exc:
                self.skipTest(f"hardlink unavailable: {exc}")
            with self.assertRaises(ValueError):
                delivery._ruya3_policy(vault)

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_policy_dir_junction_is_rejected_fail_closed(self):
        with tempfile.TemporaryDirectory(prefix="avx-del-pjunc-") as tmp:
            base = Path(tmp)
            outside = base / "outside"
            outside.mkdir()
            (outside / ".beyin-remote.json").write_text('{"secret":"synthetic"}', encoding="utf-8")
            vault = base / "kasa-link"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(vault), str(outside)],
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                self.skipTest(f"mklink /J unavailable: {res.stderr}")
            try:
                with self.assertRaises(ValueError):
                    delivery._ruya3_policy(vault)
            finally:
                if vault.exists():
                    subprocess.run(["cmd", "/c", "rmdir", str(vault)], capture_output=True)


if __name__ == "__main__":
    unittest.main()
