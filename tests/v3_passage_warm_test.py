"""warm(): the explicit passage cache build behind beyin.py sync --passages."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402

QUERY = "quartz observatory calibration"
RECORDS = 6


class PassageWarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-passage-warm-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / "vault", root / "state"
        (self.vault / "knowledge").mkdir(parents=True)
        self.store = runtime.MemoryStore(self.state, self.vault)
        for number in range(RECORDS):
            source = f"knowledge/note-{number}.md"
            text = f"Quartz observatory calibration number {number} uses a zircon reference {number}."
            (self.vault / source).write_text(text, encoding="utf-8")
            self.store.ingest({"id": f"n{number}", "source": source, "text": text, "facts": {}, "kind": "note",
                               "status": "active", "visibility": "internal",
                               "updated_at": "2026-09-20T10:00:00Z"})
        (self.vault / "daily").mkdir()
        (self.vault / "daily/2026-09-20.md").write_text("Quartz daily line.", encoding="utf-8")
        self.store.ingest({"id": "d1", "source": "daily/2026-09-20.md", "text": "Quartz daily line.", "facts": {},
                           "kind": "note", "status": "active", "visibility": "internal",
                           "updated_at": "2026-09-20T10:00:00Z"})
        self.cache = self.state / passage.CACHE_NAME

    def read_only_store(self):
        return runtime.MemoryStore(self.state, self.vault, read_only=True)

    def test_steps_checkpoint_until_the_turn_pool_is_complete(self):
        written = []
        original = passage._write_cache

        def write(path, blob):
            written.append(len(blob["records"]))
            original(path, blob)

        # One record per step: every step must keep its progress for the next one.
        with patch.object(passage, "WARM_STEP_SECONDS", -1.0), patch.object(passage, "_write_cache", write):
            result = passage.warm(self.store)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["records"], RECORDS)  # daily/ stays out, as on the turn path
        self.assertEqual(written, list(range(1, RECORDS + 1)))
        # The turn reuses the cache as it is: no record is tokenised again, nothing is rewritten.
        with patch.object(passage, "_passages", side_effect=AssertionError("rebuilt")), \
                patch.object(passage, "_write_cache", side_effect=AssertionError("rewritten")):
            context = passage.context_for(self.read_only_store(), "claude", QUERY)
        self.assertTrue(context["records"])

    def test_unwritable_cache_ends_the_run(self):
        steps = []
        build = passage.build

        def counted(*args, **kwargs):
            steps.append(1)
            return build(*args, **kwargs)

        with patch.object(passage, "WARM_STEP_SECONDS", -1.0), patch.object(passage, "build", counted), \
                patch.object(passage.tempfile, "NamedTemporaryFile", side_effect=PermissionError("read-only state")):
            result = passage.warm(self.store)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(len(steps), 2)
        self.assertFalse(self.cache.exists())

    def test_pending_build_counts_the_records_it_found_saved(self):
        notes = self.read_only_store()._eligible()[0]
        # Outside a hook deadline a stopped build saves its passages but no frequencies.
        with self.assertRaises(passage.IndexPending) as pending:
            passage.build(self.state, notes, deadline=0)
        self.assertEqual(pending.exception.cached, 0)
        saved = passage._read_cache(self.cache)
        self.assertEqual(len(saved["records"]), 1)
        self.assertNotIn("pool", saved)
        with self.assertRaises(passage.IndexPending) as pending:
            passage.build(self.state, notes, deadline=0)
        self.assertEqual(pending.exception.cached, 1)


if __name__ == "__main__":
    unittest.main()
