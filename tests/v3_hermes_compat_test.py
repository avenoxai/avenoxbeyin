"""Exercise the compatibility helper on a disposable Git checkout, including CRLF."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_hermes_test import load, SCRIPTS

SCRIPT = SCRIPTS / 'beyin_v3_hermes_compat.py'
compat = load(SCRIPT, 'hermes_compat')


class CompatTest(unittest.TestCase):
    def setUp(self):
        assets = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = assets / "Hermes checkout"
        self.root.mkdir()
        self.git("init")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "true")
        self.source = self.root / "existing"
        self.source.write_bytes(b"stock\r\n")
        build = self.root / "scripts/build/tui.mjs"
        build.parent.mkdir(parents=True)
        # The fixture uses Python as its local runtime to exercise the real subprocess path.
        build.write_text("from pathlib import Path\n"
                         "if Path('fail').exists(): raise SystemExit(1)\n"
                         "out = Path('ui-tui/dist/entry.js')\n"
                         "out.parent.mkdir(parents=True, exist_ok=True)\n"
                         "out.write_bytes(Path('existing').read_bytes())\n")
        self.git("add", ".")
        self.git("commit", "-m", "baseline")
        head = self.git("rev-parse", "HEAD").decode().strip()
        self.source.write_bytes(b"patched\r\n")
        (self.root / "new").write_bytes(b"addition\r\n")
        self.git("add", ".")
        data = self.git("diff", "--cached", "--full-index")
        (assets / "hermes-agent-fixture.patch").write_bytes(data)
        self.dependency = self.root / "node_modules/esbuild/package.json"
        self.dependency.parent.mkdir(parents=True)
        self.dependency.touch()
        self.git("reset", "--hard", "HEAD")
        self.enterContext(patch.multiple(compat, ASSETS=assets, RELEASES={head: "fixture"},
                                         DIGESTS={"fixture": hashlib.sha256(data).hexdigest()}))
        self.enterContext(patch.object(compat.shutil, "which", return_value=sys.executable))
        self.enterContext(patch.dict(os.environ, {"HERMES_TUI_DIR": ""}))

    def git(self, *args):
        return compat.git(self.root, *args)

    def test_apply_retry_remove_preserve_index_and_rebuild(self):
        (self.root / "unrelated").touch()
        self.git("add", "unrelated")
        compat.operate("check", self.root)
        (self.root / "fail").touch()
        with self.assertRaisesRegex(ValueError, "Source is applied"):
            compat.operate("apply", self.root)
        (self.root / "fail").unlink()
        compat.operate("apply", self.root)
        bundle = self.root / "ui-tui/dist/entry.js"
        self.assertEqual(bundle.read_text(), "patched\n")
        compat.operate("remove", self.root)
        self.assertEqual(bundle.read_text(), "stock\n")
        self.assertFalse((self.root / "new").exists())
        self.assertEqual(self.git("diff", "--cached", "--name-only").strip(), b"unrelated")

    def test_preserves_local_changes_and_new_file_collisions(self):
        new = self.root / "new"
        new.write_text("my file")
        with self.assertRaisesRegex(ValueError, "local changes"):
            compat.operate("apply", self.root)
        self.assertEqual(new.read_text(), "my file")
        new.unlink()
        bundled = self.root / "hermes_cli/tui_dist/entry.js"
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        with self.assertRaisesRegex(ValueError, "bundled TUI"):
            compat.operate("apply", self.root)
        with patch.dict(os.environ, {"HERMES_TUI_DIR": str(self.root / "ui-tui")}):
            compat.operate("apply", self.root)
        self.source.write_text("my edits")
        with self.assertRaisesRegex(ValueError, "local changes"):
            compat.operate("remove", self.root)
        self.git("add", "existing")
        with self.assertRaisesRegex(ValueError, "staged"):
            compat.operate("remove", self.root)
        self.assertEqual(self.source.read_text(), 'my edits')

    def test_preflight_preserves_stock_checkout(self):
        with patch.dict(os.environ, {"HERMES_TUI_DIR": "other"}), self.assertRaisesRegex(ValueError, "prebuilt"):
            compat.operate("apply", self.root)
        self.dependency.unlink()
        with self.assertRaisesRegex(ValueError, "node-deps.mjs"):
            compat.operate("apply", self.root)
        self.dependency.touch()
        with patch.dict(compat.RELEASES, {"0" * 40: "fixture"}, clear=True):
            for action in ("apply", "check"):
                with self.assertRaisesRegex(ValueError, "Unsupported Hermes commit") as error:
                    compat.operate(action, self.root)
                for hint in ("Supported builds: fixture", "enabled in the active Hermes profile",
                             "CLI and TUI get no", "docs/v3/HERMES.md"):
                    self.assertIn(hint, str(error.exception))
        asset = compat.ASSETS / "hermes-agent-fixture.patch"
        asset.write_bytes(asset.read_bytes() + b"unexpected content")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            compat.operate("apply", self.root)
        self.assertEqual(self.source.read_text(), "stock\n")


if __name__ == "__main__":
    unittest.main()
