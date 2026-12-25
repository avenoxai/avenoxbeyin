"""Hermes plugin shim must refuse symlink/NTFS junction escapes before exec_module."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_hermes as hermes  # noqa: E402


def _load_shim(shim_path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, shim_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Could not load generated Hermes plugin shim")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_poison(target_dir: Path, marker: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    poison = target_dir / "beyin_v3_hermes.py"
    poison.write_text(
        f"from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n"
        f"def register(ctx, vault=None):\n"
        f"    pass\n",
        encoding="utf-8",
    )
    return poison


class _FakeCtx:
    def __init__(self):
        self.hooks = {}

    def register_hook(self, name, hook):
        self.hooks[name] = hook


class HermesPluginJunctionExecTest(unittest.TestCase):
    def _build_shim(self, vault: Path, root: Path, env_vault: str | None = None):
        planned = hermes.plan_plugin(vault, root / "state")
        shim_bytes = planned[".claude/hermes-plugin/__init__.py"]
        shim_path = root / "plugin" / "__init__.py"
        shim_path.parent.mkdir(parents=True, exist_ok=True)
        shim_path.write_bytes(shim_bytes)
        return shim_path

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_scripts_dir_ntfs_junction_does_not_exec_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            (vault / ".claude").mkdir(parents=True)
            outside = root / "outside_scripts"
            marker = root / "pwned_scripts.txt"
            _write_poison(outside, marker)

            junction = vault / ".claude" / "scripts"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

            shim_path = self._build_shim(vault, root)
            shim = _load_shim(shim_path, "hermes_shim_junction_scripts")
            shim.register(_FakeCtx())

            self.assertFalse(marker.exists(), "Poisoned module behind NTFS junction must not execute")

    @unittest.skipUnless(os.name == "nt", "Windows NTFS junction test")
    def test_claude_dir_ntfs_junction_does_not_exec_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            vault.mkdir(parents=True)
            outside_claude = root / "outside_claude"
            marker = root / "pwned_claude.txt"
            _write_poison(outside_claude / "scripts", marker)

            junction = vault / ".claude"
            res = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junction), str(outside_claude)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

            shim_path = self._build_shim(vault, root)
            shim = _load_shim(shim_path, "hermes_shim_junction_claude")
            shim.register(_FakeCtx())

            self.assertFalse(marker.exists(), "Poisoned module under .claude junction must not execute")

    def test_normal_vault_module_executes_and_registers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            scripts = vault / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            marker = root / "registered.txt"
            (scripts / "beyin_v3_hermes.py").write_text(
                f"from pathlib import Path\n"
                f"def register(ctx, vault=None):\n"
                f"    Path({str(marker)!r}).write_text(str(vault), encoding='utf-8')\n",
                encoding="utf-8",
            )
            shim_path = self._build_shim(vault, root)
            shim = _load_shim(shim_path, "hermes_shim_normal")
            shim.register(_FakeCtx())

            self.assertTrue(marker.exists())
            self.assertEqual(Path(marker.read_text(encoding="utf-8")).resolve(), vault.resolve())

    def test_plan_plugin_rejects_control_chars_in_vault(self):
        for bad in ("/tmp/vault\nline2", "/tmp/vault\rline2", "/tmp/vault\x00bad"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hermes.plan_plugin(bad, "/tmp/state")

    @unittest.skipUnless(os.name != "nt", "POSIX symlink test")
    def test_posix_symlink_module_does_not_exec(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            scripts = vault / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            outside = root / "outside"
            marker = root / "pwned_posix.txt"
            poison = _write_poison(outside, marker)
            (scripts / "beyin_v3_hermes.py").symlink_to(poison)

            shim_path = self._build_shim(vault, root)
            shim = _load_shim(shim_path, "hermes_shim_posix_symlink")
            shim.register(_FakeCtx())

            self.assertFalse(marker.exists(), "Poisoned symlinked module must not execute")


if __name__ == "__main__":
    unittest.main()
