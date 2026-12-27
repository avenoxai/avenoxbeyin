"""How often does a panel view deduplicate the transcript history?"""
from contextlib import closing
import unittest
from unittest.mock import patch

from v3_kullanim_paneli_helpers import PanelCase, reply, transcript, usage


class UsageSummaryMaterializationTest(PanelCase):
    def test_the_store_keeps_the_version_that_3_38_reads(self):
        # Older panels drop tool and hook history on an unknown schema.
        with closing(usage.connect(self.state)) as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()[0], '2')

    def test_each_view_reads_the_request_history_once(self):
        transcript(self.projects / 'proj/s1.jsonl', *(reply(i) for i in range(600)))
        self.ingest()
        connect = usage.connect
        queries = []

        def traced(state):
            db = connect(state)
            db.set_trace_callback(queries.append)
            return db

        with patch.object(usage, 'connect', traced):
            for view in ('summary', 'detail'):
                with self.subTest(view):
                    queries.clear()
                    if view == 'summary':
                        self.assertEqual(self.summary()['toplam']['istek'], 600)
                    else:
                        self.assertEqual(len(usage.session_detail(self.state, 's1')['istekler']), 600)
                    self.assertEqual(sum('from ureq' in sql.lower() for sql in queries), 1)


if __name__ == '__main__':
    unittest.main()
