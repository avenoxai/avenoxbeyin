"""A job from its first process to its result: owners, deadlines, recovery, publication and the journal.

No agent CLI, model or network request runs. The POSIX tests start only short-lived Python children of
their own. Forcing os.link to ENOTSUP stands in for a volume without hard links; it is no exFAT mount.
"""
import contextlib
import ctypes as C
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
from unittest.mock import Mock, patch
from urllib.parse import unquote
import uuid

from v3_package_helpers import inherited_env
from v3_yakala_ajan_test import AgentFiles, SCRIPTS, simulated, yakala


QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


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

    def linux(self, stat, platform='linux'):
        boot = '00000000-0000-0000-0000-000000000001'

        def read(path, **_):
            if isinstance(stat, Exception):
                raise stat
            return boot if Path(path).name == 'boot_id' else stat  # Windows paths use backslashes

        with simulated('posix', platform), patch.object(Path, 'read_text', read):
            return yakala._agent_process_identity(123)

    def test_linux_and_android_read_the_birth_of_a_live_process_from_procfs(self):
        live = {'pid': 123, 'kind': 'linux-starttime', 'birth': '998877',
                'boot': '00000000-0000-0000-0000-000000000001'}
        fields = ' '.join(['0'] * 18 + ['998877'] + ['0'] * 3)
        for platform, head, expected in (
                ('linux', '123 (odd ) process\n(name)) R ', live),
                ('linux', '123 (dead) Z ', None),
                ('android', '123 (python3) S ', live),  # Termux, since Python 3.13
                ('android', '123 (python3) Z ', None)):
            with self.subTest(platform=platform, head=head):
                self.assertEqual(self.linux(head + fields, platform), expected)

    def test_linux_unreadable_or_foreign_identity_is_not_mistaken_for_absent(self):
        for stat, error in ((PermissionError('denied'), PermissionError), (OSError('io failure'), OSError),
                            ('321 (foreign) R ' + '0 ' * 25, OSError)):  # another PID namespace
            with self.subTest(stat=stat), self.assertRaises(error):
                self.linux(stat)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Real Linux procfs race')
    def test_linux_process_reaped_after_stat_open_is_absent(self):
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                   **QUIET, env=inherited_env())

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

    @contextlib.contextmanager
    def windows(self, handle=321, waiting=258):
        def times(owned, created, *_):
            self.assertEqual(owned, 321)
            created._obj.value = 987654321
            return 1

        kernel = types.SimpleNamespace(OpenProcess=Mock(return_value=handle), CloseHandle=Mock(),
                                      WaitForSingleObject=Mock(return_value=waiting),
                                      GetProcessTimes=Mock(side_effect=times))
        with simulated('nt', 'win32'), patch.object(C, 'WinDLL', return_value=kernel, create=True), \
                patch.object(C, 'get_last_error', return_value=5, create=True):
            yield kernel

    def test_windows_birth_and_liveness_are_read_from_one_owned_handle(self):
        with self.windows() as kernel:
            self.assertEqual(yakala._agent_process_identity(123),
                             {'pid': 123, 'kind': 'windows-filetime', 'birth': '987654321'})
        kernel.OpenProcess.assert_called_once_with(0x101000, False, 123)
        kernel.CloseHandle.assert_called_once_with(321)

    def test_windows_exited_process_is_absent_but_access_denied_is_ambiguous(self):
        with self.windows(waiting=0) as kernel:  # also when its exit code is 259 (STILL_ACTIVE)
            self.assertIsNone(yakala._agent_process_identity(123))
        kernel.GetProcessTimes.assert_not_called()
        kernel.CloseHandle.assert_called_once_with(321)
        with self.windows(handle=None) as kernel, self.assertRaises(OSError):
            yakala._agent_process_identity(123)
        kernel.CloseHandle.assert_not_called()

    def test_darwin_birth_is_read_and_a_short_struct_fails_closed(self):
        def info(pid, flavor, arg, address, length):
            self.assertEqual((pid, flavor, arg, length), (123, 3, 0, 136))
            address._obj.pid, address._obj.status = pid, 2
            address._obj.start_sec, address._obj.start_usec = 1700000000, 998877
            return length

        library = types.SimpleNamespace(proc_pidinfo=Mock(side_effect=info))
        with simulated('posix', 'darwin'), patch.object(C, 'CDLL', return_value=library):
            self.assertEqual(yakala._agent_process_identity(123),
                             {'pid': 123, 'kind': 'darwin-starttime', 'birth': '1700000000:998877'})
            library.proc_pidinfo = Mock(return_value=128)
            with self.assertRaises(OSError):
                yakala._agent_process_identity(123)


class AgentOrphanRecoveryTest(AgentFiles):
    def test_cli_lifetime_budget_starts_after_preflight(self):
        self.configure(timeout_seconds=30)
        _, job, _ = self.queued()
        clock = [0]
        owned = types.SimpleNamespace(process=types.SimpleNamespace(
            pid=os.getpid(), poll=Mock(return_value=0), wait=Mock(return_value=0)), close=Mock())

        def preflight(*_):
            clock[0] = 125000000000  # several slow, independently bounded discovery probes
            return []

        with patch.object(yakala, '_agent_executable', return_value=['fake-cli']), \
                patch.object(yakala, '_agent_preflight', side_effect=preflight), \
                patch.object(yakala, '_agent_owned_process', return_value=owned), \
                patch('time.monotonic_ns', side_effect=lambda: clock[0]):
            yakala._agent_run_job(self.vault, self.state, job)
        self.assertEqual(self.stored(job)['runtime_deadline_ns'], 155000000000)

    def recover(self, identity, *, identity_lookup=None):
        self.configure()
        _, old, card = self.queued(text='Interrupted job')
        old.update(state='running', agent_pid=os.getpid(), worker_pid=os.getpid(),
                   worker_identity=yakala._agent_process_identity(os.getpid()),
                   runtime_deadline_ns=time.monotonic_ns() + 60000000000)
        if identity is not None:
            old['agent_identity'] = identity
        self.store(old)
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
        recovered = self.stored(old)
        self.assertEqual(recovered['state'], 'approval_required')
        # The terminal state must still revoke tools after process metadata becomes
        # readable again, even while that stored worker generation is live.
        self.assertTrue(yakala._agent_same_process(recovered['worker_identity']))
        with self.assertRaisesRegex(ValueError, 'not running'):
            yakala._agent_require_live_job(recovered)
        self.assertEqual(yakala.release_agent_card(self.vault, self.state, card['id'])['status'], 'ajan_karti_serbest')
        return recovered

    def test_reused_legacy_or_unreadable_agent_pid_is_quarantined_without_a_signal(self):
        live = yakala._agent_process_identity(os.getpid())
        old = {'pid': os.getpid(), 'kind': 'windows-filetime', 'birth': 'old-process-generation'}
        for name, identity, lookup in (
                ('reused', dict(live, birth=live['birth'] + '-old'), None),
                ('legacy record without an identity', None, None),
                ('unreadable', old, PermissionError(5, 'Access denied'))):
            with self.subTest(name=name):
                recovered = self.recover(identity, identity_lookup=lookup)
                if lookup:
                    self.assertIn('surec kimligi dogrulanamadi', recovered['result_summary'])
                    self.assertIn('kismi etkiler bilinmiyor', recovered['result_summary'])

    def test_guardian_identity_becoming_unreadable_during_wait_is_quarantined(self):
        identity = yakala._agent_process_identity(os.getpid())
        with patch('time.sleep') as sleep:
            recovered = self.recover(identity, identity_lookup=[identity, OSError('Process metadata unavailable')])
        sleep.assert_called_once_with(0.1)
        self.assertIn('surec kimligi dogrulanamadi', recovered['result_summary'])

    def test_reconciliation_finds_a_renamed_card_and_gives_up_on_a_deleted_one(self):
        self.configure()
        for fate in ('renamed', 'deleted'):
            with self.subTest(fate=fate):
                _, old, card = self.queued(text='Card while the agent was running: ' + fate)
                self.store(old, state='completed', result_summary='Agent completed.', card_reconcile=True)
                renamed = card['path'].with_name('yeni-ad-' + card['path'].name)
                card['path'].rename(renamed)
                if fate == 'deleted':
                    renamed.unlink()
                self.assertEqual(yakala._agent_worker(self.vault, self.state), 0)
                self.assertFalse(self.stored(old, check_card=False).get('card_reconcile'))
                if fate == 'renamed':
                    self.assertEqual(yakala.read_card(renamed)[0]['durum'], 'islendi')

    def test_worker_quarantines_a_reassigned_or_removed_card_and_runs_the_next_job(self):
        self.configure()
        owner = '00000000-0000-4000-8000-000000000001'
        update = yakala._agent_update_card
        for fate in ('reassigned', 'removed'):
            with self.subTest(fate=fate):
                _, blocked, card = self.queued(text='ilk metin ' + fate)
                _, following, _ = self.queued(text='ikinci metin ' + fate)
                if fate == 'reassigned':
                    yakala.write_card(card['path'], dict(self.current(card)['meta'], ajan_isi=owner), card['body'])

                def remove_before_update(vault, job, status, reason='', **fields):
                    if fate == 'removed' and job['id'] == blocked['id'] and status == 'ajanda':
                        card['path'].unlink()
                    return update(vault, job, status, reason, **fields)

                with patch.object(yakala, '_agent_update_card', side_effect=remove_before_update):
                    self.assertEqual(self.run_worker('completed'), [following['id']])
                saved = self.stored(blocked, check_card=False)
                self.assertEqual(saved['state'], 'approval_required')
                self.assertIn('Kart', saved['result_summary'])
                self.assertFalse(saved['card_reconcile'])
                if fate == 'reassigned':  # the card belongs to someone else and is not written
                    self.assertEqual(yakala.read_card(card['path'])[0]['ajan_isi'], owner)

    def test_failed_wakeup_does_not_overwrite_a_job_claimed_by_another_worker(self):
        self.configure()
        saved, original = self.card()

        def claimed_before_failure(vault, state):
            current = yakala.find_card(vault, saved['id'], state)
            job = yakala._agent_load_job(vault, state, current['meta']['ajan_isi'])
            self.store(job, state='running', agent_pid=4321)
            yakala._agent_update_card(vault, job, 'ajanda', ajan_asama='calisiyor')
            raise OSError('Only the redundant wake-up process failed')

        self.spawned.side_effect = claimed_before_failure
        result = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Kaynağı işle.')
        job = self.stored({'id': result['job_id']})
        card = yakala.find_card(self.vault, saved['id'], self.state)
        self.assertEqual(job['state'], 'running')
        self.assertEqual(job['agent_pid'], 4321)
        self.assertEqual(card['meta']['durum'], 'ajanda')
        self.assertEqual(card['meta']['ajan_asama'], 'calisiyor')

    def test_precommit_crash_preserves_the_card_and_does_not_block_the_next_job(self):
        self.configure()
        _, interrupted, original = self.queued(text='Interrupted preparation')
        self.store(interrupted, state='preparing')
        # Reproduce the crash between job.json creation and the card's owner/status commit.
        yakala.write_card(original['path'], original['meta'], original['body'])
        before = original['path'].read_bytes()
        _, next_job, _ = self.queued(text='The next independent request')
        self.assertEqual(self.run_worker(), [next_job['id']])
        self.assertEqual(original['path'].read_bytes(), before)
        for job in (interrupted, next_job):
            self.assertEqual(self.stored(job)['state'], 'approval_required')


class WorkerFiles(AgentFiles):
    def worker(self, failure=None):
        """The worker as the launcher starts it. Without an agent CLI a job ends as approval_required."""
        with patch.object(yakala, '_agent_executable', side_effect=failure or FileNotFoundError('claude')):
            self.assertEqual(yakala.main(['_ajan-worker', '--state', str(self.state)],
                                         vault=self.vault, state=self.state), 0)

    def durum(self, card):
        return {row['id']: row['durum'] for row in self.cli('liste')['kartlar']}[card['id']]


class AgentApprovalCountTest(WorkerFiles):
    def waiting(self):
        cards = self.cli('liste', '--durum', 'onay-bekliyor')['kartlar']
        return self.cli('ajan')['onay_bekliyor'], len(cards)

    def approval(self, text='İncelenecek metin'):
        self.configure()
        _, job, card = self.queued(text=text)
        self.worker()
        return job, card

    def rename(self, path):
        return path.rename(path.with_name('yeni-ad-' + path.name))

    def test_released_and_resent_approvals_leave_the_status_count(self):
        _, card = self.approval()
        self.assertEqual(self.waiting(), (1, 1))
        self.assertEqual(self.cli('ajan-serbest', card['id'])['status'], 'ajan_karti_serbest')
        self.assertEqual(self.waiting(), (0, 0))
        self.cli('ajan-gonder', card['id'], '--istek', 'Yeniden özetle.')
        self.worker()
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
            self.worker()
        self.assertEqual(self.stored(job)['state'], 'approval_required')
        self.assertEqual(self.durum(card), 'ajanda')
        status = self.cli('ajan')
        self.assertEqual((status['sirada'], status['calisiyor'], status['onay_bekliyor']), (0, 0, 1))

    def test_approval_in_a_previous_inbox_is_still_counted(self):
        self.approval()
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)
        moved = self.cli('kur', '--kisayol-yok', '--klasor', 'Notlar/Yakala')
        self.assertEqual(moved['klasor'], 'Notlar/Yakala')
        self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)

    def unrelated_card(self, folder):
        # A list-typed ajan_isi (hand edit) must not stop the status command.
        (folder / 'ilgisiz.md').write_bytes(
            b'---\ntur: "yakala"\ndurum: "ajanda"\najan_isi: ["baska-is"]\n---\n\nIlgisiz kart.\n')

    def test_renamed_waiting_card_is_counted_once_and_two_owners_are_not(self):
        _, card = self.approval()
        renamed = self.rename(card['path'])
        self.assertEqual(self.waiting(), (1, 1))
        self.unrelated_card(renamed.parent)
        self.assertEqual(self.waiting(), (1, 1))
        renamed.with_name('kopya-' + card['path'].name).write_bytes(renamed.read_bytes())
        self.assertEqual(self.waiting(), (0, 2))

    def test_many_unresolved_jobs_scan_the_inbox_once(self):
        cards = [self.approval('Kart ' + str(index))[1]['path'] for index in range(6)]
        for path in cards[:3]:
            path.unlink()  # removed by the user: an unresolved old approval job
        inbox_dir = self.rename(cards[3]).parent  # one real approval, renamed
        twin = self.rename(cards[4])
        twin.with_name('kopya-' + cards[4].name).write_bytes(twin.read_bytes())  # two owners: not counted
        self.rename(cards[5]).unlink()  # renamed, then removed
        self.unrelated_card(inbox_dir)
        for index in range(5):
            self.card(text='Ilgisiz kaynak ' + str(index))
        reads, listings = [], []
        real, real_iterdir = yakala.read_card, Path.iterdir

        def counted(path):
            reads.append(Path(path).name)
            return real(path)

        def listed(folder):
            listings.append(folder)
            return real_iterdir(folder)

        with patch.object(yakala, 'read_card', side_effect=counted), patch.object(Path, 'iterdir', listed):
            self.assertEqual(self.cli('ajan')['onay_bekliyor'], 1)
        # Six unresolved jobs, one pass: one inbox listing, an unrelated card is read once,
        # the matched card at most twice.
        self.assertEqual(listings.count(inbox_dir), 1)
        self.assertEqual(reads.count('ilgisiz.md'), 1)
        self.assertLessEqual(max(map(reads.count, reads)), 2)
        self.assertLessEqual(len(reads), len(list(inbox_dir.glob('*.md'))) + 1)

    def test_deeply_nested_card_does_not_hide_a_renamed_approval(self):
        _, own = self.approval('Kendi karti')
        _, card = self.approval()
        self.rename(card['path'])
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


class AgentLateReconcileTest(WorkerFiles):
    def test_late_reconcile_never_reverts_a_card_the_user_finished(self):
        for failure, ended, user_steps in (
                (FileNotFoundError('claude'), 'onay-bekliyor', (('ajan-serbest',), ('isle',), ('bitti',))),
                (RuntimeError('client crashed'), 'hata', (('bitti',),))):
            with self.subTest(ended=ended):
                self.configure()
                _, job, card = self.queued(text='Kart ' + ended)
                with self.locked_job_record('approval_required', 'failed'):
                    self.worker(failure)
                self.assertEqual(self.durum(card), ended)
                self.assertTrue(self.stored(job)['card_reconcile'])
                for step in user_steps:
                    self.cli(*step, card['id'])
                self.assertEqual(self.durum(card), 'islendi')
                self.worker()  # any later Ctrl+Enter, ajan-gonder or ajan-devam wakes it
                self.assertEqual(self.durum(card), 'islendi')
                self.assertFalse(self.stored(job)['card_reconcile'])

    def test_late_reconcile_never_reclaims_a_released_card_that_failed_again(self):
        self.configure()
        _, job, card = self.queued(text='Kart serbest')
        with self.locked_job_record('failed'):
            self.worker(RuntimeError('client crashed'))
        self.assertEqual(self.durum(card), 'hata')
        self.assertTrue(self.stored(job)['card_reconcile'])
        self.cli('ajan-serbest', card['id'])
        with patch.object(yakala, 'extract', side_effect=OSError('source unreachable')):
            self.assertEqual(self.cli('isle', card['id'])['kartlar'][0]['durum'], 'hata')  # the user's own run
        before = card['path'].read_bytes()
        self.assertIn(b'kullaniciya-devredildi', before)
        with patch.object(yakala, '_agent_notify') as notify:
            self.worker()
        notify.assert_not_called()
        self.assertEqual(card['path'].read_bytes(), before)
        self.assertFalse(self.stored(job)['card_reconcile'])

    def test_queued_job_whose_card_was_reset_by_hand_still_starts(self):
        # The ajanda-only rule is for results. Claiming a queued job keeps the base owner check,
        # so one hand-edited card does not leave its job `running` and stop the queue.
        self.configure()
        _, job, card = self.queued(text='Kart elle sifirlandi')
        yakala.write_card(card['path'], dict(self.current(card)['meta'], durum='bekliyor'), card['body'])
        self.worker()
        self.assertEqual(self.stored(job)['state'], 'approval_required')
        self.assertEqual(self.durum(card), 'onay-bekliyor')


@unittest.skipIf(os.name == 'nt', 'POSIX guardian integration; Windows uses its native Job Object.')
class AgentPosixGuardianTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='yakala-guardian-')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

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

    def guarded(self, command, seconds):
        owned = yakala._AgentPosixProcess(command, deadline_ns=time.monotonic_ns() + int(seconds * 10 ** 9),
                                          **QUIET, close_fds=True)
        self.addCleanup(owned.close)
        owned.process.wait(timeout=60)
        return owned

    def test_independent_deadline_stops_cli_and_grandchild(self):
        command, ids = self.child_command()
        for seconds in (1, 5, 20):  # a loaded runner needs longer to start two interpreters
            with self.assertRaises(TimeoutError):
                self.guarded(command, seconds).result_code()
            if ids.is_file():
                break
        self.assert_children_stopped(ids)

    def test_expired_guardian_never_starts_the_cli(self):
        marker = self.folder / 'must-not-start'
        command = [sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', str(marker)]
        with self.assertRaises(TimeoutError):
            self.guarded(command, -1).result_code()
        self.assertFalse(marker.exists())

    def test_successful_cli_exit_code_is_preserved_and_group_is_reaped(self):
        command, ids = self.child_command()
        command[2] = command[2].removesuffix('time.sleep(300)') + 'raise SystemExit(7)'
        self.assertEqual(self.guarded(command, 60).result_code(), 7)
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
        worker = subprocess.Popen([sys.executable, '-c', worker_code, str(SCRIPTS),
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


class AgentFinalizationTest(AgentFiles):
    TRACK = b'ID3\x04\0\0\0\0\0\0a deterministic public test track'

    def assertNewestEntry(self, fixture):
        self.assertUntouched(fixture, 'last')
        saved = self.stored(fixture.job)
        self.assertNotIn('last_session', saved)
        journal = self.vault / saved['journal']
        self.assertEqual(journal.parent, fixture.card['path'].parent / 'Ajan')
        self.assertRegex(journal.name, r'^Gunluk-\d{4}-\d\d\.md$')
        text = yakala._agent_read_note(journal)
        self.assertIn('visibility: "internal"', text)
        self.assertRegex(text, r'(?m)^- \d{4}-\d\d-\d\d \d\d:\d\d · claude · ' +
                         fixture.job['session_id'][:8] + r' · (completed|approval_required)\n')
        targets = [(journal.parent / unquote(link)).resolve()
                   for link in re.findall(r'\[[^\]]+\]\(([^)]+)\)', text)]
        self.assertEqual(targets, [fixture.card['path'], self.vault / saved['outcome'], self.vault / saved['receipt']])
        self.assertNotIn(fixture.job['session_id'], text)  # Only the first eight characters.
        return text

    def assertUntouched(self, fixture, *names):
        for name in names:
            self.assertEqual(fixture.before[name].read_bytes(), fixture.kept[name], name)

    def prepared(self, download_names=('track.mp3',)):
        (self.vault / 'beyin.py').write_text('# Test receipt entry; never executed.\n', encoding='utf-8')
        memory = self.vault / 'memory'
        memory.mkdir()
        last = memory / 'Last-Session.md'
        last.write_text('# Last Session\n\nAnother session wrote this.\n', encoding='utf-8')
        other = memory / 'existing.md'
        other.write_text('Existing knowledge must not be replaced.\n', encoding='utf-8')
        self.configure(last_session_path='memory/Last-Session.md')
        _, job, card = self.queued(request='Bu parçayı indir ve kaynağını hatırla.',
                                   url='https://example.com/music', why='Kullanıcının kaynak notu.')
        self.start(job)
        note = self.tool(job, 'write_note', title='Verified music',
                         content='Public track: https://example.com/track.mp3')

        def fetch(url, byte_limit, output):
            self.assertEqual(byte_limit, 50 * 1024 * 1024)
            output.write(self.TRACK)
            return {'url': url, 'body': None, 'bytes': len(self.TRACK), 'content_type': 'audio/mpeg',
                    'sha256': hashlib.sha256(self.TRACK).hexdigest()}

        source = {'url': job['url'], 'text': 'Available tracks',
                  'links': ['https://example.com/' + name for name in download_names]}
        with patch.object(yakala, '_agent_fetch_source', return_value=source):
            self.tool(job, 'fetch_source', url=job['url'])
        with patch.object(yakala, '_agent_public_get', side_effect=fetch):
            downloads = [self.tool(job, 'download', url='https://example.com/' + name, filename=name)
                         for name in download_names]
        self.tool(job, 'complete', status='completed', summary='Kaynak doğrulandı ve dosya hazırlandı.',
                  notes=[note['path']], downloads=downloads)
        files = {'card': card['path'], 'last': last, 'other': other, 'note': self.vault / note['path']}
        return types.SimpleNamespace(job=job, card=card, note=note, before=files,
                                     kept={name: path.read_bytes() for name, path in files.items()},
                                     target=self.downloads / ('track-yakala-' + job['id'][:8] + '.mp3'))

    def receipt_process(self, fixture, source='valid', status='succeeded'):
        """Model the probed integration contract; no beyin.py implementation is assumed or executed."""
        def run(argv, timeout, cwd=None):
            self.assertEqual(argv[1:3], [str(self.vault / 'beyin.py'), 'receipt'])
            self.assertEqual(cwd, str(self.vault))
            if '--help' in argv:
                return 0, '--file --harness --session --json', ''
            self.assertEqual(argv[argv.index('--harness') + 1], fixture.job['client'])
            self.assertNotIn('--session', argv)  # beyin.py: --file cannot be combined with receipt flags
            payload = json.loads(Path(argv[argv.index('--file') + 1]).read_text(encoding='utf-8'))
            self.assertEqual(payload['session'], fixture.job['session_id'])
            self.assertEqual(payload['event_id'], 'yakala-' + fixture.job['id'])
            self.assertIn(fixture.job['card_path'], payload['refs'])
            self.assertIn(fixture.note['path'], payload['refs'])
            reference = 'memory/receipt-' + fixture.job['id'] + '.md'
            if source != 'missing':
                text = payload['event_id'] if source == 'valid' else 'This source does not confirm that receipt.'
                with (self.vault / reference).open('x', encoding='utf-8') as output:
                    output.write('# Receipt\n\n' + text + '\n')
            response = {'event_id': payload['event_id'], 'source': reference}
            if status is not None:
                response['status'] = status
            return 0, json.dumps(response), ''
        return patch.object(yakala, '_run', side_effect=run)

    def run_client(self, job, **event):
        """A stand-in client that prints one result event and exits with zero."""
        process = types.SimpleNamespace(pid=4321, poll=Mock(return_value=0), wait=Mock(return_value=0))
        owned = types.SimpleNamespace(process=process, close=Mock())

        def launch(command, **options):
            self.assertNotIn(job['request'], command)
            self.assertIn(job['request'], options['stdin'].read().decode('utf-8'))
            row = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Finished', **event}
            options['stdout'].write(json.dumps(row).encode('utf-8') + b'\n')
            return owned

        with patch.object(yakala, '_agent_executable', return_value=['fake-claude']), \
                patch.object(yakala, '_agent_preflight'), \
                patch.object(yakala, '_agent_owned_process', side_effect=launch), \
                self.window_process_identity(process.pid), patch.object(yakala, '_agent_kill') as kill:
            yakala._agent_run_job(self.vault, self.state, job)
        kill.assert_called_once_with(owned)

    def test_claude_exit_zero_cannot_finalize_without_an_observed_session_id(self):
        self.configure()
        _, job, original = self.queued()
        self.assertTrue(job['session_id'])  # A planned identity is not proof that this CLI used it.
        yakala._agent_json(self.job_folder(job) / 'result.json',
                           {'schema': 1, 'job_id': job['id'], 'status': 'completed',
                            'summary': 'Unverified success', 'notes': [], 'downloads': []})
        with patch.object(yakala, '_agent_finalize', return_value=('completed', 'must not happen')) as finalize:
            self.run_client(job)
        finalize.assert_not_called()
        self.assertEqual(self.stored(job)['state'], 'failed')
        self.assertEqual(self.current(original)['meta']['durum'], 'hata')

    def finalize(self, fixture, **receipt):
        with self.receipt_process(fixture, **receipt) as process:
            result = yakala._agent_finalize(self.vault, self.state, fixture.job)
        self.assertEqual(process.call_count, 2)
        return result

    def test_success_publishes_exact_bytes_and_verified_memory_before_card_completion(self):
        fixture = self.prepared()
        terminal, summary = self.finalize(fixture)
        self.assertEqual(terminal, 'completed')
        self.assertEqual(fixture.target.read_bytes(), self.TRACK)
        self.assertUntouched(fixture, 'card', 'other', 'note')
        saved = self.stored(fixture.job)
        self.assertEqual(saved['published'][0]['sha256'], hashlib.sha256(self.TRACK).hexdigest())
        self.assertEqual(saved['published'][0]['path'], str(fixture.target))
        self.assertEqual(saved['published'][0]['source_url'], 'https://example.com/track.mp3')
        self.assertTrue((self.vault / saved['outcome']).is_file())
        self.assertIn('yakala-' + fixture.job['id'], (self.vault / saved['receipt']).read_text(encoding='utf-8'))
        journal = self.assertNewestEntry(fixture)
        self.assertEqual(journal.count('<!-- yakala-ajan:' + fixture.job['id'] + ' -->'), 1)
        self.assertNotIn(summary, journal)
        yakala._agent_end(self.vault, self.state, fixture.job, terminal, summary)
        card = self.current(fixture.card)
        self.assertEqual(card['meta']['durum'], 'islendi')
        self.assertEqual(card['meta']['ajan_receipt'], saved['receipt'])
        self.assertEqual(card['body'], fixture.card['body'])

    def assertSummaryOmitted(self, visibility):
        fixture = self.prepared(download_names=())
        meta = dict(fixture.card['meta'], visibility=visibility)
        fixture.card['path'].write_text(yakala._dump(meta, fixture.card['body']), encoding='utf-8')
        result = self.job_folder(fixture.job) / 'result.json'
        manifest = json.loads(result.read_text(encoding='utf-8'))
        manifest['summary'] = 'PRIVATE_SUMMARY_CANARY: ad, adres ve ozel sonuc.'
        yakala._agent_json(result, manifest)
        self.finalize(fixture)
        journal = self.assertNewestEntry(fixture)
        self.assertNotIn('PRIVATE_SUMMARY_CANARY', journal)
        self.assertNotIn(fixture.job['request'], journal)
        self.assertNotIn(fixture.job['url'], journal)
        outcome = self.vault / fixture.job['outcome']
        self.assertIn('PRIVATE_SUMMARY_CANARY', yakala._agent_read_note(outcome, own=True))
        with self.assertRaisesRegex(ValueError, 'private'):
            yakala._agent_read_note(outcome)

    def test_private_card_summary_stays_in_private_result_and_out_of_journal(self):
        self.assertSummaryOmitted('private')

    def test_internal_card_can_also_have_a_private_summary(self):
        self.assertSummaryOmitted('internal')

    def test_change_seen_before_replace_keeps_the_other_writer_and_adds_no_entry(self):
        # Accepted residual risk (documented): a write landing after this check and before
        # os.replace is lost; there is no portable compare-and-swap for tools without our lock.
        fixture = self.prepared(download_names=())
        journal = fixture.card['path'].parent / 'Ajan' / ('Gunluk-' + yakala.now().strftime('%Y-%m') + '.md')
        journal.write_bytes(b'# Agent journal\r\n\r\nAn earlier entry.\r\n')
        concurrent = journal.read_bytes() + b'Concurrent editor: important new decision.\r\n'
        original = yakala._agent_insert_journal

        def insert(before, card):
            journal.write_bytes(concurrent)
            return original(before, card)

        with patch.object(yakala, '_agent_insert_journal', side_effect=insert), self.assertRaises(ValueError):
            self.finalize(fixture)
        self.assertEqual(journal.read_bytes(), concurrent)
        self.assertUntouched(fixture, 'last')
        saved = self.stored(fixture.job)
        self.assertTrue((self.vault / saved['outcome']).is_file())
        self.assertTrue((self.vault / saved['receipt']).is_file())
        self.assertNotIn('journal', saved)

    def test_unverified_receipt_keeps_outputs_and_never_overwrites_prior_memory(self):
        fixture = self.prepared()
        with self.assertRaises(ValueError):
            self.finalize(fixture, source='wrong-event')
        self.assertEqual(fixture.target.read_bytes(), self.TRACK)
        self.assertUntouched(fixture, 'card', 'last', 'other', 'note')
        saved = self.stored(fixture.job)
        self.assertNotEqual(saved['state'], 'completed')
        self.assertFalse(saved.get('receipt'))
        self.assertTrue(saved.get('outcome'))
        self.assertIn(json.dumps(str(fixture.target), ensure_ascii=False),
                      (self.vault / saved['outcome']).read_text(encoding='utf-8'))

    def test_only_a_known_receipt_status_is_a_verified_success(self):
        (self.vault / 'beyin.py').write_text('# Test receipt entry; never executed.\n', encoding='utf-8')
        (self.vault / 'memory').mkdir()
        self.configure()
        for status in (None, 'queued', 'timeout', 'unknown', 'approval_required', 'onay-bekliyor', 'success',
                       ' Recorded '):
            with self.subTest(status=status):
                _, job, _ = self.queued(text='Receipt status ' + str(status))
                fixture = types.SimpleNamespace(job=job, note={'path': job['card_path']})
                with self.receipt_process(fixture, status=status), self.assertRaises(ValueError):
                    yakala._agent_receipt(self.vault, self.state, job, 'Check pending status', [job['card_path']])

    def test_partial_publication_preserves_existing_target_and_records_actual_effects(self):
        fixture = self.prepared(download_names=('track.mp3', 'existing.mp3'))
        conflict = self.downloads / ('existing-yakala-' + fixture.job['id'][:8] + '.mp3')
        existing = b'An existing download belongs to the user.'
        conflict.write_bytes(existing)
        terminal, summary = self.finalize(fixture)
        self.assertEqual(terminal, 'approval_required')
        self.assertEqual(fixture.target.read_bytes(), self.TRACK)
        self.assertEqual(conflict.read_bytes(), existing)
        self.assertUntouched(fixture, 'card')
        folder = self.job_folder(fixture.job)
        self.assertEqual((folder / 'downloads/track.mp3').read_bytes(), self.TRACK)
        saved = self.stored(fixture.job)
        self.assertEqual([item['path'] for item in saved['published']], [str(fixture.target)])
        self.assertEqual(saved['published'][0]['sha256'], hashlib.sha256(self.TRACK).hexdigest())
        outcome = (self.vault / saved['outcome']).read_text(encoding='utf-8')
        self.assertIn('approval_required', outcome)
        self.assertIn(json.dumps(str(fixture.target), ensure_ascii=False), outcome)
        payload = json.loads((folder / 'receipt.json').read_text(encoding='utf-8'))
        self.assertIn('approval_required', payload['summary'])
        self.assertIn(saved['outcome'], payload['refs'])
        journal = self.assertNewestEntry(fixture)
        self.assertIn('approval_required', journal)
        partial = conflict.with_name(conflict.name + '.part')
        self.assertEqual(partial.read_bytes(), self.TRACK)
        self.assertEqual([entry['state'] for entry in saved['publication_intents']], ['published', 'copying'])
        self.assertEqual(saved['publication_intents'][1]['partial'], str(partial))
        self.assertIn(json.dumps(str(partial), ensure_ascii=False), outcome)
        self.assertEqual({path.name for path in self.downloads.iterdir()},
                         {fixture.target.name, conflict.name, partial.name})
        yakala._agent_end(self.vault, self.state, fixture.job, terminal, summary)
        self.assertEqual(self.current(fixture.card)['meta']['durum'], 'onay-bekliyor')

    def test_exit_zero_and_complete_without_a_verified_receipt_are_not_completion(self):
        fixture = self.prepared()
        with patch.object(yakala, '_agent_notify') as notify, self.receipt_process(fixture, source='missing'):
            self.run_client(fixture.job, session_id=fixture.job['session_id'])
        self.assertEqual(self.stored(fixture.job)['state'], 'approval_required')
        card = self.current(fixture.card)
        self.assertEqual(card['meta']['durum'], 'onay-bekliyor')
        self.assertEqual(card['body'], fixture.card['body'])
        self.assertEqual(notify.call_args_list, [
            mock.call(self.state, fixture.job['card_id'], 'started', fixture.job['card_path'], vault=self.vault),
            mock.call(self.state, fixture.job['card_id'], 'approval', fixture.job['card_path'], vault=self.vault)])
        self.assertUntouched(fixture, 'last')
        self.assertEqual(fixture.target.read_bytes(), self.TRACK)

    def test_timeout_closes_the_owned_process_tree_before_recording_terminal_status(self):
        self.configure(timeout_seconds=30)
        result, job, card = self.queued()
        observed = []
        owned = types.SimpleNamespace(process=types.SimpleNamespace(pid=4321,
                                      poll=Mock(return_value=None), wait=Mock()),
                                      close=Mock(side_effect=lambda: observed.append('tree-closed')))
        original_end = yakala._agent_end

        def record_end(*args):
            observed.append('terminal-recorded')
            return original_end(*args)

        # Model the Windows job's close boundary, without loading Win32 or signalling a real PID.
        worker_identity = yakala._agent_process_identity(os.getpid())
        with simulated('nt', 'unit-test'), \
                patch.object(yakala, '_agent_executable', return_value=['fake-claude']), \
                patch.object(yakala, '_agent_process_identity', return_value=worker_identity), \
                patch.object(yakala, '_agent_preflight'), patch.object(yakala, '_agent_owned_process', return_value=owned), \
                patch('time.monotonic', side_effect=[0, 31]), patch.object(yakala, '_agent_end', side_effect=record_end):
            yakala._agent_run_job(self.vault, self.state, job)
        self.assertEqual(observed, ['tree-closed', 'terminal-recorded'])
        owned.close.assert_called_once()
        owned.process.wait.assert_not_called()
        saved = self.stored(job)
        self.assertEqual(saved['state'], 'failed')
        self.assertIn('TimeoutError', saved['result_summary'])
        self.assertEqual(self.current(card)['meta']['durum'], 'hata')


class StorageFiles(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='yakala-storage-review-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.vault = self.base / 'Ornek Beyin'
        self.vault.mkdir()
        self.state, self.local_state = self.base / 'selected-state', self.base / 'default-state'
        default = patch.object(yakala, 'default_state', return_value=self.local_state)
        default.start()
        self.addCleanup(default.stop)

    def note(self, relative, body='Ordinary text'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8', newline='')
        return path

    def capture_folder(self, name):
        self.state.mkdir(exist_ok=True)
        (self.state / yakala.STATE_FILE).write_text(json.dumps({'klasor': name}), encoding='utf-8')
        (self.vault / name).mkdir(parents=True, exist_ok=True)

    def saved(self, job):
        folder = yakala._agent_job_dir(self.vault, self.state, job['id'])
        return json.loads((folder / 'job.json').read_text(encoding='utf-8'))

    def job(self, url='https://example.com/source'):
        result = yakala.capture(self.vault, url=url, state=self.state)
        return {'id': str(uuid.uuid4()), 'card_id': result['id'], 'card_path': result['path'],
                'state': 'running', 'client': 'claude', 'url': url,
                'config': dict(yakala._agent_defaults(self.vault), client='claude',
                               downloads_dir=str(self.base / 'Downloads'))}


class PublicationFallbackTest(StorageFiles):
    def no_links(self):
        return patch.object(yakala.os, 'link', side_effect=OSError(errno.ENOTSUP, 'No hard links'))

    def tearDown(self):
        self.assertEqual(list(self.vault.glob('.ajan-new-*')), [])  # no private stage stays behind

    def test_native_fallback_publishes_exact_durable_bytes_without_temporary_alias(self):
        target = self.vault / 'tam-sonuc.json'
        data = ('{"sonuc":"\u00fc\u011f\u0131"}\n' * 1000).encode('utf-8')
        original = yakala.os.fsync
        visible = []

        def observe(fd):
            visible.append(target.exists())
            return original(fd)

        with self.no_links(), patch.object(yakala.os, 'fsync', side_effect=observe):
            yakala._agent_create_bytes(target, data)
        self.assertFalse(visible[0])
        self.assertEqual(target.read_bytes(), data)

    def test_existing_and_racing_files_and_folders_are_not_replaced(self):
        existing = self.note('existing.md', 'USER BYTES')
        racing, folder = self.vault / 'racing.md', self.vault / 'folder'
        self.note('folder/keep.txt', 'KEEP')
        rename = yakala._agent_rename_noreplace

        def competing_writer(source, destination):
            if destination == racing:
                racing.write_bytes(b'OTHER WRITER')
            return rename(source, destination)

        with self.no_links(), patch.object(yakala, '_agent_rename_noreplace', side_effect=competing_writer):
            for target, error in ((existing, FileExistsError), (racing, FileExistsError), (folder, OSError)):
                with self.subTest(target=target.name), self.assertRaises(error):
                    yakala._agent_create_bytes(target, b'agent bytes')
        self.assertEqual((existing.read_bytes(), racing.read_bytes()), (b'USER BYTES', b'OTHER WRITER'))
        self.assertEqual((folder / 'keep.txt').read_bytes(), b'KEEP')

    def test_symlink_target_and_linked_parent_are_refused(self):
        outside = self.base / 'outside'
        outside.mkdir()
        target = outside / 'keep.md'
        target.write_bytes(b'OUTSIDE')
        try:
            (self.vault / 'link.md').symlink_to(target)
            (self.vault / 'linked-dir').symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest('Symlink creation unavailable: ' + str(exc))
        with self.no_links():
            for path in (self.vault / 'link.md', self.vault / 'linked-dir/new.md'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    yakala._agent_create_bytes(path, b'agent result')
        self.assertEqual(target.read_bytes(), b'OUTSIDE')
        self.assertFalse((outside / 'new.md').exists())

    def test_a_failed_write_or_publication_leaves_no_destination(self):
        target = self.vault / 'result.json'
        for name, failure in (
                ('content fsync', patch.object(yakala.os, 'fsync', side_effect=OSError(errno.ENOSPC, 'Disk full'))),
                ('exclusive rename', patch.object(yakala, '_agent_rename_noreplace',
                                                  side_effect=OSError(errno.ENOTSUP, 'No exclusive rename')))):
            with self.subTest(failure=name), self.no_links(), failure, self.assertRaises(OSError):
                yakala._agent_create_bytes(target, b'partial result')
            self.assertFalse(target.exists())

    def test_permission_failure_is_not_treated_as_filesystem_capability_failure(self):
        with patch.object(yakala.os, 'link', side_effect=PermissionError(errno.EACCES, 'Denied')), \
                patch.object(yakala, '_agent_rename_noreplace') as rename:
            with self.assertRaises(PermissionError):
                yakala._agent_create_bytes(self.vault / 'result.json', b'data')
        rename.assert_not_called()

    def test_changed_stage_is_not_published_or_removed_as_our_private_file(self):
        target = self.vault / 'result.json'
        replaced = []

        def swap(source, destination, **options):
            source.rename(self.vault / 'original.owned')  # Retain the inode to preclude reuse.
            source.write_bytes(b'REPLACEMENT OWNED BY ANOTHER WRITER')
            replaced.append(source)
            raise OSError(errno.ENOTSUP, 'No links')

        with patch.object(yakala.os, 'link', side_effect=swap):
            with self.assertRaisesRegex(ValueError, 'Gecici yayin dosyasi degisti'):
                yakala._agent_create_bytes(target, b'original result')
        self.assertFalse(target.exists())
        self.assertEqual(replaced[0].read_bytes(), b'REPLACEMENT OWNED BY ANOTHER WRITER')
        replaced[0].unlink()

    def test_linux_and_macos_exclusive_flags_and_errno_are_used(self):
        source, target = self.vault / 'source', self.vault / 'target'
        for platform, symbol, expected in (
                ('linux', 'renameat2', (-100, os.fsencode(source), -100, os.fsencode(target), 1)),
                ('android', 'renameat2', (-100, os.fsencode(source), -100, os.fsencode(target), 1)),
                ('darwin', 'renamex_np', (os.fsencode(source), os.fsencode(target), 4))):
            call = Mock(return_value=0)
            library = types.SimpleNamespace(**{symbol: call})
            with self.subTest(platform=platform), patch.object(sys, 'platform', platform), \
                    patch.object(C, 'CDLL', return_value=library):
                yakala._agent_rename_noreplace(source, target)
                call.assert_called_once_with(*expected)
                call.return_value = -1
                with patch.object(C, 'get_errno', return_value=errno.EEXIST):
                    with self.assertRaises(FileExistsError):
                        yakala._agent_rename_noreplace(source, target)

    def test_windows_uses_rename_without_replace_or_cross_volume_copy_flags(self):
        source, target = self.vault / 'source', self.vault / 'target'
        native = Mock()
        with patch.object(sys, 'platform', 'win32'), \
                patch.object(yakala, 'os', types.SimpleNamespace(name='nt', rename=native)):
            yakala._agent_rename_noreplace(source, target)
        native.assert_called_once_with(source, target)

    def test_missing_native_symbol_does_not_fall_back_to_overwriting_rename(self):
        with patch.object(sys, 'platform', 'linux'), patch.object(C, 'CDLL', return_value=object()), \
                patch.object(yakala.os, 'replace') as replace, patch.object(yakala.os, 'rename') as rename:
            with self.assertRaises(OSError):
                yakala._agent_rename_noreplace(self.vault / 'source', self.vault / 'target')
        replace.assert_not_called()
        rename.assert_not_called()

    def test_two_real_processes_publish_one_complete_winner(self):
        target = self.vault / 'winner.md'
        program = '''
import errno, pathlib, sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as yakala
print('ready', flush=True)
sys.stdin.readline()
try:
    with patch.object(yakala.os, 'link', side_effect=OSError(errno.ENOTSUP, 'No hard links')):
        yakala._agent_create_bytes(pathlib.Path(sys.argv[2]), sys.argv[3].encode() * 200000)
except FileExistsError:
    print('conflict', flush=True)
else:
    print('published', flush=True)
'''
        processes = [subprocess.Popen([sys.executable, '-c', program, str(SCRIPTS), str(target), value],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True, env=inherited_env()) for value in ('A', 'B')]
        try:
            for process in processes:
                self.assertEqual(process.stdout.readline().strip(), 'ready')
            for process in processes:
                process.stdin.write('go\n')
                process.stdin.flush()
            results = []
            for process in processes:
                output, error = process.communicate(timeout=15)
                self.assertEqual(process.returncode, 0, error)
                results.append(output.strip())
            self.assertCountEqual(results, ['published', 'conflict'])
            self.assertIn(target.read_bytes(), (b'A' * 200000, b'B' * 200000))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.communicate(timeout=5)

    def prepared_download(self):
        job = self.job()
        folder = yakala._agent_job_dir(self.vault, self.state, job['id'])
        (folder / 'downloads').mkdir(parents=True)
        data = b'ID3\x04\x00\x00\x00\x00\x00\x00Verified media'
        (folder / 'downloads/track.mp3').write_bytes(data)
        item = {'filename': 'track.mp3', 'staging_path': 'track.mp3', 'bytes': len(data),
                'sha256': hashlib.sha256(data).hexdigest(), 'source_url': job['url']}
        yakala._agent_json(folder / 'download-manifests/track.mp3.json', item)
        return job, item, data

    def test_download_final_publication_also_works_without_hard_links(self):
        job, item, data = self.prepared_download()
        with self.no_links():
            published = yakala._agent_publish_downloads(self.vault, self.state, job, {'downloads': [item]})
        target = Path(published[0]['path'])
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(target.with_name(target.name + '.part').exists())
        saved = self.saved(job)
        self.assertEqual(saved['publication_intents'][0]['state'], 'published')
        self.assertEqual(saved['published'], published)

    def test_download_conflict_keeps_user_bytes_and_complete_part(self):
        job, item, data = self.prepared_download()
        destination = Path(job['config']['downloads_dir'])
        destination.mkdir()
        target = destination / ('track-yakala-' + job['id'][:8] + '.mp3')
        target.write_bytes(b'USER TRACK')
        with self.no_links(), self.assertRaises(FileExistsError):
            yakala._agent_publish_downloads(self.vault, self.state, job, {'downloads': [item]})
        self.assertEqual(target.read_bytes(), b'USER TRACK')
        self.assertEqual(target.with_name(target.name + '.part').read_bytes(), data)
        self.assertEqual(job['published'], [])


class CaptureStoreScopeTest(StorageFiles):
    def assert_closed(self, path, canary):
        with self.assertRaises(ValueError):
            yakala._agent_safe_note(self.vault, path, state=self.state)
        self.assertEqual(yakala._agent_note_search(self.vault, canary, self.state)['matches'], [])

    def test_unrelated_case_variants_of_dosyalar_are_readable_and_searchable(self):
        job = self.job()
        for relative in ('Dosyalar/ordinary.md', 'knowledge/DOSYALAR/plan.md', 'projects/Dosyalar/notes/idea.md'):
            self.note(relative, 'NORMAL_FOLDER_CANARY')
            safe = yakala._agent_safe_note(self.vault, relative, job, state=self.state)
            self.assertEqual(yakala._agent_read_note(safe), 'NORMAL_FOLDER_CANARY')
        matches = yakala._agent_note_search(self.vault, 'NORMAL_FOLDER_CANARY', self.state)['matches']
        self.assertEqual(len(matches), 3)

    def test_actual_store_requires_link_even_for_ordinary_filename(self):
        job = self.job()
        parent = Path(job['card_path']).parent
        own = (parent / yakala.FILES / 'linked.md').as_posix()
        other = (parent / yakala.FILES / 'other.md').as_posix()
        self.note(own, 'OWN_CAPTURE')
        self.note(other, 'OTHER_CAPTURE')
        card = self.vault / job['card_path']
        card.write_text(card.read_text(encoding='utf-8') + '\n## Dosyalar\n\n- [[' + own + ']]\n', encoding='utf-8')
        self.assertEqual(yakala._agent_safe_note(self.vault, own, job, state=self.state), self.vault / own)
        with self.assertRaises(ValueError):
            yakala._agent_safe_note(self.vault, other, job, state=self.state)
        self.assertEqual(yakala._agent_note_search(self.vault, 'CAPTURE', self.state)['matches'], [])

    def test_custom_configured_store_is_protected_before_first_card_commit(self):
        self.capture_folder('work/collect')
        path = 'work/collect/DOSYALAR/copied.md'
        self.note(path, 'COPY_IN_PROGRESS_CANARY')
        self.assert_closed(path, 'COPY_IN_PROGRESS_CANARY')

    def test_historical_moved_store_stays_private_after_inbox_change(self):
        job = self.job()
        parent = (self.vault / job['card_path']).parent
        self.note((parent.relative_to(self.vault) / 'dosyalar/nested/private.md').as_posix(), 'OLD_STORE_CANARY')
        moved = self.vault / 'old-collection'
        parent.rename(moved)
        self.capture_folder('current-collection')
        # No newly introduced marker, nor reliance on the old store's name or .gitignore.
        self.assertFalse((moved / 'dosyalar/.gitignore').exists())
        self.assert_closed('old-collection/dosyalar/nested/private.md', 'OLD_STORE_CANARY')

    def test_an_ordinary_dosyalar_folder_is_not_taken_for_an_attachment_store(self):
        self.note('knowledge/example.md', '---\ntitle: example\n---\nExample:\ntur: yakala\n')
        path = self.note('knowledge/Dosyalar/ordinary.md', 'NORMAL_BODY_CANARY')
        self.note('knowledge/Dosyalar/.gitignore', '*.tmp\n')
        self.assertEqual(yakala._agent_safe_note(self.vault, path.relative_to(self.vault).as_posix()), path)

    def test_orphaned_captured_files_remain_private_after_their_cards_move_away(self):
        incoming = self.base / 'incoming.md'
        incoming.write_text('ORPHAN_CAPTURE_CANARY', encoding='utf-8')
        self.capture_folder('original-capture')
        captured = yakala.capture(self.vault, files=[incoming], state=self.state)
        card = self.vault / captured['path']
        original = card.parent
        card.rename(self.vault / 'moved-card.md')
        self.capture_folder('new-capture')
        self.assertEqual((original / 'dosyalar/.gitignore').read_text(), '*\n')
        self.assert_closed('original-capture/dosyalar/incoming.md', 'ORPHAN_CAPTURE_CANARY')

    def test_private_metadata_inside_ordinary_dosyalar_is_still_respected(self):
        path = self.note('knowledge/Dosyalar/personal.md', '---\nvisibility: private\n---\nPRIVATE_CANARY')
        safe = yakala._agent_safe_note(self.vault, path.relative_to(self.vault).as_posix())
        with self.assertRaises(ValueError):
            yakala._agent_read_note(safe)
        self.assertEqual(yakala._agent_note_search(self.vault, 'PRIVATE_CANARY', self.state)['matches'], [])


class AgentJournalTest(StorageFiles):
    def journal_job(self):
        # A fresh source per job: capturing the same URL again returns the existing card instead.
        job = self.job('https://example.com/j/' + uuid.uuid4().hex[:6])
        job.update(session_id=str(uuid.uuid4()), journal_time='2026-10-20T12:34:56+03:00',
                   outcome=(Path(job['card_path']).parent / 'Ajan' / job['id'] / '__host-result.md').as_posix(),
                   receipt='memory/receipt-' + job['id'] + '.md')
        self.note(job['outcome'], '---\nvisibility: private\n---\nPRIVATE_RESULT_CANARY')
        self.note(job['receipt'], '# Receipt\n')
        return job

    def write(self, job, terminal='completed'):
        return yakala._agent_write_journal(self.vault, self.state, job, terminal)

    def journal(self, job):
        return self.vault / Path(job['outcome']).parent.parent / 'Gunluk-2026-10.md'

    def test_configured_capture_folder_is_used_without_companion_scan(self):
        self.capture_folder('Custom/Captures')
        job = self.journal_job()
        unrelated = [self.note(path, '# User session\n') for path in (
            '850-Companion/Last-Session.md', '850-Echo/Last-Session.md',
            'archive/850-Companion/Last-Session.md', 'projects/docs/Last-Session.md')]
        before = [path.read_bytes() for path in unrelated]
        with patch.object(yakala.os, 'scandir', side_effect=AssertionError('No companion discovery')):
            journal = self.write(job)
        self.assertEqual(journal, self.vault / 'Custom/Captures/Ajan/Gunluk-2026-10.md')
        self.assertEqual([path.read_bytes() for path in unrelated], before)
        self.assertEqual(job['journal'], 'Custom/Captures/Ajan/Gunluk-2026-10.md')

    def test_missing_file_has_internal_frontmatter_title_and_one_short_entry(self):
        job = self.journal_job()
        journal = self.write(job)
        text = yakala._agent_read_note(journal)  # No own/private exemption.
        self.assertIn('visibility: "internal"', text)
        self.assertIn('# Yakala ajan gunlugu - 2026-10\n\n- 2026-10-20 12:34', text)
        entry = text[text.index('- 2026-10-20'):]
        self.assertEqual(entry.count('<!-- yakala-ajan:' + job['id'] + ' -->'), 1)
        self.assertLessEqual(len(entry), 300)  # Includes all link targets and the UUID marker.
        self.assertIn('claude · ' + job['session_id'][:8] + ' · completed', entry)
        self.assertNotIn(job['session_id'], entry)
        matches = yakala._agent_note_search(self.vault, 'Gunluk-2026-10', self.state)['matches']
        self.assertEqual([item['path'] for item in matches], [job['journal']])

    def test_repeat_after_reload_and_month_rollover_keeps_one_byte_identical_entry(self):
        job = self.journal_job()
        journal = self.write(job)
        before = journal.read_bytes()
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 11, 1)), \
                patch.object(yakala, 'write_file') as replace, patch.object(yakala, '_agent_create_bytes') as create:
            self.assertEqual(self.write(self.saved(job)), journal)
        self.assertNotIn(journal, [call.args[0] for call in replace.call_args_list])
        create.assert_not_called()
        self.assertEqual(journal.read_bytes(), before)
        self.assertFalse(journal.with_name('Gunluk-2026-11.md').exists())

    def test_first_attempt_pins_month_before_publication_even_when_write_fails(self):
        job = self.journal_job()
        job.pop('journal_time')
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 10, 31, 23, 59)), \
                patch.object(yakala, '_agent_create_bytes', side_effect=OSError('Disk full')), \
                self.assertRaises(OSError):
            self.write(job)
        saved = self.saved(job)
        self.assertEqual(saved['journal_time'], '2026-10-31T23:59:00')
        self.assertNotIn('journal', saved)
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 11, 1)):
            journal = self.write(saved)
        self.assertEqual(journal.name, 'Gunluk-2026-10.md')
        self.assertEqual(journal.read_text(encoding='utf-8').count('<!-- yakala-ajan:'), 1)

    def test_newest_first_preserves_frontmatter_earlier_bytes_and_crlf(self):
        first = self.journal_job()
        journal = self.write(first)
        before = journal.read_bytes().replace(b'\n', b'\r\n')
        journal.write_bytes(before)
        second = self.journal_job()
        second['journal_time'] = '2026-10-20T12:35:00+03:00'
        self.write(second, 'approval_required')
        text = journal.read_bytes()
        split = before.index(b'- 2026-10-20')
        self.assertTrue(text.startswith(before[:split]))
        self.assertTrue(text.endswith(before[split:]))
        self.assertLess(text.index(second['id'].encode()), text.index(first['id'].encode()))
        self.assertEqual(text.count(b'\n'), text.count(b'\r\n'))
        self.assertEqual(text.count(b'# Yakala ajan gunlugu'), 1)
        self.assertEqual(text.count(b'<!-- yakala-ajan:'), 2)
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))

        # A BOM stays above the frontmatter.
        before = b'\xef\xbb\xbf' + text
        journal.write_bytes(before)
        self.write(self.journal_job())
        text = journal.read_bytes()
        self.assertTrue(text.startswith(before[:split + 3]), text[:200])
        self.assertTrue(text.endswith(before[split + 3:]))
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))

    def test_new_job_in_new_month_creates_separate_journal_and_ignores_a_legacy_last_session(self):
        job = self.journal_job()
        job['last_session'] = 'nonexistent/Last-Session.md'
        october = self.write(job)
        self.assertNotIn('last_session', job)
        self.assertFalse((self.vault / 'nonexistent').exists())
        before = october.read_bytes()
        next_job = self.journal_job()
        next_job['journal_time'] = '2026-11-01T00:00:00+03:00'
        november = self.write(next_job)
        self.assertEqual(november.name, 'Gunluk-2026-11.md')
        self.assertEqual(october.read_bytes(), before)
        self.assertNotIn(job['id'], november.read_text(encoding='utf-8'))

    def test_linked_journal_is_not_followed(self):
        job = self.journal_job()
        outside = self.note('elsewhere/user.md', 'USER BYTES')
        journal = self.journal(job)
        try:
            journal.symlink_to(outside)
        except OSError as exc:
            self.skipTest('Symlink creation unavailable: ' + str(exc))
        with self.assertRaises(ValueError):
            self.write(job)
        self.assertEqual(outside.read_bytes(), b'USER BYTES')

    def test_linked_journal_directory_is_not_followed(self):
        job = self.journal_job()
        other = self.vault / 'Other'
        other.mkdir()
        # Use a fresh card parent so the per-job notes do not already occupy Ajan/.
        job['card_path'] = 'Other/card.md'
        self.note(job['card_path'])
        try:
            (other / 'Ajan').symlink_to(self.vault / Path(job['outcome']).parent.parent, target_is_directory=True)
        except OSError as exc:
            self.skipTest('Symlink creation unavailable: ' + str(exc))
        with self.assertRaises(ValueError):
            self.write(job)
        self.assertFalse((other / 'Ajan/Gunluk-2026-10.md').exists())

    def test_creation_race_does_not_replace_other_writer(self):
        job = self.journal_job()
        original = yakala._agent_create_bytes

        def race(path, data):
            path.write_bytes(b'OTHER WRITER')
            return original(path, data)

        with patch.object(yakala, '_agent_create_bytes', side_effect=race), self.assertRaises(FileExistsError):
            self.write(job)
        self.assertEqual(self.journal(job).read_bytes(), b'OTHER WRITER')
        self.assertNotIn('journal', job)

    def test_full_readback_is_verified_even_when_marker_survives(self):
        job = self.journal_job()
        original = yakala._agent_create_bytes

        def corrupt(path, data):
            return original(path, data.replace(b'completed', b'CORRUPTED'))

        with patch.object(yakala, '_agent_create_bytes', side_effect=corrupt), \
                self.assertRaisesRegex(ValueError, 'geri okunamadi'):
            self.write(job)
        self.assertNotIn('journal', job)

    def test_oversized_journal_is_preserved(self):
        job = self.journal_job()
        journal = self.journal(job)
        before = b'x' * (2 * 1024 * 1024 + 1)
        journal.write_bytes(before)
        with self.assertRaisesRegex(ValueError, 'cok buyuk'):
            self.write(job)
        self.assertEqual(journal.read_bytes(), before)


class CaptureLockScopeTest(StorageFiles):
    @unittest.skipIf(os.name == 'nt', 'Windows uses its existing named mutex')
    def test_agent_disabled_capture_creates_no_vault_lock_or_agent_state(self):
        yakala.capture(self.vault, text='ordinary capture', state=self.state)
        self.assertFalse((self.vault / '.beyin-yakala-card.lock').exists())
        self.assertTrue(yakala._capture_lock_path(self.vault).is_file())
        self.assertFalse((self.local_state / 'yakala/ajan').exists())
        self.assertFalse((self.state / 'yakala/ajan').exists())

    @unittest.skipIf(os.name == 'nt', 'Windows uses its existing named mutex')
    def test_lock_domain_does_not_change_with_enabled_agent_or_pinned_state(self):
        expected = yakala._capture_lock_path(self.vault)
        self.note('.beyin-runtime.json', json.dumps({'state': str(self.state)}))
        for client in ('claude', 'kapali'):
            yakala._agent_json(yakala._agent_root(self.state) / 'config.json',
                               dict(yakala._agent_defaults(self.vault), client=client))
            yakala.capture(self.vault, text=client, state=self.state)
            self.assertEqual(yakala._capture_lock_path(self.vault), expected)
        self.assertFalse((self.vault / '.beyin-yakala-card.lock').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX cross-process flock integration')
    def test_different_explicit_states_still_serialize_two_real_processes(self):
        program = '''
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as yakala
yakala.default_state = lambda vault: Path(sys.argv[3])
print('ready', flush=True)
yakala.capture(Path(sys.argv[2]), text='from child', state=Path(sys.argv[4]))
print('captured', flush=True)
'''
        process = None
        try:
            with yakala._WindowsCommitLock(self.vault):
                process = subprocess.Popen([sys.executable, '-c', program, str(SCRIPTS), str(self.vault),
                                            str(self.local_state), str(self.base / 'another-selected-state')],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           env=inherited_env())
                self.assertEqual(process.stdout.readline().strip(), 'ready')
                with self.assertRaises(subprocess.TimeoutExpired):
                    process.communicate(timeout=0.3)
                self.assertEqual(yakala.cards(self.vault, self.state), [])
            output, error = process.communicate(timeout=10)
            self.assertEqual(process.returncode, 0, error)
            self.assertIn('captured', output)
            self.assertEqual(len(yakala.cards(self.vault, self.state)), 1)
        finally:
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate(timeout=5)


class LocalDiskPathTest(unittest.TestCase):
    """The network-path guard must not refuse a local disk written with the long-path prefix.

    Python under the Claude desktop app (an MSIX package) resolves the state folder to
    `\\\\?\\C:\\Users\\...`; every agent path then starts with two backslashes like a share.
    """

    def test_long_path_prefix_on_a_drive_is_local(self):
        for text in ('C:\\Users\\a\\state', '\\\\?\\C:\\Users\\a\\state', '\\\\?\\d:\\x', '//?/C:/Users/a'):
            with self.subTest(text=text):
                self.assertTrue(yakala._agent_local_path(text))

    def test_shares_devices_and_bare_prefixes_stay_refused(self):
        for text in ('\\\\server\\share\\x', '//server/share/x', '\\\\?\\UNC\\server\\share\\x',
                     '\\\\.\\C:\\x', '\\\\.\\pipe\\x', '\\\\?\\Volume{0}\\x', '\\\\?\\C:', '\\\\?\\', '\\\\?\\1:\\x'):
            with self.subTest(text=text):
                self.assertFalse(yakala._agent_local_path(text))

    @unittest.skipUnless(os.name == 'nt', 'Windows long-path prefix')
    def test_agent_paths_under_a_long_path_state_are_accepted(self):
        with tempfile.TemporaryDirectory() as folder:
            long = Path('\\\\?\\' + str(Path(folder).resolve()))
            self.assertEqual(yakala._agent_no_links(long / 'yakala' / 'ajan'), long / 'yakala' / 'ajan')
            created = yakala._agent_private_dir(long / 'yakala' / 'ajan' / 'jobs')
            self.assertTrue(Path(folder, 'yakala', 'ajan', 'jobs').is_dir())
            self.assertEqual(created, long / 'yakala' / 'ajan' / 'jobs')
        with self.assertRaisesRegex(ValueError, 'yerel diskte'):
            yakala._agent_no_links(Path('\\\\?\\UNC\\server\\share\\state'))


if __name__ == '__main__':
    unittest.main()
