"""Exercise the compatibility helper on a disposable Git checkout, including CRLF."""
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "template/.claude/scripts/beyin_v3_hermes_compat.py"
spec = importlib.util.spec_from_file_location("hermes_compat", SCRIPT)
compat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compat)


class PackagedAssetsTest(unittest.TestCase):
    def test_all_supported_releases_have_matching_full_index_patches(self):
        for release in compat.RELEASES.values():
            with self.subTest(release=release):
                data = (compat.ASSETS / f"hermes-agent-{release}.patch").read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), compat.DIGESTS[release])
                sections = sum(line.startswith(b"diff --git ") for line in data.splitlines())
                self.assertEqual(len(compat.patch_files(data)), sections)


class CompatTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        assets = Path(self.temp.name)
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
        (assets / "hermes-agent-fixture.patch").write_bytes(self.git("diff", "--cached", "--full-index"))
        digest = hashlib.sha256((assets / "hermes-agent-fixture.patch").read_bytes()).hexdigest()
        manifest = self.root / "node_modules/esbuild/package.json"
        manifest.parent.mkdir(parents=True)
        manifest.touch()
        self.git("reset", "--hard", "HEAD")
        for override in [patch.object(compat, "ASSETS", assets), patch.object(compat, "RELEASES", {head: "fixture"}),
                         patch.object(compat, "DIGESTS", {"fixture": digest}),
                         patch.object(compat.shutil, "which", return_value=sys.executable),
                         patch.dict(os.environ, {"HERMES_TUI_DIR": ""})]:
            override.start()
            self.addCleanup(override.stop)

    def git(self, *args):
        return compat.git(self.root, *args)

    def run_action(self, action):
        compat.operate(action, self.root)

    def test_apply_retry_remove_preserve_index_and_rebuild(self):
        (self.root / "unrelated").touch()
        self.git("add", "unrelated")
        self.run_action("check")
        (self.root / "fail").touch()
        with self.assertRaisesRegex(ValueError, "Source is applied"):
            self.run_action("apply")
        (self.root / "fail").unlink()
        self.run_action("apply")
        bundle = self.root / "ui-tui/dist/entry.js"
        self.assertEqual(bundle.read_text(), "patched\n")
        self.run_action("remove")
        self.assertEqual(bundle.read_text(), "stock\n")
        self.assertFalse((self.root / "new").exists())
        self.assertEqual(self.git("diff", "--cached", "--name-only").strip(), b"unrelated")

    def test_preserves_local_changes_and_new_file_collisions(self):
        new = self.root / "new"
        new.write_text("my file")
        with self.assertRaisesRegex(ValueError, "local changes"):
            self.run_action("apply")
        self.assertEqual(new.read_text(), "my file")
        new.unlink()
        self.run_action("apply")
        self.source.write_text("my edits")
        with self.assertRaisesRegex(ValueError, "local changes"):
            self.run_action("remove")
        self.git("add", "existing")
        with self.assertRaisesRegex(ValueError, "staged"):
            self.run_action("remove")

    def test_checksum_failure_preserves_source(self):
        asset = compat.ASSETS / "hermes-agent-fixture.patch"
        asset.write_bytes(asset.read_bytes() + b"unexpected content")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.run_action("apply")
        self.assertEqual(self.source.read_text(), "stock\n")

    def test_missing_dependency_is_detected_before_mutation(self):
        (self.root / "node_modules/esbuild/package.json").unlink()
        with self.assertRaisesRegex(ValueError, "node-deps.mjs"):
            self.run_action("apply")
        self.assertEqual(self.source.read_text(), "stock\n")

    def test_checkout_tui_can_override_bundled_product(self):
        bundled = self.root / "hermes_cli/tui_dist/entry.js"
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        with self.assertRaisesRegex(ValueError, "bundled TUI"):
            self.run_action("apply")
        with patch.dict(os.environ, {"HERMES_TUI_DIR": str(self.root / "ui-tui")}):
            self.run_action("apply")

    def test_rejects_unknown_head_and_prebuilt_override(self):
        with patch.dict(os.environ, {"HERMES_TUI_DIR": "other"}):
            with self.assertRaisesRegex(ValueError, "prebuilt"):
                self.run_action("apply")
        self.git("commit", "--allow-empty", "-m", "different commit")
        with self.assertRaisesRegex(ValueError, "Unsupported Hermes commit"):
            self.run_action("apply")
        self.assertEqual(self.source.read_text(), "stock\n")


    def test_unsupported_head_explains_what_still_works(self):
        self.git("commit", "--allow-empty", "-m", "unpackaged build")
        with self.assertRaises(ValueError) as caught:
            self.run_action("check")
        message = str(caught.exception)
        self.assertIn("Supported builds", message)
        self.assertIn("enabled in the active Hermes profile", message)
        self.assertIn("docs/v3/HERMES.md", message)
        self.assertIn("CLI and TUI", message)
        self.assertEqual(self.source.read_text(), "stock\n")


if __name__ == "__main__":
    unittest.main()
