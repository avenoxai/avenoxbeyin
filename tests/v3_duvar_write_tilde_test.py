"""Regression tests: duvar.py karar() expands ~ in Write/Edit/apply_patch paths."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "extras" / "kesin-sinirlar" / "duvar.py"


class DuvarWriteTildeTest(unittest.TestCase):
    def _run_hook(self, root: Path, vault: Path, rules: Path, payload: dict) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = str(root)
        env["USERPROFILE"] = str(root)
        env["APPDATA"] = str(root)
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                "kanca",
                "--kurallar",
                str(rules),
                "--kasa",
                str(vault),
            ],
            input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=15,
        )

    def test_write_with_tilde_path_in_vault_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "kasa-Şule"
            vault.mkdir(parents=True, exist_ok=True)
            rules = vault / "Kurallar.md"
            rules.write_text(
                "- Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->\n",
                encoding="utf-8",
            )
            cwd = root / "work"
            cwd.mkdir(parents=True, exist_ok=True)

            payload = {
                "tool_name": "Write",
                "tool_input": {"file_path": "~/kasa-Şule/arac.py"},
                "cwd": str(cwd),
            }
            proc = self._run_hook(root, vault, rules, payload)
            stderr = proc.stderr.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 2, stderr)
            self.assertIn("no-code-in-vault", stderr)

    def test_apply_patch_with_tilde_path_in_vault_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "kasa-Şule"
            vault.mkdir(parents=True, exist_ok=True)
            rules = vault / "Kurallar.md"
            rules.write_text(
                "- Beyinde kod yazılmaz. <!-- beyin-guard: no-code-in-vault -->\n",
                encoding="utf-8",
            )
            cwd = root / "work"
            cwd.mkdir(parents=True, exist_ok=True)

            payload = {
                "tool_name": "apply_patch",
                "tool_input": {
                    "command": "*** Begin Patch\n*** Add File: ~/kasa-Şule/betik.py\n+print(1)\n*** End Patch\n"
                },
                "cwd": str(cwd),
            }
            proc = self._run_hook(root, vault, rules, payload)
            stderr = proc.stderr.decode("utf-8", "replace")
            self.assertEqual(proc.returncode, 2, stderr)
            self.assertIn("no-code-in-vault", stderr)


if __name__ == "__main__":
    unittest.main()
