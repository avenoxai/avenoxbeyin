"""Security regression tests for extras/ruya/auto/runner.py junction and stop guards."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timezone, timedelta


REPO = Path(__file__).resolve().parents[1]
AUTO_DIR = REPO / "extras" / "ruya" / "auto"
RUNNER_PATH = AUTO_DIR / "runner.py"


def _load_runner(cfg_path: Path):
    with mock.patch.dict(os.environ, {"RUYA_CONFIG": str(cfg_path)}):
        for name in ("ruya_settings", "runner_sec_test"):
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location("runner_sec_test", RUNNER_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _make_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except OSError:
            return False
    res = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0


def _remove_link(link: Path) -> None:
    if not os.path.lexists(link):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        try:
            link.unlink()
        except OSError:
            shutil.rmtree(link, ignore_errors=True)


class RunnerJunctionAndStopTests(unittest.TestCase):
    def test_load_rejects_reparse_file_or_junction_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = _load_runner(root / "missing-settings.json")
            target_dir = root / "real"
            target_dir.mkdir(parents=True, exist_ok=True)
            (target_dir / "status.json").write_text('{"ok": true}', encoding="utf-8")
            junction_dir = root / "junc"
            if not _make_junction(junction_dir, target_dir):
                self.skipTest("Cannot create junction/symlink in this environment")
            try:
                with self.assertRaises(ValueError):
                    runner.load(junction_dir / "status.json")
            finally:
                _remove_link(junction_dir)

    def test_lock_rejects_junction_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = _load_runner(root / "missing-settings.json")
            target_dir = root / "real-lock"
            target_dir.mkdir(parents=True, exist_ok=True)
            junction_dir = root / "junc-lock"
            if not _make_junction(junction_dir, target_dir):
                self.skipTest("Cannot create junction/symlink in this environment")
            try:
                with self.assertRaises(ValueError):
                    with runner.lock(junction_dir):
                        pass
            finally:
                _remove_link(junction_dir)

    def test_atom_rejects_existing_reparse_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = _load_runner(root / "missing-settings.json")
            target = root / "status.json"
            target.write_text('{"old": true}', encoding="utf-8")
            real_lstat = Path.lstat

            def fake_lstat(self, *args, **kwargs):
                info = real_lstat(self, *args, **kwargs)
                if self == target:
                    return mock.Mock(
                        st_mode=stat.S_IFREG | 0o600,
                        st_reparse_tag=0xA000000C,
                        st_file_attributes=0x400,
                        st_nlink=1,
                    )
                return info

            with mock.patch.object(Path, "lstat", fake_lstat):
                with self.assertRaises(ValueError):
                    runner.atom(target, {"new": True})

    def test_knowledge_check_rejects_junction_knowledge_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = _load_runner(root / "missing-settings.json")
            vault = root / "kasa-ornek"
            vault.mkdir(parents=True, exist_ok=True)
            outside = root / "outside-knowledge"
            outside.mkdir(parents=True, exist_ok=True)
            (outside / "index.md").write_text("gizli bilgi satiri", encoding="utf-8")
            junc = vault / "knowledge"
            if not _make_junction(junc, outside):
                self.skipTest("Cannot create junction/symlink in this environment")
            try:
                runner.VAULT = vault
                self.assertIsNone(runner.knowledge_check("gizli bilgi"))
            finally:
                _remove_link(junc)

    def test_execute_stops_on_dangling_dur_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runner = _load_runner(root / "missing-settings.json")
            private = root / "private"
            private.mkdir(parents=True, exist_ok=True)
            runner.PRIVATE = private
            runner.FIRST = {"weekly": datetime(2020, 1, 1).date(), "monthly": datetime(2020, 1, 1).date()}
            dur = private / "DUR"
            real_lexists = os.path.lexists
            real_exists = Path.exists

            def fake_lexists(path):
                if Path(path) == dur:
                    return True
                return real_lexists(path)

            def fake_exists(self):
                if self == dur:
                    return False
                return real_exists(self)

            now = datetime(2026, 12, 25, 13, 0, tzinfo=timezone(timedelta(hours=3)))
            with (
                mock.patch("os.path.lexists", side_effect=fake_lexists),
                mock.patch.object(Path, "exists", fake_exists),
                mock.patch.object(runner, "run_review", side_effect=AssertionError("should stop before run_review")),
            ):
                out = runner.execute("weekly", "run", now)
            self.assertEqual(out.get("status"), "stopped")


if __name__ == "__main__":
    unittest.main()
