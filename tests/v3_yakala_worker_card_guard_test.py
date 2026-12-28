"""Regression tests for _agent_worker surviving a card conflict/removal at dequeue."""
import unittest
from unittest.mock import patch

import v3_yakala_ajan_test as fixtures

yakala = fixtures.yakala

class WorkerCardGuardTest(fixtures.AgentFiles):
    def test_reassigned_card_is_not_overwritten(self):
        self.check_conflict(removed=False)

    def test_removed_card_does_not_block_queue(self):
        self.check_conflict(removed=True)

    def check_conflict(self, removed):
        self.configure(client='claude')
        _, first, card = self.queued(request='İlk iş', text='ilk metin')
        _, second, _ = self.queued(request='İkinci iş', text='ikinci metin')
        update = yakala._agent_update_card
        path = card['path']
        if not removed:
            meta, body = yakala.read_card(path)
            yakala.write_card(path, dict(meta, ajan_isi=second['id']), body)
            before = path.read_bytes()

        def dequeue(vault, job, status, *args, **kwargs):
            if removed and job['id'] == first['id'] and status == 'ajanda':
                path.unlink()
            return update(vault, job, status, *args, **kwargs)

        with patch.object(yakala, '_agent_update_card', dequeue):
            self.assertEqual(self.run_worker(), [second['id']])
        job = yakala._agent_load_job(self.vault, self.state, first['id'], check_card=False)
        self.assertEqual((job['state'], job['card_reconcile']), ('approval_required', False))
        self.assertIn('Kart', job['result_summary'])
        if removed:
            self.assertFalse(path.exists())
        else:
            self.assertEqual(path.read_bytes(), before)

if __name__ == '__main__':
    unittest.main()
