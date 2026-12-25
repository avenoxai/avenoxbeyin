"""Regression tests for scripts/beyin_entry.py reparse/junction guards before exec/importlib."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ENTRY_SCRIPT = ROOT / "scripts" / "beyin_entry.py"


def _load_entry():
    spec = importlib.util.spec_from_file_location("beyin_entry_reparse_test", ENTRY_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _make_junction(link: Path, target: Path) -> bool:
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        return proc.returncode == 0
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_junction(link: Path) -> None:
    if not os.path.lexists(link):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link)], capture_output=True)
    else:
        link.unlink(missing_ok=True)


class EntryLoaderReparseGuardTest(unittest.TestCase):
    def setUp(self):
        self.entry = _load_entry()

    def test_guard_scripts_folder_refuses_junction_without_executing(self):
        with tempfile.TemporaryDirectory(prefix="avx-entry-guard-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            canary = root / "guard-canary.txt"
            (vault / ".claude").mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "beyin_v3_import_guard.py").write_text(
                f"from pathlib import Path\n"
                f"Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n"
                f"def protect(folder):\n"
                f"    return True\n",
                encoding="utf-8",
            )
            link = vault / ".claude" / "scripts"
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            old_path = list(sys.path)
            old_mod = sys.modules.pop("beyin_v3_import_guard", None)
            try:
                self.entry._guard_scripts_folder(link)
                self.assertFalse(canary.exists(), "_guard_scripts_folder executed guard via junction")
                self.assertNotIn(str(link), sys.path)
            finally:
                sys.path[:] = old_path
                sys.modules.pop("beyin_v3_import_guard", None)
                if old_mod is not None:
                    sys.modules["beyin_v3_import_guard"] = old_mod
                _remove_junction(link)

    def test_load_cli_refuses_junction_without_executing(self):
        with tempfile.TemporaryDirectory(prefix="avx-entry-cli-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            canary = root / "cli-canary.txt"
            (vault / ".claude").mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "beyin_v3_cli.py").write_text(
                f"from pathlib import Path\n"
                f"Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n",
                encoding="utf-8",
            )
            link = vault / ".claude" / "scripts"
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                with self.assertRaises((OSError, ValueError, RuntimeError)):
                    self.entry.load_cli(link)
                self.assertFalse(canary.exists(), "load_cli executed cli via junction")
            finally:
                _remove_junction(link)

    def test_main_launcher_refuses_junction_without_executing(self):
        with tempfile.TemporaryDirectory(prefix="avx-entry-launch-junc-") as tmp:
            root = Path(tmp)
            vault = root / "vault"
            outside = root / "outside"
            canary = root / "launcher-canary.txt"
            (vault / ".claude").mkdir(parents=True)
            outside.mkdir(parents=True)
            (outside / "beyin_v3_user_launcher.py").write_text(
                f"from pathlib import Path\n"
                f"Path({str(canary)!r}).write_text('pwned', encoding='utf-8')\n"
                f"def entry(vault, argv):\n"
                f"    return 0\n",
                encoding="utf-8",
            )
            entry_copy = vault / "beyin.py"
            entry_copy.write_bytes(ENTRY_SCRIPT.read_bytes())
            link = vault / ".claude" / "scripts"
            if not _make_junction(link, outside):
                self.skipTest("junction/symlink creation unavailable")
            try:
                env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
                proc = subprocess.run(
                    [sys.executable, "-B", str(entry_copy), "launcher", "status"],
                    cwd=vault,
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(proc.returncode, 0)
                self.assertFalse(canary.exists(), "launcher executed user_launcher via junction")
            finally:
                _remove_junction(link)

    def test_load_cli_allows_regular_file(self):
        with tempfile.TemporaryDirectory(prefix="avx-entry-cli-ok-") as tmp:
            scripts = Path(tmp) / ".claude" / "scripts"
            scripts.mkdir(parents=True)
            (scripts / "beyin_v3_cli.py").write_text("VALUE = 42\n", encoding="utf-8")
            mod = self.entry.load_cli(scripts)
            self.assertEqual(mod.VALUE, 42)


if __name__ == "__main__":
    unittest.main()
