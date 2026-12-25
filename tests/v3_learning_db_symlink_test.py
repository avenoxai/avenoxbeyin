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

import beyin_v3_learning as learning


class LearningDbSymlinkTest(unittest.TestCase):
    def _create_db(self, path: Path) -> None:
        conn = sqlite3.connect(path)
        try:
            conn.execute("CREATE TABLE records (id TEXT PRIMARY KEY, payload TEXT)")
            conn.commit()
        finally:
            conn.close()

    def test_hidden_sources_fails_closed_on_symlink_db(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-db-sym-") as raw:
            state = Path(raw)
            db_path = state / "memory.sqlite3"
            self._create_db(db_path)
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(self):
                if self == db_path:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaises(ValueError):
                    learning._hidden_sources(state, ["notes/sample.md"])

    def test_hidden_sources_fails_closed_on_dangling_symlink_db(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-db-dsym-") as raw:
            state = Path(raw)
            db_path = state / "memory.sqlite3"
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(self):
                if self == db_path:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaises(ValueError):
                    learning._hidden_sources(state, ["notes/sample.md"])

    def test_hidden_sources_real_symlink_if_supported(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-db-rsym-") as raw:
            state = Path(raw)
            target = state / "other.sqlite3"
            self._create_db(target)
            db_path = state / "memory.sqlite3"
            try:
                os.symlink(target, db_path)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(ValueError):
                learning._hidden_sources(state, ["notes/sample.md"])


if __name__ == "__main__":
    unittest.main()
