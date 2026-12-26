"""Regression tests for _agent_worker surviving a card conflict/removal at dequeue."""
import unittest
from unittest.mock import patch

import v3_yakala_ajan_test as fixtures

yakala = fixtures.yakala


class WorkerCardGuardTest(fixtures.AgentFiles):
    def test_worker_quarantines_reassigned_card_and_runs_next_queued_job(self):
        self.configure(client='claude')
        _, job1, card1 = self.queued(request='İlk iş', text='ilk metin')
        _, job2, _ = self.queued(request='İkinci iş', text='ikinci metin')
        meta, body = yakala.read_card(card1['path'])
        meta['ajan_isi'] = '00000000-0000-4000-8000-000000000001'
        yakala.write_card(card1['path'], meta, body)

        ran = []

        def fake_run(vault, state, job):
            ran.append(job['id'])
            yakala._agent_end(vault, state, job, 'completed', 'tamam')

        with patch.object(yakala, '_agent_run_job', side_effect=fake_run):
            code = yakala._agent_worker(self.vault, self.state)

        self.assertEqual(code, 0)
        self.assertEqual(ran, [job2['id']])
        reloaded1 = yakala._agent_load_job(self.vault, self.state, job1['id'], check_card=False)
        self.assertEqual(reloaded1['state'], 'approval_required')
        self.assertIn('Kart', reloaded1['result_summary'])
        self.assertFalse(reloaded1['card_reconcile'])
        # Card belongs to someone else; it must not be overwritten.
        current_meta, _ = yakala.read_card(card1['path'])
        self.assertEqual(current_meta['ajan_isi'], '00000000-0000-4000-8000-000000000001')

    def test_worker_quarantines_card_removed_at_dequeue_and_runs_next_queued_job(self):
        self.configure(client='claude')
        _, job1, card1 = self.queued(request='İlk iş', text='ilk metin')
        _, job2, _ = self.queued(request='İkinci iş', text='ikinci metin')
        real_update = yakala._agent_update_card

        def remove_before_update(vault, job, status, reason='', **fields):
            if job['id'] == job1['id'] and status == 'ajanda':
                card1['path'].unlink()
            return real_update(vault, job, status, reason, **fields)

        ran = []

        def fake_run(vault, state, job):
            ran.append(job['id'])
            yakala._agent_end(vault, state, job, 'completed', 'tamam')

        with patch.object(yakala, '_agent_update_card', side_effect=remove_before_update), \
                patch.object(yakala, '_agent_run_job', side_effect=fake_run):
            code = yakala._agent_worker(self.vault, self.state)

        self.assertEqual(code, 0)
        self.assertEqual(ran, [job2['id']])
        reloaded1 = yakala._agent_load_job(self.vault, self.state, job1['id'], check_card=False)
        self.assertEqual(reloaded1['state'], 'approval_required')
        self.assertIn('Kart', reloaded1['result_summary'])
        self.assertFalse(reloaded1['card_reconcile'])


if __name__ == '__main__':
    unittest.main()
