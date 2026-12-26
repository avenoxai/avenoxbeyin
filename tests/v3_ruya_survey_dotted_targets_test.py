"""Regression tests for Survey.targets() matching Corpus._link_targets() on dotted note names."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
RUYA_RESEARCH = Path(os.environ.get("RUYA_RESEARCH_ROOT", REPO_ROOT / "extras" / "ruya" / "research"))
ENGINE_ROOT = Path(os.environ.get("BEYIN_ENGINE_ROOT", REPO_ROOT / "template" / ".claude" / "scripts"))
if str(RUYA_RESEARCH) not in sys.path:
    sys.path.insert(0, str(RUYA_RESEARCH))

from corpus import Corpus  # noqa: E402


class TestRuyaSurveyDottedTargets(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ruya-survey-dotted-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.vault = self.base / "Vault"
        self.state = self.base / "State"
        self.vault.mkdir()
        self.state.mkdir()
        self.sqlite = self.state / "memory.sqlite3"
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            for table in ("records", "receipts"):
                db.execute(f"create table {table}(id text primary key, payload text)")
        self.corpus = Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE_ROOT)
        self.addCleanup(self.corpus.close)

    def _add(self, rel, content, visibility="internal"):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))
        payload = {
            "source": rel,
            "kind": "note",
            "visibility": visibility,
            "source_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        with closing(sqlite3.connect(self.sqlite)) as db, db:
            db.execute("insert or replace into records values(?, ?)", (rel, json.dumps(payload)))
        return path

    def test_dotted_date_link_does_not_collide_with_private_short_note(self):
        self._add("notes/26.md", "---\ntitle: 26\nvisibility: private\n---\nGizli icerik.\n", "private")
        self._add("other/26.12.md", "---\ntitle: 26.12\n---\nAcik toplanti ozeti.\n", "internal")
        self._add("notes/ozet.md", "---\ntitle: Ozet\n---\nBkz [[26.12]].\n", "internal")

        self.corpus.refresh()
        survey = self.corpus.remote_session()[5]
        doc = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/ozet.md",)).fetchone()

        self.assertEqual([r["path"] for r in self.corpus._link_targets(doc, "26.12")], ["other/26.12.md"])
        self.assertEqual(survey.targets("notes/ozet.md", "26.12"), {"other/26.12.md"})
        self.assertFalse(survey.private_link("notes/ozet.md", "Bkz [[26.12]]."))
        self.assertTrue(survey._known("notes/ozet.md", "26.12"))
        self.assertTrue(survey.allows([{"path": "notes/ozet.md", "start": 4, "end": 4}], "Bkz [[26.12]]."))

    def test_dotted_version_link_does_not_spread_private_origin(self):
        self._add("notes/v1.md", "---\ntitle: v1\nvisibility: private\n---\nGizli taslak.\n", "private")
        self._add("archive/v1.2.md", "---\ntitle: v1.2\n---\nGenel surum notu.\n", "internal")
        self._add("notes/rapor.md", "---\ntitle: Rapor\nderived_from: [\"[[v1.2]]\"]\n---\nOzet satir.\n", "internal")

        self.corpus.refresh()
        survey = self.corpus.remote_session()[5]

        self.assertEqual(survey.targets("notes/rapor.md", "v1.2"), {"archive/v1.2.md"})
        self.assertNotIn("notes/rapor.md", survey.private)
        self.assertTrue(survey.shareable("notes/rapor.md"))

    def test_real_extension_still_matches_stem_in_survey(self):
        self._add("notes/rapor.md", "---\ntitle: Rapor\nvisibility: private\n---\nGizli rapor.\n", "private")
        self._add("notes/bag.md", "---\ntitle: Bag\n---\nBkz [[rapor.pdf]].\n", "internal")

        self.corpus.refresh()
        survey = self.corpus.remote_session()[5]

        self.assertEqual(survey.targets("notes/bag.md", "rapor.pdf"), {"notes/rapor.md"})
        self.assertTrue(survey.private_link("notes/bag.md", "Bkz [[rapor.pdf]]."))


if __name__ == "__main__":
    unittest.main()
