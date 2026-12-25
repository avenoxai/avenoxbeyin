import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "template" / ".claude" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_learning as learning


class LearningLedgerSymlinkTest(unittest.TestCase):
    def _sample_record(self, rec_id="r1", session="sess1"):
        return {
            "id": rec_id,
            "session": session,
            "candidate": "synthetic learning item",
            "source": "",
            "scope": "global",
            "status": "candidate",
            "created_at": "2026-01-01T00:00:00+00:00",
        }

    def test_atomic_append_rejects_symlink_ledger(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-append-") as raw:
            state = Path(raw)
            ledger = state / learning.LEARNING_STATE_FILE
            target = state / "outside.txt"
            target.write_text("original\n", encoding="utf-8")
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(self):
                if self == ledger:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_is_symlink):
                with self.assertRaises(OSError):
                    learning._atomic_append(ledger, self._sample_record())

            self.assertFalse(ledger.exists())
            self.assertEqual(target.read_text(encoding="utf-8"), "original\n")

    def test_iter_candidates_refuses_symlink_ledger(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-iter-") as raw:
            state = Path(raw)
            ledger = state / learning.LEARNING_STATE_FILE
            ledger.write_text(json.dumps(self._sample_record()) + "\n", encoding="utf-8")
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(self):
                if self == ledger:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_is_symlink):
                self.assertEqual(
                    list(learning._iter_candidates(state, None, "candidate", None, None,
                                                   strict=False, include_cli_fallback=False)),
                    [],
                )
                with self.assertRaises(OSError):
                    list(learning._iter_candidates(state, None, "candidate", None, None,
                                                   strict=True, include_cli_fallback=False))

    def test_resolve_candidates_refuses_symlink_ledger_and_temp(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-res-") as raw:
            state = Path(raw)
            ledger = state / learning.LEARNING_STATE_FILE
            temp = state / (learning.LEARNING_STATE_FILE + ".tmp")
            ledger.write_text(json.dumps(self._sample_record()) + "\n", encoding="utf-8")
            real_is_symlink = Path.is_symlink

            def fake_ledger_symlink(self):
                if self == ledger:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_ledger_symlink):
                self.assertEqual(learning.resolve_candidates(state, session="sess1", strict=False), 0)
                with self.assertRaises(OSError):
                    learning.resolve_candidates(state, session="sess1", strict=True)

            temp.write_text("do-not-overwrite\n", encoding="utf-8")

            def fake_temp_symlink(self):
                if self == temp:
                    return True
                return real_is_symlink(self)

            with patch.object(Path, "is_symlink", fake_temp_symlink):
                with self.assertRaises(OSError):
                    learning.resolve_candidates(state, session="sess1", strict=True)
            self.assertEqual(temp.read_text(encoding="utf-8"), "do-not-overwrite\n")

    def test_real_symlink_if_supported(self):
        with tempfile.TemporaryDirectory(prefix="avx-learn-rsym-") as raw:
            state = Path(raw)
            ledger = state / learning.LEARNING_STATE_FILE
            target = state / "outside.txt"
            target.write_text(json.dumps(self._sample_record()) + "\n", encoding="utf-8")
            try:
                os.symlink(target, ledger)
            except OSError as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(OSError):
                learning._atomic_append(ledger, self._sample_record("r2"))
            with self.assertRaises(OSError):
                learning.resolve_candidates(state, session="sess1", strict=True)
            self.assertEqual(target.read_text(encoding="utf-8").count("\n"), 1)


if __name__ == "__main__":
    unittest.main()
