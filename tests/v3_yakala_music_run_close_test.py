"""A music helper that leaves something behind never holds the tool call: not a descendant with the inherited
output, not an input that nobody reads."""
import sys
import tempfile
import time
import unittest

from v3_yakala_helpers import YakalaCase, yakala

CHILD = 'import time; time.sleep(60)'

class MusicHelperTest(YakalaCase):
    def setUp(self):  # Windows holds the folder of a helper that was just ended for some milliseconds more
        self.make_vault(tempfile.TemporaryDirectory(prefix='yakala-', ignore_cleanup_errors=True))

    def run_helper(self, code, **options):
        started = time.monotonic()
        output = yakala._agent_music_run([sys.executable, '-I', '-c', code, CHILD], self.root, timeout=30, limit=1024, **options)
        self.assertLess(time.monotonic() - started, 25)
        return output

    def test_a_descendant_that_keeps_the_output_open_does_not_hold_the_call(self):
        code = ('import os, subprocess, sys; os.write(1, b"ses"); '
                'subprocess.Popen([sys.executable, "-I", "-c", sys.argv[1]], stdin=subprocess.DEVNULL)')
        self.assertEqual(self.run_helper(code), b'ses')

    def test_the_input_arrives_whole_and_may_be_left_unread(self):
        sample = bytes(range(256)) * 4096
        self.assertEqual(self.run_helper('import sys; print(len(sys.stdin.buffer.read()), end="")', input_bytes=sample), b'1048576')
        self.assertEqual(self.run_helper('print("tamam", end="")', input_bytes=sample), b'tamam')

    def test_a_flood_a_failure_and_a_late_helper_are_refused(self):
        for code, error, timeout in (('import os; os.write(1, b"x" * 4096)', TimeoutError, 30),
                                     ('raise SystemExit(3)', ValueError, 30), (CHILD, TimeoutError, 0.3)):
            with self.subTest(code=code), self.assertRaises(error):
                yakala._agent_music_run([sys.executable, '-I', '-c', code], self.root, timeout, 1024)

if __name__ == '__main__':
    unittest.main()
