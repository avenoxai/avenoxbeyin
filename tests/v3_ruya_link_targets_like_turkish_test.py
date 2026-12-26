"""Regression tests for SQLite LIKE wildcard escaping and Turkish İ folding in Corpus._link_targets()."""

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


class TestRuyaLinkTargetsLikeTurkish(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ruya-link-targets-")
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

    def test_underscore_and_percent_do_not_act_as_like_wildcards(self):
        self._add("notes/plan1a.md", "---\ntitle: Plan Bir\n---\nAcik not.\n")
        self._add("notes/1000.md", "---\ntitle: Bin\n---\nAcik sayi notu.\n")
        self._add("notes/ozet.md", "---\ntitle: Ozet\n---\nBkz [[plan_a]] ve [[100%]].\n")

        self.corpus.refresh()
        ozet = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/ozet.md",)).fetchone()

        self.assertEqual(self.corpus._link_targets(ozet, "plan_a"), [])
        self.assertEqual(self.corpus._link_targets(ozet, "100%"), [])

    def test_exact_underscore_note_still_matches(self):
        self._add("notes/plan_a.md", "---\ntitle: Plan A\n---\nAcik A.\n")
        self._add("notes/plan1a.md", "---\ntitle: Plan Bir\n---\nAcik 1.\n")
        self._add("notes/ozet.md", "---\ntitle: Ozet\n---\nBkz [[plan_a]].\n")

        self.corpus.refresh()
        ozet = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/ozet.md",)).fetchone()

        self.assertEqual([r["path"] for r in self.corpus._link_targets(ozet, "plan_a")], ["notes/plan_a.md"])

    def test_turkish_dotted_capital_i_matches_lowercase_note_and_backlink(self):
        self._add("notes/istanbul.md", "---\ntitle: istanbul\n---\nAcik sehir notu.\n")
        self._add("notes/gezi.md", "---\ntitle: Gezi\n---\nBkz [[İstanbul]].\n")

        self.corpus.refresh()
        ist = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/istanbul.md",)).fetchone()
        gezi = self.corpus.db.execute("SELECT * FROM docs WHERE path=?", ("notes/gezi.md",)).fetchone()

        self.assertEqual([r["path"] for r in self.corpus._link_targets(gezi, "İstanbul")], ["notes/istanbul.md"])
        related = self.corpus.related(ist["id"])
        self.assertEqual([r["doc_id"] for r in related], [gezi["id"]])
        self.assertEqual(related[0]["relation"], "backlink")


if __name__ == "__main__":
    unittest.main()
