import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_bridge as bridge  # noqa: E402


class BridgeAntigravityOwnerSymlinkTest(unittest.TestCase):
    def test_antigravity_owner_refuses_broken_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            state = root / "state"
            target = bridge.global_hook_path("antigravity", home=home)
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == target:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink):
                owner = bridge._antigravity_owner(state, home=home)

            self.assertEqual(owner, "unidentified")

    def test_antigravity_owner_refuses_live_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            state = root / "state"
            target = bridge.global_hook_path("antigravity", home=home)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('{"beyin-v3-bridge": {}}', encoding="utf-8")
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == target:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink), \
                    mock.patch.object(Path, "read_text", side_effect=AssertionError("read_text called on symlink")):
                owner = bridge._antigravity_owner(state, home=home)

            self.assertEqual(owner, "unidentified")

    def test_antigravity_owner_reports_absent_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            owner = bridge._antigravity_owner(root / "state", home=root / "home")
            self.assertEqual(owner, "absent")


if __name__ == "__main__":
    unittest.main()
