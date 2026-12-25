"""Regression tests for ~ (expanduser) handling in extras/web-kopru/web_kopru.py."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "web-kopru" / "web_kopru.py"


class WebKopruTildeTest(unittest.TestCase):
    def _env_with_home(self, home: Path) -> dict[str, str]:
        env = os.environ.copy()
        env["HOME"] = str(home)
        env["USERPROFILE"] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["PYTHONUTF8"] = "1"
        return env

    def _run(self, args: list[str], cwd: Path, home: Path) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            cwd=str(cwd),
            env=self._env_with_home(home),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=20,
        )

    def test_kontrol_expands_tilde_vault_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            vault = home / "kasa-Şule"
            (vault / ".claude" / "scripts").mkdir(parents=True)
            work.mkdir()
            cfg = home / "kopru-config.json"
            cfg.write_text("{}", encoding="utf-8")

            proc = self._run(
                ["kontrol", "--vault", "~/kasa-Şule", "--config", "~/kopru-config.json", "--json"],
                cwd=work,
                home=home,
            )
            data = json.loads(proc.stdout)
            self.assertTrue(data["vault_ok"], f"stdout={proc.stdout} stderr={proc.stderr}")
            self.assertEqual(data["config"], "valid", f"stdout={proc.stdout} stderr={proc.stderr}")

    def test_unknown_user_home_is_still_answered_as_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run(["ozet", "--vault", "~yokboylebiri/kasa", "--dry-run", "--json"],
                             cwd=Path(tmp), home=Path(tmp))
            self.assertEqual(json.loads(proc.stdout), {"status": "error", "error": "invalid_vault"}, proc.stderr)

    def test_ozet_expands_tilde_vault_and_fails_past_invalid_vault(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            vault = home / "kasa-Şule"
            vault.mkdir(parents=True)
            work.mkdir()

            proc = self._run(
                ["ozet", "--vault", "~/kasa-Şule", "--dry-run", "--json"],
                cwd=work,
                home=home,
            )
            data = json.loads(proc.stdout)
            self.assertNotEqual(
                data.get("error"),
                "invalid_vault",
                f"~ vault was not expanded: stdout={proc.stdout} stderr={proc.stderr}",
            )

    def test_ayristir_expands_tilde_file_and_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            inbox = home / "gelen notlar"
            inbox.mkdir(parents=True)
            work.mkdir()
            note = inbox / "not.md"
            note.write_text("icerik", encoding="utf-8")

            proc_file = self._run(
                ["ayristir", "--file", "~/gelen notlar/not.md", "--json"],
                cwd=work,
                home=home,
            )
            data_file = json.loads(proc_file.stdout)
            self.assertNotEqual(
                data_file.get("error"),
                "file_not_found",
                f"~ file was not expanded: stdout={proc_file.stdout}",
            )

            proc_dir = self._run(
                ["ayristir", "--dir", "~/gelen notlar", "--json"],
                cwd=work,
                home=home,
            )
            data_dir = json.loads(proc_dir.stdout)
            self.assertNotEqual(
                data_dir.get("error"),
                "invalid_dir",
                f"~ dir was not expanded: stdout={proc_dir.stdout}",
            )

    def test_ozet_out_and_state_expand_tilde(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            work = root / "work"
            vault = home / "kasa-Şule"
            state = home / "state-dir"
            scripts_dir = vault / ".claude" / "scripts"
            scripts_dir.mkdir(parents=True)
            state.mkdir(parents=True)
            work.mkdir()

            # Minimal stub core modules so ozet reaches _resolve_state_dir and --out.
            (scripts_dir / "beyin_v3.py").write_text(
                "def default_state(v):\n    return str(v / '.state')\n",
                encoding="utf-8",
            )
            (scripts_dir / "beyin_v3_jev.py").write_text(
                "def read_remote_policy(v):\n    return {'allow_remote': True}\n",
                encoding="utf-8",
            )
            (scripts_dir / "beyin_v3_secrets.py").write_text(
                "def redact_text(text, state_dir=None):\n    return text, 0\n"
                "def load_custom_patterns(state_dir=None):\n    return []\n",
                encoding="utf-8",
            )
            (vault / "Core.md").write_text("# Core\nMerhaba\n", encoding="utf-8")

            proc = self._run(
                [
                    "ozet",
                    "--vault", "~/kasa-Şule",
                    "--state", "~/state-dir",
                    "--out", "~/cikti/ozet.md",
                    "--json",
                ],
                cwd=work,
                home=home,
            )
            self.assertNotEqual(
                json.loads(proc.stdout).get("error"),
                "state_dir_not_found",
                f"~ state was not expanded: stdout={proc.stdout} stderr={proc.stderr}",
            )
            self.assertNotEqual(
                json.loads(proc.stdout).get("error"),
                "invalid_vault",
                f"~ vault was not expanded: stdout={proc.stdout} stderr={proc.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
