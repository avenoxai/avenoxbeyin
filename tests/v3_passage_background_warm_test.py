"""The sync worker finishes the passage cache in the background when prompts have none (#1534).

A large vault without a usable passages.sqlite3 (first install, new computer, or an update that
changed the cache format) lost its first prompts: each spent its budget on one build step and
then ran out of time in the whole-note fallback.
"""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import beyin_v3_passage_store as index_store  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

NOTES = 6


class BackgroundWarmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-background-warm-', ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        for number in range(NOTES):
            self.note(number)
        SyncEngine(self.vault, self.state).sync()
        self.cache = self.state / index_store.NAME
        small = patch.object(hook, 'WARM_SMALL', NOTES - 1)  # these few notes stand for a large vault
        small.start()
        self.addCleanup(small.stop)

    def note(self, number, front=''):
        (self.vault / f'notes/n{number}.md').write_text(
            f'{front}# Quartz {number}\n\nQuartz observatory calibration {number}.\n', encoding='utf-8')

    def log(self):
        return json.loads((self.state / hook.WARM_LOG).read_text(encoding='utf-8'))

    def complete(self):
        """A prompt finds every passage and rewrites nothing."""
        with patch.object(passage, '_passages', side_effect=AssertionError('rebuilt')), \
                patch.object(index_store, 'save', side_effect=AssertionError('rewritten')):
            store = runtime.MemoryStore(self.state, self.vault, read_only=True)
            return passage.context_for(store, 'claude', 'quartz observatory calibration')['records']

    def worker(self, *extra, **env):
        """The worker main() runs, with the background process it would start captured."""
        started = []
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude', '--worker', *extra]
        with patch.object(sys, 'argv', argv), patch.dict(os.environ, inherited_env(**env), clear=True), \
                patch('builtins.print'), patch.object(hook.subprocess, 'Popen', lambda cmd, **kw: started.append(cmd)):
            hook.main()
        return [cmd for cmd in started if '--warm-passages' in cmd]

    def test_a_new_small_vault_starts_no_process(self):
        with patch.object(hook, 'WARM_SMALL', NOTES):
            self.assertEqual(self.worker(), [])  # its prompt has not built the cache yet
            hook.record_timeout(self.state)
            self.assertEqual(len(self.worker()), 1)  # it could not, whatever the number of notes
            (self.state / hook.TIMEOUT_LOG).unlink()
            self.note(NOTES)
            self.assertEqual(len(self.worker()), 1)

    def test_real_worker_completes_a_missing_cache_and_a_previous_format(self):
        for number in range(150):  # the real process has the real limit
            (self.vault / f'notes/more{number}.md').write_text(f'# Garden {number}\n\nTomato bed {number}.\n', encoding='utf-8')
        for old in (False, True):
            if not old:
                self.assertFalse(self.cache.exists())
            else:
                # What an update finds: the previous release's cache and its own record of building it.
                index_store._create(self.cache, 'another format', 1)
                hook.atomic(self.state / hook.WARM_LOG, dict(self.log(), format=[passage.CACHE_VERSION - 1, passage._PARAMS]))
            env = inherited_env(PYTHONDONTWRITEBYTECODE='1')
            env.pop('BEYIN_V3_NO_SPAWN', None)
            done = subprocess.run([sys.executable, str(SCRIPTS / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                                   '--state', str(self.state), '--harness', 'claude', '--worker'],
                                  env=env, capture_output=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            deadline = time.monotonic() + 60
            finished = False
            while not finished and time.monotonic() < deadline:
                time.sleep(0.1)
                try:
                    finished = passage.cache_current(self.state) and self.log()['saved']
                except (AttributeError, KeyError, OSError, ValueError):
                    pass
            self.assertTrue(finished, 'the worker left prompts without a passage cache')
            self.assertEqual(len(self.complete()), 5)

    def test_the_background_run_inherits_python_b(self):
        # A hook process too: without -B it would open the module cache the user turned off.
        flags = {name: getattr(sys.flags, name) for name in dir(sys.flags) if name.islower() and name[0] != '_'}
        for on in (1, 0):
            with self.subTest(on=on), patch.object(sys, 'flags', SimpleNamespace(**dict(flags, dont_write_bytecode=on))):
                command, = self.worker()
                self.assertEqual(command[1] == '-B', bool(on))

    def test_a_ready_cache_starts_nothing(self):
        command, = self.worker()  # a hook may be waiting: the run starts late
        self.assertNotIn('--maintenance', command)
        command, = self.worker('--maintenance')
        self.assertIn('--maintenance', command)
        hook.warm_passages(self.vault, self.state)
        self.assertEqual(self.worker(), [])
        self.assertTrue(self.complete())

    def test_only_a_vault_whose_prompts_use_the_cache_is_warmed(self):
        self.assertEqual(self.worker('--metadata-only'), [])
        self.assertEqual(self.worker(BEYIN_V3_NO_SPAWN='1'), [])
        from beyin_v3_preferences import read
        with patch('beyin_v3_preferences.read', lambda vault: dict(read(vault), context_mode='session')):
            self.assertEqual(self.worker(), [])

    def later(self, seconds):
        return patch.object(hook.time, 'time', return_value=time.time() + seconds)

    def test_timeouts_and_a_note_changed_every_turn_start_one_run_an_hour(self):
        hook.warm_passages(self.vault, self.state)
        runs = []
        with patch.object(passage, 'warm', side_effect=lambda store: runs.append(1)):
            for turn in range(8):
                self.note(0, f'---\ntitle: turn {turn}\n---\n')
                SyncEngine(self.vault, self.state).sync()
                hook.record_timeout(self.state)
                self.assertEqual(self.worker('--maintenance'), [])
                hook.warm_passages(self.vault, self.state)
        self.assertEqual(runs, [])
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(self.complete())

    def test_an_hour_later_a_ready_cache_without_timeouts_starts_nothing(self):
        hook.warm_passages(self.vault, self.state)
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertFalse(hook.passage_warm_due(self.state))

    def test_a_large_import_does_not_wait(self):
        hook.warm_passages(self.vault, self.state)
        health = self.state / 'hook-health.json'
        hook.record_timeout(self.state)
        for grown, due in ((hook.WARM_GROWTH, False), (hook.WARM_GROWTH + 1, True)):
            hook.atomic(health, {'sync': {'indexed': grown}})
            self.assertEqual(hook.passage_warm_due(self.state), due)
        hook.warm_passages(self.vault, self.state)
        hook.record_timeout(self.state)
        self.assertFalse(hook.passage_warm_due(self.state))  # the same import is a reason only once

    def test_a_cache_that_keeps_disappearing_is_built_once_in_five_minutes(self):
        """A cleaner or a synced state folder takes the file away after each save; every turn ends with a Stop."""
        runs, original = [], passage.warm

        def counted(store):
            runs.append(1)
            return original(store)

        def six_turns():
            for _ in range(6):
                if self.worker('--maintenance'):
                    hook.warm_passages(self.vault, self.state)
                self.cache.unlink(missing_ok=True)
        with patch.object(passage, 'warm', counted):
            six_turns()
            self.assertEqual(len(runs), 1)
            with self.later(hook.WARM_CUT_SECONDS + 1):
                six_turns()
        self.assertEqual(len(runs), 2)

    def prompt(self, seconds=60.0):
        """An ordinary prompt within its time limit; `seconds` is its budget for new notes."""
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with patch.object(passage, 'BUILD_SECONDS', seconds):
            return store.context_for('claude', 'quartz observatory calibration', strict=True,
                                     deadline=time.monotonic() + 60)

    def test_the_next_prompt_takes_a_deleted_or_hidden_note_out_of_the_file(self):
        words = (b'deletedword', b'Deletedheading', b'hiddenword', b'Hiddenheading', b'oldword')
        for name, text in (('gone', '## Deletedheading\n\ndeletedword'), ('hide', '## Hiddenheading\n\nhiddenword'),
                           ('edit', 'oldword')):
            (self.vault / f'notes/{name}.md').write_text(f'# Quartz {name}\n\n{text} observatory.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        self.prompt()
        saved = self.cache.read_bytes()
        self.assertEqual([word for word in words if word not in saved], [])
        (self.vault / 'notes/gone.md').unlink()
        (self.vault / 'notes/hide.md').write_text('---\nvisibility: private\n---\n# Quartz\n\nhiddenword\n', encoding='utf-8')
        (self.vault / 'notes/edit.md').write_text('# Quartz edit\n\nnewword observatory.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        self.prompt()
        saved = self.cache.read_bytes()
        self.assertEqual([word for word in words if word in saved], [])
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), NOTES + 1)
        self.assertTrue(self.complete())

    def test_a_cache_that_prompts_built_starts_no_process(self):
        # A new vault, or one updated from a release that kept no record: nothing is missing.
        # On Windows the needless process kept the folders of short tests open.
        self.prompt()
        self.assertTrue(passage.cache_current(self.state))
        self.assertEqual(self.worker(), [])
        for reason in (lambda: hook.record_timeout(self.state), self.cache.unlink):
            for name in (hook.WARM_LOG, hook.TIMEOUT_LOG):
                (self.state / name).unlink(missing_ok=True)
            self.prompt()
            self.assertFalse(hook.passage_warm_due(self.state))
            time.sleep(0.01)
            reason()
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_run_a_day_takes_out_what_no_prompt_did(self):
        note = self.vault / 'notes/gone.md'
        note.write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        self.prompt()
        self.assertEqual(self.worker(), [])  # nothing is missing: the first day begins now
        for _day in range(2):
            note.unlink(missing_ok=True)
            SyncEngine(self.vault, self.state).sync()
            with self.later(hook.WARM_CLEAN_SECONDS - 60):
                self.assertEqual(self.worker(), [])
            with self.later(hook.WARM_CLEAN_SECONDS + 60):
                self.assertEqual(len(self.worker()), 1)
                hook.warm_passages(self.vault, self.state)
                self.assertEqual(self.worker(), [])
            self.assertNotIn(b'deletedword', self.cache.read_bytes())
            hook.atomic(self.state / hook.WARM_LOG, dict(self.log(), at=time.time()))

    def test_a_run_that_did_not_finish_is_tried_again(self):
        index_store._create(self.cache, passage._FORMAT, 0)
        hook.record_timeout(self.state)
        with patch.object(passage, 'warm', return_value={'status': 'pending'}):
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(passage.cache_current(self.state))
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))
        self.assertTrue(self.complete())

    def test_a_large_import_does_not_wait_for_a_timeout(self):
        hook.warm_passages(self.vault, self.state)
        for grown, due in ((hook.WARM_GROWTH, False), (hook.WARM_GROWTH + NOTES + 1, True)):
            hook.atomic(self.state / 'hook-health.json', {'sync': {'indexed': grown}})
            self.assertEqual(hook.passage_warm_due(self.state), due)
        hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))

    def test_the_passages_command_takes_a_deleted_note_out_at_once(self):
        (self.vault / 'notes/gone.md').write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        (self.vault / 'notes/other.md').write_text('---\nproject: alfa\n---\n# Quartz\n\nprojectword\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        store = runtime.MemoryStore(self.state, self.vault)
        passage.warm(store)
        (self.vault / 'notes/gone.md').unlink()
        SyncEngine(self.vault, self.state).sync()
        self.assertEqual(passage.warm(store)['status'], 'complete')
        saved = self.cache.read_bytes()
        self.assertNotIn(b'deletedword', saved)
        self.assertIn(b'projectword', saved)
        with patch.object(index_store, 'save', side_effect=AssertionError('rewritten')):
            passage.warm(store)  # nothing left to take out

    def test_a_lost_cache_that_a_prompt_began_again_is_finished_after_five_minutes(self):
        for number in range(NOTES, 40):  # words of their own, so that the size says how much is there
            self.note(number, ' '.join(f'kelime{number}x{word}' for word in range(200)) + '\n\n')
        SyncEngine(self.vault, self.state).sync()
        hook.warm_passages(self.vault, self.state)
        self.cache.unlink()
        self.prompt(seconds=-1.0)
        self.assertEqual(len(index_store.read(self.state, passage._FORMAT)[0].docs), 1)
        self.assertTrue(passage.cache_current(self.state))
        hook.record_timeout(self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_CUT_SECONDS + 1):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))
        self.assertTrue(self.complete())

    def busy(self):
        """Another process is writing the index."""
        db = sqlite3.connect(self.cache, isolation_level=None, check_same_thread=False)
        self.addCleanup(db.close)
        db.execute('BEGIN IMMEDIATE')
        return db

    def test_an_index_held_for_a_moment_is_still_saved(self):
        hook.warm_passages(self.vault, self.state)
        self.note(0, '---\ntitle: changed\n---\n')
        SyncEngine(self.vault, self.state).sync()
        db = self.busy()
        release = threading.Timer(0.2, db.rollback)
        release.start()
        self.addCleanup(release.join)
        self.assertEqual(passage.warm(runtime.MemoryStore(self.state, self.vault))['status'], 'complete')
        self.assertTrue(self.complete())

    def test_a_prompt_does_not_wait_for_a_held_index(self):
        hook.warm_passages(self.vault, self.state)
        self.note(0, '---\ntitle: changed\n---\n')
        SyncEngine(self.vault, self.state).sync()
        self.busy()
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with patch.object(index_store, 'WAIT', 30.0):
            started = time.monotonic()
            found = store.context_for('claude', 'quartz observatory calibration', strict=True,
                                      deadline=time.monotonic() + 60)
        self.assertLess(time.monotonic() - started, 15)
        self.assertTrue(found['records'])

    def test_an_index_refused_every_time_waits_an_hour_not_a_day(self):
        real = index_store.os.open

        def refused(path, *args, **kwargs):
            # Only the index: the lock and the log of the run are opened the same way.
            if str(path).startswith(str(self.cache)):
                asked.append(path)
                raise PermissionError('refused')
            return real(path, *args, **kwargs)
        asked = []
        with patch.object(index_store.os, 'open', refused):
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(asked)
        self.assertFalse(self.log()['saved'])
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_killed_run_is_tried_again_after_five_minutes(self):
        with patch.object(passage, 'warm', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(301):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_the_next_format_gets_its_own_attempt_and_a_clock_set_back_does_not_block(self):
        hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with patch.object(passage, 'CACHE_VERSION', passage.CACHE_VERSION + 1), patch.object(passage, '_FORMAT', 'next'):
            self.assertTrue(hook.passage_warm_due(self.state))
        self.cache.unlink()
        with self.later(-30 * 86400):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_a_state_folder_that_refuses_the_log_is_not_worked_on(self):
        with patch.object(hook, 'atomic', side_effect=PermissionError('read-only')), \
                patch.object(passage, '_passages', side_effect=AssertionError('built')):
            with self.assertRaises(PermissionError):
                hook.warm_passages(self.vault, self.state)

    def test_two_sessions_build_once(self):
        built, original, errors = [], passage._passages, []

        def slow(record):
            built.append(record['id'])
            time.sleep(0.05)
            return original(record)

        def run():
            try:
                hook.warm_passages(self.vault, self.state)
            except OSError as exc:  # the lock is held: main() drops this run
                errors.append(exc)

        with patch.object(passage, '_passages', slow):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual(len(built), NOTES)
        self.assertLessEqual(len(errors), 1)
        self.assertTrue(self.complete())

    def test_a_prompt_step_never_replaces_a_newer_cache(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        notes, original, ran = store._eligible()[0], passage._passages, []

        def meanwhile(record):
            if not ran:  # the background run finishes while this prompt tokenises its first note
                ran.append(1)
                hook.warm_passages(self.vault, self.state)
            return original(record)

        token = runtime._context_deadline.set(time.monotonic() + 60)
        try:
            with patch.object(passage, '_passages', meanwhile), self.assertRaises(passage.IndexPending):
                passage.build(self.state, notes, seconds=-1)
        finally:
            runtime._context_deadline.reset(token)
        self.assertTrue(self.complete())

    def test_private_and_excluded_notes_stay_out(self):
        self.note(90, '---\nvisibility: private\n---\n')
        (self.vault / 'daily').mkdir()
        (self.vault / 'daily/2026-01-01.md').write_text('# Quartz\n\nQuartz dailyonlyword line.\n', encoding='utf-8')
        self.note(91, '---\nvisibility: private\n---\nprivateonlyword\n')
        SyncEngine(self.vault, self.state).sync()
        hook.warm_passages(self.vault, self.state)
        snapshot, _status = index_store.read(self.state, passage._FORMAT)
        self.assertEqual(len(snapshot.docs), NOTES)
        self.assertNotIn(b'onlyword', self.cache.read_bytes())
        self.assertNotIn('quartz', (self.state / hook.WARM_LOG).read_text(encoding='utf-8').lower())


if __name__ == '__main__':
    unittest.main()
