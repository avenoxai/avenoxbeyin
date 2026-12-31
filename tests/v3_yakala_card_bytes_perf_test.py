import os
import random
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from v3_yakala_helpers import yakala


class _GrowingFile:
    """File-like wrapper that simulates a file growing between fstat() and read()."""

    def __init__(self, payload, reported_size):
        self._payload = payload
        self._pos = 0
        self._reported_size = reported_size
        self.read_args = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def fileno(self):
        return 0

    def read(self, n=-1):
        self.read_args.append(n)
        if n is None or n < 0:
            out = self._payload[self._pos:]
            self._pos = len(self._payload)
            return out
        out = self._payload[self._pos:self._pos + n]
        self._pos += len(out)
        return out


class _FakeStat:
    def __init__(self, st_mode, st_size):
        self.st_mode = st_mode
        self.st_size = st_size


class YakalaCardBytesPerfTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, name, data):
        path = self.root / name
        path.write_bytes(data)
        return path

    def _read_with_reported_size(self, payload, reported_size, limit):
        fake_path = self.root / 'growing.md'
        fake_stream = _GrowingFile(payload, reported_size)
        fake_stat = _FakeStat(stat.S_IFREG | 0o600, reported_size)
        with patch.object(yakala.os, 'lstat', return_value=fake_stat), \
             patch.object(yakala.os, 'open', return_value=0), \
             patch.object(yakala.os, 'fstat', return_value=fake_stat), \
             patch('builtins.open', return_value=fake_stream):
            result = yakala._card_bytes(fake_path, limit)
        return result, fake_stream.read_args

    def test_empty_single_and_small_cards(self):
        empty = self._write('empty.md', b'')
        one = self._write('one.md', b'x')
        small = self._write('small.md', b'hello\nworld')

        self.assertEqual(yakala._card_bytes(empty, yakala.CARD_BYTES), b'')
        self.assertEqual(yakala._card_bytes(one, yakala.CARD_BYTES), b'x')
        self.assertEqual(yakala._card_bytes(small, yakala.CARD_BYTES), b'hello\nworld')

    def test_small_card_does_not_preallocate_card_bytes(self):
        payload = b'a' * 128
        result, read_args = self._read_with_reported_size(payload, len(payload), yakala.CARD_BYTES)
        self.assertEqual(result, payload)
        self.assertEqual(read_args, [len(payload) + 1])

    def test_st_size_over_limit_and_card_head(self):
        body = ('---\ntur: yakala\n---\n\n' + 'abcde' * 800).encode('utf-8')
        path = self._write('long.md', body)

        self.assertEqual(yakala._card_bytes(path, 2400), body[:2401])
        head = yakala._card_head(path)
        self.assertEqual(head, body[:2400].decode('utf-8-sig', 'ignore').replace('\r\n', '\n').replace('\r', '\n')[:600])

    def test_st_size_over_card_bytes_raises_before_read(self):
        fake_path = self.root / 'huge.md'
        fake_stat = _FakeStat(stat.S_IFREG | 0o600, yakala.CARD_BYTES + 1)
        fake_stream = _GrowingFile(b'x', yakala.CARD_BYTES + 1)
        with patch.object(yakala.os, 'lstat', return_value=fake_stat), \
             patch.object(yakala.os, 'open', return_value=0), \
             patch.object(yakala.os, 'fstat', return_value=fake_stat), \
             patch('builtins.open', return_value=fake_stream):
            with self.assertRaises(OSError):
                yakala._card_bytes(fake_path, yakala.CARD_BYTES)
        self.assertEqual(fake_stream.read_args, [])

    def test_card_growing_between_fstat_and_read(self):
        cases = [
            (0, 1, 10),
            (0, 10, 10),
            (0, 15, 10),
            (0, 5, 0),
            (3, 5, 10),
            (3, 10, 10),
            (3, 11, 10),
            (3, 20, 10),
            (9, 12, 10),
            (10, 12, 10),
            (11, 20, 10),
        ]
        for reported_size, actual_size, limit in cases:
            with self.subTest(reported=reported_size, actual=actual_size, limit=limit):
                payload = bytes(range(actual_size))
                got, read_args = self._read_with_reported_size(payload, reported_size, limit)
                self.assertEqual(got, payload[:limit + 1])
                self.assertLessEqual(sum(read_args), limit + 1)

    def test_card_shrinking_between_fstat_and_read(self):
        payload = b'shrunk'
        got, read_args = self._read_with_reported_size(payload, 50, 100)
        self.assertEqual(got, payload)
        self.assertEqual(read_args, [51])

    def test_randomized_lengths_match_baseline_semantics(self):
        rng = random.Random(20261231)
        boundaries = [0, 1, 2, 15, 16, 17, 2399, 2400, 2401, 4095, 4096, 4097]
        for _ in range(120):
            limit = rng.choice(boundaries + [rng.randint(0, 5000)])
            actual_size = rng.choice([0, 1, max(0, limit - 1), limit, limit + 1, limit + 2, rng.randint(0, 5200)])
            reported_size = rng.choice([0, actual_size, max(0, actual_size - rng.randint(0, 50)), actual_size + rng.randint(0, 50)])
            reported_size = min(reported_size, yakala.CARD_BYTES)
            payload = rng.randbytes(actual_size) if actual_size else b''
            got, read_args = self._read_with_reported_size(payload, reported_size, limit)
            expected = payload[:limit + 1]
            self.assertEqual(got, expected, f'limit={limit} actual={actual_size} reported={reported_size}')
            self.assertLessEqual(max(read_args), limit + 1)
            self.assertEqual(read_args[0], min(reported_size, limit) + 1)


if __name__ == '__main__':
    unittest.main()
