"""The agent queue: single and bulk submissions, their durable records, selected sources and cancelling.

Real files, locks, card ownership and worker loop. Only notifications and the worker launch are stand-ins.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import types
import unittest
from unittest.mock import patch
import uuid

from v3_package_helpers import inherited_env
from v3_yakala_ajan_test import AgentFiles, SCRIPTS, yakala


class QueueFiles(AgentFiles):
    def bulk(self, **options):
        options.setdefault('request', 'Bu kaynagi incele ve sonucunu kaynaklariyla not et.')
        return yakala.enqueue_agent_batch(self.vault, self.state, **options)

    def submit(self, **options):
        # Sending needs the plan of a preview the user saw. A test of a stale plan passes its own.
        if 'expected_plan' not in options:
            options['expected_plan'] = self.bulk(**options)['plan']
        return self.bulk(send=True, **options)

    def single(self, card_id, request='Kaynağı kısa özetle.', **options):
        return yakala.enqueue_agent(self.vault, self.state, card_id, request, **options)

    def members(self, result):
        batch = yakala._agent_batch_load(self.vault, self.state, result['batch_id'])
        return [yakala._agent_batch_member(self.vault, self.state, batch, item) for item in batch['items']]

    def jobs(self):
        return [job['id'] for job in yakala._agent_jobs(self.vault, self.state)]

    def mutate_card(self, card, **values):
        current = self.current(card)
        current['meta'].update(values)
        yakala.write_card(current['path'], current['meta'], current['body'])

    def dated_cards(self, *texts):
        """Cards in a known capture order."""
        cards = [self.card(text=text)[1] for text in texts]
        for day, card in enumerate(cards, 1):
            self.mutate_card(card, yakalandi='2026-01-%02dT00:00:00+00:00' % day)
        return cards

    def contents(self, cards):
        return [card['path'].read_bytes() for card in cards]

    def no_submissions(self):
        root = yakala._agent_root(self.state)
        self.assertFalse((root / 'jobs').exists())
        self.assertFalse((root / 'batches').exists())
        self.spawned.assert_not_called()


class QueueSubmissionTest(QueueFiles):
    def test_a_refused_request_keeps_the_saved_card_and_starts_nothing(self):
        saved, card = self.card()
        before = card['path'].read_bytes()
        with self.assertRaises(ValueError):
            self.single(saved['id'])  # the agent is off
        self.configure()
        for card_id, request in ((saved['id'], ''), (saved['id'], ' '), (saved['id'], '\r\n\t'),
                                 ('../olmayan', 'Özetle.')):
            with self.subTest(card=card_id, request=request), self.assertRaises(ValueError):
                self.single(card_id, request)
        self.assertEqual(card['path'].read_bytes(), before)
        self.no_submissions()

    def test_job_path_rejects_non_uuid_traversal(self):
        for value in ('../outside', '../../outside', '', '/tmp/outside', '..\\outside'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                yakala._agent_job_dir(self.vault, self.state, value)

    def test_request_is_durable_before_worker_is_spawned(self):
        self.configure()
        saved, card = self.card()
        observed = []

        def inspect(vault, state):
            observed.append(self.current(card)['meta']['durum'])
            return types.SimpleNamespace(pid=22)

        self.spawned.side_effect = inspect
        result = self.single(saved['id'])
        self.assertEqual((result['status'], observed), ('ajanda', ['ajanda']))
        uuid.UUID(result['job_id'])
        self.assertEqual(self.stored({'id': result['job_id']})['request'], 'Kaynağı kısa özetle.')
        self.assertEqual(self.current(card)['meta']['durum'], 'ajanda')

    def test_repeated_delivery_wakes_the_same_job_even_after_a_sender_crash(self):
        self.configure()
        saved, _ = self.card()
        # The fixture launches no worker: this is what a sender leaves that dies before its wake-up.
        first = self.single(saved['id'], delivery_id=uuid.uuid4().hex)
        job = self.stored({'id': first['job_id']})
        for card_id, failure, status in ((saved['id'], None, 'ayni_ajan_isi'),
                                         (saved['id'] + '.md', None, 'ayni_ajan_isi'),
                                         (saved['id'], OSError('wake-up failed'), 'ajan_baslatilamadi')):
            with self.subTest(card=card_id, failure=failure):
                self.spawned.reset_mock()
                self.spawned.side_effect = failure
                again = self.single(card_id, delivery_id=job['delivery_id'])
                self.spawned.assert_called_once_with(self.vault, self.state)
                self.assertEqual((again['job_id'], again['session_id']), (first['job_id'], first['session_id']))
                self.assertEqual(again['status'], status)
                self.assertEqual(self.jobs(), [job['id']])
                self.assertEqual(self.stored(job)['state'], 'queued')
                self.assertEqual(self.stored(job)['request'], 'Kaynağı kısa özetle.')

    def test_a_damaged_job_record_cannot_stop_an_unrelated_queued_job(self):
        self.configure()
        for damage in ('sort key', 'missing summary'):
            with self.subTest(damage=damage):
                _, damaged, _ = self.queued(text='Damaged record: ' + damage)
                _, healthy, _ = self.queued(text='Healthy record next to: ' + damage)
                if damage == 'sort key':
                    self.store(damaged, created_ns='bad timestamp')
                else:
                    damaged.pop('result_summary', None)
                    self.store(damaged, state='failed', card_reconcile=True)
                target, log = self.job_folder(damaged) / 'job.json', yakala._agent_root(self.state) / 'worker.log'
                before = target.read_bytes()
                self.assertEqual(self.run_worker(), [healthy['id']])
                self.assertEqual(target.read_bytes(), before)
                self.assertIn('Is kaydi okunamadi', log.read_text(encoding='utf-8'))
                log.unlink()

    def test_old_config_and_job_ignore_missing_last_session_and_still_start(self):
        self.configure()
        legacy = dict(yakala._agent_defaults(self.vault), client='claude',
                      last_session_path='missing/Last-Session.md')
        yakala._agent_json(self.config_path, legacy)
        self.assertNotIn('last_session_path', yakala.agent_settings(self.vault, self.state))
        _, job, card = self.queued()
        self.store(job, config=legacy, last_session='missing/Last-Session.md', state='running')
        loaded = self.stored(job)
        self.assertEqual(loaded['last_session'], 'missing/Last-Session.md')
        self.assertNotIn('last_session_path', loaded['config'])
        self.assertEqual(self.jobs(), [job['id']])
        with patch.object(yakala, '_agent_executable', side_effect=ValueError('Test launch boundary')) as launch:
            yakala._agent_run_job(self.vault, self.state, loaded)
        launch.assert_called_once()  # The missing legacy path no longer blocks startup.
        saved = self.stored(job)
        self.assertEqual(saved['state'], 'approval_required')
        self.assertEqual(self.current(card)['meta']['durum'], 'onay-bekliyor')
        self.assertEqual(self.jobs(), [job['id']])
        settings = yakala._agent_validate_settings(dict(saved['config'], last_session_path='../outside.md'),
                                                   self.vault)
        self.assertNotIn('last_session_path', settings)  # Ignored, never a write target.

    @unittest.skipIf(os.name == 'nt', 'This exercises POSIX flock with real workers; Win32 needs its native gate.')
    def test_two_real_workers_run_each_job_once_without_overlapping(self):
        self.configure()
        _, first, _ = self.queued(text='First real worker test')
        _, second, _ = self.queued(text='Second real worker test')
        trace = Path(self.tmp.name) / 'worker-trace.txt'
        active = Path(self.tmp.name) / 'worker-active'
        script = '''import os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
vault, state, trace, active = map(Path, sys.argv[2:])
y.default_state = lambda vault: state  # the parent's card-lock domain, not the user's state root
y._agent_notify = lambda *args, **kwargs: None
def run(vault, state, job):
    fd = os.open(active, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with trace.open('a', encoding='utf-8') as out:
            out.write(job['id'] + '\\n')
            out.flush()
        time.sleep(0.15)
        y._agent_end(vault, state, job, 'approval_required', 'Real worker lock test')
    finally:
        active.unlink()
y._agent_run_job = run
sys.exit(y._agent_worker(vault, state))
'''
        command = [sys.executable, '-c', script, str(SCRIPTS), str(self.vault), str(self.state), str(trace), str(active)]
        workers = [subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                   for _ in range(2)]
        try:
            for worker in workers:
                output, error = worker.communicate(timeout=15)
                self.assertEqual(worker.returncode, 0, (output + error).decode('utf-8', 'replace'))
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait(timeout=5)
        self.assertCountEqual(trace.read_text(encoding='utf-8').splitlines(), [first['id'], second['id']])
        self.assertFalse(active.exists())

    def test_recaptured_url_uses_the_current_request_not_the_first_neden_section(self):
        self.configure()
        saved, original = self.card(url='https://example.com/source', why='Bu eski istek.')
        same = yakala.capture(self.vault, url='https://example.com/source', why='Bu yeni istek.', state=self.state)
        self.assertEqual(same['id'], saved['id'])
        self.assertEqual(yakala._section(self.current(original)['body'], 'Neden'), 'Bu eski istek.')
        result = self.single(same['id'], 'Bu yeni istek.')
        self.assertEqual(self.stored({'id': result['job_id']})['request'], 'Bu yeni istek.')

    def test_queue_limit_keeps_the_next_capture_pending(self):
        self.configure(max_queue=1)
        self.queued(text='Birinci kaynak')
        saved, card = self.card(text='İkinci kaynak')
        before = card['path'].read_bytes()
        with self.assertRaises(ValueError):
            self.single(saved['id'])
        self.assertEqual(card['path'].read_bytes(), before)

    def test_a_refused_launch_keeps_the_card_and_says_how_to_recover(self):
        # A popup of a pre-agent listener sits in a Job Object without BREAKAWAY_OK: starting the
        # worker outside it then fails with ERROR_ACCESS_DENIED.
        denied = OSError(13, 'Access is denied')
        denied.winerror = 5
        hint = 'yakala kur ile dinleyiciyi yenile'
        self.configure()
        for error, listener in ((denied, True), (OSError(2, 'No such file or directory'), False),
                                (PermissionError(13, 'Permission denied'), False)):
            with self.subTest(error=error):
                saved, card = self.card(text='Kaynak ' + repr(error), why='Bu not kalsın.')
                self.spawned.reset_mock()
                self.spawned.side_effect = error
                result = self.single(saved['id'])
                self.spawned.assert_called_once()
                self.assertEqual(result['status'], 'ajan_baslatilamadi')
                self.assertEqual(self.stored({'id': result['job_id']})['state'], 'failed')
                kept = self.current(card)
                self.assertEqual(kept['body'], card['body'])
                self.assertEqual(kept['meta']['durum'], 'hata')
                for text in (result['hata'], kept['meta']['ajan_notu']):
                    self.assertEqual(hint in text, listener)
                    self.assertEqual('yakala kur' in text, listener)

    def test_settings_changed_during_the_lock_wait_are_read_again(self):
        self.configure(ag='acik')
        saved, card = self.card()
        before = card['path'].read_bytes()
        lock = yakala._AgentFileLock
        for change, music, message in (
                ({'network': 'kisitli'}, {'schema': 1, 'extract': True, 'upload': None}, 'Ses isleme'),
                ({'client': 'kapali'}, None, 'Ajan kapali')):

            @contextlib.contextmanager
            def changed_lock(path):
                with lock(path):
                    if path.name == 'queue.lock':
                        yakala.configure_agent(self.vault, self.state, **{'client': 'claude', **change})
                    yield

            with self.subTest(change=change), patch.object(yakala, '_AgentFileLock', side_effect=changed_lock), \
                    self.assertRaisesRegex(ValueError, message):
                self.single(saved['id'], music=music)
        self.assertEqual(card['path'].read_bytes(), before)
        self.assertEqual(self.jobs(), [])
        self.spawned.assert_not_called()

    def test_active_ownership_survives_manual_pending_reset_and_id_aliases(self):
        self.configure()
        saved, card = self.card()
        first = self.single(saved['id'] + '.md')
        self.mutate_card(card, durum='bekliyor')  # an unrelated editor does not release a live job
        with self.assertRaisesRegex(ValueError, 'zaten sirada'):
            self.single(saved['id'] + '.md', 'Duplicate request.')
        result = self.submit()
        self.assertEqual(result['status'], 'toplu_bos')
        self.assertEqual(result['atlanan'][0]['id'], card['id'])
        self.assertEqual(self.jobs(), [first['job_id']])

    def race(self, single_id, bulk_id):
        """A single and a bulk sender at the same moment: exactly one of them may submit."""
        barrier = threading.Barrier(2)
        results, errors = [], []

        def sender(send):
            try:
                barrier.wait(timeout=5)
                results.append(send())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=sender, args=(send,))
                   for send in (lambda: self.single(single_id), lambda: self.submit(ids=[bulk_id]))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
            self.assertFalse(thread.is_alive(), 'queue or card lock deadlocked')
        self.assertEqual((len(results), [type(error) for error in errors]), (1, [ValueError]))
        self.assertEqual(len(self.jobs()), 1)
        self.spawned.assert_called_once()

    def test_concurrent_single_and_bulk_senders_share_the_capacity(self):
        self.configure(max_queue=1)
        first, second = (self.card(text=text)[0]['id'] for text in ('Single source', 'Batch source'))
        self.race(first, second)
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_concurrent_senders_of_one_card_cannot_duplicate_it_with_free_capacity(self):
        self.configure(max_queue=32)
        card_id = self.card()[0]['id']
        self.race(card_id + '.md', card_id)


class BatchPreviewTest(QueueFiles):
    def test_off_preview_is_read_only_and_reports_that_send_is_disabled(self):
        _, card = self.card()
        before = card['path'].read_bytes()
        self.assertFalse(self.state.exists())
        result = self.bulk()
        self.assertEqual(result['status'], 'toplu_onizleme')
        self.assertEqual(result['ajan'], 'kapali')
        self.assertFalse(result['gonderilebilir'])
        self.assertFalse(self.state.exists())
        self.assertEqual(before, card['path'].read_bytes())
        self.spawned.assert_not_called()

    def test_plain_capture_and_enabled_preview_never_submit(self):
        self.configure()
        _, card = self.card()
        before = card['path'].read_bytes()
        self.assertEqual(yakala.pending(self.vault, self.state), 1)
        self.assertTrue(self.bulk()['gonderilebilir'])
        self.assertEqual(before, card['path'].read_bytes())
        self.no_submissions()

    def test_a_card_with_a_utf8_bom_is_selected_and_sent(self):
        self.configure()
        _, card = self.card()
        card['path'].write_bytes(b'\xef\xbb\xbf' + card['path'].read_bytes())
        self.assertEqual([row['id'] for row in self.bulk()['kartlar']], [card['id']])
        job = self.members(self.submit())[0]
        meta = self.current(card)['meta']
        self.assertEqual((meta['durum'], meta['ajan_isi']), ('ajanda', job['id']))

    def test_request_source_and_bounds_are_explicit(self):
        self.card()
        invalid = [dict(), dict(request='x', use_why=True), dict(request=''), dict(request='x\0y'),
                   dict(request='x' * 16001), dict(request='x', limit=0), dict(request='x', limit=33),
                   dict(request='x', limit=True), dict(request='x', send=1), dict(request='x', ids='../bad'),
                   dict(request='x', ids=['../bad']), dict(request='x', kinds='youtube'),
                   dict(request='x', kinds=['--execute']), dict(request='x', domains=['example.com/path']),
                   dict(request='x', domains=['localhost']), dict(request='x', expected_plan='not-a-plan')]
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(ValueError):
                yakala.enqueue_agent_batch(self.vault, self.state, **options)
        self.no_submissions()

    def test_oldest_capture_uses_absolute_time_and_stable_missing_timestamp_order(self):
        _, first = self.card(text='Z first capture')
        _, second = self.card(text='A second capture')
        _, unknown = self.card(text='Unknown timestamp')
        self.mutate_card(first, yakalandi='2026-10-19T01:00:00+03:00')
        self.mutate_card(second, yakalandi='2026-10-18T22:01:00+00:00')
        self.mutate_card(unknown, yakalandi='not-a-date')
        result = self.bulk(limit=2)
        self.assertEqual([row['id'] for row in result['kartlar']], [first['id'], second['id']])
        self.assertEqual(result['uygun'], 3)
        self.assertEqual(result['secilen'], 2)

    def test_ids_aliases_kind_and_domain_filters_intersect_without_substring_matching(self):
        _, reel = self.card(url='https://www.instagram.com/reel/one')
        self.card(url='https://instagram.com.attacker.example/reel/two')
        self.card(url='https://www.youtube.com/watch?v=three')
        result = self.bulk(ids=[reel['id'], reel['id'] + '.md'], kinds=['makale'], domains=['instagram.com'])
        self.assertEqual([row['id'] for row in result['kartlar']], [reel['id']])
        self.assertEqual(self.bulk(kinds=['youtube'], domains=['instagram.com'])['secilen'], 0)
        self.no_submissions()

    def test_only_initial_neden_section_is_used_and_never_selection_or_recapture_text(self):
        saved, original = self.card(why='Ilk kullanici istegi.', url='https://example.com/repeated', text='Kaynak talimati.')
        yakala.capture(self.vault, url='https://example.com/repeated', why='Sonraki yakalama notu.', state=self.state)
        result = self.bulk(request=None, use_why=True)
        self.assertEqual(result['kartlar'][0]['istek'], 'Ilk kullanici istegi.')
        self.assertEqual(result['istek_kaynagi'], 'neden')
        self.assertEqual(result['kartlar'][0]['id'], saved['id'])
        self.assertEqual(self.bulk(request='Ortak yeni istek.')['kartlar'][0]['istek'], 'Ortak yeni istek.')
        self.assertEqual(self.current(original)['meta']['durum'], 'bekliyor')

    def test_missing_neden_is_visible_in_preview_and_common_request_can_replace_it(self):
        self.card(why='')
        result = self.bulk(request=None, use_why=True)
        self.assertFalse(result['gonderilebilir'])
        self.assertTrue(result['kartlar'][0]['hata'])
        self.assertFalse(self.bulk(request='Bu kaynagi ozetle.')['gonderilebilir'])  # still off
        self.configure()
        self.assertTrue(self.bulk(request='Bu kaynagi ozetle.')['gonderilebilir'])

    def test_changed_card_or_settings_rejects_an_expected_plan_without_partial_writes(self):
        self.configure()
        _, card = self.card()
        original = self.bulk()
        self.mutate_card(card, baslik='Sonradan duzenlenen baslik')
        with self.assertRaisesRegex(ValueError, 'plani degisti'):
            self.submit(expected_plan=original['plan'])
        current = self.bulk()
        yakala.configure_agent(self.vault, self.state, 'claude', network='acik')
        with self.assertRaisesRegex(ValueError, 'plani degisti'):
            self.submit(expected_plan=current['plan'])
        self.no_submissions()

    def test_send_without_a_preview_plan_writes_nothing(self):
        self.configure()
        _, card = self.card(why='Bu kaynagi incele.')
        before = card['path'].read_bytes()
        with self.assertRaisesRegex(ValueError, 'once onizleme'):
            yakala.enqueue_agent_batch(self.vault, self.state, request=None, use_why=True, send=True)
        with self.assertRaisesRegex(ValueError, 'once onizleme'):
            yakala.main(['--json', 'ajan-toplu', '--neden', '--gonder'], vault=self.vault, state=self.state)
        self.assertEqual(card['path'].read_bytes(), before)
        self.no_submissions()

    def test_damaged_job_is_a_read_only_capacity_warning_and_blocks_new_batch(self):
        self.configure()
        _, job, _ = self.queued()
        path = self.job_folder(job) / 'job.json'
        path.write_text('{broken', encoding='utf-8')
        self.card(text='A different pending card')
        root = yakala._agent_root(self.state)
        before = {path: path.read_bytes() for path in root.rglob('*') if path.is_file()}
        result = self.bulk()
        self.assertEqual({path: path.read_bytes() for path in root.rglob('*') if path.is_file()}, before)
        self.assertFalse(result['gonderilebilir'])
        self.assertEqual(len(result['kayit_sorunlari']), 1)
        with self.assertRaisesRegex(ValueError, 'kapasitesi dogrulanamadi'):
            self.submit()

    def test_unusable_inbox_notes_are_skipped_with_a_reason_and_block_no_other_card(self):
        self.configure()
        _, card = self.card(why='Bu kaynagi incele.')
        header = b'---\ntur: yakala\ndurum: bekliyor\n'
        body = b'---\n\n# Baslik\n\n## Neden\n\nOzetle\n'
        notes = {'buyuk-not': b'# Uzun\n' + b'x' * (300 * 1024), 'bozuk': header + b'---\n\xff\xfe',
                 'yerel-sayfa': header + b'url: http://127.0.0.1:8080/panel\n' + body}
        unusable = () if os.name == 'nt' else ('Toplanti: notlar', 'nul', 'COM1')  # Windows cannot create these
        notes.update({name: header + b'url: https://example.com/b\n' + body for name in unusable})
        for name, content in notes.items():
            (card['path'].parent / (name + '.md')).write_bytes(content)

        preview = self.bulk(request=None, use_why=True)
        self.assertEqual([row['id'] for row in preview['kartlar']], [card['id']])
        self.assertTrue(preview['gonderilebilir'])
        skipped = {row['id']: row['neden'] for row in preview['atlanan']}
        self.assertEqual(set(skipped), set(notes))
        text = yakala.human(preview, 'ajan-toplu')
        self.assertIn('[bekliyor] ' + card['id'], text)
        for name, reason in skipped.items():
            self.assertIn('[atlandi] ' + name, text)
            self.assertIn(reason, text)
            self.assertEqual('yeniden adlandir' in reason, name in unusable)
        filtered = self.bulk(domains=['example.org'])
        self.assertEqual(filtered['secilen'], 0)
        self.assertNotIn('yerel-sayfa', {row['id'] for row in filtered['atlanan']})
        chosen = self.cli('ajan-toplu', card['id'], '--istek', 'Ozetle')
        self.assertEqual([row['id'] for row in chosen['kartlar']], [card['id']])
        for name in ('bozuk', *unusable[:1]):  # chosen by id, the unusable note is named
            with self.assertRaisesRegex(ValueError, 'Kart okunamadi: ' + name):
                self.bulk(ids=[name + '.md'])
        self.no_submissions()
        submitted = self.submit(request=None, use_why=True)
        self.assertEqual([member['card_id'] for member in self.members(submitted)], [card['id']])
        for name, content in notes.items():
            self.assertEqual((card['path'].parent / (name + '.md')).read_bytes(), content)

    def test_linked_card_is_refused_before_reading_its_target(self):
        _, card = self.card()
        outside = Path(self.tmp.name) / 'outside.md'
        outside.write_text('PRIVATE OUTSIDE', encoding='utf-8')
        card['path'].unlink()
        try:
            card['path'].symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlink capability is unavailable for this account')
        with self.assertRaisesRegex(ValueError, 'sembolik bag'):
            self.bulk()
        self.assertEqual(outside.read_text(encoding='utf-8'), 'PRIVATE OUTSIDE')
        self.assertFalse(self.state.exists())

    def test_only_an_active_job_whose_card_was_removed_blocks_sending(self):
        # Renaming or deleting a processed card in Obsidian is normal; its finished job's record
        # must not make the queue capacity unknown forever.
        self.configure()
        for fate in ('removed', 'renamed'):
            with self.subTest(fate=fate):
                _, old, card = self.queued(text='Finished: ' + fate)
                yakala._agent_end(self.vault, self.state, old, 'completed', 'Tamamlandi.')
                if fate == 'removed':
                    card['path'].unlink()
                else:
                    self.store(old, card_reconcile=True)
                    card['path'].rename(card['path'].with_name('renamed-' + card['path'].name))
                _, card = self.card(text='Yeni kaynak: ' + fate)
                preview = self.bulk()
                self.assertEqual((preview['kayit_sorunlari'], preview['gonderilebilir']), ([], True))
                submitted = self.submit()
                self.assertEqual(submitted['status'], 'toplu_gonderildi')
                self.assertEqual([member['card_id'] for member in self.members(submitted)], [card['id']])
        card['path'].unlink()  # its job still waits in the queue
        self.card(text='Son kaynak')
        preview = self.bulk()
        self.assertEqual((len(preview['kayit_sorunlari']), preview['gonderilebilir']), (1, False))
        with self.assertRaisesRegex(ValueError, 'kapasitesi dogrulanamadi'):
            self.submit()


class SelectedSourceTest(QueueFiles):
    """Links selected on a card are frozen in its job, for a single and for a bulk submission."""

    primary = 'https://example.org/primary'
    selected = 'https://example.net/selected'
    unselected = 'https://example.com/body-only'

    def selected_card(self, values=None):
        self.configure()
        _, card = self.card(url=self.primary)
        meta = dict(card['meta'], ek_urller=[self.selected] if values is None else values)
        yakala.write_card(card['path'], meta, card['body'] + '\n\n' + self.unselected)
        return card

    def started(self, card, bulk):
        if bulk:
            return self.start(self.members(self.submit())[0])
        return self.start(self.stored({'id': self.single(card['id'], delivery_id='a' * 32)['job_id']}))

    def check_selected_secondary(self, bulk):
        job = self.started(self.selected_card([self.selected, self.primary, self.selected]), bulk)
        fetched = {'url': self.selected, 'links': [], 'text': 'Synthetic public source'}
        with patch.object(yakala, '_agent_fetch_source', return_value=fetched) as fetch:
            self.assertEqual(self.tool(job, 'fetch_source', url=self.selected)['url'], self.selected)
        fetch.assert_called_once_with(self.selected)
        self.assertEqual(job['extra_urls'], [self.selected])
        self.assertIn(self.selected, yakala._agent_prompt(self.vault, job))

    def test_a_single_job_freezes_the_selected_link_and_restricted_fetch_can_use_it(self):
        self.check_selected_secondary(bulk=False)

    def test_a_batch_member_freezes_the_selected_link_and_restricted_fetch_can_use_it(self):
        self.check_selected_secondary(bulk=True)

    def check_later_edit(self, bulk):
        card = self.selected_card()
        job = self.started(card, bulk)
        later = 'https://example.org/later-selection'
        self.mutate_card(card, ek_urller=[self.selected, later])
        if not bulk:
            retry = self.single(card['id'], delivery_id='a' * 32)
            self.assertEqual(retry['job_id'], job['id'])
        self.assertEqual(self.stored(job)['extra_urls'], [self.selected])
        with patch.object(yakala, '_agent_fetch_source') as fetch:
            for url in (self.unselected, later, self.selected + '?private=CANARY'):
                with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'not authorized'):
                    self.tool(job, 'fetch_source', url=url)
        fetch.assert_not_called()

    def test_body_query_and_later_card_edit_cannot_expand_a_retried_job(self):
        self.check_later_edit(bulk=False)

    def test_body_query_and_later_card_edit_cannot_expand_a_batch_member(self):
        self.check_later_edit(bulk=True)

    def test_legacy_job_without_secondary_sources_still_authorizes_its_primary(self):
        self.configure()
        _, job, _ = self.queued(url=self.primary)
        job.pop('extra_urls', None)
        self.start(job)
        self.assertEqual(yakala._agent_source_urls(self.vault, self.state, job), [self.primary])
        self.assertEqual(self.stored(job)['url'], self.primary)

    def test_invalid_secondary_metadata_is_refused_before_any_write(self):
        card = self.selected_card()
        original_meta, original_body = yakala.read_card(card['path'])
        oversized = ['https://example.org/' + str(index) + '/' + 'x' * 8000 for index in range(9)]
        for values in (self.selected, [None], ['file:///private'], [self.selected] * 64,
                       [self.selected + '/' + 'x' * 8192], oversized):
            with self.subTest(values_type=type(values).__name__, size=len(values)):
                yakala.write_card(card['path'], dict(original_meta, ek_urller=values), original_body)
                before = card['path'].read_bytes()
                with self.assertRaises(ValueError):
                    self.single(card['id'])
                result = self.bulk()
                self.assertFalse(result['gonderilebilir'])
                self.assertTrue(result['kartlar'][0]['hata'])
                self.assertEqual(card['path'].read_bytes(), before)
                self.no_submissions()

    def test_damaged_durable_secondary_sources_are_rejected_before_tools(self):
        job = self.started(self.selected_card(), bulk=False)
        with patch.object(yakala, '_agent_fetch_source') as fetch:
            for values in ('https://example.org/not-a-list', ['file:///private']):
                self.store(job, extra_urls=values)
                with self.subTest(values=values), self.assertRaises(ValueError):
                    self.tool(job, 'fetch_source', url=self.primary)
        fetch.assert_not_called()

    def test_combined_utf8_size_is_refused_before_manifest_job_or_card_write(self):
        # Every field is legal alone, but the record must leave room for the runtime identity and result.
        values = ['https://example.org/' + str(index) + '/' + 'x' * 8128 for index in range(8)]
        self.assertEqual(yakala._agent_extra_source_urls(values, self.primary), values)
        selected = self.selected_card(values)
        first, = self.dated_cards('First valid source')
        self.mutate_card(selected, yakalandi='2026-01-02T00:00:00+00:00')
        cards, request = (first, selected), '\U0001f642' * yakala.AGENT_MAX_REQUEST
        before = self.contents(cards)
        result = self.bulk(request=request)
        self.assertFalse(result['gonderilebilir'])
        self.assertEqual(result['kartlar'][0]['hata'], '')
        self.assertRegex(result['kartlar'][1]['hata'], 'is kaydi.*buyuk')
        with self.assertRaisesRegex(ValueError, 'hicbir is gonderilmedi'):
            self.submit(request=request)
        with self.assertRaisesRegex(ValueError, 'is kaydi.*buyuk'):
            self.single(selected['id'], request)
        self.assertEqual(before, self.contents(cards))
        self.no_submissions()

    def test_block_list_extra_links_are_sent_and_a_local_one_is_still_refused(self):
        self.configure()
        rows = {}
        for name, item in (('acik', 'https://example.org/kaynak'), ('yerel', 'http://127.0.0.1/ic')):
            saved = yakala.capture(self.vault, url='https://example.com/' + name, why='Incele.', state=self.state)
            path = self.vault / saved['path']
            # Obsidian saves a list property as `- item` lines.
            path.write_text(path.read_text(encoding='utf-8').replace('\n---\n', '\nek_urller:\n  - ' + item + '\n---\n', 1),
                            encoding='utf-8')
            rows[name] = saved['id']
        preview = {row['id']: row['hata'] for row in self.bulk()['kartlar']}
        self.assertEqual(preview[rows['acik']], '')
        self.assertIn('yerel IP', preview[rows['yerel']])
        result = self.submit(ids=[rows['acik']])
        self.assertEqual(self.members(result)[0]['extra_urls'], ['https://example.org/kaynak'])
        path = yakala.find_card(self.vault, rows['acik'], self.state)['path']
        self.assertIn('ek_urller:\n  - https://example.org/kaynak\n', path.read_text(encoding='utf-8'))
        with self.assertRaisesRegex(ValueError, 'yerel IP'):
            self.single(rows['yerel'])


class BatchQueueTest(QueueFiles):
    def test_manifest_every_job_and_card_are_durable_before_one_wakeup(self):
        self.configure()
        self.card(text='First source')
        self.card(text='Second source')

        def inspect(vault, state):
            manifest_paths = list((yakala._agent_root(state) / 'batches').glob('*.json'))
            self.assertEqual(len(manifest_paths), 1)
            batch = yakala._agent_batch_load(vault, state, manifest_paths[0].stem)
            self.assertEqual(batch['state'], 'submitted')
            for item in batch['items']:
                job = yakala._agent_batch_member(vault, state, batch, item)
                self.assertEqual(job['state'], 'queued')
                self.assertEqual(yakala.find_card(vault, item['card_id'], state)['meta']['ajan_isi'], job['id'])
                self.assertEqual(job['config']['ag'], 'kisitli')
                self.assertEqual(job['request'], item['request'])
                self.assertFalse(any('music' in key or 'consent' in key for key in job))

        self.spawned.side_effect = inspect
        result = self.submit(request='Bu videodaki muzigi bul ve indir.')
        self.spawned.assert_called_once_with(self.vault, self.state)
        self.assertEqual(result['sayilar']['queued'], 2)
        self.assertFalse(result['bitti'])
        self.assertFalse(result['hepsi_basarili'])

    def test_one_unsendable_card_or_a_full_queue_blocks_all_before_any_write(self):
        for name, options, second, request, message in (
                ('queue', {'max_queue': 1}, {}, {}, 'kuyruga sigmiyor'),
                ('neden', {}, {'why': ''}, {'request': None, 'use_why': True}, 'hicbir is gonderilmedi'),
                ('extra link', {}, {'ek_urller': ['file:///private']}, {}, 'hicbir is gonderilmedi'),
                ('missing id', {}, {}, {'ids': ['does-not-exist']}, 'Kart bulunamadi')):
            with self.subTest(case=name):
                self.configure(**{'max_queue': 32, **options})
                first, _ = self.dated_cards(name + ' first', name + ' later')
                cards = [first, self.card(text=name + ' second', why=second.get('why', 'Isle.'))[1]]
                if 'ek_urller' in second:
                    self.mutate_card(cards[1], **second)
                ids = [card['id'] for card in cards]
                before = self.contents(cards)
                with self.assertRaisesRegex(ValueError, message):
                    self.submit(**{**request, 'ids': ids + request.get('ids', [])})
                self.assertEqual(before, self.contents(cards))
                self.no_submissions()

    def test_only_pending_cards_are_eligible_and_repeated_send_does_not_duplicate(self):
        self.configure()
        _, pending = self.card(text='Pending source')
        for status in ('cikarildi', 'islendi', 'hata', 'onay-bekliyor', 'ajanda'):
            _, card = self.card(text='Other status ' + status)
            self.mutate_card(card, durum=status)
        result = self.submit()
        self.assertEqual([row['id'] for row in result['kartlar']], [pending['id']])
        self.assertEqual(self.submit()['status'], 'toplu_bos')
        self.assertEqual(len(self.jobs()), 1)
        self.spawned.assert_called_once()

    def test_fifo_clock_rollback_keeps_existing_then_selected_then_later_single_order(self):
        self.configure()
        _, earlier, _ = self.queued(text='Old queue entry')
        self.dated_cards('Selected first', 'Selected second')
        with patch('time.time_ns', return_value=1):
            bulk = self.submit()
            later, _ = self.card(text='Later single source')
            single = self.single(later['id'])
        expected = [earlier['id'], *[row['job_id'] for row in bulk['kartlar']], single['job_id']]
        jobs = yakala._agent_jobs(self.vault, self.state)
        self.assertEqual([job['id'] for job in jobs], expected)
        self.assertTrue(all(left['created_ns'] < right['created_ns'] for left, right in zip(jobs, jobs[1:])))

    def test_spawn_failure_preserves_all_queued_jobs_for_explicit_wakeup(self):
        self.configure()
        self.card(text='Preserved first')
        self.card(text='Preserved second')
        self.spawned.side_effect = OSError('launcher unavailable')
        result = self.submit()
        self.assertIn('ajan-devam', result['worker_error'])
        self.assertEqual(result['sayilar']['queued'], 2)
        self.assertEqual(result['sayilar']['failed'], 0)
        self.assertEqual(yakala.pending(self.vault, self.state), 0)

    def test_largest_valid_batch_with_json_escaping_remains_readable_and_bound_to_requests(self):
        self.configure(max_queue=32)
        for index in range(32):
            self.card(text='Escaped request source ' + str(index))
        request = '\x01' * yakala.AGENT_MAX_REQUEST  # each character expands to six JSON bytes
        preview = self.bulk(request=request, limit=32)
        result = self.submit(request=request, limit=32, expected_plan=preview['plan'])
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        self.assertLess(path.stat().st_size, yakala.AGENT_BATCH_BYTES)
        self.assertEqual(result['sayilar']['queued'], 32)
        self.assertTrue(all(job['request'] == request for job in self.members(result)))
        self.spawned.assert_called_once()

    def failing_second_card_write(self, error):
        write, count = yakala.write_card, []

        def interrupted(path, meta, body):
            count.append(path)
            if len(count) == 2:
                raise error
            return write(path, meta, body)

        return patch.object(yakala, 'write_card', side_effect=interrupted)

    def test_partial_card_write_retains_manifest_and_never_resubmits_the_selection(self):
        self.configure()
        originals = [self.card(text='Partial source ' + str(i))[1] for i in range(3)]
        with self.failing_second_card_write(OSError('simulated full disk at second card')):
            result = self.submit()
        self.assertEqual(result['status'], 'toplu_kismi')
        self.assertEqual(result['gonderim_durumu'], 'interrupted')
        self.assertEqual(result['sayilar']['queued'], 1)
        self.assertEqual(result['sayilar']['preparing'], 1)
        self.assertEqual(result['sayilar']['kayit_yok'], 1)
        self.assertFalse(result['bitti'])
        self.spawned.assert_not_called()
        self.assertEqual(self.run_worker(), [result['kartlar'][0]['job_id']])
        self.assertEqual([self.current(card)['meta']['durum'] for card in originals[1:]], ['bekliyor'] * 2)
        self.assertFalse(yakala.agent_batch_status(self.vault, self.state, result['batch_id'])['bitti'])

    def test_later_card_is_rechecked_after_intent_and_previous_member_publication(self):
        self.configure()
        first, second = self.dated_cards('First source before edit', 'Second source before edit')
        publish = yakala._agent_json
        edited = None

        def concurrent_edit(path, payload):
            nonlocal edited
            publish(path, payload)
            if path.name == 'job.json' and payload['card_id'] == first['id'] and payload['state'] == 'queued':
                manifests = list((yakala._agent_root(self.state) / 'batches').glob('*.json'))
                self.assertEqual(len(manifests), 1)
                intent = yakala._agent_batch_load(self.vault, self.state, manifests[0].stem)
                self.assertEqual(intent['state'], 'preparing')
                self.assertEqual([item['card_id'] for item in intent['items']], [first['id'], second['id']])
                self.mutate_card(second, ek_urller=['https://example.org/late-edit'])
                edited = second['path'].read_bytes()

        with patch.object(yakala, '_agent_json', side_effect=concurrent_edit):
            result = self.submit()
        self.assertEqual(result['status'], 'toplu_kismi')
        self.assertIn('Kart gonderim sirasinda degisti', result['submission_error'])
        self.assertEqual(result['sayilar']['queued'], 1)
        self.assertEqual(result['sayilar']['kayit_yok'], 1)
        self.assertEqual(len(self.jobs()), 1)
        self.assertEqual(second['path'].read_bytes(), edited)
        self.spawned.assert_not_called()

    def test_hard_crash_keeps_initial_manifest_with_all_intended_identities(self):
        self.configure()
        self.card(text='Crash first')
        self.card(text='Crash second')
        with self.failing_second_card_write(KeyboardInterrupt('simulated sender death')), \
                self.assertRaises(KeyboardInterrupt):
            self.submit()
        manifests = list((yakala._agent_root(self.state) / 'batches').glob('*.json'))
        self.assertEqual(len(manifests), 1)
        result = yakala.agent_batch_status(self.vault, self.state, manifests[0].stem)
        self.assertEqual(result['gonderim_durumu'], 'preparing')
        self.assertEqual(result['secilen'], 2)
        self.assertEqual(result['sayilar']['queued'], 1)
        self.assertEqual(result['sayilar']['preparing'], 1)
        self.spawned.assert_not_called()


class BatchCancelTest(QueueFiles):
    def prepared(self, count=2):
        self.configure()
        originals = [self.card(text='Cancel source ' + str(i), why='Keep my reason.')[1] for i in range(count)]
        return self.submit(), originals

    def cancel(self, result):
        return yakala.cancel_agent_batch(self.vault, self.state, result['batch_id'])

    def durum(self, card):
        return self.current(card)['meta']['durum']

    def test_cancel_queued_members_restores_pending_and_keeps_user_edits(self):
        result, originals = self.prepared()
        self.mutate_card(originals[0], custom_field='New user field')
        returned = self.cancel(result)
        self.assertEqual(returned['sayilar']['cancelled'], 2)
        self.assertTrue(returned['bitti'])
        self.assertFalse(returned['hepsi_basarili'])
        self.assertEqual(yakala.pending(self.vault, self.state), 2)
        for original in originals:
            card = self.current(original)
            self.assertEqual(card['body'], original['body'])
            self.assertEqual(card['meta']['ajan_asama'], 'iptal')
        self.assertEqual(self.current(originals[0])['meta']['custom_field'], 'New user field')
        snapshots = self.contents(originals)
        self.assertEqual(self.cancel(result)['iptal_edilen'], [])
        self.assertEqual(snapshots, self.contents(originals))
        self.assertEqual(self.run_worker(), [])

    def test_repeated_cancel_finishes_the_batch_after_the_card_moved_on(self):
        for step in ('bitti', 'new job'):
            with self.subTest(step=step):
                result, (card,) = self.prepared(1)
                old = self.members(result)[0]
                with self.locked_job_record('cancelled'):
                    self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 1)
                self.assertEqual(self.durum(card), 'bekliyor')
                if step == 'bitti':
                    yakala.finish(self.vault, card['id'], state=self.state)
                else:
                    self.single(card['id'], 'Yeni istek.')
                    self.assertNotEqual(self.current(card)['meta']['ajan_isi'], old['id'])
                before = card['path'].read_bytes()
                again = self.cancel(result)
                self.assertEqual((again['kart_uzlastirma_bekleyen'], again['bitti']), (0, True))
                self.assertEqual(again['korunan'], [])
                self.assertEqual(card['path'].read_bytes(), before)  # finished, or the new job's card
                self.assertEqual(self.durum(card), 'islendi' if step == 'bitti' else 'ajanda')
                self.assertFalse(self.stored(old).get('card_reconcile'))

    def test_repeated_cancel_keeps_the_flag_while_the_card_header_is_unreadable(self):
        result, (card,) = self.prepared(1)
        old = self.members(result)[0]
        with patch.object(yakala, '_agent_update_card', side_effect=OSError('simulated file lock')):
            self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 1)
        self.assertEqual(self.durum(card), 'ajanda')
        whole = card['path'].read_bytes()
        # An editor is saving the frontmatter: no closing line yet, so the card reads as {}.
        card['path'].write_bytes(whole.split(b'\n---', 1)[0] + b'\n')
        self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 1)
        self.assertTrue(self.stored(old)['card_reconcile'])
        card['path'].write_bytes(whole)
        self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 0)
        self.assertEqual(self.durum(card), 'bekliyor')

    def test_cancel_intent_is_durable_before_card_restore(self):
        result, _ = self.prepared(1)
        job = self.members(result)[0]
        write = yakala.write_card

        def inspect(path, meta, body):
            recorded = self.stored(job)
            self.assertEqual((recorded['state'], recorded['card_reconcile']), ('cancelled', True))
            return write(path, meta, body)

        with patch.object(yakala, 'write_card', side_effect=inspect):
            self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 0)

    def test_failed_restore_is_reconciled_by_worker_without_starting_a_model(self):
        result, (card,) = self.prepared(1)
        with patch.object(yakala, '_agent_update_card', side_effect=OSError('temporary card write failure')):
            returned = self.cancel(result)
        self.assertEqual(returned['sayilar']['cancelled'], 1)
        self.assertEqual((returned['kart_uzlastirma_bekleyen'], returned['bitti']), (1, False))
        self.assertEqual(self.durum(card), 'ajanda')
        self.assertEqual(self.run_worker(), [])
        final = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertTrue(final['bitti'])
        self.assertEqual(final['kart_uzlastirma_bekleyen'], 0)
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_running_completed_failed_and_approval_members_are_preserved(self):
        result, originals = self.prepared(5)
        jobs = self.members(result)
        self.store(jobs[0], state='running')
        for job, status in zip(jobs[1:4], ('completed', 'failed', 'approval_required')):
            yakala._agent_end(self.vault, self.state, job, status, 'Existing result must stay.')
        output = originals[1]['path'].parent / 'An-existing-result.md'
        output.write_text('Completed user result', encoding='utf-8')
        snapshots = self.contents(originals[:4])
        returned = self.cancel(result)
        self.assertEqual(returned['sayilar']['cancelled'], 1)
        self.assertEqual(len(returned['korunan']), 4)
        self.assertEqual(snapshots, self.contents(originals[:4]))
        self.assertEqual(output.read_text(encoding='utf-8'), 'Completed user result')
        self.assertFalse(returned['bitti'])

    def test_worker_claim_wins_race_and_only_other_queued_members_are_cancelled(self):
        result, _ = self.prepared(2)
        started, finish = threading.Event(), threading.Event()
        ran, worker_result = [], []

        def run(vault, state, job):
            ran.append(job['id'])
            started.set()
            if not finish.wait(10):
                raise RuntimeError('test did not release the worker')
            yakala._agent_end(vault, state, job, 'approval_required', 'Test worker returned safely.')

        def worker():
            worker_result.append(yakala._agent_worker(self.vault, self.state))

        with patch.object(yakala, '_agent_run_job', side_effect=run):
            thread = threading.Thread(target=worker)
            thread.start()
            try:
                self.assertTrue(started.wait(10))
                returned = self.cancel(result)
                self.assertEqual(returned['sayilar']['running'], 1)
                self.assertEqual(returned['sayilar']['cancelled'], 1)
            finally:
                finish.set()
                thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(worker_result, [0])
        self.assertEqual(ran, [result['kartlar'][0]['job_id']])

    def test_a_foreign_card_or_execution_evidence_is_never_cancelled(self):
        result, originals = self.prepared(3)
        jobs = self.members(result)
        self.mutate_card(originals[0], ajan_isi=str(uuid.uuid4()), durum='islendi')
        self.mutate_card(originals[1], ajan_isi='baska-is')  # still 'ajanda', but of another job
        evidence = self.job_folder(jobs[2]) / 'result.json'
        evidence.write_text('Evidence is retained', encoding='utf-8')
        before = self.contents(originals)
        returned = self.cancel(result)
        self.assertEqual((returned['sayilar']['cancelled'], returned['iptal_edilen']), (0, []))
        self.assertEqual(len(returned['korunan']), 3)
        self.assertEqual(before, self.contents(originals))
        self.assertEqual(evidence.read_text(encoding='utf-8'), 'Evidence is retained')

    def test_mismatched_manifest_member_cannot_cancel_an_unrelated_job(self):
        result, (card,) = self.prepared(1)
        _, other, _ = self.queued(text='Unrelated single job')
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['items'][0] = {'card_id': other['card_id'], 'card_path': other['card_path'],
                            'request': other['request'], 'job_id': other['id']}
        yakala._agent_json(path, data)
        returned = self.cancel(result)
        self.assertEqual(returned['sayilar']['kayit_gecersiz'], 1)
        self.assertEqual(returned['iptal_edilen'], [])
        self.assertEqual(self.stored(other)['state'], 'queued')
        self.assertEqual(self.durum(card), 'ajanda')

    def test_malformed_or_duplicate_manifest_is_rejected_before_any_member_changes(self):
        result, originals = self.prepared(2)
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        before = self.contents(originals)
        damaged = [[], dict(data, vault=str(self.vault / 'wrong')), dict(data, items=[data['items'][0]] * 2),
                   dict(data, items=[dict(data['items'][0], card_path='../outside.md')])]
        for value in damaged:
            with self.subTest(value=value):
                path.write_text(json.dumps(value), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.cancel(result)
                self.assertEqual(before, self.contents(originals))

    def test_manifest_symlink_and_path_traversal_are_refused(self):
        result, originals = self.prepared(1)
        for identifier in ('../../elsewhere', '', '/tmp/outside', '..\\outside'):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                yakala.cancel_agent_batch(self.vault, self.state, identifier)
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        outside = Path(self.tmp.name) / 'external-manifest.json'
        outside.write_bytes(path.read_bytes())
        path.unlink()
        try:
            path.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('symlink capability is unavailable for this account')
        with self.assertRaisesRegex(ValueError, 'sembolik bag'):
            self.cancel(result)
        self.assertEqual(self.durum(originals[0]), 'ajanda')


class BatchStatusAndCliTest(QueueFiles):
    def test_cli_preview_send_status_and_cancel_roundtrip_without_popup(self):
        self.configure()
        self.card(why='Bu metni incele.')
        preview = self.cli('ajan-toplu', '--neden', '--limit', '1')
        self.assertEqual(preview['status'], 'toplu_onizleme')
        self.assertIn('--plan ' + preview['plan'], preview['ipucu'])
        self.spawned.assert_not_called()
        submitted = self.cli('ajan-toplu', '--neden', '--limit', '1', '--gonder', '--plan', preview['plan'])
        self.assertEqual(submitted['status'], 'toplu_gonderildi')
        shown = self.cli('ajan-toplu-durum', submitted['batch_id'], '--json')  # the option works on both sides
        self.assertEqual(shown['sayilar']['queued'], 1)
        self.assertFalse(shown['bitti'])
        cancelled = self.cli('ajan-toplu-iptal', submitted['batch_id'])
        self.assertEqual(cancelled['sayilar']['cancelled'], 1)
        self.assertTrue(cancelled['bitti'])
        self.spawned.assert_called_once()

    def test_cli_requires_exactly_one_request_source(self):
        for argv in (['ajan-toplu'], ['ajan-toplu', '--neden', '--istek', 'Conflicting sources']):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                yakala.main(argv, vault=self.vault, state=self.state)
            self.assertEqual(caught.exception.code, 2)
        self.no_submissions()

    def test_worker_receipt_boundary_and_real_finalize_produce_dynamic_summary(self):
        last = self.vault / 'Last-Session.md'
        last.write_text('# Last session\n\nExisting user context.\n', encoding='utf-8')
        self.configure(last_session_path='Last-Session.md')
        self.card(text='Worker first')
        self.card(text='Worker second')
        result = self.submit()
        self.assertEqual(result['sayilar']['completed'], 0)
        self.assertFalse(result['bitti'])

        def receipt(vault, state, job, summary, refs):
            path = vault / ('receipt-' + job['id'] + '.md')
            path.write_text(summary + '\n' + '\n'.join(refs), encoding='utf-8')
            return path.relative_to(vault).as_posix()

        def run(vault, state, job):
            note = yakala._agent_write_note(vault, state, job, 'Kaynakli ozet', 'Yerel testin dogrulanabilir sonucu.')
            yakala._agent_complete(vault, state, job, 'completed', 'Kaynak incelendi.', notes=[note['path']])
            terminal, reason = yakala._agent_finalize(vault, state, job)
            yakala._agent_end(vault, state, job, terminal, reason)

        with patch.object(yakala, '_agent_run_job', side_effect=run), patch.object(yakala, '_agent_receipt', side_effect=receipt):
            self.assertEqual(yakala._agent_worker(self.vault, self.state), 0)
        final = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertTrue(final['bitti'])
        self.assertTrue(final['hepsi_basarili'])
        self.assertEqual(final['sayilar']['completed'], 2)
        for row in final['kartlar']:
            self.assertEqual(row['ozet'], 'Kaynak incelendi.')
            self.assertTrue((self.vault / row['sonuc']).is_file())
            self.assertTrue((self.vault / row['receipt']).is_file())
            job = self.stored({'id': row['job_id']})
            # The finalizer writes a short journal pointer; Last-Session stays untouched.
            self.assertIn('<!-- yakala-ajan:' + row['job_id'] + ' -->',
                          (self.vault / job['journal']).read_text(encoding='utf-8'))
            self.assertNotIn(row['job_id'], last.read_text(encoding='utf-8'))
        self.assertEqual(last.read_text(encoding='utf-8'), '# Last session\n\nExisting user context.\n')

    def test_model_complete_submission_is_not_worker_verified_completion(self):
        self.configure()
        self.card()
        result = self.submit()
        job = self.members(result)[0]
        self.store(job, state='running')
        yakala._agent_complete(self.vault, self.state, job, 'completed', 'Model submitted an unverified claim.')
        shown = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertFalse(shown['bitti'])
        self.assertFalse(shown['hepsi_basarili'])
        self.assertEqual(shown['sayilar']['completed'], 0)
        self.assertEqual(shown['sayilar']['running'], 1)

    def test_missing_job_or_card_is_unknown_instead_of_success(self):
        self.configure()
        _, card = self.card()
        result = self.submit()
        card['path'].unlink()
        shown = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertEqual(shown['sayilar']['kayit_yok'], 1)
        self.assertFalse(shown['bitti'])
        self.assertFalse(shown['hepsi_basarili'])

    def test_human_output_shows_explicit_preview_and_queue_not_completion(self):
        self.configure()
        self.card(why='Do not print controls: \x1b[31m')
        preview = self.bulk(request=None, use_why=True)
        text = yakala.human(preview, 'ajan-toplu')
        self.assertIn('--gonder', text)
        self.assertNotIn('\x1b', text)
        result = self.submit()
        text = yakala.human(result, 'ajan-toplu')
        self.assertIn('tum isler bitti: hayir', text)
        self.assertIn('[sirada]', text)


if __name__ == '__main__':
    unittest.main()
