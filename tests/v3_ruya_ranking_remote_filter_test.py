"""Remote-eligibility filtering tests for extras/ruya/research/ranking.py."""
from __future__ import annotations

from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESEARCH_DIR = ROOT / "extras" / "ruya" / "research"
RUNTIME_DIR = ROOT / "template" / ".claude" / "scripts"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from corpus import Corpus  # noqa: E402
import ranking  # noqa: E402
from tools_read import ToolsRead  # noqa: E402


class RecordingEmbedding:
    def __init__(self, all_ids):
        self.all_ids = list(all_ids)
        self.last_allowed_ids = None

    def search_batch(self, queries, limit, allowed_ids=None):
        self.last_allowed_ids = None if allowed_ids is None else set(allowed_ids)
        pool = self.all_ids if allowed_ids is None else [i for i in self.all_ids if i in allowed_ids]
        return [[(ident, 0.9 - idx * 0.01) for idx, ident in enumerate(pool[:limit])] for _ in queries]


class RuyaRankingRemoteFilterTest(unittest.TestCase):
    def _write_note(self, vault: Path, state: Path, name: str, body: str, **metadata) -> None:
        relative = f"knowledge/{name}.md"
        file = vault / relative
        file.write_text(body, encoding="utf-8")
        record = dict(
            source=relative,
            source_sha256=sha256(file.read_bytes()).hexdigest(),
            kind="note",
            **metadata,
        )
        with closing(sqlite3.connect(state / "memory.sqlite3")) as db, db:
            db.execute("INSERT INTO records VALUES(?,?)", (name, json.dumps(record)))

    def _build_vault(self, root: Path) -> tuple[Path, Path]:
        vault = root / "vault"
        state = root / "state"
        (vault / "knowledge").mkdir(parents=True)
        state.mkdir(parents=True)
        with closing(sqlite3.connect(state / "memory.sqlite3")) as db:
            for table in ("records", "receipts"):
                db.execute(f"CREATE TABLE {table}(id TEXT PRIMARY KEY, payload TEXT)")
        self._write_note(
            vault, state, "public",
            "# Public\n\nOrkide bakimi ve sulama plani.\n",
            visibility="internal",
        )
        self._write_note(
            vault, state, "peer",
            "# Peer\n\nOrkide bakimi gunluk takip.\n\nBkz: [[public]]\n",
            visibility="internal",
        )
        self._write_note(
            vault, state, "restricted",
            "# Restricted\n\nOrkide bakimi gizli parola=supersecretvalue ve [[public]].\n",
            visibility="private", remote_allowed=False,
        )
        self._write_note(
            vault, state, "secret_line",
            "# SecretLine\n\nOrkide bakimi ayar api_key=sk-1234567890abcdef ve [[public]].\n",
            visibility="internal",
        )
        return vault, state

    def test_local_excludes_non_remote_chunks_from_lanes_scores_and_preserves_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = self._build_vault(Path(tmp))
            index_path = Path(tmp) / "corpus.db"
            corpus = Corpus(vault, state, index_path, engine_root=RUNTIME_DIR)
            try:
                corpus.refresh()
                all_chunks = list(corpus.chunks())
                allowed = corpus.candidate_ids()
                non_remote = {chunk.id for chunk in all_chunks} - allowed
                self.assertTrue(non_remote, "Fixture must contain non-remote restricted chunks")

                public_ids = [
                    c.id for c in all_chunks
                    if c.path.endswith("public.md") and c.id in allowed and "Orkide bakimi" in c.text
                ]
                peer_ids = [
                    c.id for c in all_chunks
                    if c.path.endswith("peer.md") and c.id in allowed and "Orkide bakimi" in c.text
                ]
                self.assertTrue(public_ids, "Expected remote-eligible anchor chunk in public.md")
                self.assertTrue(peer_ids, "Expected remote-eligible peer chunk in peer.md")
                anchor_id = public_ids[0]

                embed = RecordingEmbedding(c.id for c in all_chunks)
                result = ranking.rank(vault, corpus, ToolsRead(corpus), embed, [anchor_id], use_jev=False)

                self.assertFalse(non_remote.intersection(result["ids"]))
                self.assertFalse(non_remote.intersection(result["scores"]))

                entry = result["report"]["lanes"][anchor_id]
                for lane in ("text", "links", "nearby", "retry", "ordered"):
                    self.assertFalse(
                        non_remote.intersection(entry[lane]),
                        f"Non-remote chunk leaked into lane '{lane}': {non_remote.intersection(entry[lane])}",
                    )
                self.assertFalse(
                    non_remote.intersection(entry["semantic"]),
                    f"Non-remote chunk leaked into lane 'semantic': {non_remote.intersection(entry['semantic'])}",
                )

                self.assertEqual(embed.last_allowed_ids, allowed)
                self.assertTrue(set(peer_ids).intersection(entry["text"]), "Eligible peer should stay in text lane")
                self.assertTrue(set(peer_ids).intersection(entry["links"]), "Eligible peer should stay in links lane")
            finally:
                corpus.db.close()


if __name__ == "__main__":
    unittest.main()
