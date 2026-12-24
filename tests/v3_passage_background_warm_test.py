"""The sync worker finishes the passage cache in the background when prompts have none (#1534).

A large vault without a usable passages.json (first install, new computer, or an update that
changed the cache format) lost its first prompts: each spent its budget on one build step and
then ran out of time in the whole-note fallback.
"""
import json
import os
from pathlib import Path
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
        self.cache = self.state / passage.CACHE_NAME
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
                patch.object(passage, '_write_cache', side_effect=AssertionError('rewritten')):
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
        for old in (None, {'version': passage.CACHE_VERSION - 1, 'params': passage._PARAMS, 'records': {}}):
            if old is None:
                self.assertFalse(self.cache.exists())
            else:
                # What an update finds: the previous release's cache and its own record of building it.
                self.cache.write_text(json.dumps(old, separators=(',', ':')), encoding='utf-8')
                hook.atomic(self.state / hook.WARM_LOG, dict(self.log(), format=[old['version'], old['params']]))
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

    def test_a_deleted_or_hidden_note_leaves_the_cache_within_a_day(self):
        words = ('deletedword', 'Deletedheading', 'hiddenword', 'Hiddenheading', 'oldword')
        for name, front, text in (('gone', '', '## Deletedheading\n\ndeletedword'), ('hide', '', '## Hiddenheading\n\nhiddenword'),
                                  ('edit', '', 'oldword')):
            (self.vault / f'notes/{name}.md').write_text(f'{front}# Quartz {name}\n\n{text} observatory.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        hook.warm_passages(self.vault, self.state)
        self.assertTrue(all(word in self.cache.read_text(encoding='utf-8') for word in words))
        (self.vault / 'notes/gone.md').unlink()
        (self.vault / 'notes/hide.md').write_text('---\nvisibility: private\n---\n# Quartz\n\nhiddenword\n', encoding='utf-8')
        (self.vault / 'notes/edit.md').write_text('# Quartz edit\n\nnewword observatory.\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        self.prompt()  # three changes are too few for a prompt to rewrite the file
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_CLEAN_SECONDS + 60):
            self.assertEqual(len(self.worker()), 1)
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))  # once a day, also for a ready cache
        saved = self.cache.read_text(encoding='utf-8')
        self.assertEqual([word for word in words if word in saved], [])
        blob = json.loads(saved)
        self.assertEqual((len(blob['records']), blob['counted']), (NOTES + 1, '1' * (NOTES + 1)))
        full = passage._frequencies({'records': {}}, blob['records'], blob['records'])
        self.assertEqual((blob['block_df'], blob['source_df']), full[:2])
        self.assertTrue(self.complete())

    def test_a_cache_that_prompts_built_starts_no_process_and_is_cleaned_after_a_day(self):
        # A new vault, or one updated from a release that kept no record: nothing is missing, nothing to clean yet.
        # On Windows the needless process kept the folders of short tests open.
        (self.vault / 'notes/gone.md').write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        self.prompt()
        self.assertTrue(passage.cache_current(self.state))
        self.assertEqual(self.worker(), [])
        (self.vault / 'notes/gone.md').unlink()
        SyncEngine(self.vault, self.state).sync()
        with self.later(hook.WARM_CLEAN_SECONDS - 60):
            self.assertEqual(self.worker(), [])
        with self.later(hook.WARM_CLEAN_SECONDS + 60):
            self.assertEqual(len(self.worker()), 1)
            hook.warm_passages(self.vault, self.state)
            self.assertEqual(self.worker(), [])
        self.assertNotIn('deletedword', self.cache.read_text(encoding='utf-8'))

    def test_the_first_note_of_the_time_delays_no_other_reason(self):
        for reason in (lambda: hook.record_timeout(self.state), self.cache.unlink):
            for name in (hook.WARM_LOG, hook.TIMEOUT_LOG):
                (self.state / name).unlink(missing_ok=True)
            self.prompt()
            self.assertFalse(hook.passage_warm_due(self.state))
            time.sleep(0.01)
            reason()
            self.assertTrue(hook.passage_warm_due(self.state))
        # 3.32.0 kept a record of its own runs, which never took a word out.
        self.prompt()
        saved = dict(self.log(), at=time.time() - hook.WARM_CLEAN_SECONDS - 60, wait=hook.WARM_RETRY_SECONDS, saved=True)
        del saved['bytes']
        hook.atomic(self.state / hook.WARM_LOG, saved)
        self.assertTrue(hook.passage_warm_due(self.state))

    def test_the_passages_command_takes_a_deleted_note_out_at_once(self):
        (self.vault / 'notes/gone.md').write_text('# Quartz\n\ndeletedword\n', encoding='utf-8')
        (self.vault / 'notes/other.md').write_text('---\nproject: alfa\n---\n# Quartz\n\nprojectword\n', encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()
        store = runtime.MemoryStore(self.state, self.vault)
        passage.warm(store)
        (self.vault / 'notes/gone.md').unlink()
        SyncEngine(self.vault, self.state).sync()
        self.assertEqual(passage.warm(store)['status'], 'complete')
        saved = self.cache.read_text(encoding='utf-8')
        self.assertNotIn('deletedword', saved)
        self.assertIn('projectword', saved)
        with patch.object(passage, '_write_cache', side_effect=AssertionError('rewritten')):
            passage.warm(store)  # nothing left to take out

    def test_a_lost_cache_that_a_prompt_began_again_is_finished_after_five_minutes(self):
        for number in range(NOTES, 40):
            self.note(number)
        SyncEngine(self.vault, self.state).sync()
        hook.warm_passages(self.vault, self.state)
        self.cache.unlink()
        self.prompt(seconds=-1.0)
        self.assertEqual(len(json.loads(self.cache.read_text(encoding='utf-8'))['records']), 1)
        self.assertTrue(passage.cache_current(self.state))
        hook.record_timeout(self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_CUT_SECONDS + 1):
            self.assertTrue(hook.passage_warm_due(self.state))
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(hook.passage_warm_due(self.state))
        self.assertTrue(self.complete())

    def refusing(self, times):
        """os.replace of the cache refused `times` times, as while a prompt or Defender has it open."""
        original, left = os.replace, [times]

        def replace(source, target):
            if Path(target).name == passage.CACHE_NAME and left[0]:
                left[0] -= 1
                raise PermissionError('open elsewhere')
            return original(source, target)
        return patch.object(passage.os, 'replace', replace)

    def test_a_cache_held_open_for_a_moment_is_still_saved(self):
        with self.refusing(2):
            hook.warm_passages(self.vault, self.state)
        self.assertTrue(self.complete())
        self.assertTrue(self.log()['saved'])

    def test_a_prompt_does_not_wait_for_a_held_cache(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with self.refusing(99), patch.object(passage.time, 'sleep', side_effect=AssertionError('waited')):
            found = store.context_for('claude', 'quartz observatory calibration', strict=True,
                                      deadline=time.monotonic() + 60)
        self.assertTrue(found['records'])
        self.assertFalse(self.cache.exists())

    def test_a_cache_refused_every_time_waits_an_hour_not_a_day(self):
        with self.refusing(99), patch.object(passage, 'REPLACE_WAITS', (0, 0)):
            hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(hook.WARM_RETRY_SECONDS + 60):
            self.assertTrue(hook.passage_warm_due(self.state))
        self.assertEqual(list(self.state.glob('.passages-*')), [])

    def test_a_killed_run_is_tried_again_after_five_minutes(self):
        with patch.object(passage, 'warm', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            hook.warm_passages(self.vault, self.state)
        self.assertFalse(hook.passage_warm_due(self.state))
        with self.later(301):
            self.assertTrue(hook.passage_warm_due(self.state))

    def test_an_oversized_cache_is_not_rebuilt_forever(self):
        for step in (passage.WARM_STEP_SECONDS, -1.0):  # finished in memory, or stuck between steps
            with patch.object(passage, 'CACHE_MAX_BYTES', 200), patch.object(passage, 'WARM_STEP_SECONDS', step):
                result = passage.warm(runtime.MemoryStore(self.state, self.vault))
                self.assertEqual((result['status'], result['oversized']), ('pending', True))
        with patch.object(passage, 'CACHE_MAX_BYTES', 200):
            hook.warm_passages(self.vault, self.state)
            self.assertFalse(self.cache.exists())
            hook.record_timeout(self.state)
            hook.atomic(self.state / 'hook-health.json', {'sync': {'indexed': 9999}})  # growing cannot help it
            self.assertFalse(hook.passage_warm_due(self.state))
            with self.later(hook.WARM_RETRY_SECONDS + 60):
                self.assertFalse(hook.passage_warm_due(self.state))
        # The next format gets its own attempt at once, and a clock set back cannot block for years.
        with patch.object(passage, 'CACHE_VERSION', passage.CACHE_VERSION + 1):
            self.assertTrue(hook.passage_warm_due(self.state))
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
        saved = self.cache.read_text(encoding='utf-8')
        self.assertEqual(len(json.loads(saved)['records']), NOTES)
        self.assertNotIn('onlyword', saved)
        self.assertNotIn('quartz', (self.state / hook.WARM_LOG).read_text(encoding='utf-8').lower())


if __name__ == '__main__':
    unittest.main()
