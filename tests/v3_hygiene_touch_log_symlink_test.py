import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hygiene as hygiene  # noqa: E402


class HygieneTouchLogSymlinkTest(unittest.TestCase):
    def test_touch_log_refuses_symlink_log_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            note = vault / "Notes" / "sample.md"
            note.parent.mkdir(parents=True)
            note.write_text("# sample\n", encoding="utf-8")
            state.mkdir()

            log = state / "touch-log.tsv"
            payload = {
                "hook_event_name": "PostToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": str(note)},
            }
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_obj):
                if path_obj == log:
                    return True
                return real_is_symlink(path_obj)

            with mock.patch.object(Path, "is_symlink", fake_is_symlink), \
                    mock.patch.object(Path, "open", side_effect=AssertionError("touch-log.tsv opened through symlink")):
                hygiene.touch_log(state, vault, payload)

            self.assertFalse(log.exists())

    def test_touch_log_writes_regular_log_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = root / "vault"
            state = root / "state"
            note = vault / "Notes" / "sample.md"
            note.parent.mkdir(parents=True)
            note.write_text("# sample\n", encoding="utf-8")

            payload = {
                "hook_event_name": "PostToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": str(note)},
            }
            hygiene.touch_log(state, vault, payload)
            log = state / "touch-log.tsv"
            self.assertTrue(log.is_file())
            self.assertIn("Notes/sample.md", log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
