"""Real NTFS junction escape regression tests for beyin_v3_parallel."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_parallel as parallel


def _make_junction(link: Path, target: Path) -> None:
    proc = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mklink /J failed ({proc.returncode}): {proc.stderr or proc.stdout}")


def _remove_junction(link: Path) -> None:
    if os.path.lexists(link):
        os.rmdir(link)


@unittest.skipUnless(os.name == "nt", "NTFS junctions require Windows")
class ParallelJunctionEscapeTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="beyin-parallel-junc-"))
        self.vault = self.base / "vault"
        self.state = self.base / "state"
        self.outside = self.base / "outside"
        self.vault.mkdir()
        self.state.mkdir()
        self.outside.mkdir()
        self._junctions = []

    def tearDown(self):
        for link in reversed(self._junctions):
            _remove_junction(link)
        shutil.rmtree(self.base, ignore_errors=True)

    def _junction(self, link: Path, target: Path) -> Path:
        link.parent.mkdir(parents=True, exist_ok=True)
        _make_junction(link, target)
        self._junctions.append(link)
        return link

    def test_touch_does_not_write_or_unlink_outside_via_markers_junction(self):
        ext_markers = self.outside / "markers"
        ext_markers.mkdir()
        old_time = time.time() - 3 * 86400
        victim = ext_markers / "victim.json"
        victim.write_text('{"keep": true}\n', encoding="utf-8")
        os.utime(victim, (old_time, old_time))

        self._junction(self.state / parallel.MARKERS, ext_markers)
        out = parallel.touch(self.state, "claude", "sess-alpha-0001")
        self.assertEqual(out, "")
        self.assertTrue(victim.exists(), "touch() unlinked a file outside state via NTFS junction")
        self.assertEqual(sorted(p.name for p in ext_markers.iterdir()), ["victim.json"])

    def test_touch_does_not_write_or_unlink_outside_via_presence_junction(self):
        ext_presence = self.outside / "presence"
        ext_presence.mkdir()
        now = time.time()
        peer_session = parallel.receipt_session("peer-session-0001")
        victim = ext_presence / f"{peer_session}.json"
        victim.write_text(
            json.dumps({
                "schema": 1,
                "session": peer_session,
                "harness": "claude",
                "last_at": now - 3 * 86400,
                "state": "a" * 32,
            }),
            encoding="utf-8",
        )
        os.utime(victim, (now - 3 * 86400, now - 3 * 86400))

        self._junction(self.vault / parallel.PRESENCE_DIR, ext_presence)
        out = parallel.touch(self.state, "claude", "sess-beta-0002", now=now, vault=self.vault)
        self.assertEqual(out, "")
        self.assertTrue(victim.exists(), "touch() unlinked a presence file outside vault via NTFS junction")
        self.assertEqual(sorted(p.name for p in ext_presence.iterdir()), [victim.name])

    def test_end_does_not_unlink_outside_via_presence_junction(self):
        ext_presence = self.outside / "presence_end"
        ext_presence.mkdir()
        session_id = "sess-gamma-0003"
        key = parallel.receipt_session(session_id)
        target = ext_presence / f"{key}.json"
        target.write_text('{"keep": true}\n', encoding="utf-8")

        self._junction(self.vault / parallel.PRESENCE_DIR, ext_presence)
        parallel.end(self.state, "claude", session_id, vault=self.vault)
        self.assertTrue(target.exists(), "end() unlinked a file outside vault via NTFS junction")

    def test_sessions_and_doctor_ignore_junction_folders(self):
        now = time.time()
        ext_markers = self.outside / "markers_ro"
        ext_markers.mkdir()
        ext_session = parallel.receipt_session("ext-ro-session")
        (ext_markers / f"{ext_session}.json").write_text(
            json.dumps({
                "schema": 1,
                "harness": "claude",
                "session": ext_session,
                "first_at": now - 10,
                "last_at": now - 10,
                "announced": [],
            }),
            encoding="utf-8",
        )
        self._junction(self.state / parallel.MARKERS, ext_markers)

        ext_presence = self.outside / "presence_ro"
        ext_presence.mkdir()
        peer_session = parallel.receipt_session("ext-peer-session")
        (ext_presence / f"{peer_session}.json").write_text(
            json.dumps({
                "schema": 1,
                "session": peer_session,
                "harness": "claude",
                "last_at": now - 10,
                "state": "b" * 32,
            }),
            encoding="utf-8",
        )
        self._junction(self.vault / parallel.PRESENCE_DIR, ext_presence)

        self.assertEqual(parallel.active_session_keys(self.state, vault=self.vault, now=now), set())
        report = parallel.doctor(self.state, vault=self.vault, now=now)
        self.assertEqual(report["markers"], 0)
        self.assertEqual(report["active"], 0)


if __name__ == "__main__":
    unittest.main()
