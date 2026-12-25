"""Regression tests for DUR kill-switch bypass and NTFS junction escape in ruya queue_store.py."""
from __future__ import annotations

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "extras" / "ruya" / "research"
QUEUE_STORE = RESEARCH / "queue_store.py"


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


def _load_queue_store():
    if str(RESEARCH) not in sys.path:
        sys.path.insert(0, str(RESEARCH))
    spec = importlib.util.spec_from_file_location("ruya_queue_store_sec_test", QUEUE_STORE)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _seed_db(db_path: Path, vault: Path, state: Path, qs) -> None:
    now = time.time()
    with closing(sqlite3.connect(db_path)) as c, c:
        c.execute("CREATE TABLE meta(k TEXT PRIMARY KEY,v TEXT NOT NULL)")
        qs.init(c)
        for k, v in {
            "version": "0.3.0",
            "mode": "live",
            "bind": [str(vault.resolve()), str(state.resolve())],
            "start": now - 60,
            "end": now + 3600,
        }.items():
            c.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)", (k, json.dumps(v)))


class QueueStoreStopAndJunctionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.vault = self.base / "kasa-ornek"
        self.state = self.base / "state"
        self.home = self.base / "queue-home"
        for d in (self.vault, self.state, self.home):
            d.mkdir(parents=True)
        self.qs = _load_queue_store()
        self.db_path = self.home / "trial.db"
        _seed_db(self.db_path, self.vault, self.state, self.qs)

    def tearDown(self):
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

    def test_active_refuses_dangling_dur_junction_or_symlink(self):
        missing = self.base / "deleted-dur-target"
        missing.mkdir()
        dur = self.home / "DUR"
        _make_junction(dur, missing)
        missing.rmdir()
        self.assertTrue(os.path.lexists(dur))
        self.assertFalse(dur.exists())

        with closing(sqlite3.connect(self.db_path)) as c:
            with self.assertRaises(ValueError):
                self.qs._active(c, self.vault, self.home)

    def test_cli_refuses_ntfs_junction_home(self):
        link_home = self.base / "junction-queue-home"
        _make_junction(link_home, self.home)
        res = subprocess.run(
            [
                sys.executable,
                str(QUEUE_STORE),
                "--vault", str(self.vault),
                "--home", str(link_home),
                "show",
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(res.returncode, 0, res.stdout)
        self.assertIn("database path", res.stderr + res.stdout)

    def test_display_refuses_ntfs_junction_taslak_dir(self):
        outside = self.base / "outside-taslak"
        outside.mkdir()
        _make_junction(self.home / "taslak", outside)
        with closing(sqlite3.connect(self.db_path)) as c, c:
            c.execute(
                "INSERT INTO cards(id,topic,created,state,body,snapshot,shown,due,run) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    "0123456789abcdef",
                    "ornek",
                    time.time(),
                    "ready",
                    json.dumps({
                        "kind": "skill",
                        "target": "ornek",
                        "title": "ornek",
                        "reason": "neden",
                        "action": "adim",
                        "refs": [],
                        "scope": "proje",
                    }),
                    json.dumps({}),
                    None,
                    None,
                    "r1",
                ),
            )
            fake_guard = mock.Mock()
            fake_guard.inspect.return_value = {"reason": "fresh"}
            with mock.patch.object(self.qs, "_ruya3_guard", return_value=fake_guard):
                with self.assertRaises(ValueError):
                    self.qs.display(c, self.vault, self.home)
        self.assertEqual(list(outside.rglob("*")), [])


if __name__ == "__main__":
    unittest.main()
