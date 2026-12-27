import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch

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

    def test_native_birth_distinguishes_reused_pids(self):
        def times(handle, created, *_):
            created._obj.value = 987654321
            return 1

        with simulated('nt', 'win32'), patch('ctypes.WinDLL', create=True) as dll:
            kernel = dll.return_value
            kernel.OpenProcess.return_value = 321
            kernel.WaitForSingleObject.return_value = 258
            kernel.GetProcessTimes.side_effect = times
            self.assertEqual(yakala._agent_process_identity(123)['birth'], '987654321')
            kernel.CloseHandle.assert_called_once_with(321)

        def info(pid, flavor, arg, address, size):
            data = address._obj
            data.pid, data.start_sec, data.start_usec = pid, 1700000000, 998877
            return size

        with simulated('posix', 'darwin'), patch('ctypes.CDLL') as lib:
            lib.return_value.proc_pidinfo.side_effect = info
            self.assertEqual(yakala._agent_process_identity(123)['birth'], '1700000000:998877')

    def test_ambiguous_process_ownership_is_distinct_from_exit(self):
        with simulated('posix', 'linux'), patch.object(Path, 'read_text') as stat:
            stat.side_effect = [ProcessLookupError(), PermissionError(), '321 (foreign) R ' + '0 ' * 25]
            self.assertIsNone(yakala._agent_process_identity(123))
            self.assertRaises(PermissionError, yakala._agent_process_identity, 123)
            self.assertRaises(OSError, yakala._agent_process_identity, 123)
        with simulated('nt', 'win32'), patch('ctypes.WinDLL', create=True) as kernel, \
                patch('ctypes.get_last_error', return_value=5, create=True):
            kernel.return_value.OpenProcess.return_value = None
            self.assertRaises(OSError, yakala._agent_process_identity, 123)
        with simulated('posix', 'darwin'), patch('ctypes.CDLL') as library:
            library.return_value.proc_pidinfo.return_value = 128  # incomplete proc_bsdinfo
            self.assertRaises(OSError, yakala._agent_process_identity, 123)

class AgentOrphanRecoveryTest(fixtures.AgentFiles):
    def recover(self, identity, *, identity_lookup=None):
        self.configure()
        _, old, card = self.queued(text='Interrupted ' + uuid.uuid4().hex)
        self.start_tools(old)
        old['agent_pid'] = os.getpid()
        if identity is not None:
            old['agent_identity'] = identity
        self.save_job(old)
        _, next_job, _ = self.queued(text='Next ' + uuid.uuid4().hex)

        with patch.object(yakala, '_agent_process_identity', wraps=yakala._agent_process_identity,
                          side_effect=identity_lookup), patch.object(yakala.os, 'kill') as kill, \
                patch.object(yakala.os, 'killpg', create=True) as killpg:
            self.assertEqual(self.run_worker(), [next_job['id']])
        kill.assert_not_called()
        killpg.assert_not_called()
        recovered = yakala._agent_load_job(self.vault, self.state, old['id'])
        self.assertEqual(recovered['state'], 'approval_required')
        # The terminal state must still revoke tools after process metadata becomes
        # readable again, even while that stored worker generation is live.
        self.assertTrue(yakala._agent_same_process(recovered['worker_identity']))
        self.assertRaisesRegex(ValueError, 'not running', yakala._agent_require_live_job, recovered)
        self.assertEqual(yakala.release_agent_card(self.vault, self.state, card['id'])['status'], 'ajan_karti_serbest')
        return recovered

    def test_stale_legacy_and_unreadable_owners_are_quarantined(self):
        identity = yakala._agent_process_identity(os.getpid())
        self.recover(dict(identity, birth=identity['birth'] + '-old'))
        self.recover(None)
        with patch('time.sleep'):
            for lookup in (PermissionError('denied'), [identity, OSError('unavailable')]):
                job = self.recover(identity, identity_lookup=lookup)
                self.assertTrue(job['result_summary'])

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
        with patch.object(yakala, '_agent_executable', side_effect=error):
            self.worker()

class AgentApprovalCountTest(AgentCommandFiles):
    def waiting(self):
        cards = self.cli('liste', '--durum', 'onay-bekliyor')['kartlar']
        return self.cli('ajan')['onay_bekliyor'], len(cards)

    def test_current_approvals_after_release_resend_and_inbox_move(self):
        self.configure()
        _, _, card = self.queued()
        self.stop_without_client()
        self.assertEqual(self.waiting(), (1, 1))
        self.cli('ajan-serbest', card['id'])
        self.assertEqual(self.waiting(), (0, 0))
        self.assertNotIn('onay', yakala.session_notice(self.vault, self.state))
        self.cli('ajan-gonder', card['id'], '--istek', 'Yeniden özetle.')
        self.stop_without_client()
        self.cli('kur', '--kisayol-yok', '--klasor', 'Notlar/Yakala')
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)

    def test_approval_with_failed_card_write_is_still_counted(self):
        self.configure()
        _, job, card = self.queued()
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

    def test_approval_count_handles_renames_duplicates_deletions_and_deep_metadata_in_one_scan(self):
        self.configure()
        cards = []
        for index in range(6):
            _, _, card = self.queued(text='Kart ' + str(index))
            self.stop_without_client()
            cards.append(card['path'])
        inbox = cards[0].parent
        for path in cards[:3]:
            path.unlink()
        cards[3].rename(inbox / 'renamed.md')
        cards[4].rename(inbox / 'twin.md')
        (inbox / 'twin-copy.md').write_bytes((inbox / 'twin.md').read_bytes())
        nested = b'baska: ' + b'[' * 100000 + b']' * 100000 + b'\n'
        (inbox / 'other.md').write_bytes(b'---\ntur: "yakala"\najan_isi: ["other"]\n' + nested + b'---\n')
        cards[5].write_bytes(cards[5].read_bytes().replace(b'\n---\n', b'\n' + nested + b'---\n', 1))
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 2)  # one renamed and one in place

class AgentBridgeLeaseTest(fixtures.AgentBridgeCase):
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
        self.assertRaisesRegex(ValueError, 'suresi gecersiz', self.call, 'search_notes', query='x')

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

    def test_late_reconcile_cannot_overwrite_the_users_next_action(self):
        self.configure()
        for action, error, ended in (('approve', FileNotFoundError('claude'), 'onay-bekliyor'),
                                     ('finish', RuntimeError('exit 1'), 'hata'), ('retry', RuntimeError('exit 1'), 'hata')):
            with self.subTest(action=action):
                _, job, card = self.queued(text='Kart ' + action)
                with self.reconcile_flag_stays():
                    self.stop_without_client(error)
                self.assertEqual(self.durum(card['id']), ended)
                self.assertTrue(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])
                if action != 'finish':
                    self.cli('ajan-serbest', card['id'])
                    offline = patch.object(yakala, 'extract', side_effect=OSError('offline'))
                    with offline if action == 'retry' else contextlib.nullcontext():
                        self.cli('isle', card['id'])
                if action != 'retry':
                    self.cli('bitti', card['id'])
                self.assertEqual(self.durum(card['id']), 'hata' if action == 'retry' else 'islendi')
                before = card['path'].read_bytes()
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

    def wait_for(self, predicate, timeout=60):
        from v3_yakala_windows_test import wait_until
        self.assertTrue(wait_until(predicate, timeout))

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
        for seconds in (1, 5):  # retry only when CI hadn't even started the child in time
            owned = self.guard(command, seconds)
            owned.process.wait(timeout=60)
            if ids.is_file():
                break
        self.assertTrue(ids.is_file())
        self.assertRaises(TimeoutError, owned.result_code)
        self.assert_children_stopped(ids)

    def test_expired_guardian_never_starts_the_cli(self):
        marker = self.folder / 'must-not-start'
        command = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', str(marker)]
        owned = self.guard(command, seconds=-1)
        owned.process.wait(timeout=60)
        self.assertRaises(TimeoutError, owned.result_code)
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
