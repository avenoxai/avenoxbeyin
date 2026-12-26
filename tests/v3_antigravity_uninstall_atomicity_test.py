"""Atomicity tests for Antigravity global bridge uninstall rollback."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge


class AntigravityUninstallAtomicityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="beyin-ag-uninst-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.home = base / "home"
        self.vault = base / "vault"
        self.state = base / "state"
        self.project = base / "project"
        for folder in (self.home, self.vault, self.state, self.project):
            folder.mkdir(parents=True, exist_ok=True)
        (self.vault / ".beyin-runtime.json").write_text(
            json.dumps({"state": str(self.state)}), encoding="utf-8"
        )

    def _install(self):
        return bridge.install_bridge(
            self.vault, self.state, "antigravity", [self.project], home=self.home
        )

    def test_failed_gemini_cleanup_restores_unlinked_hooks_json(self):
        self._install()
        hooks_path = bridge.global_hook_path("antigravity", home=self.home)
        gemini_path = bridge.global_gemini_md_path(home=self.home)
        before_hooks = hooks_path.read_bytes()
        before_gemini = gemini_path.read_bytes()

        with mock.patch.object(bridge, "remove_gemini_md", side_effect=OSError("locked")):
            with self.assertRaisesRegex(OSError, "locked"):
                bridge.uninstall_bridge(
                    "antigravity", home=self.home, state=self.state, vault=self.vault
                )

        self.assertTrue(hooks_path.is_file(), "hooks.json must be restored after GEMINI.md failure")
        self.assertEqual(hooks_path.read_bytes(), before_hooks)
        self.assertEqual(gemini_path.read_bytes(), before_gemini)

    def test_failed_gemini_cleanup_restores_rewritten_hooks_json_with_other_entries(self):
        hooks_path = bridge.global_hook_path("antigravity", home=self.home)
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(
            json.dumps({"other-hook": {"Stop": [{"command": "echo hi"}]}}, indent=2) + "\n",
            encoding="utf-8",
        )
        self._install()
        gemini_path = bridge.global_gemini_md_path(home=self.home)
        before_hooks = hooks_path.read_bytes()
        before_gemini = gemini_path.read_bytes()

        with mock.patch.object(bridge, "remove_gemini_md", side_effect=OSError("denied")):
            with self.assertRaisesRegex(OSError, "denied"):
                bridge.uninstall_bridge(
                    "antigravity", home=self.home, state=self.state, vault=self.vault
                )

        self.assertEqual(hooks_path.read_bytes(), before_hooks)
        self.assertIn("beyin-v3-bridge", json.loads(hooks_path.read_text(encoding="utf-8")))
        self.assertIn("other-hook", json.loads(hooks_path.read_text(encoding="utf-8")))
        self.assertEqual(gemini_path.read_bytes(), before_gemini)

    def test_failed_gemini_cleanup_preserves_concurrent_hooks_json_edit(self):
        hooks_path = bridge.global_hook_path("antigravity", home=self.home)
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(
            json.dumps({"user-hook": {"Stop": [{"command": "echo keep"}]}}, indent=2) + "\n",
            encoding="utf-8",
        )
        self._install()
        concurrent_bytes = (
            json.dumps({"user-hook": {"Stop": [{"command": "echo updated"}]}}, indent=2) + "\n"
        ).encode("utf-8")

        def mutate_then_fail(home=None):
            hooks_path.write_bytes(concurrent_bytes)
            raise OSError("gemini failed")

        with mock.patch.object(bridge, "remove_gemini_md", side_effect=mutate_then_fail):
            with self.assertRaisesRegex(OSError, "gemini failed"):
                bridge.uninstall_bridge(
                    "antigravity", home=self.home, state=self.state, vault=self.vault
                )

        self.assertEqual(hooks_path.read_bytes(), concurrent_bytes)

    def test_successful_uninstall_removes_hooks_and_gemini_block(self):
        self._install()
        hooks_path = bridge.global_hook_path("antigravity", home=self.home)
        gemini_path = bridge.global_gemini_md_path(home=self.home)

        result = bridge.uninstall_bridge(
            "antigravity", home=self.home, state=self.state, vault=self.vault
        )

        self.assertEqual(result["status"], "uninstalled")
        self.assertGreaterEqual(result["removed_count"], 2)
        self.assertFalse(hooks_path.exists())
        self.assertFalse(gemini_path.exists())


if __name__ == "__main__":
    unittest.main()
