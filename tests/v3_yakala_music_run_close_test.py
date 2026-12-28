from pathlib import Path
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from v3_yakala_helpers import yakala

class TestAgentMusicRunStreamClose(unittest.TestCase):
    def test_only_finished_streams_are_closed(self):
        class Worker(threading.Thread):
            def join(self, timeout=None):
                super().join(min(timeout, 0.05) if timeout else timeout)

        for blocked in ('stdin', 'stdout'):
            entered, release = threading.Event(), threading.Event()
            def wait(*args):
                entered.set()
                release.wait(10)
                return b''

            proc = Mock(returncode=0)
            proc.poll.return_value = 0
            proc.stdout.read1.return_value = b''
            stream = getattr(proc, blocked)
            (stream.read1 if blocked == 'stdout' else stream.write).side_effect = wait
            with self.subTest(blocked=blocked), patch.object(yakala.subprocess, 'Popen', return_value=proc), \
                    patch.object(yakala, 'threading', SimpleNamespace(Thread=Worker, Event=threading.Event)):
                try:
                    def run():
                        yakala._agent_music_run(['tool'], Path.cwd(), timeout=1, limit=1024, input_bytes=b'abc')
                    if blocked == 'stdout':
                        self.assertRaises(ValueError, run)
                    else:
                        run()
                        proc.stdout.close.assert_called_once()
                    self.assertTrue(entered.is_set())
                    stream.close.assert_not_called()
                finally:
                    release.set()
