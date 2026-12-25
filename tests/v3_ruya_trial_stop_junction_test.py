"""Regression tests for DUR kill-switch bypass and NTFS junction guards in ruya trial.py."""
from __future__ import annotations

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "extras" / "ruya" / "research"


def _make_junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise OSError(res.stderr or res.stdout or "mklink /J failed")
    else:
        os.symlink(target, link, target_is_directory=True)


def _load_trial(cfg_path: Path):
    old_cfg = os.environ.get("RUYA_CONFIG")
    os.environ["RUYA_CONFIG"] = str(cfg_path)
    if str(RESEARCH) not in sys.path:
        sys.path.insert(0, str(RESEARCH))
    for name in ("ruya_settings", "trial", "queue_store"):
        sys.modules.pop(name, None)
    try:
        spec = importlib.util.spec_from_file_location("ruya_trial_sec_test", RESEARCH / "trial.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(mod)
        return mod
    finally:
        if old_cfg is None:
            os.environ.pop("RUYA_CONFIG", None)
        else:
            os.environ["RUYA_CONFIG"] = old_cfg


class TrialStopAndJunctionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.vault = self.base / "kasa-ornek"
        self.state = self.base / "state"
        self.home = self.base / "trial-home"
        self.outside = self.base / "outside"
        for d in (self.vault, self.state, self.home, self.outside):
            d.mkdir(parents=True)
        self.cfg = self.base / "settings.json"
        self.cfg.write_text(json.dumps({
            "vault": str(self.vault),
            "state": str(self.state),
            "trial": str(self.home),
            "research": True,
            "astra": True,
        }), encoding="utf-8")
        self.trial = _load_trial(self.cfg)
        self.trial.init(self.home)

    def tearDown(self):
        # Remove junctions before TemporaryDirectory cleanup on Windows.
        for candidate in list(self.base.rglob("*")):
            try:
                st = candidate.lstat()
                if getattr(st, "st_reparse_tag", 0):
                    if os.name == "nt":
                        os.rmdir(candidate)
                    else:
                        candidate.unlink()
            except OSError:
                pass
        self._tmp.cleanup()

    def test_dangling_dur_junction_or_symlink_blocks_gate_and_begin(self):
        # Create a dangling NTFS junction (Windows) or dangling symlink (POSIX) at home/DUR.
        missing = self.base / "deleted-target"
        missing.mkdir()
        dur = self.home / "DUR"
        _make_junction(dur, missing)
        missing.rmdir()
        self.assertTrue(os.path.lexists(dur))
        self.assertFalse(dur.exists())

        with closing(self.trial.db(self.home)) as c:
            with self.assertRaises(ValueError):
                self.trial.begin(c, self.home, now=time.time())

        # Remove DUR, start properly, then put dangling DUR back and verify gate() returns False.
        if os.name == "nt":
            os.rmdir(dur)
        else:
            dur.unlink()
        with closing(self.trial.db(self.home)) as c:
            self.trial.begin(c, self.home, now=time.time())
            self.assertTrue(self.trial.gate(c, self.home))

        missing.mkdir()
        _make_junction(dur, missing)
        missing.rmdir()
        with closing(self.trial.db(self.home)) as c:
            self.assertFalse(self.trial.gate(c, self.home))

    def test_db_refuses_junction_home_and_save_refuses_junction_parent(self):
        link_home = self.base / "junction-home"
        _make_junction(link_home, self.home)
        with self.assertRaises(ValueError):
            self.trial.db(link_home)

        link_out = self.base / "junction-out"
        _make_junction(link_out, self.outside)
        with self.assertRaises(ValueError):
            self.trial.save(link_out / "window.json", {"ok": False})
        self.assertFalse((self.outside / "window.json").exists())

    def test_init_refuses_dangling_trial_db_link(self):
        alt_home = self.base / "alt-home"
        alt_home.mkdir()
        missing = self.base / "missing-db-dir"
        missing.mkdir()
        db_link = alt_home / "trial.db"
        _make_junction(db_link, missing)
        missing.rmdir()
        self.assertTrue(os.path.lexists(db_link))
        with self.assertRaises((RuntimeError, ValueError)):
            self.trial.init(alt_home)


if __name__ == "__main__":
    unittest.main()
