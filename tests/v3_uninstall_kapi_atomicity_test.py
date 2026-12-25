"""Uninstall and first-install rollback must not destroy launcher or Kapi on refusal."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UninstallKapiAtomicityTests(unittest.TestCase):
    def setUp(self):
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
        self.installer = _load("test_install_v3_kapi_atom", ROOT / "scripts" / "install_v3.py")
        self.updater = _load("test_update_kapi_atom", SCRIPTS / "beyin_v3_update.py")
        self.launcher = _load("test_launcher_kapi_atom", SCRIPTS / "beyin_v3_user_launcher.py")

    def _install_vault(self, root):
        vault = root / "vault"
        state = root / "state"
        home = root / "home"
        vault.mkdir()
        home.mkdir()
        self.installer.install(vault, state, version="3.0.0")
        return vault, state, home

    def _install_launcher(self, vault, home):
        command = home / ".local" / "bin" / ("beyin.exe" if os.name == "nt" else "beyin")
        config = home / ".config" / "beyin" / "launcher.json"
        command.parent.mkdir(parents=True, exist_ok=True)
        config.parent.mkdir(parents=True, exist_ok=True)
        content = self.launcher.wrapper(vault)
        command.write_bytes(content)
        import hashlib
        data = {
            "vault": str(vault.resolve()),
            "default": "claude",
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        config.write_text(json.dumps(data), encoding="utf-8")
        return command, config, (command.parent, config)

    def _seed_kapi_record(self, vault, state, *, damaged_registry=False):
        kapi_record = {
            "schema": 1,
            "vault": str(vault.resolve()),
            "hooks": {},
            "profiles": {},
        }
        (state / "kapi-kur.json").write_text(json.dumps(kapi_record), encoding="utf-8")
        if damaged_registry:
            (state / "kapi-baglanti.json").write_text("{damaged", encoding="utf-8")

    def test_uninstall_keeps_launcher_when_kapi_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state, home = self._install_vault(Path(tmp))
            command, config, dirs = self._install_launcher(vault, home)
            self._seed_kapi_record(vault, state, damaged_registry=True)
            with patch.object(self.installer, "user_launcher", return_value=self.launcher), \
                 patch.object(self.launcher, "directories", return_value=dirs):
                with self.assertRaises(ValueError):
                    self.installer.install(vault, state, uninstall=True)
            self.assertTrue(command.is_file(), "launcher command deleted despite Kapi refusal")
            self.assertTrue(config.is_file(), "launcher config deleted despite Kapi refusal")
            self.assertTrue((vault / ".beyin-version").is_file(), "vault should remain installed")

    def test_uninstall_does_not_remove_kapi_when_launcher_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state, home = self._install_vault(Path(tmp))
            command, config, dirs = self._install_launcher(vault, home)
            command.write_bytes(b"user edited launcher")
            self._seed_kapi_record(vault, state, damaged_registry=False)
            kapi_calls = []

            def fake_remove_kapi(_vault, _state):
                kapi_calls.append("called")
                return {"hooks": [], "skills": [], "links": [], "kept": []}

            with patch.object(self.installer, "user_launcher", return_value=self.launcher), \
                 patch.object(self.installer, "_remove_kapi", side_effect=fake_remove_kapi), \
                 patch.object(self.launcher, "directories", return_value=dirs):
                with self.assertRaises(ValueError):
                    self.installer.install(vault, state, uninstall=True)
            self.assertEqual(kapi_calls, [], "Kapi removal must not run when launcher refuses")
            self.assertTrue(command.is_file())
            self.assertTrue(config.is_file())

    def test_first_install_rollback_keeps_launcher_when_kapi_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state, home = self._install_vault(Path(tmp))
            command, config, dirs = self._install_launcher(vault, home)
            self._seed_kapi_record(vault, state, damaged_registry=True)
            real_load = self.updater._load_beside

            def fake_load(name):
                if name == "beyin_v3_user_launcher":
                    return self.launcher
                return real_load(name)

            with patch.object(self.updater, "_load_beside", side_effect=fake_load), \
                 patch.object(self.launcher, "directories", return_value=dirs):
                with self.assertRaises(ValueError):
                    self.updater.rollback(vault, state)
            self.assertTrue(command.is_file(), "launcher command deleted despite Kapi refusal on rollback")
            self.assertTrue(config.is_file(), "launcher config deleted despite Kapi refusal on rollback")
            self.assertTrue((state / "last-update.json").is_file(), "last-update.json must remain")
            self.assertTrue((vault / ".beyin-version").is_file(), "vault should remain installed")

    def test_first_install_rollback_does_not_remove_kapi_when_launcher_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state, home = self._install_vault(Path(tmp))
            command, config, dirs = self._install_launcher(vault, home)
            command.write_bytes(b"user edited launcher")
            self._seed_kapi_record(vault, state, damaged_registry=False)
            real_load = self.updater._load_beside
            real_managed = self.updater._managed_helpers
            kapi_calls = []

            def fake_load(name):
                if name == "beyin_v3_user_launcher":
                    return self.launcher
                return real_load(name)

            class ManagedProxy:
                def __init__(self, inner):
                    self._inner = inner

                def __getattr__(self, attr):
                    return getattr(self._inner, attr)

                def remove_kapi(self, _vault, _state):
                    kapi_calls.append("called")
                    return {"hooks": [], "skills": [], "links": [], "kept": []}

            with patch.object(self.updater, "_load_beside", side_effect=fake_load), \
                 patch.object(self.updater, "_managed_helpers", side_effect=lambda: ManagedProxy(real_managed())), \
                 patch.object(self.launcher, "directories", return_value=dirs):
                with self.assertRaises(ValueError):
                    self.updater.rollback(vault, state)
            self.assertEqual(kapi_calls, [], "Kapi removal must not run when launcher refuses on rollback")
            self.assertTrue(command.is_file())
            self.assertTrue(config.is_file())


if __name__ == "__main__":
    unittest.main()
