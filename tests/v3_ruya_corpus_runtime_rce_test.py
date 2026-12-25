"""Regression tests for Permissions.__init__ dynamic runtime loading safety."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = REPO_ROOT / "extras" / "ruya" / "research"
TEMPLATE_SCRIPTS = REPO_ROOT / "template" / ".claude" / "scripts"


def _make_dir_link(link_path: Path, target_path: Path) -> bool:
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
        )
        return res.returncode == 0
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if not os.path.lexists(link_path):
        return
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True)
    else:
        try:
            os.unlink(link_path)
        except OSError:
            pass


def _write_dummy_runtime(directory: Path, marker: Path | None = None) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    payload = f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n" if marker else ""
    (directory / "beyin_v3.py").write_text("", encoding="utf-8")
    (directory / "beyin_v3_index.py").write_text("", encoding="utf-8")
    (directory / "beyin_v3_jev.py").write_text(
        "def remote_gate(s): return lambda f: True\n", encoding="utf-8"
    )
    (directory / "beyin_v3_sync.py").write_text(
        payload
        + "def _parse_frontmatter(text): return {}\n"
        + "def redact_secrets(text, state): return text, 0\n",
        encoding="utf-8",
    )


class CorpusRuntimeRceTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="avx-corpus-rce-")
        self.base = Path(self._tmp.name)
        self.links: list[Path] = []

    def tearDown(self) -> None:
        for link in reversed(self.links):
            _remove_dir_link(link)
        self._tmp.cleanup()

    def _run_py(self, code: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
        )

    def test_rejects_junction_scripts_dir_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        evil = self.base / "evil"
        marker = self.base / "pwned.txt"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(evil, marker)
        link = vault / ".claude" / "scripts"
        if not _make_dir_link(link, evil):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        code = (
            f"import sys; sys.path.insert(0, r'{RESEARCH_DIR}'); import corpus\n"
            f"corpus.Permissions(r'{vault}', r'{state}')\n"
        )
        res = self._run_py(code)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Unsafe Beyin runtime path", res.stderr)
        self.assertFalse(marker.exists(), "Target script must not execute through junction")

    def test_rejects_junction_dot_claude_dir_without_exec(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        evil_claude = self.base / "evil_claude"
        marker = self.base / "pwned_parent.txt"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(evil_claude / "scripts", marker)
        link = vault / ".claude"
        if not _make_dir_link(link, evil_claude):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        code = (
            f"import sys; sys.path.insert(0, r'{RESEARCH_DIR}'); import corpus\n"
            f"corpus.Permissions(r'{vault}', r'{state}')\n"
        )
        res = self._run_py(code)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Unsafe Beyin runtime path", res.stderr)
        self.assertFalse(marker.exists(), "Target script must not execute through .claude junction")

    def test_rejects_junction_engine_root(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        evil = self.base / "evil_engine"
        marker = self.base / "pwned_engine.txt"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(evil, marker)
        link = self.base / "engine_link"
        if not _make_dir_link(link, evil):
            self.skipTest("Could not create directory junction/symlink")
        self.links.append(link)

        code = (
            f"import sys; sys.path.insert(0, r'{RESEARCH_DIR}'); import corpus\n"
            f"corpus.Permissions(r'{vault}', r'{state}', engine_root=r'{link}')\n"
        )
        res = self._run_py(code)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Unsafe Beyin runtime path", res.stderr)
        self.assertFalse(marker.exists())

    def test_rejects_hardlinked_runtime_module(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        scripts = vault / ".claude" / "scripts"
        outside = self.base / "outside_sync.py"
        marker = self.base / "pwned_hardlink.txt"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(scripts)
        (scripts / "beyin_v3_sync.py").unlink()
        outside.write_text(
            f"open(r'{marker}', 'w', encoding='utf-8').write('EXECUTED')\n"
            "def _parse_frontmatter(text): return {}\n"
            "def redact_secrets(text, state): return text, 0\n",
            encoding="utf-8",
        )
        try:
            os.link(outside, scripts / "beyin_v3_sync.py")
        except OSError:
            self.skipTest("Hardlinks unavailable on this filesystem")

        code = (
            f"import sys; sys.path.insert(0, r'{RESEARCH_DIR}'); import corpus\n"
            f"corpus.Permissions(r'{vault}', r'{state}')\n"
        )
        res = self._run_py(code)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("A current Beyin runtime is required", res.stderr)
        self.assertFalse(marker.exists())

    def test_rejects_cross_vault_sys_modules_poisoning(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        scripts = vault / ".claude" / "scripts"
        other = self.base / "other_runtime"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(scripts)
        _write_dummy_runtime(other)

        code = (
            f"import sys, types\n"
            f"sys.path.insert(0, r'{RESEARCH_DIR}')\n"
            f"import corpus\n"
            f"m = types.ModuleType('beyin_v3')\n"
            f"m.__file__ = r'{other / 'beyin_v3.py'}'\n"
            f"sys.modules['beyin_v3'] = m\n"
            f"corpus.Permissions(r'{vault}', r'{state}')\n"
        )
        res = self._run_py(code)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Conflicting Beyin runtime already loaded", res.stderr)

    def test_valid_runtime_does_not_prepend_sys_path_zero(self) -> None:
        vault = self.base / "kasa-ornek"
        state = self.base / "state"
        scripts = vault / ".claude" / "scripts"
        vault.mkdir()
        state.mkdir()
        _write_dummy_runtime(scripts)
        shutil.copy2(TEMPLATE_SCRIPTS / "beyin_v3_import_guard.py", scripts / "beyin_v3_import_guard.py")

        code = (
            f"import sys\n"
            f"sys.path.insert(0, r'{RESEARCH_DIR}')\n"
            f"import corpus\n"
            f"before0 = sys.path[0]\n"
            f"p = corpus.Permissions(r'{vault}', r'{state}')\n"
            f"assert sys.path[0] == before0, f'sys.path[0] polluted: {{sys.path[0]}}'\n"
            f"assert callable(p.remote_gate)\n"
            f"print('OK')\n"
        )
        res = self._run_py(code)
        self.assertEqual(res.returncode, 0, msg=res.stderr)
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
