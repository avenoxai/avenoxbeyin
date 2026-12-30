"""Regression tests for ~ expansion of vault/state in beyin_v3_openbot.py."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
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

    def test_plan_openbot_bridge_resolves_tilde_and_relative_vault_for_workspace_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            home = root / "home"
            vault = home / "kasa-\u015eule"
            workspace = home / "proje-1"
            db_path = root / "openbot.sqlite3"
            for directory in (vault, workspace):
                directory.mkdir(parents=True)
            agent = {
                "id": "agent-1",
                "workspacePath": str(workspace),
                "provider": "codex",
                "access": "workspace",
                "memory": False,
                "additionalFolders": [str(vault)],
            }
            with closing(sqlite3.connect(db_path)) as conn:
                conn.execute(
                    "CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, thread_id TEXT, model TEXT NOT NULL, "
                    "updated_at TEXT, sort_order INTEGER NOT NULL, "
                    "agent_json TEXT NOT NULL CHECK(json_valid(agent_json)), last_event_sequence INTEGER NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO projection_agents VALUES (?, ?, ?, ?, 0, ?, 1)",
                    ("agent-1", "thread-1", "test-model", "2026-12-30T12:00:00Z", json.dumps(agent)),
                )
                conn.commit()
            env = {
                "HOME": str(home),
                "USERPROFILE": str(home),
                "APPDATA": str(home / "appdata"),
            }
            previous_cwd = os.getcwd()
            try:
                os.chdir(home)
                with patch.dict(os.environ, env, clear=False):
                    for raw_vault in ("~/kasa-\u015eule", "kasa-\u015eule"):
                        planned = openbot.plan_openbot_bridge(raw_vault, [str(workspace)], openbot_db=db_path)
                        ws_info = planned["workspaces"][0]
                        self.assertEqual(ws_info["db_status"], "ok", raw_vault)
                        self.assertTrue(ws_info["agents"][0]["has_vault_folder"], raw_vault)
                        self.assertFalse(
                            any("Additional folders" in w for w in planned["warnings"]),
                            (raw_vault, planned["warnings"]),
                        )
            finally:
                os.chdir(previous_cwd)


if __name__ == "__main__":
    unittest.main()
