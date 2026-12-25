"""Windows Codex hook commands must reject shell/PowerShell metacharacter injection."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import render_codex_hooks as codex  # noqa: E402


class RenderCodexCmdInjectTest(unittest.TestCase):
    def test_windows_rejects_control_and_shell_injection_chars(self):
        cases = [
            r"C:\vault\a\nb\.claude\hooks\session-start.ps1",
            "C:\\vault\\a\rb\\.claude\\hooks\\session-start.ps1",
            "C:\\vault\\a\nb\\.claude\\hooks\\session-start.ps1",
            "C:\\vault\\a\x00b\\.claude\\hooks\\session-start.ps1",
            'C:\\vault\\a" & echo pwned & "\\.claude\\hooks\\session-start.ps1',
            r"C:\vault\%COMSPEC%\.claude\hooks\session-start.ps1",
            r"C:\vault\a&b\.claude\hooks\session-start.ps1",
            r"C:\vault\a|b\.claude\hooks\session-start.ps1",
            r"C:\vault\a^b\.claude\hooks\session-start.ps1",
            r"C:\vault\a<b\.claude\hooks\session-start.ps1",
            r"C:\vault\a>b\.claude\hooks\session-start.ps1",
            r"C:\vault\a!b\.claude\hooks\session-start.ps1",
            r"C:\vault\$(calc)\.claude\hooks\session-start.ps1",
            r"C:\vault\a`b\.claude\hooks\session-start.ps1",
            r"C:\vault\a;b\.claude\hooks\session-start.ps1",
            "C:\\vault\\trailing\\",
        ]
        # Skip the literal backslash-n case which is valid on Windows.
        cases.pop(0)
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                codex._command(bad, "windows")

    @unittest.skipUnless(os.name == "nt", "Windows cmd.exe injection proof")
    def test_windows_render_rejects_real_ntfs_special_char_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            for folder_name in ("vault&inject", "vault$(sub)", "vault%TEMP%", "vault;semi", "vault`tick"):
                with self.subTest(folder_name=folder_name):
                    vault = Path(tmp) / folder_name
                    vault.mkdir()
                    with self.assertRaises(ValueError):
                        codex.render(vault, "windows")

    def test_windows_quote_breakout_does_not_emit_cmd_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "pwned.txt"
            evil = Path(f'C:\\vault\\a" & echo pwned > "{marker}" & "\\.claude\\hooks\\session-start.ps1')
            with self.assertRaises(ValueError):
                cmd = codex._command(evil, "windows")
                if os.name == "nt":
                    subprocess.run(["cmd.exe", "/d", "/c", cmd], capture_output=True, check=False)
            self.assertFalse(marker.exists())

    def test_windows_allows_spaces_unicode_parens_and_apostrophe(self):
        safe = Path("C:\\Users\\Demo's\\Türkçe Kasa (v3)\\.claude\\hooks\\session-start.ps1")
        cmd = codex._command(safe, "windows")
        self.assertTrue(cmd.startswith("pwsh.exe -NoProfile -ExecutionPolicy Bypass -File "))
        self.assertIn("session-start.ps1", cmd)

    def test_posix_rejects_nul_byte(self):
        with self.assertRaises(ValueError):
            codex._command(Path("/tmp/bad\x00vault/.codex/hooks/session-start.sh"), "posix")


if __name__ == "__main__":
    unittest.main()
