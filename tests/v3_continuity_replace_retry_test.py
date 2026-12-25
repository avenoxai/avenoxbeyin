"""Regression tests for Windows sharing-violation retry in continuity anchor writes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3 as runtime
import beyin_v3_continuity as continuity


def _winerror(code: int, message: str = "sharing violation") -> PermissionError:
    err = PermissionError(13, message)
    err.winerror = code
    return err


def windows_os(replace):
    """A module's own view of os. Patching os.name itself breaks Path() on Linux and macOS."""
    return SimpleNamespace(**{**vars(os), "name": "nt", "replace": replace})


class ContinuityReplaceRetryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="avx-continuity-retry-")
        self.vault = Path(self.tmp.name) / "vault"
        self.state = Path(self.tmp.name) / "state"
        self.vault.mkdir()
        self.state.mkdir()
        self.store = runtime.MemoryStore(self.state, self.vault)
        (self.vault / "notes").mkdir()
        text = "# Alpha Plan\n\nRelease checklist for widget service.\n"
        (self.vault / "notes" / "alpha.md").write_text(text, encoding="utf-8")
        self.record = self.store.ingest({
            "id": "alpha-1",
            "kind": "note",
            "visibility": "internal",
            "project": "alpha",
            "title": "Alpha Plan",
            "text": text,
            "source": "notes/alpha.md",
            "updated_at": "2026-12-01T00:00:00Z",
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_remember_retries_transient_windows_sharing_violation(self):
        delivered = runtime.pack_context([self.record], 3, 4000)
        path = continuity._path(self.store, "claude", "sess-1", create=True)
        path.write_text(json.dumps({"version": 2, "at": 1, "project": "alpha", "refs": []}), encoding="utf-8")

        real_replace = os.replace
        calls = []

        def flaky_replace(src, dst):
            calls.append((src, dst))
            if len(calls) == 1:
                raise _winerror(32)
            return real_replace(src, dst)

        with (
            mock.patch("beyin_v3_files.os", windows_os(flaky_replace)),
            mock.patch("beyin_v3_files.time.sleep"),
        ):
            continuity.remember(
                self.store,
                "claude",
                "sess-1",
                "alpha widget checklist",
                delivered,
                now=1000.0,
            )

        self.assertEqual(len(calls), 2)
        self.assertTrue(path.is_file(), "existing anchor must not be unlinked on transient lock")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(saved["at"], 1000.0)
        self.assertEqual(saved["project"], "alpha")
        self.assertEqual(saved["refs"][0]["id"], "alpha-1")


if __name__ == "__main__":
    unittest.main()
