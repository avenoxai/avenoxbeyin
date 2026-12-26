import json
import sqlite3
import sys
import unittest
from pathlib import Path

RESEARCH_DIR = Path(__file__).resolve().parents[1] / "extras" / "ruya" / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

import corpus  # noqa: E402


class RuyaLinkTargetsTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        corpus.Corpus._add_fold(self.db)
        self.db.execute(
            "CREATE TABLE docs ("
            "id TEXT PRIMARY KEY, locator TEXT, path TEXT, area TEXT, kind TEXT, "
            "sha TEXT, policy_sha TEXT, reason TEXT, title TEXT, date TEXT, "
            "tags TEXT, links TEXT, event TEXT, derived INTEGER, body_start INTEGER, "
            "lines INTEGER, source_key TEXT, record_id TEXT, record_signature TEXT)"
        )
        self.corpus = object.__new__(corpus.Corpus)
        self.corpus.db = self.db
        self.corpus.key = b"\x00" * 32

    def tearDown(self):
        self.db.close()

    def _add(self, doc_id, path, title, links=()):
        self.db.execute(
            "INSERT INTO docs VALUES (?, ?, ?, 'notes', 'note', 'h', 'p', '', ?, '', '[]', ?, '', 0, 0, 1, '', 'r', 's')",
            (doc_id, "file:" + path, path, title, json.dumps(list(links))),
        )

    def _ids(self, rows):
        return sorted(row["id"] for row in rows)

    def test_underscore_wildcard_does_not_match_other_note(self):
        self._add("d1", "notes/a1b.md", "Other")
        doc = {"path": "other/index.md"}
        self.assertEqual(self.corpus._link_targets(doc, "a_b"), [])

    def test_percent_wildcard_does_not_match_other_note(self):
        self._add("d1", "notes/rapor.md", "Rapor")
        doc = {"path": "other/index.md"}
        self.assertEqual(self.corpus._link_targets(doc, "%rapor"), [])
        self.assertEqual(self.corpus._link_targets(doc, "%"), [])

    def test_exact_underscore_and_percent_filenames_still_match(self):
        self._add("d1", "notes/a1b.md", "Other")
        self._add("d2", "notes/a_b.md", "Underscore")
        self._add("d3", "notes/100%_plan.md", "Percent")
        doc = {"path": "other/index.md"}
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "a_b")), ["d2"])
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "100%_plan")), ["d3"])

    def test_non_md_suffix_notes_match_by_stem_and_explicit_suffix(self):
        self._add("d1", "notes/sub.markdown", "DiffTitle")
        self._add("d2", "notes/memo.txt", "CustomMemo")
        self._add("d3", "rootnote.canvas", "RootCanvas")
        doc = {"path": "other/index.md"}
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "sub")), ["d1"])
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "sub.markdown")), ["d1"])
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "memo")), ["d2"])
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "memo.txt")), ["d2"])
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "rootnote")), ["d3"])

    def test_non_md_backlink_and_no_wildcard_backlink(self):
        self._add("d1", "notes/a1b.md", "Other")
        self._add("d2", "notes/sub.markdown", "DiffTitle")
        self._add("d3", "other/ref_bad.md", "RefBad", links=["a_b"])
        self._add("d4", "other/ref_md.md", "RefMd", links=["sub.markdown"])
        self._add("d5", "other/ref_stem.md", "RefStem", links=["sub"])
        self.corpus._get_lines = lambda doc_id, remote, session: (self.corpus._doc(doc_id), ["line"])
        self.corpus._source_now = lambda doc: ["line"]
        self.assertEqual(self.corpus.related("d1"), [])
        self.assertEqual(
            sorted(item["doc_id"] for item in self.corpus.related("d2")),
            ["d4", "d5"],
        )

    def test_dot_in_title_does_not_match_numeric_note(self):
        self._add("d1", "notes/26.md", "26")
        doc = {"path": "other/index.md"}
        self.assertEqual(self.corpus._link_targets(doc, "26.12 toplantisi"), [])

    def test_ambiguous_bare_link_returns_all_matching_stems(self):
        self._add("d1", "a/shared.md", "Shared One")
        self._add("d2", "b/shared.md", "Shared Two")
        doc = {"path": "other/index.md"}
        self.assertEqual(self._ids(self.corpus._link_targets(doc, "shared")), ["d1", "d2"])


if __name__ == "__main__":
    unittest.main()
