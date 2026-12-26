"""Process generation, orphan revocation and independent POSIX deadline regressions.

No agent CLI, model or network request runs. POSIX integration tests create only
our own short-lived Python children and a sleeping grandchild in temporary paths.
"""
import contextlib
import ctypes as C
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import inherited_env
import v3_yakala_ajan_test as fixtures

yakala, simulated = fixtures.yakala, fixtures.simulated


class AgentProcessIdentityTest(unittest.TestCase):
    def test_current_native_process_identity_is_stable_and_requires_birth(self):
        identity = yakala._agent_process_identity(os.getpid())
        self.assertIsNotNone(identity)
        self.assertEqual(identity['pid'], os.getpid())
        self.assertTrue(yakala._agent_same_process(identity))
        self.assertFalse(yakala._agent_same_process(dict(identity, birth=identity['birth'] + '-old')))
        self.assertFalse(yakala._agent_same_process({'pid': os.getpid()}))

    def test_invalid_pids_never_reach_an_os_api(self):
        for pid in (None, True, False, 0, -1, '123', 2 ** 31):
            with self.subTest(pid=pid), patch.object(yakala.os, 'kill') as kill:
                self.assertIsNone(yakala._agent_process_identity(pid))
                kill.assert_not_called()

    def test_procfs_start_time_identifies_only_a_live_process(self):
        boot = '00000000-0000-0000-0000-000000000001'
        fields = ' ' + ' '.join(['0'] * 18 + ['998877'] + ['0'] * 3)
        live = {'pid': 123, 'kind': 'linux-starttime', 'birth': '998877', 'boot': boot}
        # Termux reports 'android' since Python 3.13; its kernel serves the same procfs fields.
        for platform in ('linux', 'android'):
            for start, expected in (('123 (odd ) process\n(name)) R', live), ('123 (dead) Z', None)):
                def read(path, **_):
                    return boot if Path(path).name == 'boot_id' else start + fields  # Windows paths use backslashes

                with self.subTest(platform=platform, start=start), simulated('posix', platform), \
                        patch.object(Path, 'read_text', read):
                    self.assertEqual(yakala._agent_process_identity(123), expected)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Real Linux procfs race')
    def test_linux_process_reaped_after_stat_open_is_absent(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=inherited_env())
        def close_process():
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)

        self.addCleanup(close_process)
        identity = yakala._agent_process_identity(process.pid)
        self.assertIsNotNone(identity)
        original_open = Path.open
        stat_path = Path('/proc', str(process.pid), 'stat')
        opened = []

        def open_then_reap(path, *args, **kwargs):
            stream = original_open(path, *args, **kwargs)
            if path == stat_path:
                opened.append(stream)
                process.kill()  # Our live Popen, not a PID recovered from state.
                process.wait(timeout=5)
            return stream

        # Preserve the real procfs descriptor: reading it after the process exits
        # raises ESRCH, unlike opening the now-missing path (ENOENT).
        with patch.object(Path, 'open', open_then_reap):
            self.assertFalse(yakala._agent_same_process(identity))
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].closed)

    def test_linux_unreadable_identity_is_not_mistaken_for_absent(self):
        for error in (PermissionError('denied'), OSError('io failure')):
            with self.subTest(error=type(error).__name__), simulated('posix', 'linux'), \
                    patch.object(Path, 'read_text', side_effect=error), self.assertRaises(type(error)):
                yakala._agent_process_identity(123)

    def test_linux_mismatched_pid_namespace_is_refused(self):
        with simulated('posix', 'linux'), self.assertRaises(OSError), \
                patch.object(Path, 'read_text', return_value='321 (foreign) R ' + '0 ' * 25):
            yakala._agent_process_identity(123)

    @contextlib.contextmanager
    def windows_kernel(self, handle, wait=None):
        kernel = types.SimpleNamespace(OpenProcess=Mock(return_value=handle),
                                      WaitForSingleObject=Mock(return_value=wait),
                                      GetProcessTimes=Mock(), CloseHandle=Mock())
        with simulated('nt', 'win32'), patch.object(C, 'WinDLL', return_value=kernel, create=True):
            yield kernel

    def test_windows_birth_and_liveness_are_read_from_one_owned_handle(self):
        def times(handle, created, *_):
            self.assertEqual(handle, 321)
            created._obj.value = 987654321
            return 1

        with self.windows_kernel(321, wait=258) as kernel:
            kernel.GetProcessTimes.side_effect = times
            self.assertEqual(yakala._agent_process_identity(123),
                             {'pid': 123, 'kind': 'windows-filetime', 'birth': '987654321'})
        kernel.OpenProcess.assert_called_once_with(0x101000, False, 123)
        kernel.CloseHandle.assert_called_once_with(321)

    def test_windows_exited_process_even_exit_code_259_is_not_live(self):
        with self.windows_kernel(321, wait=0) as kernel:
            self.assertIsNone(yakala._agent_process_identity(123))
        kernel.GetProcessTimes.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(321)

    def test_windows_access_denied_is_ambiguous_not_an_absent_process(self):
        with self.windows_kernel(None) as kernel, self.assertRaises(OSError), \
                patch.object(C, 'get_last_error', return_value=5, create=True):
            yakala._agent_process_identity(123)
        kernel.CloseHandle.assert_not_called()

    def test_darwin_proc_bsdinfo_layout_and_birth(self):
        def info(pid, flavor, arg, address, length):
            self.assertEqual((pid, flavor, arg, length), (123, 3, 0, 136))
            address._obj.pid, address._obj.status = pid, 2
            address._obj.start_sec, address._obj.start_usec = 1700000000, 998877
            return length

        library = types.SimpleNamespace(proc_pidinfo=Mock(side_effect=info))
        with simulated('posix', 'darwin'), patch.object(C, 'CDLL', return_value=library):
            self.assertEqual(yakala._agent_process_identity(123),
                             {'pid': 123, 'kind': 'darwin-starttime', 'birth': '1700000000:998877'})

    def test_darwin_short_struct_read_fails_closed(self):
        library = types.SimpleNamespace(proc_pidinfo=Mock(return_value=128))
        with simulated('posix', 'darwin'), patch.object(C, 'CDLL', return_value=library), self.assertRaises(OSError):
            yakala._agent_process_identity(123)


class AgentOrphanRecoveryTest(fixtures.AgentFiles):
    def test_cli_lifetime_budget_starts_after_preflight(self):
        self.configure(timeout_seconds=30)
        _, job, _ = self.queued()
        clock = [0]
        owned = fixtures.owned_cli()
        owned.process.pid = os.getpid()

        def preflight(*_):
            clock[0] = 125000000000  # several slow, independently bounded discovery probes
            return []

        with patch.object(yakala, '_agent_executable', return_value=['fake-cli']), \
                patch.object(yakala, '_agent_preflight', side_effect=preflight), \
                patch.object(yakala, '_agent_owned_process', return_value=owned), \
                patch('time.monotonic_ns', side_effect=lambda: clock[0]):
            yakala._agent_run_job(self.vault, self.state, job)
        saved = yakala._agent_load_job(self.vault, self.state, job['id'])
        self.assertEqual(saved['runtime_deadline_ns'], 155000000000)

    def recover(self, identity, *, identity_lookup=None):
        self.configure()
        _, old, card = self.queued(text='Interrupted job')
        old.update(state='running', agent_pid=os.getpid(), worker_pid=os.getpid(),
                   worker_identity=yakala._agent_process_identity(os.getpid()),
                   runtime_deadline_ns=time.monotonic_ns() + 60000000000)
        if identity is not None:
            old['agent_identity'] = identity
        self.save_job(old)
        _, next_job, _ = self.queued(text='Next independent job')

        def run(vault, state, job):
            recovered = yakala._agent_load_job(vault, state, old['id'])
            self.assertEqual(recovered['state'], 'approval_required')
            with self.assertRaisesRegex(ValueError, 'not running'):
                yakala._agent_require_live_job(recovered)
            yakala._agent_end(vault, state, job, 'approval_required', 'Test complete.')

        with patch.object(yakala, '_agent_run_job', side_effect=run) as run_job, \
                patch.object(yakala, '_agent_process_identity', wraps=yakala._agent_process_identity,
                             side_effect=identity_lookup), \
                patch.object(yakala.os, 'kill') as kill, \
                patch.object(yakala.os, 'killpg', create=True) as killpg:
            self.assertEqual(yakala._agent_worker(self.vault, self.state), 0)
        kill.assert_not_called()
        killpg.assert_not_called()
        self.assertEqual([call.args[2]['id'] for call in run_job.call_args_list], [next_job['id']])
        recovered = yakala._agent_load_job(self.vault, self.state, old['id'])
        self.assertEqual(recovered['state'], 'approval_required')
        # The terminal state must still revoke tools after process metadata becomes
        # readable again, even while that stored worker generation is live.
        self.assertTrue(yakala._agent_same_process(recovered['worker_identity']))
        with self.assertRaisesRegex(ValueError, 'not running'):
            yakala._agent_require_live_job(recovered)
        self.assertEqual(yakala.release_agent_card(self.vault, self.state, card['id'])['status'], 'ajan_karti_serbest')
        return recovered

    def test_reused_agent_pid_never_blocks_queue_or_receives_signal(self):
        identity = yakala._agent_process_identity(os.getpid())
        self.recover(dict(identity, birth=identity['birth'] + '-old'))

    def test_legacy_pid_only_job_is_quarantined_without_rerun_or_signal(self):
        self.recover(None)

    def test_unqueryable_reused_agent_pid_is_quarantined_without_blocking_queue(self):
        identity = {'pid': os.getpid(), 'kind': 'windows-filetime', 'birth': 'old-process-generation'}
        recovered = self.recover(identity, identity_lookup=PermissionError(5, 'Access denied'))
        self.assertIn('surec kimligi dogrulanamadi', recovered['result_summary'])
        self.assertIn('kismi etkiler bilinmiyor', recovered['result_summary'])

    def test_guardian_identity_becoming_unreadable_during_wait_is_quarantined(self):
        identity = yakala._agent_process_identity(os.getpid())
        with patch('time.sleep') as sleep:
            recovered = self.recover(identity, identity_lookup=[identity, OSError('Process metadata unavailable')])
        sleep.assert_called_once_with(0.1)
        self.assertIn('surec kimligi dogrulanamadi', recovered['result_summary'])

    def test_reconciliation_follows_a_renamed_card_and_ends_for_a_deleted_one(self):
        self.configure()
        _, renamed_job, renamed = self.queued(text='Card renamed while agent was running')
        _, deleted_job, deleted = self.queued(text='Card deleted while agent was running')
        for job in (renamed_job, deleted_job):
            self.save_job(job, state='completed', result_summary='Agent completed successfully.', card_reconcile=True)
        new_path = renamed['path'].with_name('yeni-ad-' + renamed['path'].name)
        renamed['path'].rename(new_path)
        deleted['path'].unlink()
        self.assertEqual(yakala._agent_worker(self.vault, self.state), 0)
        self.assertFalse(yakala._agent_load_job(self.vault, self.state, renamed_job['id']).get('card_reconcile'))
        self.assertEqual(yakala.read_card(new_path)[0].get('durum'), 'islendi')
        orphan = yakala._agent_load_job(self.vault, self.state, deleted_job['id'], check_card=False)
        self.assertFalse(orphan.get('card_reconcile'))


class AgentCommandFiles(fixtures.AgentFiles):
    def cli(self, *argv):
        output = io.StringIO()
        with patch.object(yakala.sys, 'stdout', output):
            self.assertEqual(yakala.main(['--json', *argv], vault=self.vault, state=self.state), 0)
        return json.loads(output.getvalue())

    def worker(self):
        self.assertEqual(yakala.main(['_ajan-worker', '--state', str(self.state)],
                                     vault=self.vault, state=self.state), 0)

    def stop_without_client(self, error=FileNotFoundError('claude')):
        # No agent CLI: the real worker ends the job at once.
        with patch.object(yakala, '_agent_executable', side_effect=error):
            self.worker()


class AgentApprovalCountTest(AgentCommandFiles):
    def waiting(self):
        cards = self.cli('liste', '--durum', 'onay-bekliyor')['kartlar']
        return self.cli('ajan')['onay_bekliyor'], len(cards)

    def test_released_and_resent_approvals_leave_the_status_count(self):
        self.configure()
        _, _, card = self.queued()
        self.stop_without_client()
        self.assertEqual(self.waiting(), (1, 1))
        self.assertEqual(self.cli('ajan-serbest', card['id'])['status'], 'ajan_karti_serbest')
        self.assertEqual(self.waiting(), (0, 0))
        self.cli('ajan-gonder', card['id'], '--istek', 'Yeniden özetle.')
        self.stop_without_client()
        self.assertEqual(self.waiting(), (1, 1))
        self.cli('ajan-serbest', card['id'])
        self.assertEqual(self.waiting(), (0, 0))
        self.assertNotIn('onay', yakala.session_notice(self.vault, self.state))

    def test_approval_with_failed_card_write_is_still_counted(self):
        self.configure()
        _, job, card = self.queued()
        # The job record says approval_required; every result write to the card fails, so it stays ajanda.
        real = yakala._agent_update_card

        def locked(vault, job, status, *args, **kwargs):
            if status != 'ajanda':
                raise OSError('simulated file lock')
            return real(vault, job, status, *args, **kwargs)

        with patch.object(yakala, '_agent_update_card', side_effect=locked):
            self.stop_without_client()
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['state'], 'approval_required')
        self.assertEqual({row['id']: row['durum'] for row in self.cli('liste')['kartlar']}[card['id']], 'ajanda')
        status = self.cli('ajan')
        self.assertEqual((status['sirada'], status['calisiyor'], status['onay_bekliyor']), (0, 0, 1))

    def test_approval_in_a_previous_inbox_is_still_counted(self):
        self.configure()
        self.queued()
        self.stop_without_client()
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)
        moved = self.cli('kur', '--kisayol-yok', '--klasor', 'Notlar/Yakala')
        self.assertEqual(moved['klasor'], 'Notlar/Yakala')
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)

    def test_renamed_waiting_card_is_counted_once(self):
        self.configure()
        _, _, card = self.queued()
        self.stop_without_client()
        card['path'].rename(card['path'].with_name('yeni-ad-' + card['path'].name))
        self.assertEqual(self.waiting(), (1, 1))

    def test_two_cards_for_one_renamed_job_are_not_counted(self):
        self.configure()
        _, _, card = self.queued()
        self.stop_without_client()
        renamed = card['path'].with_name('yeni-ad-' + card['path'].name)
        card['path'].rename(renamed)
        copy = renamed.with_name('kopya-' + card['path'].name)
        copy.write_bytes(renamed.read_bytes())
        self.assertEqual(self.waiting(), (0, 2))

    def test_many_unresolved_jobs_scan_the_inbox_once(self):
        self.configure()
        cards = []
        for index in range(6):
            _, _, card = self.queued(text='Kart ' + str(index))
            self.stop_without_client()
            cards.append(card['path'])
        for path in cards[:3]:
            path.unlink()  # removed by the user: an unresolved old approval job
        renamed = cards[3].with_name('yeni-ad-' + cards[3].name)
        cards[3].rename(renamed)  # one real approval, renamed
        twin = cards[4].with_name('yeni-ad-' + cards[4].name)
        cards[4].rename(twin)
        twin.with_name('kopya-' + cards[4].name).write_bytes(twin.read_bytes())  # two owners: not counted
        cards[5].rename(cards[5].with_name('yeni-ad-' + cards[5].name))
        cards[5].with_name('yeni-ad-' + cards[5].name).unlink()  # renamed, then removed
        inbox_dir = renamed.parent
        (inbox_dir / 'ilgisiz.md').write_bytes(
            b'---\ntur: "yakala"\ndurum: "ajanda"\najan_isi: ["baska-is"]\n---\n\nIlgisiz kart.\n')
        for index in range(5):
            self.card(text='Ilgisiz kaynak ' + str(index))
        reads = {}
        real = yakala.read_card

        def counted(path):
            key = Path(path).name
            reads[key] = reads.get(key, 0) + 1
            return real(path)

        listings = []
        real_iterdir = Path.iterdir

        def listed(folder):
            listings.append(folder)
            return real_iterdir(folder)

        with patch.object(yakala, 'read_card', side_effect=counted), patch.object(Path, 'iterdir', listed):
            self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)
        # Six unresolved jobs, one pass: one inbox listing, an unrelated card is read once,
        # the matched card at most twice.
        self.assertEqual(sum(folder == inbox_dir for folder in listings), 1)
        self.assertEqual(reads.get('ilgisiz.md'), 1)
        self.assertLessEqual(max(reads.values()), 2)
        self.assertLessEqual(sum(reads.values()), len(list(inbox_dir.glob('*.md'))) + 1)

    def test_deeply_nested_card_does_not_hide_a_renamed_approval(self):
        self.configure()
        _, _, own = self.queued(text='Kendi karti')
        self.stop_without_client()
        _, _, card = self.queued()
        self.stop_without_client()
        card['path'].rename(card['path'].with_name('yeni-ad-' + card['path'].name))
        # A frontmatter value nested past the JSON decoder's recursion limit (hand edit or a broken sync):
        # in an unrelated card, and in a job's own card at its recorded path. The card reader keeps such a
        # value as text, so the own card still counts as waiting for approval next to the renamed one.
        nested = b'baska: ' + b'[' * 100000 + b']' * 100000 + b'\n'
        (card['path'].parent / 'derin.md').write_bytes(b'---\ntur: "yakala"\n' + nested + b'---\n\nBozuk kart.\n')
        own['path'].write_bytes(own['path'].read_bytes().replace(b'\n---\n', b'\n' + nested + b'---\n', 1))
        # From Python 3.14 the decoder's depth limit follows the C stack size (this depth decodes under a large
        # `ulimit -s`), so the error is pinned here: the test checks the skip path, not the decoder's own limit.
        real_loads = json.loads

        def deep_limited(value, *args, **kwargs):
            if isinstance(value, (str, bytes)) and value.count('[' if isinstance(value, str) else b'[') > 1000:
                raise RecursionError('maximum recursion depth exceeded')
            return real_loads(value, *args, **kwargs)

        with patch.object(yakala.json, 'loads', deep_limited):
            self.assertEqual(self.cli('ajan')['onay_bekliyor'], 2)


class AgentBridgeLeaseTest(unittest.TestCase):
    setUp = fixtures.AgentBridgeFilesTest.setUp
    call = fixtures.AgentBridgeFilesTest.call
    protocol = fixtures.AgentBridgeFilesTest.protocol
    handshake = fixtures.AgentBridgeFilesTest.handshake

    def test_worker_pid_reuse_revokes_every_tool(self):
        identity = self.job['worker_identity']
        self.job['worker_identity'] = dict(identity, birth=identity['birth'] + '-old')
        for name, arguments in (
                ('read_note', {'path': 'AGENTS.md'}), ('search_notes', {'query': 'x'}),
                ('fetch_source', {'url': self.job['url']}), ('download', {'url': self.job['url'], 'filename': 'a.mp3'}),
                ('write_note', {'title': 'x', 'content': 'x'}), ('complete', {'status': 'completed', 'summary': 'x'})):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'araclar kapatildi'):
                self.call(name, **arguments)

    def test_expired_lease_closes_bridge_even_if_worker_still_lives(self):
        self.job['runtime_deadline_ns'] = time.monotonic_ns() - 1
        with self.assertRaisesRegex(ValueError, 'suresi gecersiz'):
            self.call('search_notes', query='x')

    def test_missing_legacy_owner_closes_before_any_capability_is_published(self):
        self.job.pop('worker_identity')
        output = io.StringIO()
        with patch.object(yakala.sys, 'stdout', output), self.assertRaises(ValueError):
            yakala._agent_mcp_main(self.vault, self.state, self.job['id'])
        self.assertEqual(output.getvalue(), '')

    def test_process_metadata_errors_close_bridge(self):
        for error in (PermissionError(5, 'Access denied'), OSError('Process metadata unavailable')):
            with self.subTest(error=type(error).__name__), \
                    patch.object(yakala, '_agent_process_identity', side_effect=error), \
                    self.assertRaisesRegex(ValueError, 'artik dogrulanamiyor'):
                self.call('search_notes', query='x')

    def test_existing_mcp_connection_stops_listing_tools_when_lease_expires(self):
        expired = dict(self.job, runtime_deadline_ns=time.monotonic_ns() - 1)
        with patch.object(yakala, '_agent_load_job', side_effect=[self.job, self.job, expired]):
            code, responses = self.protocol(self.handshake() + [{'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}])
        self.assertEqual(code, 1)
        self.assertIn('capabilities', responses[0]['result'])
        self.assertEqual(responses[1]['error']['code'], -32000)
        self.assertNotIn('tools', responses[1].get('result', {}))


class AgentLateReconcileTest(AgentCommandFiles):
    def durum(self, card_id):
        return {row['id']: row['durum'] for row in self.cli('liste')['kartlar']}[card_id]

    def test_late_reconcile_never_reverts_a_card_the_user_finished(self):
        for failure, ended, user_steps in (
                (FileNotFoundError('claude'), 'onay-bekliyor', (('ajan-serbest',), ('isle',), ('bitti',))),
                (RuntimeError('client crashed'), 'hata', (('bitti',),))):
            with self.subTest(ended=ended):
                self.configure()
                _, job, card = self.queued(text='Kart ' + ended)
                with self.reconcile_flag_stays():
                    self.stop_without_client(failure)
                self.assertEqual(self.durum(card['id']), ended)
                self.assertTrue(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])
                for step in user_steps:
                    self.cli(*step, card['id'])
                self.assertEqual(self.durum(card['id']), 'islendi')
                self.worker()  # any later Ctrl+Enter, ajan-gonder or ajan-devam wakes it
                self.assertEqual(self.durum(card['id']), 'islendi')
                self.assertFalse(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])

    def test_late_reconcile_never_reclaims_a_released_card_that_failed_again(self):
        self.configure()
        _, job, card = self.queued(text='Kart serbest')
        with self.reconcile_flag_stays():
            self.stop_without_client(RuntimeError('client crashed'))
        self.assertEqual(self.durum(card['id']), 'hata')
        self.assertTrue(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])
        self.cli('ajan-serbest', card['id'])
        with patch.object(yakala, 'extract', side_effect=OSError('source unreachable')):
            self.assertEqual(self.cli('isle', card['id'])['kartlar'][0]['durum'], 'hata')  # the user's own run
        before = card['path'].read_bytes()
        self.assertIn(b'kullaniciya-devredildi', before)
        with patch.object(yakala, '_agent_notify') as notify:
            self.worker()
        notify.assert_not_called()
        self.assertEqual(card['path'].read_bytes(), before)
        self.assertFalse(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])

    def test_queued_job_whose_card_was_reset_by_hand_still_starts(self):
        # The ajanda-only rule is for results. Claiming a queued job keeps the base owner check,
        # so one hand-edited card does not leave its job `running` and stop the queue.
        self.configure()
        _, job, card = self.queued(text='Kart elle sifirlandi')
        current = yakala.find_card(self.vault, card['id'], self.state)
        current['meta']['durum'] = 'bekliyor'
        yakala.write_card(current['path'], current['meta'], current['body'])
        self.stop_without_client()
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, job['id'])['state'], 'approval_required')
        self.assertEqual(self.durum(card['id']), 'onay-bekliyor')


@unittest.skipIf(os.name == 'nt', 'POSIX guardian integration; Windows uses its native Job Object.')
class AgentPosixGuardianTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='yakala-guardian-')))

    # A hang guard: well under the 300 s the children sleep, so their own end never passes for a stop.
    def wait_for(self, predicate, timeout=60):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail('Expected process boundary did not complete before timeout.')

    def child_command(self):
        ids = self.folder / 'child-pids.json'
        child = ('import os,sys,json,time,subprocess; from pathlib import Path; '
                 'child=subprocess.Popen([sys.executable,"-c","import time; time.sleep(300)"]); '
                 # Renamed into place: a waiter that sees the file must never read half of it.
                 'part=Path(sys.argv[1]+".part"); part.write_text(json.dumps([os.getpid(),child.pid])); '
                 'os.replace(part, sys.argv[1]); time.sleep(300)')
        return [sys.executable, '-c', child, str(ids)], ids

    def assert_children_stopped(self, ids):
        pids = json.loads(ids.read_text())
        self.wait_for(lambda: all(yakala._agent_process_identity(pid) is None for pid in pids))

    def guard(self, command, seconds):
        owned = yakala._AgentPosixProcess(command, deadline_ns=time.monotonic_ns() + seconds * 1000000000,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, close_fds=True)
        self.addCleanup(owned.close)
        return owned

    def test_independent_deadline_stops_cli_and_grandchild(self):
        command, ids = self.child_command()
        # Long enough for two interpreters to start on a loaded CI runner and write their PIDs
        # before the deadline; a 1.2 s budget failed at load average ~150.
        owned = self.guard(command, seconds=5)
        self.wait_for(ids.is_file)
        owned.process.wait(timeout=60)
        with self.assertRaises(TimeoutError):
            owned.result_code()
        self.assert_children_stopped(ids)

    def test_expired_guardian_never_starts_the_cli(self):
        marker = self.folder / 'must-not-start'
        command = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', str(marker)]
        owned = self.guard(command, seconds=-1)
        owned.process.wait(timeout=60)
        with self.assertRaises(TimeoutError):
            owned.result_code()
        self.assertFalse(marker.exists())

    def test_successful_cli_exit_code_is_preserved_and_group_is_reaped(self):
        command, ids = self.child_command()
        command[2] = command[2].removesuffix('time.sleep(300)') + 'raise SystemExit(7)'
        owned = self.guard(command, seconds=60)
        owned.process.wait(timeout=60)
        self.assertEqual(owned.result_code(), 7)
        self.assert_children_stopped(ids)

    def test_worker_sigkill_closes_guardian_cli_and_grandchild_without_pid_signal(self):
        command, ids = self.child_command()
        guardian = self.folder / 'guardian.json'
        worker_code = '''
import json,os,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import beyin_v3_yakala as y
# Past every wait below: only the worker's death may end the guardian.
owned=y._AgentPosixProcess(json.loads(sys.argv[2]),deadline_ns=time.monotonic_ns()+300000000000,
                         stdin=y.subprocess.DEVNULL,stdout=y.subprocess.DEVNULL,
                         stderr=y.subprocess.DEVNULL,close_fds=True)
part=Path(sys.argv[3]+'.part')
part.write_text(json.dumps(y._agent_process_identity(owned.process.pid)))
os.replace(part,sys.argv[3])
time.sleep(300)
'''
        worker = subprocess.Popen([sys.executable, '-c', worker_code, str(fixtures.SCRIPTS),
                                   json.dumps(command), str(guardian)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, close_fds=True,
                                  env=inherited_env())

        def close_worker():
            if worker.poll() is None:
                worker.kill()
            worker.wait(timeout=5)
            worker.stderr.close()

        self.addCleanup(close_worker)
        self.wait_for(lambda: ids.is_file() and guardian.is_file())
        identity = json.loads(guardian.read_text())
        self.assertTrue(yakala._agent_same_process(identity))
        worker.kill()  # Only the Popen we just created, never a durable PID.
        worker.wait(timeout=5)
        self.wait_for(lambda: not yakala._agent_same_process(identity))
        self.assert_children_stopped(ids)


if __name__ == '__main__':
    unittest.main()
