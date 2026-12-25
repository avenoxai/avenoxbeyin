"""Tests for PanelServer concurrency safety and Windows SO_REUSEADDR."""
from __future__ import annotations

import hmac
import http.client
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
PANEL_DIR = REPO / 'extras' / 'kullanim-paneli'
if str(PANEL_DIR) not in sys.path:
    sys.path.insert(0, str(PANEL_DIR))

import panel  # noqa: E402


class PanelSessionRaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state'
        self.state.mkdir(parents=True, exist_ok=True)
        self.core = panel.PanelCore(self.state)
        self.server = panel.PanelServer(0, self.core)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.port, timeout=5)
        try:
            hdrs = {'Host': f'127.0.0.1:{self.server.port}'}
            if headers:
                hdrs.update(headers)
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def test_allow_reuse_address_disabled_on_windows(self):
        self.assertEqual(panel.PanelServer.allow_reuse_address, os.name not in ('nt', 'cygwin'))

    def test_single_use_launch_token_is_atomic_under_concurrency(self):
        token = self.server.launch_token
        barrier = threading.Barrier(2)
        real_compare = hmac.compare_digest
        entered = 0
        entered_lock = threading.Lock()

        def delayed_compare(a, b):
            nonlocal entered
            if a == token.encode() and b == token.encode():
                with entered_lock:
                    should_wait = entered < 2
                    entered += 1
                if should_wait:
                    try:
                        barrier.wait(timeout=0.5)
                    except threading.BrokenBarrierError:
                        pass
            return real_compare(a, b)

        results = []

        def worker():
            results.append(self._request('GET', f'/?token={token}'))

        with mock.patch.object(panel.hmac, 'compare_digest', side_effect=delayed_compare):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)

        statuses = sorted(r[0] for r in results)
        self.assertEqual(statuses, [303, 401], f'Single-use launch token accepted twice: {statuses}')

    def test_concurrent_session_eviction_on_post_returns_401_not_500(self):
        cookie = self.server.new_session()
        original_session = panel.PanelHandler._session

        def evicting_session(handler):
            found = original_session(handler)
            if found == cookie:
                for _ in range(panel.MAX_SESSIONS):
                    self.server.new_session()
            return found

        with mock.patch.object(panel.PanelHandler, '_session', evicting_session):
            status, _, _ = self._request(
                'POST',
                self.server.app_path + 'api/etkinlik',
                headers={
                    'Origin': f'http://127.0.0.1:{self.server.port}',
                    'Content-Type': 'application/json',
                    'Cookie': f'kullanim_paneli_{self.server.port}={cookie}',
                    'X-Panel-CSRF': 'stale',
                },
                body=b'{}',
            )
        self.assertEqual(status, 401)

    def test_concurrent_session_eviction_on_page_returns_401_not_500(self):
        cookie = self.server.new_session()
        original_session = panel.PanelHandler._session

        def evicting_session(handler):
            found = original_session(handler)
            if found == cookie:
                for _ in range(panel.MAX_SESSIONS):
                    self.server.new_session()
            return found

        with mock.patch.object(panel.PanelHandler, '_session', evicting_session):
            status, _, _ = self._request(
                'GET',
                self.server.app_path,
                headers={'Cookie': f'kullanim_paneli_{self.server.port}={cookie}'},
            )
        self.assertEqual(status, 401)


if __name__ == '__main__':
    unittest.main()
