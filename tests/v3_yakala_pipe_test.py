"""#486: the Windows popup channel over real OS pipes: delays are waited for, EOF ends it."""
import subprocess
import sys
import time
import unittest

from v3_package_helpers import inherited_env
from v3_yakala_helpers import SCRIPTS, yakala

# Split the packets at the OS stream on both sides. A pause is not EOF (#486).
CHILD = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
pipe = y._JsonPipe(sys.stdin.buffer, sys.stdout.buffer)
for part in (b'{"type":"REA', b'DY"}\n{"type":"ACTIVE"}\n'):
    time.sleep(0.08)
    sys.stdout.buffer.write(part)
    sys.stdout.buffer.flush()
while not pipe.failed.wait(0.01):
    message = pipe.receive()
    if message is not None:
        pipe.send({'echo': message})
pipe.finish()
"""

class RealPipeTest(unittest.TestCase):
    def test_delayed_split_packets_then_eof(self):
        owned = yakala._OwnedProcess([sys.executable, '-c', CHILD, str(SCRIPTS)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=inherited_env())
        self.addCleanup(owned.close)
        child = owned.process
        pipe = yakala._JsonPipe(child.stdout, child.stdin)
        self.addCleanup(pipe.finish)

        def receive():
            end = time.monotonic() + 10
            while time.monotonic() < end:
                message = pipe.receive()
                if message is not None:
                    return message
                self.assertFalse(pipe.failed.wait(0.01), 'disconnected before EOF')
            self.fail('packet timed out')

        self.assertEqual([receive(), receive()], [{'type': 'READY'}, {'type': 'ACTIVE'}])
        for part in (b'{"type":"ACT', b'IVATE","capture_id":"', b'ab"}\n'):
            child.stdin.write(part)
            child.stdin.flush()
            self.assertFalse(pipe.failed.wait(0.05))
        self.assertEqual(receive(), {'echo': {'type': 'ACTIVATE', 'capture_id': 'ab'}})
        self.assertTrue(pipe.send({'type': 'STOP'}))
        self.assertEqual(receive(), {'echo': {'type': 'STOP'}})
        self.assertIsNone(child.poll())
        child.stdin.close()
        self.assertEqual(child.wait(timeout=10), 0)
        self.assertTrue(pipe.failed.wait(5))

if __name__ == '__main__':
    unittest.main()
