"""Windows Antigravity hook commands must reject cmd.exe metacharacter injection."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import render_antigravity_hooks as agy  # noqa: E402


class RenderAntigravityCmdInjectTest(unittest.TestCase):
    def test_windows_rejects_control_and_cmd_injection_chars(self):
        cases = [
            "C:\\vault\\a\rb\\antigravity_hooks.py",
            "C:\\vault\\a\nb\\antigravity_hooks.py",
            "C:\\vault\\a\x00b\\antigravity_hooks.py",
            'C:\\vault\\a" & echo pwned & "\\antigravity_hooks.py',
            r"C:\vault\%COMSPEC%\antigravity_hooks.py",
            r"C:\vault\a&b\antigravity_hooks.py",
            r"C:\vault\a|b\antigravity_hooks.py",
            r"C:\vault\a^b\antigravity_hooks.py",
            r"C:\vault\a<b\antigravity_hooks.py",
            r"C:\vault\a>b\antigravity_hooks.py",
            r"C:\vault\a!b\antigravity_hooks.py",
            "C:\\vault\\trailing\\",
        ]
        for bad in cases:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                agy._quote(bad, "windows")

    @unittest.skipUnless(os.name == "nt", "Windows cmd.exe injection proof")
    def test_windows_render_rejects_real_ntfs_special_char_vault(self):
        with tempfile.TemporaryDirectory() as tmp:
            for folder_name in ("vault&inject", "vault%TEMP%", "vault^caret", "vault!bang"):
                with self.subTest(folder_name=folder_name):
                    vault = Path(tmp) / folder_name
                    adapter = vault / ".claude" / "scripts" / "antigravity_hooks.py"
                    adapter.parent.mkdir(parents=True)
                    adapter.write_text("# adapter\n", encoding="utf-8")
                    with self.assertRaises(ValueError):
                        agy.render(vault, "windows", Path(sys.executable))

    def test_windows_quote_breakout_does_not_emit_cmd_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "pwned.txt"
            evil = Path(f'C:\\vault\\a" & echo pwned > "{marker}" & "\\antigravity_hooks.py')
            with self.assertRaises(ValueError):
                cmd = agy._command(Path("python.exe"), evil, "pre-invocation", "windows")
                if os.name == "nt":
                    subprocess.run(["cmd.exe", "/d", "/c", cmd], capture_output=True, check=False)
            self.assertFalse(marker.exists())

    def test_windows_allows_spaces_unicode_parens_and_apostrophe(self):
        safe = r"C:\Users\Demo's\Türkçe Kasa (v3)\antigravity_hooks.py"
        quoted = agy._quote(safe, "windows")
        self.assertEqual(quoted, f'"{safe}"')

    def test_posix_rejects_nul_byte(self):
        with self.assertRaises(ValueError):
            agy._quote("/tmp/bad\x00vault/antigravity_hooks.py", "posix")


if __name__ == "__main__":
    unittest.main()
