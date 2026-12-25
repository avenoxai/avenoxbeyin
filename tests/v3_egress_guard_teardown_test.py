"""Regression tests for _EgressGuard teardown and ytdlp_config() lock races."""
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_yakala as yakala


class TestEgressGuardTeardown(unittest.TestCase):
    def test_close_marks_closed_and_ends_sockets_before_server_shutdown(self):
        guard = yakala._EgressGuard()
        events = []

        class _FakeSock:
            def shutdown(self, _how):
                events.append('socket_shutdown')

        sock = _FakeSock()
        guard._track(sock)
        real_shutdown = guard.server.shutdown

        def _spied_shutdown():
            events.append(('server_shutdown', guard.closed))
            real_shutdown()

        with mock.patch.object(guard.server, 'shutdown', side_effect=_spied_shutdown):
            guard.close()

        self.assertIn('socket_shutdown', events)
        server_idx = next(i for i, e in enumerate(events) if isinstance(e, tuple) and e[0] == 'server_shutdown')
        sock_idx = events.index('socket_shutdown')
        self.assertTrue(events[server_idx][1], 'guard.closed must be True before server.shutdown()')
        self.assertLess(sock_idx, server_idx, 'live sockets must be ended before server.shutdown()')

    def test_ytdlp_config_cannot_race_with_close_folder_removal(self):
        guard = yakala._EgressGuard()
        entered_writer = threading.Event()
        allow_writer = threading.Event()
        real_writer = yakala._ytdlp_proxy_file
        errors = []
        close_finished = threading.Event()

        def _slow_writer(folder, url, *options):
            entered_writer.set()
            allow_writer.wait(timeout=2.0)
            return real_writer(folder, url, *options)

        def _run_close():
            guard.close()
            close_finished.set()

        with mock.patch.object(yakala, '_ytdlp_proxy_file', side_effect=_slow_writer):
            t_cfg = threading.Thread(target=lambda: _call_catch(guard.ytdlp_config, errors))
            t_cfg.start()
            self.assertTrue(entered_writer.wait(timeout=2.0))
            t_close = threading.Thread(target=_run_close)
            t_close.start()
            # While ytdlp_config holds the lock creating the file, close() must wait
            # instead of deleting the folder out from under it.
            time.sleep(0.1)
            self.assertFalse(close_finished.is_set(),
                             'close() removed guard.folder while ytdlp_config() was still writing to it')
            allow_writer.set()
            t_cfg.join(timeout=5.0)
            t_close.join(timeout=5.0)

        self.assertEqual(errors, [], f'ytdlp_config failed during concurrent close: {errors}')
        self.assertTrue(close_finished.is_set())


def _call_catch(fn, errors):
    try:
        fn()
    except Exception as exc:
        errors.append(exc)


if __name__ == '__main__':
    unittest.main()
