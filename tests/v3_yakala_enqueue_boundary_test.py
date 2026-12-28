import contextlib
from unittest.mock import patch

from v3_yakala_ajan_test import AgentFiles, yakala as y

class EnqueueBoundaryTest(AgentFiles):
    def test_revoked_permission_while_waiting_for_the_queue_lock(self):
        lock = y._AgentFileLock
        music = dict(schema=1, extract=True, upload=None)
        for client, options, reason in (('kapali', {}, 'Ajan kapali'), ('claude', {'music': music}, 'Ses isleme')):
            self.configure(ag='acik')
            saved, card = self.card()
            before = card['path'].read_bytes()

            @contextlib.contextmanager
            def revoke(path):
                with lock(path):
                    if path.name == 'queue.lock':
                        y.configure_agent(self.vault, self.state, client, network='kisitli')
                    yield
            with self.subTest(client=client), patch.object(y, '_AgentFileLock', revoke):
                with self.assertRaisesRegex(ValueError, reason):
                    y.enqueue_agent(self.vault, self.state, saved['id'], 'Read this source.', **options)
                self.assertEqual((card['path'].read_bytes(), y._agent_jobs(self.vault, self.state)), (before, []))
                self.spawned.assert_not_called()

    def test_filename_alias_accepts_retries_but_never_two_owners(self):
        self.configure()
        saved, _ = self.card()
        alias = saved['id'] + '.md'
        delivery = 'a' * 32
        first = y.enqueue_agent(self.vault, self.state, alias, 'Read this source.', delivery_id=delivery)
        again = y.enqueue_agent(self.vault, self.state, alias, 'Read this source.', delivery_id=delivery)
        self.assertEqual(again['job_id'], first['job_id'])
        card = y.find_card(self.vault, saved['id'], self.state)
        card['meta']['durum'] = 'bekliyor'
        y.write_card(card['path'], card['meta'], card['body'])
        with self.assertRaisesRegex(ValueError, 'zaten sirada'):
            y.enqueue_agent(self.vault, self.state, alias, 'Duplicate request.')
        self.assertEqual([job['id'] for job in y._agent_jobs(self.vault, self.state)], [first['job_id']])
