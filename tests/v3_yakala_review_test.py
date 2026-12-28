"""Job budgets and trust boundaries with real interprocess locks."""
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types
import unittest
import uuid
from unittest.mock import patch
from v3_yakala_windows_test import wait_until

from v3_package_helpers import inherited_env
import v3_yakala_ajan_test as fixtures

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

if __name__ == '__main__':
    unittest.main()
