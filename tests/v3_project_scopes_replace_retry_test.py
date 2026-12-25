"""Regression tests for Windows sharing-violation retry in beyin_v3_projects._save_project_scopes()."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"))
import beyin_v3_projects


def windows_os(replace):
    """beyin_v3_files's own view of os. Patching os.name itself breaks Path() on Linux and macOS."""
    return patch("beyin_v3_files.os", SimpleNamespace(**{**vars(os), "name": "nt", "replace": replace}))


class ProjectScopesReplaceRetryTests(unittest.TestCase):
    def test_save_project_scopes_retries_transient_windows_sharing_violation(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            original_replace = os.replace
            calls = []

            def flaky_replace(src, dst):
                calls.append((src, dst))
                if len(calls) == 1:
                    err = PermissionError(13, "sharing violation")
                    err.winerror = 32
                    raise err
                return original_replace(src, dst)

            payload = {"folders": {"alpha": "alpha"}, "shared_unscoped": False}
            with windows_os(flaky_replace), patch("beyin_v3_files.time.sleep"):
                beyin_v3_projects._save_project_scopes(vault, payload)

            self.assertEqual(len(calls), 2)
            saved = json.loads((vault / beyin_v3_projects.PROJECT_SCOPES_FILE).read_text(encoding="utf-8"))
            self.assertEqual(saved, payload)

    def test_save_project_scopes_does_not_retry_non_sharing_permission_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            calls = []

            def denied_replace(src, dst):
                calls.append((src, dst))
                raise PermissionError(13, "permission denied")

            with windows_os(denied_replace):
                with self.assertRaises(PermissionError):
                    beyin_v3_projects._save_project_scopes(vault, {"folders": {}, "shared_unscoped": False})

            self.assertEqual(len(calls), 1)
            self.assertFalse((vault / beyin_v3_projects.PROJECT_SCOPES_FILE).exists())


if __name__ == "__main__":
    unittest.main()
