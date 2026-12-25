"""Regression tests for ~ expansion of vault/state in beyin_v3_openbot.py."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_openbot as openbot


class OpenBotVaultTildeTest(unittest.TestCase):
    def test_plan_install_and_uninstall_expand_tilde_vault_and_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "home"  # macOS: the temporary folder is behind a link
            vault = home / "kasa-\u015eule"
            state = home / "state"
            workspace = home / "proje-1"
            for directory in (vault, state, workspace):
                directory.mkdir(parents=True)
            env = {
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "appdata"),
            }
            with patch.dict(os.environ, env, clear=False):
                planned = openbot.plan_openbot_bridge("~/kasa-\u015eule", ["~/proje-1"])
                self.assertEqual(planned["project_roots"], [str(workspace.resolve())])

                installed = openbot.install_openbot_bridge(
                    "~/kasa-\u015eule", "~/state", ["~/proje-1"]
                )
                self.assertEqual(installed["status"], "installed")
                self.assertTrue((workspace / "AGENTS.md").is_file())

                removed = openbot.uninstall_openbot_bridge(
                    ["~/proje-1"], vault="~/kasa-\u015eule"
                )
                self.assertEqual(removed["status"], "uninstalled")
                self.assertGreater(removed["removed_count"], 0)

    def test_uninstall_without_a_vault_says_what_is_missing(self):
        with self.assertRaisesRegex(ValueError, "requires a vault"):
            openbot.uninstall_openbot_bridge(["proje-1"], vault=None)


if __name__ == "__main__":
    unittest.main()
