"""Security regression tests for extras/ruya/research/ruya_settings.py."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


REPO = Path(__file__).resolve().parents[1]
SETTINGS_PATH = REPO / "extras" / "ruya" / "research" / "ruya_settings.py"


def _load_settings(cfg_path: Path):
    with mock.patch.dict(os.environ, {"RUYA_CONFIG": str(cfg_path)}):
        spec = importlib.util.spec_from_file_location("ruya_settings_sec_test", SETTINGS_PATH)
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


class RuyaSettingsSecurityTests(unittest.TestCase):
    def test_read_rejects_dangling_config_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            missing = root / "missing.json"
            mod = _load_settings(missing)
            cfg = root / "settings.json"
            mod.CONFIG = cfg
            real_lexists = os.path.lexists
            real_is_file = Path.is_file

            def fake_lexists(path):
                if Path(path) == cfg:
                    return True
                return real_lexists(path)

            def fake_is_file(self):
                if self == cfg:
                    return False
                return real_is_file(self)

            with (
                mock.patch("os.path.lexists", side_effect=fake_lexists),
                mock.patch.object(Path, "is_file", fake_is_file),
            ):
                with self.assertRaises(ValueError):
                    mod.read()

    def test_read_rejects_config_inside_junction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real_dir = root / "real-cfg"
            real_dir.mkdir(parents=True, exist_ok=True)
            (real_dir / "settings.json").write_text(json.dumps({"version": "0.6.0"}), encoding="utf-8")
            junc = root / "junc-cfg"
            if not _make_junction(junc, real_dir):
                self.skipTest("Cannot create junction/symlink in this environment")
            try:
                mod = _load_settings(root / "missing.json")
                mod.CONFIG = junc / "settings.json"
                with self.assertRaises(ValueError):
                    mod.read()
            finally:
                _remove_link(junc)

    def test_permitted_stops_on_dangling_dur_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            stop_dir = root / "stop-dir"
            stop_dir.mkdir(parents=True, exist_ok=True)
            dur = stop_dir / "DUR"
            mod = _load_settings(root / "missing.json")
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

            with (
                mock.patch("os.path.lexists", side_effect=fake_lexists),
                mock.patch.object(Path, "exists", fake_exists),
                mock.patch.object(mod, "allowed", return_value=True),
            ):
                self.assertFalse(mod.permitted("weekly", stops=(stop_dir,)))


if __name__ == "__main__":
    unittest.main()
