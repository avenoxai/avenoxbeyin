import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_user_launcher as launcher


class LauncherLockSymlinkTest(unittest.TestCase):
    def test_settings_lock_rejects_symlink_lock_file(self):
        with tempfile.TemporaryDirectory(prefix="avx-launcher-sym-") as raw:
            directory = Path(raw)
            lock_path = directory / "beyin-launcher.lock"
            target = directory / "outside.txt"
            target.write_text("keep", encoding="utf-8")

            real_is_symlink = Path.is_symlink
            real_open = Path.open
            opened = []

            def fake_is_symlink(self):
                if self == lock_path:
                    return True
                return real_is_symlink(self)

            def spy_open(self, *args, **kwargs):
                if self == lock_path:
                    opened.append(str(self))
                return real_open(self, *args, **kwargs)

            with (
                patch.object(Path, "is_symlink", fake_is_symlink),
                patch.object(Path, "open", spy_open),
            ):
                with self.assertRaises(ValueError):
                    with launcher.settings_lock(directory):
                        pass

            self.assertEqual(opened, [])
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_settings_lock_rejects_real_and_dangling_symlink(self):
        with tempfile.TemporaryDirectory(prefix="avx-launcher-rsym-") as raw:
            directory = Path(raw)
            lock_path = directory / "beyin-launcher.lock"
            target = directory / "outside.txt"
            target.write_text("keep", encoding="utf-8")
            try:
                os.symlink(target, lock_path)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(ValueError):
                with launcher.settings_lock(directory):
                    pass
            self.assertEqual(target.read_text(encoding="utf-8"), "keep")

            lock_path.unlink()
            missing = directory / "missing.txt"
            os.symlink(missing, lock_path)
            with self.assertRaises(ValueError):
                with launcher.settings_lock(directory):
                    pass
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
