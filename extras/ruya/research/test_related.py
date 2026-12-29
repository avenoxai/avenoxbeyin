"""Related document limits across the model adapter, broker and live corpus."""
from contextlib import closing

import research
from broker import Broker
from corpus import Corpus
from test_corpus import ENGINE, VaultFixture
from tools_read import ToolsRead


class RelatedLimit(VaultFixture):
    def setUp(self):
        super().setUp()
        self.corpus = self.enterContext(closing(
            Corpus(self.vault, self.state, self.base / "index.sqlite3", engine_root=ENGINE)
        ))
        self.broker = Broker(self.corpus, ToolsRead(self.corpus))
        self.note("knowledge/Plan.md", "Sulamatakvimi için [[Sera]] ve [[Bahce]] kayıtlarına bak.")
        self.note("knowledge/Sera.md", "Serada sulama sabah yapılacak.")
        self.note("knowledge/Bahce.md", "Bahçede program haftalık.")
        self.corpus.refresh()
        self.doc_id = self.corpus.search("Sulamatakvimi", 1)[0].doc_id

    def related(self, limit):
        request = dict(tool="related", doc_id=self.doc_id, limit=limit, question="Hangi bağlantılar var?",
                       query="", other_id="", start=0, offset=0, mode="hybrid")
        state = research._ArchiveState(log=lambda *a, **kw: None, stop=lambda: False,
                                       budgets=research._resolve_budgets({}))
        result, = research._execute_tool_requests(
            [request], role=research.RESEARCHER_A, phase="independent", turn=1,
            tool=self.broker.call, state=state,
        )
        self.assertTrue(result["ok"], result)
        return result

    def test_only_the_requested_number_of_links_is_shown(self):
        self.assertEqual(len(self.related(2)["data"]["hits"]), 2)
        self.assertEqual(len(self.related(1)["data"]["hits"]), 1)
        self.assertTrue(self.broker.guard())

    def test_default_and_oversized_requests_remain_usable(self):
        for limit in (0, -1, 100):
            with self.subTest(limit=limit):
                result = self.related(limit)
                self.assertEqual(len(result["data"]["hits"]), 2)
                if limit <= 0:
                    self.assertNotIn("limit", result["args"])
                else:
                    self.assertEqual(result["args"]["limit"], 30)
        self.assertTrue(self.broker.guard())

    def test_revalidation_repeats_the_limited_query(self):
        hit, = self.related(1)["data"]["hits"]
        self.assertTrue(self.broker.guard())
        name = "Sera" if hit["doc_id"] == self.corpus.search("sabah", 1)[0].doc_id else "Bahce"
        self.note(f"knowledge/{name}.md", "Program değişti.")
        self.assertFalse(self.broker.guard())
