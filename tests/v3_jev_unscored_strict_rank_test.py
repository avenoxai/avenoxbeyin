"""Unscored strict records in auto_context must interleave locally, never sort at 0."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import unhurried_advisor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client
import beyin_v3_passage as passage

QUERY = 'quartz deploy pipeline steps'
SECRET = 'sk-' + 'b' * 40


class UnscoredStrictRankTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(root / 'state', self.vault)
        self.state = self.store.state_dir
        self.calls = []
        self.answers = {'topical': 0.95}
        self.env = patch.dict(os.environ, {'TYPESAFE_API_KEY': 'synthetic-key'}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        unhurried_advisor(self, advisor)
        indexing = patch.object(passage, 'BUILD_SECONDS', 60)
        indexing.start()
        self.addCleanup(indexing.stop)
        client.set_mode(self.state, 'on', enable=('auto_context',))

    def record(self, ident, text, **extra):
        source = extra.pop('source', ident + '.md')
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return self.store.ingest(dict(id=ident, title=ident, text=text, source=source, **extra))

    def transport(self, url, body, key, timeout):
        self.calls.append(body)
        notes = body['state']['notes']
        answers = {'topical': {'type': 'noul', 'noul': self.answers['topical']}}
        for key_, note in notes.items():
            answers[key_] = {'type': 'noul', 'noul': self.answers[note['title']]}
        return {'answers': answers, 'usage': {'input_tokens': 256}}

    def run_auto(self, query=QUERY, budget_chars=8000):
        local = self.store.context_for('claude', query, strict=True)
        result = advisor.auto_context(self.store, 'claude', query, local,
                                      budget_chars=budget_chars, transport=self.transport)
        return local, result

    def sent_titles(self):
        return {note['title'] for body in self.calls for note in body['state']['notes'].values()}

    def test_secret_withheld_strict_record_is_interleaved_not_evicted_at_zero(self):
        # s_secret is an internal, remote_allowed=True strict match withheld only by _holds_secret.
        self.record('s_secret', f'Quartz deploy pipeline steps token {SECRET}.')
        for idx, score in enumerate((0.92, 0.85, 0.80, 0.75), start=1):
            ident = f's{idx}'
            self.record(ident, f'Quartz deploy pipeline steps note {idx}.')
            self.answers[ident] = score
        # Two loose matches (one shared word only) rescued above AUTO_RESCUE.
        self.record('l1', 'Undo a previous release and deploy safely.')
        self.record('l2', 'Check rollback health and deploy again.')
        self.answers['l1'] = 0.90
        self.answers['l2'] = 0.82

        local, result = self.run_auto()
        local_ids = [r['id'] for r in local['records']]
        self.assertIn('s_secret', local_ids)
        self.assertNotIn('s_secret', self.sent_titles())
        self.assertNotIn(SECRET, str(self.calls))

        delivered = [r['id'] for r in result['records']]
        # Protected unscored strict match must interleave right after the top scored note
        # instead of sinking to score 0 behind five remote-scored notes and being evicted.
        self.assertEqual(delivered, ['s1', 's_secret', 'l1', 's2', 'l2'])
        self.assertEqual(result['jev']['added'], 2)
        self.assertEqual(result['jev']['dropped'], 2)

    def test_policy_local_and_secret_withheld_strict_records_keep_strict_order(self):
        # Both are unscored strict records; one is refused by remote_allowed, the other by secret scan.
        self.record('s_policy', 'Quartz deploy pipeline steps policy local note.', remote_allowed=False)
        self.record('s_secret', f'Quartz deploy pipeline steps secret note {SECRET}.')
        for idx, score in enumerate((0.94, 0.88, 0.81), start=1):
            ident = f's{idx}'
            self.record(ident, f'Quartz deploy pipeline steps remote {idx}.')
            self.answers[ident] = score
        self.record('l1', 'Rollback guide before you deploy.')
        self.record('l2', 'Verify health before you deploy.')
        self.answers['l1'] = 0.91
        self.answers['l2'] = 0.84

        local, result = self.run_auto()
        local_unscored = [r['id'] for r in local['records'] if r['id'] in ('s_policy', 's_secret')]
        self.assertEqual(len(local_unscored), 2)
        self.assertTrue(self.sent_titles().isdisjoint({'s_policy', 's_secret'}))
        self.assertNotIn(SECRET, str(self.calls))

        delivered = [r['id'] for r in result['records']]
        self.assertIn('s_policy', delivered)
        self.assertIn('s_secret', delivered)
        self.assertEqual([i for i in delivered if i in ('s_policy', 's_secret')], local_unscored)
        # Interleaved with remote-scored records: slots 1 and 3 hold the two unscored strict matches.
        self.assertEqual(delivered[0], 's1')
        self.assertEqual(delivered[1], local_unscored[0])
        self.assertEqual(delivered[2], 'l1')
        self.assertEqual(delivered[3], local_unscored[1])
        self.assertEqual(delivered[4], 's2')

    def test_gate_failure_keeps_secret_withheld_strict_record(self):
        self.record('s_secret', f'Quartz deploy pipeline steps key {SECRET}.')
        self.record('s1', 'Quartz deploy pipeline steps remote one.')
        self.record('s2', 'Quartz deploy pipeline steps remote two.')
        self.answers.update(topical=0.05, s1=0.9, s2=0.8)

        _local, result = self.run_auto()
        self.assertNotIn('s_secret', self.sent_titles())
        self.assertEqual([r['id'] for r in result['records']], ['s_secret'])
        self.assertEqual(result['jev'], {'dropped': 2, 'added': 0})


if __name__ == '__main__':
    unittest.main()
