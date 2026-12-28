"""Synthetic durable Hermes counters: no Hermes account, user data, or network."""
import hashlib
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

from v3_hermes_test import HermesCase, MODULE

def key(session):
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


class HermesTurnStateTest(HermesCase):
    def setUp(self):
        super().setUp()
        self.file = self.state / self.module.TURNS_FILE
        self.run = self.enterContext(patch.object(self.module, 'run_hook', return_value='ctx'))

    def seed(self, session='synthetic-session', turns=14, platform='cli', at=None):
        self.file.write_text(json.dumps({'schema': 2, 'sessions': {
            key(session): {'turns': turns, 'platform': platform, 'at': time.time() if at is None else at}
        }}), encoding='utf-8')

    def turn(self, hooks, session='synthetic-session', **kw):
        kw.setdefault('platform', 'mattermost')
        return hooks['pre_llm_call'](session_id=session, user_message='synthetic prompt', **kw)

    def reminders(self, hooks, first, count):
        return [i for i in range(first, first+count) if '[Hafıza]' in self.turn(hooks)['context']]

    def stored(self):
        return json.loads(self.file.read_text(encoding='utf-8'))['sessions']

    def test_failed_replace_does_not_repeat_turn_15_and_recovers_pending_delta(self):
        self.seed()
        original = self.file.read_bytes()
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError('synthetic private path')), \
                self.assertLogs(self.module.LOGGER, level='WARNING') as logs:
            self.assertEqual(self.reminders(hooks, 15, 17), [15, 30])
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn('synthetic private path', '\n'.join(logs.output))
        # Another process can commit while this process retains unwritten increments.
        self.turn(self.hooks())
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 33)

    def test_session_ids_are_stored_as_hashes_only(self):
        session = 'synthetic-private-chat-id-987654'
        self.seed(session=session)
        result = self.turn(self.hooks(), session)
        self.assertIn('15. mesaj', result['context'])
        data = json.loads(self.file.read_text(encoding='utf-8'))
        self.assertEqual(data['schema'], 2)
        self.assertEqual(data['sessions'][key(session)]['turns'], 15)
        for path in self.state.iterdir():
            if path.is_file():
                self.assertNotIn(session.encode(), path.read_bytes())
                self.assertNotIn(b'synthetic prompt', path.read_bytes())

    def test_unreadable_or_malformed_file_is_preserved_while_memory_advances(self):
        self.seed()
        hooks = self.hooks()
        self.turn(hooks)
        original = self.file.read_bytes()
        with patch.object(self.module, 'load_turns', side_effect=PermissionError()), self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(hooks, 16, 15), [30])
        self.assertEqual(self.file.read_bytes(), original)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 31)
        self.file.write_bytes(b'{synthetic malformed')
        with self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(self.hooks(), 1, 30), [15, 30])
        self.assertEqual(self.file.read_bytes(), b'{synthetic malformed')

    def test_expired_state_is_not_resumed_and_cache_cannot_resurrect_finalized_state(self):
        self.seed(at=time.time() - self.module.TURNS_KEEP_SECONDS - 1)
        one = self.hooks()
        self.assertNotIn('[Hafıza]', self.turn(one)['context'])
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 1)
        two = self.hooks()
        two['on_session_finalize'](session_id='synthetic-session')
        self.turn(one)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 1)

    def test_successful_finalize_does_not_override_another_process_reopening_session(self):
        self.seed()
        one = self.hooks()
        one['on_session_finalize'](session_id='synthetic-session')
        two = self.hooks()
        self.turn(two, is_first_turn=True, platform='telegram')
        self.turn(one)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 2)
        self.assertEqual(self.stored()[key('synthetic-session')]['platform'], 'telegram')

    @unittest.skipIf(os.name == 'nt', 'POSIX permission fixture')
    def test_real_permission_errors_preserve_state_and_cadence(self):
        for path, mode, access, restore in [(self.state, 0o500, os.W_OK, 0o700), (self.file, 0, os.R_OK, 0o600)]:
            with self.subTest(path=path):
                self.seed()
                hooks = self.hooks()
                if path == self.file:
                    self.turn(hooks)
                original = self.file.read_bytes()
                path.chmod(mode)
                try:
                    if os.access(path, access):
                        self.skipTest('executor bypasses POSIX permissions')
                    with self.assertLogs(self.module.LOGGER):
                        if path == self.file:
                            self.assertEqual(self.reminders(hooks, 16, 15), [30])
                        else:
                            self.assertEqual(self.reminders(hooks, 15, 2), [15])
                finally:
                    path.chmod(restore)
                self.assertEqual(self.file.read_bytes(), original)
                self.turn(hooks)
                self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 31 if path == self.file else 17)

    def test_failed_finalize_discards_unwritten_delta_even_when_disk_stays_unreadable(self):
        self.seed(platform='telegram')
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks)
            hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.assertEqual([call.args[2]['hook_event_name'] for call in self.run.call_args_list], ['UserPromptSubmit'])
        with patch.object(self.module, 'load_turns', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks, is_first_turn=True, platform='mattermost')
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 2)

    def test_repeated_failed_finalize_keeps_known_unattended_platform(self):
        self.seed(platform='telegram')
        hooks = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            for _ in range(2):
                hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.run.assert_not_called()
        self.assertNotIn(key('synthetic-session'), self.stored())

    def test_failed_finalize_does_not_override_newer_disk_platform_on_recovery(self):
        self.seed(platform='cli')
        one = self.hooks()
        with patch.object(self.module.os, 'replace', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            one['on_session_finalize'](session_id='synthetic-session')
            self.turn(one, is_first_turn=True, platform='mattermost')
        two = self.hooks()
        self.turn(two, is_first_turn=True, platform='telegram')
        self.turn(one)
        self.assertEqual(self.stored()[key('synthetic-session')]['platform'], 'telegram')
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 17)

    def test_retention_bounds_include_dirty_memory_and_reject_nonfinite_times(self):
        records = {key('synthetic-' + str(i)): {'turns': 14, 'platform': 'telegram', 'at': time.time() - i}
                   for i in range(self.module.TURNS_KEEP_MAX + 10)}
        for value in ('nan', 'inf'):
            records[key(value)] = dict(turns=14, platform='cli', at=float(value))
        self.file.write_text(json.dumps({'schema': 2, 'sessions': records}), encoding='utf-8')
        hooks = self.hooks()
        self.turn(hooks)
        self.assertEqual(len(self.stored()), self.module.TURNS_KEEP_MAX)
        self.assertTrue(self.stored().keys().isdisjoint(map(key, ('synthetic-209', 'nan', 'inf'))))
        # Windows can return the same wall time for many turns in a burst.
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'load_turns', side_effect=PermissionError()), \
                self.assertLogs(self.module.LOGGER, level='WARNING'):
            for i in range(self.module.TURNS_KEEP_MAX + 1):
                self.turn(hooks, 'synthetic-dirty-' + str(i), is_first_turn=True, platform='mattermost')
            # The oldest local delta was evicted rather than growing forever.
            self.turn(hooks, 'synthetic-dirty-0')
        self.turn(hooks, 'synthetic-dirty-0')
        self.assertEqual(self.stored()[key('synthetic-dirty-0')]['turns'], 2)

    def test_same_tick_persistence_keeps_most_recent_touches_across_restart(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first'):
                self.turn(hooks, session)
            # The stored order must break ties even after the process-local cache is gone.
            self.turn(self.hooks(), 'synthetic-third')
        records = self.stored()
        self.assertEqual(set(records), {key('synthetic-first'), key('synthetic-third')})
        self.assertEqual(records[key('synthetic-first')]['turns'], 2)
        self.assertEqual(records[key('synthetic-third')]['turns'], 1)

    def test_same_tick_cwd_cache_keeps_most_recent_touches(self):
        with patch.object(self.module.time, 'time', return_value=time.time()), \
                patch.object(self.module, 'TURNS_KEEP_MAX', 2):
            hooks = self.hooks()
            for session in ('synthetic-first', 'synthetic-second', 'synthetic-first', 'synthetic-third'):
                self.turn(hooks, session, cwd=str(self.vault / session))
            calls = self.run.call_count
            hooks['on_session_finalize'](session_id='synthetic-second')
            self.assertEqual(self.run.call_count, calls, 'an evicted session has no admitted evidence left')
            for session in ('synthetic-first', 'synthetic-third'):
                hooks['on_session_finalize'](session_id=session)
                self.assertEqual(self.run.call_args.args[2]['cwd'], str(self.vault / session))

    def test_first_turn_without_platform_does_not_forget_known_unattended_platform(self):
        self.seed(platform='telegram')
        original = self.file.read_bytes()
        hooks = self.hooks()
        self.assertIsNone(self.turn(hooks, is_first_turn=True, platform=None), 'no platform, no admission')
        self.assertEqual(self.file.read_bytes(), original, 'a refused turn leaves the stored platform alone')
        hooks['on_session_finalize'](session_id='synthetic-session', platform='gateway')
        self.run.assert_not_called()

    def test_malformed_numeric_time_and_surrogate_id_fail_open(self):
        self.seed(session='synthetic-invalid-time', at=10 ** 400)
        hooks = self.hooks()
        self.turn(hooks, 'synthetic-\ud800')
        self.assertEqual(len(self.stored()), 1)
        self.assertEqual(next(iter(self.stored().values()))['turns'], 1)
        self.turn(hooks, 'synthetic-\ud801')
        self.assertEqual(sorted(r['turns'] for r in self.stored().values()), [1, 1])

    @unittest.skipIf(os.name == 'nt', 'POSIX unlock injection; close releases the real lock')
    def test_unlock_error_after_commit_does_not_replay_committed_increment(self):
        import fcntl
        self.seed()
        hooks = self.hooks()
        flock = fcntl.flock
        def failing_unlock(fd, operation):
            if operation == fcntl.LOCK_UN:
                raise OSError('synthetic unlock error')
            return flock(fd, operation)
        with patch.object(fcntl, 'flock', failing_unlock), self.assertLogs(self.module.LOGGER, level='WARNING'):
            self.turn(hooks)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 16)

    def worker(self, code, *args):
        prelude = 'import sys,time\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nimport beyin_v3_hermes as m\n'
        process = subprocess.Popen([sys.executable, '-c', prelude + code, str(MODULE.parent), *args],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='utf-8', env=inherited_env())
        def stop():
            if process.poll() is None:
                process.kill()
                process.communicate()
        self.addCleanup(stop)
        self.assertEqual(process.stdout.readline().strip(), 'ready')
        return process

    def test_lock_timeout_is_bounded_and_deferred_turns_reconcile(self):
        self.seed()
        original = self.file.read_bytes()
        worker = self.worker('''with m._turns_lock(sys.argv[2]):
    print("ready", flush=True)
    sys.stdin.readline()
''', self.state)
        hooks = self.hooks()
        start = time.monotonic()
        with patch.object(self.module, 'TURNS_LOCK_TIMEOUT', .05), self.assertLogs(self.module.LOGGER):
            self.assertEqual(self.reminders(hooks, 15, 2), [15])
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(self.file.read_bytes(), original)
        _, stderr = worker.communicate('release\n', timeout=10)
        self.assertEqual(worker.returncode, 0, stderr)
        self.turn(hooks)
        self.assertEqual(self.stored()[key('synthetic-session')]['turns'], 17)

    def test_competing_processes_keep_all_sessions_and_all_shared_turns(self):
        code = '''m.run_hook = lambda *a, **kw: ''
m.TURNS_LOCK_TIMEOUT=20
original=m.load_turns
def delayed(*a,**kw):
    value=original(*a,**kw);time.sleep(.015);return value
m.load_turns=delayed
hooks=m.make_hooks(Path(sys.argv[2]),Path(sys.argv[3]))
print("ready",flush=True);sys.stdin.readline()
for n in range(5):
    for session in ("synthetic-shared", "synthetic-worker-"+sys.argv[4]):
        hooks["pre_llm_call"](session_id=session,platform="telegram",is_first_turn=n==0)
'''
        workers = [self.worker(code, self.vault, self.state, str(i)) for i in range(4)]
        for worker in workers:
            worker.stdin.write('go\n')
            worker.stdin.flush()
        for worker in workers:
            _, stderr = worker.communicate(timeout=30)
            self.assertEqual((worker.returncode, stderr), (0, ''))
        records = self.stored()
        self.assertEqual(len(records), 5)
        self.assertEqual(records[key('synthetic-shared')]['turns'], 20)
        for i in range(4):
            self.assertEqual(records[key('synthetic-worker-' + str(i))]['turns'], 5)
        hooks = self.hooks()
        hooks['on_session_finalize'](session_id='synthetic-shared', platform='gateway')
        self.run.assert_not_called()
        self.assertNotIn(key('synthetic-shared'), self.stored())


if __name__ == '__main__':
    unittest.main()
