import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_parallel as parallel
import beyin_v3_triage as triage


class TriagePresenceContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'vault'
        self.state_local = self.base / 'state-local'
        self.state_remote = self.base / 'state-remote'
        self.vault.mkdir()
        self.state_local.mkdir()
        self.state_remote.mkdir()
        (self.vault / '.beyin-companion').write_text('{"enabled": true}\n', encoding='utf-8')
        self.now = 1_765_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_machine_presence_not_counted_as_other_device(self):
        parallel.touch(self.state_local, 'claude', 'local-session-1', now=self.now - 60, vault=self.vault)
        report = triage.scan_companion(self.vault, self.state_local, now=self.now)
        self.assertEqual(report['active_presence'], 0)

    def test_remote_active_and_stale_mtime_rewritten_presence(self):
        # Local machine active session: must NOT be counted as another device.
        parallel.touch(self.state_local, 'claude', 'local-session-1', now=self.now - 120, vault=self.vault)
        # Remote machine stale session (old last_at, but fresh mtime simulating sync/checkout).
        parallel.touch(self.state_remote, 'codex', 'remote-stale-1', now=self.now - 7200, vault=self.vault)
        stale_key = parallel.receipt_session('remote-stale-1')
        stale_file = self.vault / '.presence' / f'{stale_key}.json'
        os.utime(stale_file, (self.now, self.now))
        # Remote machine active session: MUST be counted.
        parallel.touch(self.state_remote, 'codex', 'remote-active-1', now=self.now - 300, vault=self.vault)

        report = triage.scan_companion(self.vault, self.state_local, now=self.now)
        self.assertEqual(report['active_presence'], 1)

    def test_future_timestamp_and_mismatched_filename_ignored(self):
        pdir = self.vault / '.presence'
        pdir.mkdir(exist_ok=True)
        # Future last_at (more than 60s ahead of now)
        sess_future = 'a' * 24
        (pdir / f'{sess_future}.json').write_text(
            json.dumps({'schema': 1, 'session': sess_future, 'harness': 'codex',
                        'last_at': self.now + 3600, 'state': 'b' * 32}),
            encoding='utf-8',
        )
        # Mismatched filename vs payload session
        sess_real = 'c' * 24
        sess_other = 'd' * 24
        (pdir / f'{sess_other}.json').write_text(
            json.dumps({'schema': 1, 'session': sess_real, 'harness': 'codex',
                        'last_at': self.now - 30, 'state': 'e' * 32}),
            encoding='utf-8',
        )
        # No timestamp field at all: must NOT fall back to fresh mtime
        (pdir / 'empty-marker.json').write_text('{}', encoding='utf-8')
        # Future legacy heartbeat
        (pdir / 'future-legacy.json').write_text(json.dumps({'heartbeat': self.now + 3600}), encoding='utf-8')

        report = triage.scan_companion(self.vault, self.state_local, now=self.now)
        self.assertEqual(report['active_presence'], 0)

    def test_legacy_heartbeat_remains_supported(self):
        pdir = self.vault / '.presence'
        pdir.mkdir(exist_ok=True)
        (pdir / 'agent-1.json').write_text(json.dumps({'heartbeat': self.now - 300}), encoding='utf-8')
        (pdir / 'agent-stale.json').write_text(json.dumps({'heartbeat': self.now - 7200}), encoding='utf-8')
        report = triage.scan_companion(self.vault, self.state_local, now=self.now)
        self.assertEqual(report['active_presence'], 1)


if __name__ == '__main__':
    unittest.main()
