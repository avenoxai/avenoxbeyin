import ctypes
import os
from pathlib import Path
import types
import unittest
from unittest.mock import patch

from v3_file_writes_test import refusal, _Windows
from v3_hatirla_test import hatirla, ScratchDirectory
import beyin_v3_files

class ReplaceTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(ScratchDirectory())).resolve()
        self.path = hatirla.log_path(self.state)

    def test_a_windows_sharing_violation_is_retried(self):
        self.path.parent.mkdir()
        self.path.write_text('old\n', encoding='utf-8')
        calls, waits, real = [], [], hatirla._durable_replace

        def move(source, target, flags):
            self.assertEqual(flags, 0x1 | 0x8)
            calls.append(source)
            if len(calls) > 2:
                Path(source).replace(target)
            return len(calls) > 2

        kernel32 = types.SimpleNamespace(MoveFileExW=move)
        # Linux and macOS have neither ctypes.get_last_error nor ctypes.WinError.
        with patch.object(ctypes, 'get_last_error', return_value=32, create=True), \
                patch.object(ctypes, 'WinError', refusal, create=True), \
                patch.object(beyin_v3_files, 'os', _Windows()), \
                patch.object(beyin_v3_files.time, 'sleep', waits.append), \
                patch.object(hatirla, '_durable_replace', lambda src, dst: real(src, dst, kernel32=kernel32)):
            hatirla._change_log(self.state, lambda lines: lines + ['new'])
        self.assertEqual((len(calls), waits), (3, list(beyin_v3_files.WAITS[:2])))
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'old\nnew\n')

    @unittest.skipUnless(os.name == 'nt', 'the real MoveFileExW call')
    def test_the_real_windows_replacement(self):
        source, target = self.state / 'yeni.tmp', self.state / 'kopyalar.jsonl'
        target.write_bytes(b'eski')
        source.write_bytes(b'yeni')
        hatirla._durable_replace(source, target)
        self.assertEqual((target.read_bytes(), source.exists()), (b'yeni', False))

if __name__ == "__main__":
    unittest.main()
