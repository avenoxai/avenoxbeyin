"""Tests that beyin_v3_index.save() retries transient Windows sharing violations via _safe_replace."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_index  # noqa: E402
import beyin_v3_sync  # noqa: E402


class IndexReplaceRetryTest(unittest.TestCase):
    def test_save_retries_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            vault.mkdir()
            state.mkdir()

            real_replace = os.replace
            calls = []

            def flaky_replace(src, dst):
                calls.append((src, dst))
                if len(calls) < 3:
                    err = PermissionError(13, "sharing violation")
                    err.winerror = 32
                    raise err
                return real_replace(src, dst)

            # Only this module's view of os: patching os.name itself breaks Path() on Linux and macOS.
            windows_os = SimpleNamespace(**{**vars(os), "name": "nt", "replace": flaky_replace})
            with mock.patch.object(beyin_v3_sync, "os", windows_os), \
                    mock.patch.object(beyin_v3_sync.time, "sleep"):
                result = beyin_v3_index.save(state, vault, add=("vendor",))

            self.assertEqual(result, ["vendor"])
            self.assertEqual(len(calls), 3)
            data = json.loads((state / beyin_v3_index.CONFIG_NAME).read_text(encoding="utf-8"))
            self.assertEqual(data["excluded_dirs"], ["vendor"])


if __name__ == "__main__":
    unittest.main()
