"""The local HTTP servers' connection cap stays below the process descriptor limit, between 16 and 256."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_http import connection_cap

INFINITY = -1


def fake_resource(soft=None, error=None):
    def getrlimit(which):
        if error:
            raise error
        return soft, INFINITY
    return SimpleNamespace(RLIMIT_NOFILE=7, RLIM_INFINITY=INFINITY, getrlimit=getrlimit)


class ConnectionCapTest(unittest.TestCase):
    def cap(self, resource):
        with patch.dict(sys.modules, {'resource': resource}):
            return connection_cap()

    def test_four_fifths_of_what_the_server_leaves_free(self):
        for soft, expected in ((1024, 256), (384, 256), (256, 153), (128, 51), (100, 28)):
            with self.subTest(soft=soft):
                self.assertEqual(self.cap(fake_resource(soft)), expected)

    def test_a_low_limit_still_allows_sixteen(self):
        for soft in (84, 64, 1):
            with self.subTest(soft=soft):
                self.assertEqual(self.cap(fake_resource(soft)), 16)

    def test_an_unlimited_or_unknown_limit_gives_the_ceiling(self):
        for soft in (INFINITY, 0):
            with self.subTest(soft=soft):
                self.assertEqual(self.cap(fake_resource(soft)), 256)

    def test_without_a_readable_limit_a_safe_middle(self):
        self.assertEqual(self.cap(None), 128)  # no resource module, as on Windows
        for error in (OSError('denied'), ValueError('bad')):
            with self.subTest(error=type(error).__name__):
                self.assertEqual(self.cap(fake_resource(error=error)), 128)
        self.assertEqual(self.cap(SimpleNamespace()), 128)  # a module without getrlimit

    def test_this_process_gets_a_cap_in_range(self):
        self.assertTrue(16 <= connection_cap() <= 256)


if __name__ == '__main__':
    unittest.main()
