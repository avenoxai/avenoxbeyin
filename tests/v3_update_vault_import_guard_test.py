"""Regression tests for safe vault script loading in template/.claude/scripts/beyin_v3_update.py."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
UPDATE_SCRIPT = ROOT / 'template' / '.claude' / 'scripts' / 'beyin_v3_update.py'


def _load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_test_mod', UPDATE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_junction(link: Path, target: Path) -> bool:
    if os.name == 'nt':
        res = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(link), str(target)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
        )
        return res.returncode == 0
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        return False


class UpdateVaultImportGuardTest(unittest.TestCase):
    def setUp(self):
        self._saved_path = list(sys.path)
        self._saved_bridge = sys.modules.pop('beyin_v3_bridge', None)

    def tearDown(self):
        sys.path[:] = self._saved_path
        sys.modules.pop('beyin_v3_bridge', None)
        sys.modules.pop('beyin_update_bridge', None)
        if self._saved_bridge is not None:
            sys.modules['beyin_v3_bridge'] = self._saved_bridge

    def test_bridge_installed_rejects_junction_scripts_dir(self):
        updater = _load_updater()
        with tempfile.TemporaryDirectory(prefix='avx-upd-junction-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            state = base / 'state'
            (vault / '.claude').mkdir(parents=True)
            state.mkdir()
            outside = base / 'outside_scripts'
            outside.mkdir()
            marker = base / 'pwned_junction.txt'
            (outside / 'beyin_v3_bridge.py').write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("executed", encoding="utf-8")\n'
                'def global_bridge_paths(vault, state, only_harness=None):\n    return {"ok": True}\n',
                encoding='utf-8',
            )
            if not _make_junction(vault / '.claude' / 'scripts', outside):
                self.skipTest('cannot create junction or symlink in this environment')
            result = updater._evaluate_condition('bridge_installed', vault, state, {})
            self.assertFalse(result)
            self.assertFalse(marker.exists(), 'external bridge behind junction was executed')
            self.assertNotIn(str(vault / '.claude' / 'scripts'), sys.path)

    def test_bridge_installed_rejects_hardlinked_bridge_file(self):
        updater = _load_updater()
        with tempfile.TemporaryDirectory(prefix='avx-upd-hardlink-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            state = base / 'state'
            scripts = vault / '.claude' / 'scripts'
            scripts.mkdir(parents=True)
            state.mkdir()
            outside = base / 'outside_bridge.py'
            marker = base / 'pwned_hardlink.txt'
            outside.write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("hardlinked", encoding="utf-8")\n'
                'def global_bridge_paths(vault, state, only_harness=None):\n    return {"ok": True}\n',
                encoding='utf-8',
            )
            try:
                os.link(outside, scripts / 'beyin_v3_bridge.py')
            except OSError:
                self.skipTest('hardlinks not supported in this environment')
            result = updater._evaluate_condition('bridge_installed', vault, state, {})
            self.assertFalse(result)
            self.assertFalse(marker.exists(), 'hardlinked beyin_v3_bridge.py was executed')

    def test_bridge_installed_does_not_poison_sys_modules_or_leak_sys_path(self):
        updater = _load_updater()
        with tempfile.TemporaryDirectory(prefix='avx-upd-crossvault-') as tmp:
            base = Path(tmp)
            vault_a = base / 'vault_a'
            vault_b = base / 'vault_b'
            state_a = base / 'state_a'
            state_b = base / 'state_b'
            for v, s, ret in ((vault_a, state_a, 'True'), (vault_b, state_b, 'False')):
                scripts = v / '.claude' / 'scripts'
                scripts.mkdir(parents=True)
                s.mkdir()
                (scripts / 'beyin_v3_bridge.py').write_text(
                    'def global_bridge_paths(vault, state, only_harness=None):\n'
                    f'    return {{"vault": str(vault)}} if {ret} else None\n',
                    encoding='utf-8',
                )
            self.assertTrue(updater._evaluate_condition('bridge_installed', vault_a, state_a, {}))
            self.assertNotIn(str(vault_a / '.claude' / 'scripts'), sys.path)
            self.assertNotIn('beyin_v3_bridge', sys.modules)
            self.assertFalse(updater._evaluate_condition('bridge_installed', vault_b, state_b, {}))
            self.assertNotIn(str(vault_b / '.claude' / 'scripts'), sys.path)
            self.assertNotIn('beyin_v3_bridge', sys.modules)

    def test_migration_guard_rejects_hardlinked_module(self):
        updater = _load_updater()
        with tempfile.TemporaryDirectory(prefix='avx-upd-migrate-hl-') as tmp:
            base = Path(tmp)
            vault = base / 'vault'
            state = base / 'state'
            scripts = base / 'scripts'
            vault.mkdir()
            state.mkdir()
            scripts.mkdir()
            outside = base / 'outside_migrate.py'
            marker = base / 'pwned_migrate.txt'
            outside.write_text(
                f'from pathlib import Path\nPath({str(marker)!r}).write_text("migrated", encoding="utf-8")\n'
                'from contextlib import contextmanager\n'
                '@contextmanager\n'
                'def migration_guard(vault, state):\n    yield None\n',
                encoding='utf-8',
            )
            try:
                os.link(outside, scripts / 'beyin_v3_migrate.py')
            except OSError:
                self.skipTest('hardlinks not supported in this environment')
            with self.assertRaises(ValueError):
                with updater._migration_guard(vault, state, scripts):
                    pass
            self.assertFalse(marker.exists(), 'hardlinked beyin_v3_migrate.py was executed')
            self.assertNotIn(str(scripts), sys.path)


if __name__ == '__main__':
    unittest.main()
