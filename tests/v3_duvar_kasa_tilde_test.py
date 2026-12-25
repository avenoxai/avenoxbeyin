"""Regression tests for ~ (expanduser) handling in extras/kesin-sinirlar/duvar.py."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "kesin-sinirlar" / "duvar.py"


def _load_duvar():
    spec = importlib.util.spec_from_file_location("duvar_tilde_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DuvarKasaTildeTest(unittest.TestCase):
    def _env_with_home(self, home: Path) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["PYTHONUTF8"] = "1"
        return env

    def test_kasada_kod_expands_tilde_kasa(self) -> None:
        duvar = _load_duvar()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            vault = home / "kasa-Şule"
            vault.mkdir(parents=True)
            target = str((vault / "app.py").resolve())
            old_home = os.environ.get("HOME")
            old_up = os.environ.get("USERPROFILE")
            try:
                os.environ["HOME"] = str(home)
                os.environ["USERPROFILE"] = str(home)
                self.assertTrue(
                    duvar.kasada_kod(target, "~/kasa-Şule"),
                    "kasada_kod failed to block code written inside ~ vault path",
                )
            finally:
                if old_home is None:
                    os.environ.pop("HOME", None)
                else:
                    os.environ["HOME"] = old_home
                if old_up is None:
                    os.environ.pop("USERPROFILE", None)
                else:
                    os.environ["USERPROFILE"] = old_up

    def test_cli_kanca_blocks_write_with_tilde_kasa_and_kurallar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            vault = home / "kasa-Şule"
            vault.mkdir(parents=True)
            work.mkdir()
            kurallar = home / "Kurallar.md"
            kurallar.write_text("- Kod yazma <!-- beyin-guard:no-code-in-vault -->\n", encoding="utf-8")

            event = {
                "tool_name": "Write",
                "cwd": str(work),
                "tool_input": {"file_path": str(vault / "script.py")},
            }
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "kanca",
                    "--kurallar",
                    "~/Kurallar.md",
                    "--kasa",
                    "~/kasa-Şule",
                ],
                input=json.dumps(event),
                cwd=str(work),
                env=self._env_with_home(home),
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(
                proc.returncode,
                2,
                f"expected exit 2 block, got {proc.returncode}: stdout={proc.stdout} stderr={proc.stderr}",
            )
            self.assertIn("no-code-in-vault", proc.stderr)


if __name__ == "__main__":
    unittest.main()
