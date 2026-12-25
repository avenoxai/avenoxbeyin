"""UTF-8 BOM regression test for beyin_v3_web.read_running()."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_web as web


class WebRunningBomTest(unittest.TestCase):
    def test_read_running_accepts_utf8_bom(self):
        with tempfile.TemporaryDirectory(prefix='v3-web-run-bom-') as tmp:
            state = Path(tmp) / 'state'
            running = state / 'web' / web.RUNNING
            running.parent.mkdir(parents=True)
            payload = {'port': 41234, 'token': 'tok-ornek', 'read_only': True}
            running.write_bytes(b'\xef\xbb\xbf' + json.dumps(payload).encode('utf-8'))

            self.assertEqual(web.read_running(state), payload)


if __name__ == '__main__':
    unittest.main()
