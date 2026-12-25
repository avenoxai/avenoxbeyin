"""Tests that web_kopru redacts parsed note fields after newline collapsing."""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_secrets as secrets_mod

spec = importlib.util.spec_from_file_location("web_kopru", ROOT / "extras" / "web-kopru" / "web_kopru.py")
web_kopru = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(web_kopru)


class TestWebKopruPostParseRedact(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state = pathlib.Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_redacts_secrets_reassembled_across_multiline_continuation(self) -> None:
        secret_pw = "s3cr3t-ornek-98765"
        evm_hex = "a1b2c3d4" * 8
        cases = [
            (
                "curl_user_split",
                f"[BEYIN-NOTU]\ntarih: 2026-12-25\nozet:\n- curl -u\n  user:{secret_pw}\n[/BEYIN-NOTU]",
                secret_pw,
            ),
            (
                "password_def_list",
                f"[BEYIN-NOTU]\ntarih: 2026-12-25\nozet:\n- password\n  : {secret_pw}\n[/BEYIN-NOTU]",
                secret_pw,
            ),
            (
                "password_eq_split",
                f"[BEYIN-NOTU]\ntarih: 2026-12-25\nozet:\n- password\n  = {secret_pw}\n[/BEYIN-NOTU]",
                secret_pw,
            ),
            (
                "cli_flag_split",
                f"[BEYIN-NOTU]\ntarih: 2026-12-25\nozet:\n- --password\n  {secret_pw}\n[/BEYIN-NOTU]",
                secret_pw,
            ),
            (
                "evm_privkey_split",
                f"[BEYIN-NOTU]\ntarih: 2026-12-25\nozet:\n- private key\n  0x{evm_hex}\n[/BEYIN-NOTU]",
                evm_hex,
            ),
        ]
        for label, raw, needle in cases:
            with self.subTest(case=label):
                notes, count = web_kopru.parse_beyin_notu_blocks(
                    raw, source_name="ornek.md", secrets_mod=secrets_mod, state_dir=self.state
                )
                self.assertEqual(len(notes), 1)
                self.assertGreater(count, 0, f"{label} reported 0 redactions")
                rendered = str(notes[0])
                self.assertNotIn(needle, rendered, f"{label} leaked secret: {rendered}")
                self.assertIn("[REDACTED]", rendered)

    def test_redacts_singleline_docs_block_after_whitespace_collapse(self) -> None:
        secret_pw = "s3cr3t-ornek-54321"
        raw = f"[BEYIN-NOTU] tarih: 2026-12-25\nozet: curl -u\nuser:{secret_pw} [/BEYIN-NOTU]"
        notes, count = web_kopru.parse_beyin_notu_blocks(
            raw, source_name="docs.md", secrets_mod=secrets_mod, state_dir=self.state
        )
        self.assertEqual(len(notes), 1)
        self.assertGreater(count, 0)
        self.assertNotIn(secret_pw, str(notes[0]))

    def test_preserves_clean_note_without_redaction(self) -> None:
        raw = "[BEYIN-NOTU]\ntarih: 2026-12-25\nproje: kasa-ornek\nozet:\n- Normal not satiri\n[/BEYIN-NOTU]"
        notes, count = web_kopru.parse_beyin_notu_blocks(
            raw, source_name="clean.md", secrets_mod=secrets_mod, state_dir=self.state
        )
        self.assertEqual(len(notes), 1)
        self.assertEqual(count, 0)
        self.assertEqual(notes[0]["ozet"], ["Normal not satiri"])


if __name__ == "__main__":
    unittest.main()
