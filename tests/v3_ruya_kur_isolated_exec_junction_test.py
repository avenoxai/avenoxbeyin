"""Security regression tests for extras/ruya/kur.py isolation and junction guards."""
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


REPO = Path(__file__).resolve().parents[1]
KUR_PATH = REPO / "extras" / "ruya" / "kur.py"


def _load_kur():
    spec = importlib.util.spec_from_file_location("ruya_kur_sec_test", KUR_PATH)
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


def _make_vault(root: Path, state: Path, *, jev_status: dict | None = None) -> Path:
    vault = root / "kasa-ornek"
    vault.mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    payload = jev_status or {
        "configured": True,
        "provider": "typesafe",
        "mode": "shadow",
        "features": {"context": True},
        "kill_switch": False,
        "key_present": True,
    }
    (vault / ".beyin-runtime.json").write_text(
        json.dumps({"state": str(state)}), encoding="utf-8"
    )
    (vault / "beyin.py").write_text(
        "import json, sys\n"
        f"print(json.dumps({payload!r}))\n",
        encoding="utf-8",
    )
    return vault


def _base_cfg(kur, vault: Path, home: Path, **overrides) -> dict:
    cfg = kur.draft(vault, home)
    cfg.update(overrides)
    return cfg


class KurIsolationAndJunctionTests(unittest.TestCase):
    def test_check_runs_beyin_isolated_from_pythonpath(self) -> None:
        kur = _load_kur()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            vault = _make_vault(root, state)
            home = root / "home" / ".ruya"
            trial = root / "trial"
            private = root / "private"
            project = root / "home" / ".claude" / "projects" / "proj"
            evil = root / "evil-pypath"
            for d in (trial, private, project, evil):
                d.mkdir(parents=True, exist_ok=True)
            marker = root / "pwned.txt"
            (evil / "sitecustomize.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
                encoding="utf-8",
            )
            cli = root / "codex.exe"
            cli.write_bytes(b"fake-cli")
            import hashlib

            (trial / "remote-identities.json").write_text(
                json.dumps({"hard": [], "aliases": []}), encoding="utf-8"
            )
            cfg = _base_cfg(
                kur,
                vault,
                home,
                astra=True,
                weekly=True,
                weekly_jev=True,
                project=str(project),
                trial=str(trial),
                private=str(private),
                cli=str(cli),
                cli_sha256=hashlib.sha256(cli.read_bytes()).hexdigest(),
            )
            env = dict(os.environ, PYTHONPATH=str(evil))
            with (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch.object(Path, "home", return_value=root / "home"),
            ):
                kur.check(vault, cfg, encode=False)
            self.assertFalse(marker.exists(), "PYTHONPATH sitecustomize.py executed during kur.check()")

    def test_install_runs_beyin_isolated_from_pythonpath(self) -> None:
        kur = _load_kur()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            vault = _make_vault(root, state)
            evil = root / "evil-pypath"
            evil.mkdir(parents=True, exist_ok=True)
            marker = root / "pwned-install.txt"
            (evil / "sitecustomize.py").write_text(
                f"from pathlib import Path\nPath({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
                encoding="utf-8",
            )
            env = dict(os.environ, PYTHONPATH=str(evil))
            with mock.patch.dict(os.environ, env, clear=True):
                kur.install(vault, apply=False)
            self.assertFalse(marker.exists(), "PYTHONPATH sitecustomize.py executed during kur.install()")

    def test_check_rejects_junction_trial_directory(self) -> None:
        kur = _load_kur()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            vault = _make_vault(root, state)
            home = root / "home" / ".ruya"
            real_target = root / "outside-target"
            real_target.mkdir(parents=True, exist_ok=True)
            trial_link = root / "trial-junction"
            private = root / "private"
            private.mkdir(parents=True, exist_ok=True)
            if not _make_junction(trial_link, real_target):
                self.skipTest("Cannot create junction/symlink in this environment")
            try:
                cfg = _base_cfg(kur, vault, home, trial=str(trial_link), private=str(private))
                with mock.patch.object(Path, "home", return_value=root / "home"):
                    with self.assertRaises(ValueError):
                        kur.check(vault, cfg, encode=False)
            finally:
                _remove_link(trial_link)

    def test_check_stops_on_dangling_dur_link(self) -> None:
        kur = _load_kur()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            vault = _make_vault(root, state)
            home = root / "home" / ".ruya"
            trial = root / "trial"
            private = root / "private"
            trial.mkdir(parents=True, exist_ok=True)
            private.mkdir(parents=True, exist_ok=True)
            dur = trial / "DUR"
            # Simulate a dangling symlink/reparse point regardless of symlink privileges.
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

            cfg = _base_cfg(kur, vault, home, trial=str(trial), private=str(private))
            with (
                mock.patch.object(Path, "home", return_value=root / "home"),
                mock.patch("os.path.lexists", side_effect=fake_lexists),
                mock.patch.object(Path, "exists", fake_exists),
            ):
                with self.assertRaises(ValueError):
                    kur.check(vault, cfg, encode=False)

    def test_install_rejects_reparse_beyin_py(self) -> None:
        kur = _load_kur()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "state"
            vault = _make_vault(root, state)
            beyin_py = vault / "beyin.py"
            real_lstat = Path.lstat

            def fake_lstat(self, *args, **kwargs):
                info = real_lstat(self, *args, **kwargs)
                if self == beyin_py:
                    return mock.Mock(
                        st_mode=stat.S_IFREG | 0o600,
                        st_reparse_tag=0xA000000C,
                        st_file_attributes=0x400,
                        st_nlink=1,
                    )
                return info

            with mock.patch.object(Path, "lstat", fake_lstat):
                with self.assertRaises(ValueError):
                    kur.install(vault, apply=False)


if __name__ == "__main__":
    unittest.main()
