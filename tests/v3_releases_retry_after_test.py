"""Regression tests for HTTP-date Retry-After and independent X-RateLimit-Reset parsing."""
import email.message
import email.utils
import io
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch
import urllib.error

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_releases as releases  # noqa: E402


class ReleasesRetryAfterTest(unittest.TestCase):
    def _raise_http(self, code, headers):
        msg = email.message.Message()
        for key, value in headers.items():
            msg[key] = value
        err = urllib.error.HTTPError(releases.OFFICIAL, code, 'Limited', msg, io.BytesIO(b''))
        with patch.object(releases.urllib.request, 'build_opener') as builder:
            builder.return_value.open.side_effect = err
            with self.assertRaises(releases.ReleaseError) as caught:
                releases.request_bytes(releases.OFFICIAL, 1024)
        return caught.exception

    def test_http_date_retry_after_is_parsed(self):
        future = email.utils.formatdate(time.time() + 600, usegmt=True)
        exc = self._raise_http(429, {'Retry-After': future})
        self.assertEqual(exc.code, 'http_429')
        self.assertGreater(exc.retry_after, 500)
        self.assertLessEqual(exc.retry_after, 605)
        self.assertIn('10 dakika sonra', exc.beyin_hint)

    def test_non_numeric_or_non_finite_retry_after_does_not_discard_ratelimit_reset(self):
        reset_at = str(int(time.time()) + 900)
        for bad_retry in ('', 'invalid-date', 'inf', 'nan'):
            with self.subTest(bad_retry=bad_retry):
                exc = self._raise_http(403, {'Retry-After': bad_retry, 'X-RateLimit-Reset': reset_at})
                self.assertEqual(exc.code, 'http_403')
                self.assertGreater(exc.retry_after, 800)
                self.assertLessEqual(exc.retry_after, 905)

    def test_negative_control_past_or_missing_headers_return_zero(self):
        past = email.utils.formatdate(time.time() - 600, usegmt=True)
        for headers in ({}, {'Retry-After': past}, {'Retry-After': 'not-a-date', 'X-RateLimit-Reset': 'bad'}):
            with self.subTest(headers=headers):
                exc = self._raise_http(429, headers)
                self.assertEqual(exc.retry_after, 0)
                self.assertIn('Bir saat kadar', exc.beyin_hint)


if __name__ == '__main__':
    unittest.main()
