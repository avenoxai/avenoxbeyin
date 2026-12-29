"""Regression tests for openai-compatible endpoint_invalid error reporting in set_mode."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client  # noqa: E402


class JevCompatibleEndpointErrorTest(unittest.TestCase):
    def test_missing_or_invalid_base_url_raises_endpoint_invalid_not_model_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            # Valid model, missing base_url must report endpoint_invalid, not openai-compatible_model_invalid.
            with self.assertRaisesRegex(ValueError, '^endpoint_invalid$'):
                client.set_mode(state, 'shadow', provider='openai-compatible', laya={'model': 'org/gpt-4o'})
            self.assertFalse((state / 'jev.json').exists())

            # Invalid non-HTTPS remote base_url must also preserve endpoint_invalid.
            with self.assertRaisesRegex(ValueError, '^endpoint_invalid$'):
                client.set_mode(
                    state,
                    'shadow',
                    provider='openai-compatible',
                    laya={'model': 'org/gpt-4o', 'base_url': 'http://example.invalid/v1'},
                )
            self.assertFalse((state / 'jev.json').exists())

    def test_negative_control_invalid_model_still_reports_model_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            with self.assertRaisesRegex(ValueError, '^openai-compatible_model_invalid$'):
                client.set_mode(state, 'shadow', provider='openai-compatible', laya={'model': 'bad model with spaces'})
            with self.assertRaisesRegex(ValueError, '^google_model_invalid$'):
                client.set_mode(state, 'shadow', provider='google', laya={'model': 'english'})


if __name__ == '__main__':
    unittest.main()
