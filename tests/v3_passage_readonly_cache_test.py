"""A read-only store (hook turn while a sync is pending or deferred) still persists passage-index progress."""
import hashlib
from pathlib import Path
import sys
import time
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "template/.claude/scripts"))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402

QUERY = "quartz observatory calibration"
RECORDS = 6


class ReadOnlyPassageCacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="v3-ro-cache-")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault, self.state = root / "vault", root / "state"
        self.vault.mkdir()
        writer = runtime.MemoryStore(self.state, self.vault)
        for number in range(RECORDS):
            source = f"knowledge/note-{number}.md"
            text = f"Quartz observatory calibration number {number} uses a zircon reference {number}."
            (self.vault / "knowledge").mkdir(exist_ok=True)
            (self.vault / source).write_text(text, encoding="utf-8")
            writer.ingest({"id": f"n{number}", "source": source, "text": text, "facts": {}, "kind": "note",
                           "status": "active", "visibility": "internal", "updated_at": "2026-09-20T10:00:00Z"})
        self.cache = self.state / passage.CACHE_NAME
        self.assertFalse(self.cache.exists())

    def read_only_store(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(store.close)
        return store

    def test_existing_utf8_cache_below_64_mib_is_reused_without_rewriting(self):
        store = self.read_only_store()
        with patch.object(passage, 'CACHE_MAX_BYTES', 64 * 1024 * 1024):
            expected = passage.context_for(store, 'claude', QUERY)
        self.assertTrue(expected['records'])
        original = self.cache.read_bytes()
        with patch.object(passage, '_passages', side_effect=AssertionError('rebuilt')), \
                patch.object(passage, '_write_cache', side_effect=AssertionError('rewritten')):
            actual = passage.context_for(self.read_only_store(), 'claude', QUERY)
        self.assertEqual(actual, expected)
        self.assertEqual(self.cache.read_bytes(), original)

    def test_note_fallback_does_not_keep_the_pending_build_alive(self):
        store = self.read_only_store()
        retrieve = store._retrieve
        active = []

        def fallback(*args, **kwargs):
            active.append(isinstance(sys.exception(), passage.IndexPending))
            return retrieve(*args, **kwargs)

        with patch.object(passage, 'BUILD_SECONDS', -1), patch.object(store, '_retrieve', fallback):
            result = passage.context_for(store, 'claude', QUERY, fallback_pending=True)
        self.assertTrue(result['records'])
        self.assertEqual(active, [False], 'the traceback retains the whole cache during note ranking')

    def test_progress_survives_between_read_only_turns(self):
        database = hashlib.sha256((self.state / "memory.sqlite3").read_bytes()).hexdigest()
        with patch.object(passage, "BUILD_SECONDS", -1.0):  # one record of progress per turn
            with self.assertRaises(passage.IndexPending):
                passage.context_for(self.read_only_store(), "claude", QUERY, strict=True)
            self.assertTrue(self.cache.is_file(), "progress must be persisted by a read-only turn")
            for _ in range(RECORDS):
                try:
                    context = passage.context_for(self.read_only_store(), "claude", QUERY, strict=True)
                    break
                except passage.IndexPending:
                    continue
            else:
                self.fail("the index never completed across read-only turns")
        self.assertTrue(context["records"])
        self.assertEqual(hashlib.sha256((self.state / "memory.sqlite3").read_bytes()).hexdigest(), database)

    def test_hook_steps_carry_frequencies_only_for_the_exact_cached_pool(self):
        store = self.read_only_store()
        notes = store._eligible()[0]
        with runtime._context_budget(time.monotonic() + 30):
            for step in (1, 2):
                with self.assertRaises(passage.IndexPending):
                    passage.build(self.state, notes, deadline=0)
                partial = passage._read_cache(self.cache)
                self.assertEqual(partial['source_df']['quartz'], step)
            # Dropping a record between turns must drop its counts too.
            actual = passage.build(self.state, notes[1:])
        expected = passage.build(self.state.parent / 'empty', notes[1:], write=False)
        self.assertEqual(actual.source_df, expected.source_df)
        self.assertEqual(actual.block_df, expected.block_df)

    def test_unwritable_cache_is_only_slower(self):
        with patch.object(passage, "BUILD_SECONDS", -1.0), patch.object(passage.tempfile, "NamedTemporaryFile",
                                                                       side_effect=PermissionError("read-only state")):
            with self.assertRaises(passage.IndexPending):
                passage.context_for(self.read_only_store(), "claude", QUERY, strict=True)
        self.assertFalse(self.cache.exists())


if __name__ == "__main__":
    unittest.main()
