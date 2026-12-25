"""Regression tests for multiline and CDATA XML secret element redaction."""

from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'))
import beyin_v3_secrets as secrets


class SecretsXmlMultilineCdataTest(unittest.TestCase):
    def test_multiline_and_cdata_xml_secrets_are_redacted(self):
        with tempfile.TemporaryDirectory(prefix='beyin-xml-sec-') as raw:
            state = Path(raw)
            cases = [
                (
                    '<password>\n  MySuperSecretPass123!\n</password>',
                    'MySuperSecretPass123!',
                ),
                (
                    '<api_key>\r\n\tcustom_provider_key_987654\r\n</api_key>',
                    'custom_provider_key_987654',
                ),
                (
                    '<password><![CDATA[CdataSecretValue42!]]></password>',
                    'CdataSecretValue42!',
                ),
                (
                    '<secret>\n  <![CDATA[\n    WrappedSecretToken88\n  ]]>\n</secret>',
                    'WrappedSecretToken88',
                ),
            ]
            for text, secret in cases:
                with self.subTest(secret=secret):
                    redacted, count = secrets.redact(text, state)
                    self.assertGreaterEqual(count, 1)
                    self.assertNotIn(secret, redacted)
                    self.assertIn('[REDACTED]', redacted)

    def test_multiline_and_cdata_placeholders_remain_unredacted(self):
        with tempfile.TemporaryDirectory(prefix='beyin-xml-sec-ok-') as raw:
            state = Path(raw)
            cases = [
                '<password>\n  changeme\n</password>',
                '<password>\n  ${DB_PASS}\n</password>',
                '<password><![CDATA[placeholder]]></password>',
                '<password><![CDATA[short]]></password>',
            ]
            for text in cases:
                with self.subTest(text=text):
                    redacted, count = secrets.redact(text, state)
                    self.assertEqual(count, 0)
                    self.assertEqual(redacted, text)

    def test_many_unclosed_cdata_values_are_read_in_reasonable_time(self):
        text = ('<password><![CDATA[' + 'a' * 50) * 6000
        with tempfile.TemporaryDirectory(prefix='beyin-xml-sec-slow-') as raw:
            started = time.perf_counter()
            secrets.redact(text, Path(raw))
            self.assertLess(time.perf_counter() - started, 20)

    def test_many_blanks_around_the_value_still_hide_it(self):
        with tempfile.TemporaryDirectory(prefix='beyin-xml-sec-blank-') as raw:
            for blank in (' ' * 90, '\n' + ' ' * 20, '\u00a0' * 70):
                with self.subTest(blank=blank):
                    text = '<password>' + blank + 'Qw7rT2Zx9kLm' + blank + '</password>'
                    self.assertNotIn('Qw7rT2', secrets.redact(text, Path(raw))[0])


if __name__ == '__main__':
    unittest.main()
