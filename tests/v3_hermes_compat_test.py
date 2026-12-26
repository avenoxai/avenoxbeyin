"""Exercise the compatibility helper on a disposable Git checkout, including CRLF."""
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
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
        self.asset = assets / "hermes-agent-fixture.patch"
        self.asset.write_bytes(self.git("diff", "--cached", "--full-index"))
        digest = hashlib.sha256(self.asset.read_bytes()).hexdigest()
        self.dependency = self.root / "node_modules/esbuild/package.json"
        self.dependency.parent.mkdir(parents=True)
        self.dependency.touch()
        self.git("reset", "--hard", "HEAD")
        for override in (patch.object(compat, "ASSETS", assets), patch.object(compat, "RELEASES", {head: "fixture"}),
                         patch.object(compat, "DIGESTS", {"fixture": digest}),
                         patch.object(compat.shutil, "which", return_value=sys.executable),
                         patch.dict(os.environ, {"HERMES_TUI_DIR": ""})):
            self.enterContext(override)

    def git(self, *args):
        return compat.git(self.root, *args)

    def run_action(self, action):
        compat.operate(action, self.root)

    def assert_refused(self, action, reason):
        with self.assertRaisesRegex(ValueError, reason) as caught:
            self.run_action(action)
        return str(caught.exception)

    def test_apply_retry_remove_preserve_index_and_rebuild(self):
        (self.root / "unrelated").touch()
        self.git("add", "unrelated")
        self.run_action("check")
        (self.root / "fail").touch()
        self.assert_refused("apply", "Source is applied")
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
        self.assert_refused("apply", "local changes")
        self.assertEqual(new.read_text(), "my file")
        new.unlink()
        self.run_action("apply")
        self.source.write_text("my edits")
        self.assert_refused("remove", "local changes")
        self.git("add", "existing")
        self.assert_refused("remove", "staged")

    def test_an_unsupported_checkout_is_refused_before_mutation(self):
        original = self.asset.read_bytes()
        self.asset.write_bytes(original + b"unexpected content")
        self.assert_refused("apply", "checksum mismatch")
        self.asset.write_bytes(original)

        self.dependency.unlink()
        self.assert_refused("apply", "node-deps.mjs")
        self.dependency.touch()

        with patch.dict(os.environ, {"HERMES_TUI_DIR": "other"}):
            self.assert_refused("apply", "prebuilt")

        bundled = self.root / "hermes_cli/tui_dist/entry.js"
        bundled.parent.mkdir(parents=True)
        bundled.touch()
        self.assert_refused("apply", "bundled TUI")
        self.assertEqual(self.source.read_text(), "stock\n")
        # The checkout's own TUI can override the bundled product.
        with patch.dict(os.environ, {"HERMES_TUI_DIR": str(self.root / "ui-tui")}):
            self.run_action("apply")
        self.assertEqual(self.source.read_text(), "patched\n")

    def test_unsupported_head_explains_what_still_works(self):
        self.git("commit", "--allow-empty", "-m", "unpackaged build")
        for action in ("check", "apply"):
            message = self.assert_refused(action, "Unsupported Hermes commit")
            for part in ("Supported builds", "enabled in the active Hermes profile", "docs/v3/HERMES.md",
                         "CLI and TUI"):
                self.assertIn(part, message)
        self.assertEqual(self.source.read_text(), "stock\n")


class StdioTest(unittest.TestCase):
    def test_cp1252_pipe_preserves_turkish_checkout_path_in_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            checkout = Path(tmp) / "hermes-\u015eule"
            checkout.mkdir()
            env = dict(os.environ, PYTHONIOENCODING="cp1252", PYTHONUTF8="0", HOME=str(Path(tmp) / "home"),
                       USERPROFILE=str(Path(tmp) / "home"), APPDATA=str(Path(tmp) / "appdata"))
            code = ("import sys\nfrom unittest.mock import patch\n"
                    f"sys.path.insert(0, {str(SCRIPT.parent)!r})\n"
                    "import beyin_v3_hermes_compat as compat\n"
                    f"checkout = {str(checkout)!r}\n"
                    "sys.argv = ['beyin_v3_hermes_compat.py', 'apply', '--checkout', checkout]\n"
                    "error = ValueError('Set HERMES_TUI_DIR to ' + checkout)\n"
                    "with patch.object(compat, 'operate', side_effect=error):\n"
                    "    raise SystemExit(compat.main())\n")
            done = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env)
            self.assertEqual(done.returncode, 1)
            self.assertIn("hermes-\u015eule", done.stderr.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
