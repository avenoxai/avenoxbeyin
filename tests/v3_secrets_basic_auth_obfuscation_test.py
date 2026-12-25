"""Regression tests for Basic auth redaction under format/escape/entity obfuscation."""
import base64
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))
import beyin_v3_secrets as secrets_mod


class BasicAuthObfuscationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_redacts_plain_basic_auth(self):
        cred = base64.b64encode(b"demo:s3cr3t-ornek").decode("ascii")
        out, count = secrets_mod.redact(f"Authorization: Basic {cred}", self.state)
        self.assertEqual(out, "Authorization: [REDACTED]")
        self.assertEqual(count, 1)

    def test_redacts_basic_auth_with_invisible_characters(self):
        cred = base64.b64encode(b"demo:s3cr3t-ornek").decode("ascii")
        for ch in ("\u200b", "\u200c", "\u00ad", "\ufeff"):
            text = f"Authorization: Basic {cred[:6]}{ch}{cred[6:]}"
            out, count = secrets_mod.redact(text, self.state)
            self.assertEqual(out, "Authorization: [REDACTED]", repr(ch))
            self.assertEqual(count, 1, repr(ch))
            self.assertNotIn(cred[6:], out)

    def test_redacts_basic_auth_with_invisible_after_scheme(self):
        cred = base64.b64encode(b"demo:s3cr3t-ornek").decode("ascii")
        out, count = secrets_mod.redact(f"Authorization: Basic\u200b {cred}", self.state)
        self.assertEqual(out, "Authorization: [REDACTED]")
        self.assertEqual(count, 1)

    def test_redacts_basic_auth_with_numeric_entity(self):
        cred = base64.b64encode(b"demo:s3cr3t-ornek").decode("ascii")
        entity = f"&#{ord(cred[6])};"
        out, count = secrets_mod.redact(f"Authorization: Basic {cred[:6]}{entity}{cred[7:]}", self.state)
        self.assertEqual(out, "Authorization: [REDACTED]")
        self.assertEqual(count, 1)

    def test_redacts_basic_auth_with_markdown_escaped_base64_tail(self):
        # Raw match stops before '\/' or '\+' and leaves the tail exposed.
        cred = base64.b64encode(b"demo:s3c?>~~").decode("ascii")
        self.assertIn("/", cred)
        self.assertIn("+", cred)
        escaped = cred.replace("+", r"\+").replace("/", r"\/")
        out, count = secrets_mod.redact(f"Authorization: Basic {escaped}", self.state)
        self.assertEqual(out, "Authorization: [REDACTED]")
        self.assertEqual(count, 1)
        self.assertNotIn(escaped[-4:], out)

    def test_redacts_obfuscated_basic_auth_with_provider_token(self):
        cred = base64.b64encode(b"demo:s3cr3t-ornek").decode("ascii")
        fake_groq = "gsk_" + "A1" * 26
        text = f"{fake_groq} Authorization: Basic {cred[:6]}\u200b{cred[6:]}"
        out, count = secrets_mod.redact(text, self.state)
        self.assertEqual(out, "[REDACTED] Authorization: [REDACTED]")
        self.assertEqual(count, 2)

    def test_preserves_non_credential_basic_text(self):
        no_colon = base64.b64encode(b"justusername").decode("ascii")
        for text in (
            f"Basic {no_colon}",
            f"Basic {no_colon[:4]}\u200b{no_colon[4:]}",
            "Basic information about the project.",
        ):
            out, count = secrets_mod.redact(text, self.state)
            self.assertEqual(out, text)
            self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
