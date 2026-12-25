"""Regression test: client_root() expands '~' in CLAUDE_CONFIG_DIR."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_web_inventory as web_inventory


class ClientRootTildeTest(unittest.TestCase):
    def test_expands_tilde_in_claude_config_dir(self):
        with tempfile.TemporaryDirectory(prefix="avx-inv-") as tmp:
            fake_home = Path(tmp).resolve() / "home"
            custom = fake_home / ".claude-alt"
            custom.mkdir(parents=True)
            cwd_dir = Path(tmp).resolve() / "cwd"
            cwd_dir.mkdir(parents=True)
            old_cwd = os.getcwd()
            env = {
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "CLAUDE_CONFIG_DIR": "~/.claude-alt",
            }
            try:
                os.chdir(cwd_dir)
                with patch.dict(os.environ, env, clear=False):
                    got = web_inventory.client_root()
            finally:
                os.chdir(old_cwd)
            self.assertEqual(got, custom.resolve())


if __name__ == "__main__":
    unittest.main()
