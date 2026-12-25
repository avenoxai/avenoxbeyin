"""Tests that jev_client._refuse_credential blocks provider tokens in settings."""
from __future__ import annotations

import pathlib
import sys
import unittest
import urllib.parse

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_jev_client as jev_client


class TestJevProviderTokenRefuse(unittest.TestCase):
    def _provider_tokens(self) -> list[tuple[str, str]]:
        # Construct synthetic tokens dynamically so static scanners do not flag them.
        return [
            ("groq", "gsk_" + "A1b2" * 13),
            ("xai", "xai-" + "Cd34" * 20),
            ("replicate", "r8_" + "Ef56" * 9 + "x"),
            ("nvidia", "nvapi-" + "Gh78" * 16),
            ("docker", "dckr_pat_" + "Ij90" * 6 + "abc"),
            ("supabase", "sbp_" + "ab12" * 10),
            ("google_oauth", "ya29." + "Kl34Mn56Op78Qr90"),
        ]

    def test_refuses_raw_provider_tokens_in_settings(self) -> None:
        for name, token in self._provider_tokens():
            with self.subTest(provider=name):
                with self.assertRaises(ValueError, msg=f"{name} token was allowed") as ctx:
                    jev_client._refuse_credential(f"https://example.invalid/{token}")
                self.assertEqual(str(ctx.exception), "credential_in_setting")

    def test_refuses_percent_encoded_provider_tokens(self) -> None:
        for name, token in self._provider_tokens():
            encoded = urllib.parse.quote(token, safe="")
            with self.subTest(provider=name):
                with self.assertRaises(ValueError, msg=f"encoded {name} token was allowed") as ctx:
                    jev_client._refuse_credential(f"https://example.invalid/{encoded}")
                self.assertEqual(str(ctx.exception), "credential_in_setting")

    def test_refuses_invisible_char_split_provider_token(self) -> None:
        token = "gsk_" + "\u200b" + "A1b2" * 13
        with self.assertRaises(ValueError) as ctx:
            jev_client._refuse_credential(token)
        self.assertEqual(str(ctx.exception), "credential_in_setting")

    def test_allows_ordinary_model_names_and_urls(self) -> None:
        for safe in (
            "https://api.example.invalid/v1",
            "xai-grok-4",
            "xai-sdk",
            "gsk_short",
            "nvapi-short",
            "sbp_short",
            "model-ornek-2026",
        ):
            with self.subTest(value=safe):
                jev_client._refuse_credential(safe)


if __name__ == "__main__":
    unittest.main()
