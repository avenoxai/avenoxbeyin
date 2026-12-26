"""From V2 to V3: the cutover, the writers V2 left behind, its doctor checks and its upgrade script."""
from contextlib import closing
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from v3_package_helpers import ROOT, inherited_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_migrate as migrate
from beyin_v3 import MemoryStore
from beyin_v3_projections import record_checkpoints
from beyin_v3_sync import SyncEngine, parse

LEGACY = '.claude/scripts/.state/'
PROMPT_LOCK = 'prompt_count.' + 'a' * 64 + '.lock'
POSIX_DOCTOR = ROOT / 'template/.claude/skills/beyin-doktor/SKILL.md'
WINDOWS_DOCTOR = ROOT / 'scripts/skill.beyin-doktor.windows.md'


def load_module(path):
    spec = importlib.util.spec_from_file_location('v2_' + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def flush_record(status='inflight', age=7200, **extra):
    """A sentinel shaped like the one stock V2 flush writes; age is seconds since its recorded start."""
    return json.dumps(dict({'session_id': 'example', 'ts': int(time.time()) - age, 'status': status}, **extra))


class MigrationCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.root, self.state = self.temp / 'vault', self.temp / 'state'
        self.root.mkdir()
        self.marker = self.state / 'v2-migration.json'

    def guard(self):
        return migrate.migration_guard(self.root, self.state)

    def migrate(self):
        """The two steps the installer and updater run around their file writes."""
        with self.guard() as plan:
            return migrate.finalize_migration(self.root, self.state, plan)

    def assert_blocked(self, reason):
        """The cutover stops, says why without the machine's own path, and records no success."""
        with self.assertRaisesRegex(RuntimeError, reason) as raised:
            self.migrate()
        self.assertNotIn(str(self.temp), str(raised.exception))
        self.assertFalse(self.marker.exists())
        return str(raised.exception)

    def source(self, rel, text=''):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def symlink(self, path, target, **options):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.symlink_to(target, **options)
        except OSError:
            self.skipTest('symlink unavailable')


class CutoverTest(MigrationCase):
    def test_sources_and_v2_state_preserved_idempotent_cutover(self):
        paths = [self.source('daily/2025-01-01.md', 'Human day\r\n'),
                 self.source('knowledge/idea.md', 'Existing knowledge ölçüm\n'),
                 self.source('Companion/Core.md', 'Existing persona\n'),
                 self.source(LEGACY + 'compile-state.json', '{"last":"2025-01-01"}')]
        before = [path.read_bytes() for path in paths]
        first = self.migrate()
        self.assertEqual(self.migrate()['cutover_at'], first['cutover_at'])
        self.assertEqual([path.read_bytes() for path in paths], before)
        self.assertTrue(self.marker.exists())

    def test_uncut_legacy_runner_prevents_success_watermark(self):
        self.source('.claude/scripts/flush.py', 'print("old writer")\n')
        self.assert_blocked('runner')

    def test_concurrent_content_edit_blocks_finalize(self):
        note = self.source('Companion/Core.md', 'old')
        with self.guard() as plan:
            note.write_text('new', encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError, 'changed'):
                migrate.finalize_migration(self.root, self.state, plan)
        self.assertEqual(note.read_text(), 'new')

    def test_finalize_with_an_earlier_success_receipt_ignores_later_source_edits(self):
        # An interrupted update, an edit, then recover: the cutover is done and finalizing writes nothing.
        note = self.source('Companion/Core.md', 'old')
        first = self.migrate()
        with self.guard() as plan:
            self.assertEqual(plan['previous'], first)
            note.write_text('new', encoding='utf-8')
            self.assertEqual(migrate.finalize_migration(self.root, self.state, plan), first)
        self.assertEqual(note.read_text(), 'new')
        self.assertEqual(json.loads(self.marker.read_text(encoding='utf-8')), first)

    def test_a_failed_copy_takes_back_the_copies_before_it(self):
        self.source(LEGACY + 'flush-state.json', '{"status":"ok"}')
        self.source(LEGACY + 'compile-state.json', '{"status":"ok"}')
        real, copied = shutil.copyfile, []

        def second_copy_fails(source, target):
            real(source, target)
            copied.append(Path(target))
            if len(copied) == 2:
                raise RuntimeError('Simulated disk full')

        with mock.patch.object(shutil, 'copyfile', second_copy_fails):
            self.assert_blocked('Simulated disk full')
        self.assertEqual([path for path in copied if path.exists()], [])
        self.assertEqual(list((self.state / 'v2-preserved-state').rglob('*.json')), [])

    def test_legacy_state_symlink_escape_rejected_without_copy(self):
        external = self.temp / 'external'
        external.mkdir()
        (external / 'flush-private.json').write_text('{}')
        self.symlink(self.root / '.claude/scripts/.state', external, target_is_directory=True)
        self.assert_blocked('symlink')
        self.assertFalse((self.state / 'v2-preserved-state').exists())

    def install_manifest(self, content):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'v3-install.json').write_text(content, encoding='utf-8')

    def test_kept_legacy_runner_finalizes_unretired_and_unchanged(self):
        self.install_manifest('{"files": {}, "kept_legacy": [".claude/scripts/flush.py"]}')
        runner = self.source('.claude/scripts/flush.py', 'print("user owned flush")\n')
        with self.guard() as plan:
            self.assertEqual(plan['kept_legacy'], ['.claude/scripts/flush.py'])
        self.assertEqual(self.migrate()['status'], 'succeeded')
        self.assertEqual(runner.read_bytes(), b'print("user owned flush")\n')
        self.assertTrue(self.marker.exists())

    def test_kept_legacy_runner_symlink_is_still_refused(self):
        self.install_manifest('{"files": {}, "kept_legacy": [".claude/scripts/flush.py"]}')
        external = self.temp / 'external-flush.py'
        external.write_text('print("external writer")\n')
        self.symlink(self.root / '.claude/scripts/flush.py', external)
        self.assert_blocked('symlink')

    def test_an_invalid_install_manifest_yields_no_plan(self):
        runner = self.source(migrate.LEGACY_RUNNERS[0], 'user-owned runner\n')
        for content in ('["not a dict"]', '{"kept_legacy": null}', '{"kept_legacy": 123}',
                        '{"kept_legacy": ["runner", {}]}', '{broken', 'null'):
            with self.subTest(content=content):
                self.install_manifest(content)
                self.assert_blocked('invalid v3-install.json')
                self.assertEqual((self.state / 'v3-install.json').read_text(encoding='utf-8'), content)
                self.assertEqual(runner.read_text(encoding='utf-8'), 'user-owned runner\n')


class LegacyWriterTest(MigrationCase):
    """V2 flush holds flush-<key>.lock from before it writes "inflight" until its terminal state. A guard
    that holds that lock has proof that the writer died mid-summary, on this machine."""

    def test_orphaned_inflight_is_recorded_when_its_writer_lock_is_free(self):
        for age in (7200, migrate.ORPHANED_FLUSH_SECONDS):  # an hour is old enough
            with self.subTest(age=age):
                record = flush_record(age=age)
                sentinel = self.source(LEGACY + 'flush-example.json', record)
                self.source(LEGACY + 'flush-example.lock')
                with self.guard() as plan:
                    self.assertEqual(plan['orphaned_legacy_state'], [LEGACY + 'flush-example.json'])
        self.assertEqual(self.migrate()['orphaned_legacy_state'], [LEGACY + 'flush-example.json'])
        self.assertEqual(sentinel.read_bytes(), record.encode('utf-8'))
        self.assertTrue((self.state / 'v2-preserved-state' / LEGACY / 'flush-example.json').exists())

    def test_free_lock_does_not_prove_a_recent_or_undated_sentinel(self):
        # The state directory travels with a synced vault and a lock does not: a flush still running
        # on another machine leaves this same picture. Only a start time an hour old rules that out.
        for label, record in (('just started', flush_record(age=0)),
                              ('under the hour', flush_record(age=migrate.ORPHANED_FLUSH_SECONDS - 120)),
                              ('clock ahead', flush_record(age=-86400)),
                              ('no ts', '{"session_id":"example","status":"inflight"}'),
                              ('null ts', '{"session_id":"example","ts":null,"status":"inflight"}'),
                              ('text ts', '{"session_id":"example","ts":"1789936860","status":"inflight"}'),
                              ('boolean ts', '{"session_id":"example","ts":true,"status":"inflight"}'),
                              ('negative ts', '{"session_id":"example","ts":-1,"status":"inflight"}'),
                              ('not a number', '{"session_id":"example","ts":NaN,"status":"inflight"}')):
            with self.subTest(label=label):
                sentinel = self.source(LEGACY + 'flush-example.json', record)
                self.source(LEGACY + 'flush-example.lock')
                self.assert_blocked(r'flush-example\.json; its lock is free here.*60 minutes old.*'
                                    r'Rerun once it is older.*terminal value such as "fail"')
                self.assertEqual(sentinel.read_bytes(), record.encode('utf-8'))

    def test_only_a_flush_inflight_claim_is_proven_by_its_own_lock(self):
        # Stock V2 also leaves antigravity-<key>.json next to antigravity-<key>.lock, and it never writes
        # "pending" or "running" at all: a free lock and an old start time prove nothing about those.
        for name, record, lock in (('antigravity-example', flush_record(state='pending', status='ok'),
                                    'antigravity-example'),
                                   ('antigravity-example', flush_record(), 'antigravity-example'),
                                   ('flush-example', flush_record(status='pending'), 'flush-example'),
                                   ('flush-example', flush_record(status='running'), 'flush-example'),
                                   ('flush-example', flush_record(state='pending'), 'flush-example'),
                                   ('flush-example', flush_record(), None),
                                   ('compile-state', '{"state":"running"}', 'compile')):
            with self.subTest(name=name, record=record, lock=lock):
                paths = [self.source(LEGACY + name + '.json', record)]
                if lock:
                    paths.append(self.source(LEGACY + lock + '.lock'))
                self.assert_blocked(name + r'\.json; verify the prior write completed.*reconcile.*'
                                           r'no V2 writer running.*terminal value such as "fail"')
                for path in paths:
                    path.unlink()

    def test_an_active_writer_lock_blocks(self):
        self.source(LEGACY + 'flush-example.json', flush_record())
        for name in ('flush-example.lock', 'compile.lock'):
            lock = self.source(LEGACY + name, '0')
            with self.subTest(name), migrate._legacy_lock(lock):
                self.assert_blocked('legacy writer lock')
            lock.unlink()

    def test_orphaned_inflight_left_after_cutover_does_not_block_a_later_guard(self):
        # update and recover enter the same guard, and a kept V2 flush can die long after the cutover.
        first = self.migrate()
        self.source(LEGACY + 'flush-later.json', flush_record())
        self.source(LEGACY + 'flush-later.lock')
        with self.guard() as plan:
            self.assertEqual(plan['orphaned_legacy_state'], [LEGACY + 'flush-later.json'])
            self.assertEqual(migrate.finalize_migration(self.root, self.state, plan), first)

    def test_legacy_lock_is_guarded_but_excluded_from_inventory(self):
        self.source(LEGACY + 'compile.lock')
        self.source(LEGACY + 'compile-state.json', '{"status":"ok"}')
        with self.guard() as plan:
            self.assertNotIn(LEGACY + 'compile.lock', plan['legacy_state'])
            self.assertIn(LEGACY + 'compile-state.json', plan['legacy_state'])

    def test_appledouble_shadow_of_a_lock_is_not_a_writer_lock(self):
        # macOS keeps a ._<name> shadow beside every file on exFAT (#1084). The lock pass would refuse
        # this one ("not an empty V2 prompt-counter lock") if it looked at it.
        self.source(LEGACY + 'flush-example.lock')
        self.source(LEGACY + '._flush-example.lock/inside', 'x')
        self.assertFalse(self.migrate().get('orphaned_legacy_state'))
        self.assertTrue(self.marker.exists())

    @unittest.skipUnless(os.name == 'posix', 'drives stock V2 flush with a shell-script model and a process-group kill')
    def test_stock_v2_flush_holds_its_lock_for_as_long_as_it_says_inflight(self):
        # The claim the orphan rule rests on, checked against the V2 writer as shipped.
        scripts, tools = self.root / '.claude/scripts', self.temp / 'bin'
        legacy, model_ready = scripts / '.state', self.temp / 'model-ready'
        legacy.mkdir(parents=True)
        tools.mkdir()
        for name in ('flush.py', '_portalock.py'):
            shutil.copyfile(SCRIPTS / name, scripts / name)
        model = tools / 'claude'
        model.write_text(f'#!/bin/sh\ncat >/dev/null\n: > {shlex.quote(str(model_ready))}\nexec sleep 300\n',
                         encoding='utf-8')
        model.chmod(0o755)
        transcript, hook_input = self.temp / 'transcript.jsonl', legacy / 'hookin-1.json'
        transcript.write_text('\n'.join(json.dumps({'type': role, 'message': {'role': role, 'content': 'Synthetic.'}})
                                        for role in ('user', 'assistant')) + '\n', encoding='utf-8')
        hook_input.write_text(json.dumps({'session_id': 'synthetic-session', 'transcript_path': str(transcript)}),
                              encoding='utf-8')
        # flush records the event time it is given; a writer that died two hours ago is the case.
        started = (datetime.now().astimezone() - timedelta(hours=2)).isoformat()
        env = inherited_env(PATH=str(tools) + os.pathsep + os.environ.get('PATH', os.defpath), HOME=str(self.temp),
                            TMPDIR=str(self.temp), PYTHONDONTWRITEBYTECODE='1', BEYIN_FAKE_NOW=started)
        writer = subprocess.Popen([sys.executable, str(scripts / 'flush.py'), '--hook-input', str(hook_input)],
                                  cwd=self.root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, start_new_session=True)

        def stop():
            if writer.returncode is None:  # a reaped writer's process group may belong to somebody else
                os.killpg(writer.pid, signal.SIGKILL)
                writer.wait(timeout=60)
        self.addCleanup(stop)
        # Wait for the stub model to finish execve before stopping the group; until then a
        # forked pre-exec child of flush.py still holds an inherited reference to the lock FD (#1474).
        sentinels = []
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline and writer.poll() is None:
            sentinels = [path for path in legacy.glob('flush-*.json') if b'"inflight"' in path.read_bytes()]
            if sentinels and model_ready.is_file():
                break
            time.sleep(0.05)
        self.assertEqual(len(sentinels), 1, 'stock flush never recorded an inflight sentinel')
        self.assertTrue(model_ready.is_file(), 'stock flush never reached its model call')
        sentinel = sentinels[0]
        self.assertTrue(sentinel.with_suffix('.lock').is_file())
        self.assert_blocked('legacy writer lock is active')
        stop()
        left = sentinel.read_bytes()
        self.assertEqual(json.loads(left)['status'], 'inflight')
        with self.guard() as plan:
            self.assertEqual(plan['orphaned_legacy_state'], [sentinel.relative_to(self.root).as_posix()])
        self.assertEqual(sentinel.read_bytes(), left)

    def lock_directory(self, name=PROMPT_LOCK, days=0, inside=None):
        """The directory V2's prompt counter makes with mkdir and normally removes again."""
        path = self.root / LEGACY / name
        path.mkdir(parents=True)
        if inside:
            (path / inside).write_bytes(b'synthetic')
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
        return path

    def test_prompt_counter_lock_directory_v2_itself_would_sweep_does_not_block(self):
        # V2's own session-start sweep removes this directory once it is empty and eight days old.
        # The guard reads that rule and leaves the directory alone.
        lock = self.lock_directory(days=migrate.STALE_LOCK_DIRECTORY_SECONDS / 86400)
        stamp = lock.lstat().st_mtime_ns
        result = self.migrate()
        self.assertEqual(result['stale_legacy_locks'], [LEGACY + PROMPT_LOCK])
        self.assertEqual(json.loads(self.marker.read_text(encoding='utf-8'))['stale_legacy_locks'],
                         [LEGACY + PROMPT_LOCK])
        self.assertEqual((list(lock.iterdir()), lock.lstat().st_mtime_ns), ([], stamp))
        self.assertNotIn(LEGACY + PROMPT_LOCK, result['legacy_state'])

    def test_a_lock_directory_v2_would_keep_blocks_and_says_what_to_do(self):
        # Seconds old may be a live hook; 7.5 days old is one V2's own sweep would still keep.
        young = (r'legacy writer lock directory in \.claude/scripts/\.state/prompt_count\.a{64}\.lock '
                 r'is less than 8 days old'
                 r'.*so rerun\..*no V2 session is running.*remove that empty directory and rerun')
        # rmdir refuses a directory with something in it, and the sweep only knows the prompt counter's name.
        other = (r'legacy writer lock in \.claude/scripts/\.state/{} is a directory '
                 r'that is not an empty V2 prompt-counter'
                 r' lock; review it locally and move it out of the V2 state directory')
        for name, days, inside, reason in ((PROMPT_LOCK, 0, None, young), (PROMPT_LOCK, 7.5, None, young),
                                           (PROMPT_LOCK, -1, None, young), (PROMPT_LOCK, 30, 'note.txt', other),
                                           ('compile.lock', 30, None, other), ('flush-example.lock', 30, None, other)):
            with self.subTest(name=name, days=days, inside=inside):
                lock = self.lock_directory(name, days, inside)
                self.assert_blocked(reason.replace('{}', re.escape(name)))
                self.assertTrue(lock.is_dir())
                shutil.rmtree(lock)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'needs a FIFO')
    def test_lock_that_is_not_a_regular_file_blocks_without_being_opened(self):
        fifo = self.root / LEGACY / 'flush-example.lock'
        fifo.parent.mkdir(parents=True)
        os.mkfifo(fifo)
        self.assert_blocked(r'legacy writer lock in \.claude/scripts/\.state/flush-example\.lock'
                            r' is not a regular file; review it locally and move it out')

    def test_lock_symlink_is_refused_with_its_path(self):
        target = self.source(LEGACY + 'elsewhere.txt')
        self.symlink(target.with_name('flush-example.lock'), target)
        self.assert_blocked(r'legacy writer lock in \.claude/scripts/\.state/flush-example\.lock is a symlink; '
                            r'review it locally')

    def low_open_file_limit(self, locks):
        """locks V2 flush locks under a soft open-file limit of 256, the macOS default; restored after."""
        import resource
        for index in range(locks):
            self.source(LEGACY + 'flush-%04d.lock' % index)
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 2 * locks:
            self.skipTest('hard open-file limit too low to hold the locks at all')
        # Only the soft limit: an unprivileged process cannot raise a lowered hard limit again.
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        resource.setrlimit(resource.RLIMIT_NOFILE, (256, hard))
        return resource, (256, hard)

    @unittest.skipUnless(os.name == 'posix', 'the soft open-file limit is a POSIX rlimit')
    def test_hundreds_of_v2_locks_fit_under_a_low_open_file_limit(self):
        # V2 flush never removes a lock, so a long-used vault holds hundreds, all open until the cutover ends.
        resource, limit = self.low_open_file_limit(400)
        last = self.root / LEGACY / 'flush-0399.lock'
        with self.guard():
            self.assertGreater(resource.getrlimit(resource.RLIMIT_NOFILE)[0], 400)
            # Every lock is really held: another open description cannot take one.
            with self.assertRaisesRegex(RuntimeError, 'legacy writer lock is active'), migrate._legacy_lock(last):
                pass
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NOFILE), limit)
        with migrate._legacy_lock(last):
            pass

    @unittest.skipUnless(os.name == 'posix', 'the soft open-file limit is a POSIX rlimit')
    def test_an_open_file_limit_it_cannot_raise_is_named_in_the_error(self):
        resource, limit = self.low_open_file_limit(400)
        with mock.patch.object(resource, 'setrlimit', side_effect=ValueError('not allowed to raise maximum limit')):
            message = self.assert_blocked(r'legacy writer lock in \.claude/scripts/\.state/flush-\d{4}\.lock'
                                          r' cannot be opened: the open-file limit is too low for the 400 legacy'
                                          r' writer locks .*ulimit -n 656\) and rerun')
        self.assertNotIn('readable and writable', message)
        self.assertEqual(resource.getrlimit(resource.RLIMIT_NOFILE), limit)

    def test_lock_that_cannot_be_opened_blocks_with_its_path(self):
        if hasattr(os, 'geteuid') and os.geteuid() == 0:
            self.skipTest('root opens a file whatever its mode')
        lock = self.source(LEGACY + 'flush-example.lock')
        lock.chmod(0o444)  # no write bit on POSIX, the read-only attribute on Windows: r+b fails on both
        self.addCleanup(lock.chmod, 0o644)
        self.assert_blocked(r'legacy writer lock in \.claude/scripts/\.state/flush-example\.lock cannot be opened'
                            r' \(.+\); make it readable and writable for this user, then rerun')

    @unittest.skipUnless(os.name == 'posix', 'directory permission bits')
    def test_state_directory_that_cannot_be_read_blocks_instead_of_passing_unseen(self):
        if os.geteuid() == 0:
            self.skipTest('root reads a directory whatever its mode')
        sentinel = self.source(LEGACY + 'flush-example.json', flush_record(age=0))
        self.source(LEGACY + 'flush-example.lock')
        legacy = sentinel.parent
        self.addCleanup(legacy.chmod, 0o755)
        for mode in (0o000, 0o311, 0o444):
            with self.subTest(mode=oct(mode)):
                legacy.chmod(mode)
                self.assert_blocked(r'legacy writer state directory \.claude/scripts/\.state cannot be read;'
                                    r' make it readable for this user, then rerun')
        # Reading is all the guard needs: a read-only state directory is not an obstacle.
        legacy.chmod(0o755)
        sentinel.write_bytes(flush_record().encode('utf-8'))
        legacy.chmod(0o555)
        with self.guard() as plan:
            self.assertEqual(plan['orphaned_legacy_state'], [LEGACY + 'flush-example.json'])

    def test_writer_record_that_cannot_be_read_blocks_with_its_path(self):
        record = self.root / LEGACY / 'flush-example.json'
        record.mkdir(parents=True)  # reading it fails on every platform
        self.assert_blocked(r'legacy writer state in \.claude/scripts/\.state/flush-example\.json cannot be read'
                            r' \(.+\); make it a readable file for this user')
        record.rmdir()
        record.write_bytes(b'{"status": "infl')
        self.assert_blocked(r'legacy writer state unreadable in \.claude/scripts/\.state/flush-example\.json; '
                            r'review locally')


class ContinuityTest(MigrationCase):
    """What the memory engine does with sources, receipts and metadata of a migrated vault."""

    def engine(self):
        self.source('notes/example.md', 'Synthetic source')
        engine = SyncEngine(self.root, self.state)
        self.addCleanup(engine.store.close)
        return engine

    def missing_receipts(self):
        return json.loads((self.state / 'receipt-gaps.json').read_text())['potential_missing_receipts']

    def test_receipts_project_new_views_without_old_day_recapture(self):
        day = self.source('daily/2025-01-01.md', 'Human daily stays exact\n')
        old_receipt = self.source('receipts/old.md', 'Historical receipt must not be recaptured')
        self.migrate()
        engine = self.engine()
        engine.receipt('new-event', 'Verified synthetic outcome.', ['notes/example.md'], 'codex')
        engine.sync()
        (daily,) = (self.root / 'daily/v3').glob('*.md')
        self.assertEqual(daily.read_text().count('Verified synthetic outcome.'), 1)
        self.assertNotIn('Historical receipt', daily.read_text())
        self.assertEqual(day.read_bytes(), b'Human daily stays exact\n')
        self.assertEqual(old_receipt.read_text(), 'Historical receipt must not be recaptured')
        self.assertIn('Verified synthetic outcome.', (self.root / 'knowledge/v3/outcomes.md').read_text())

    def test_manual_generated_view_edit_preserved_and_reported(self):
        engine = self.engine()
        engine.receipt('one', 'One outcome.', ['notes/example.md'], 'codex')
        target = self.root / 'knowledge/v3/outcomes.md'
        target.write_text('Manual edit', encoding='utf-8')
        result = engine.sync()
        self.assertEqual(result['status'], 'degraded')
        self.assertIn('receipt_view', [warning.get('kind') for warning in result['warnings']])
        self.assertEqual(target.read_text(), 'Manual edit')

    def test_companion_private_metadata_excluded(self):
        self.source('Companion/Core.md', '---\n{"visibility":"private"}\n---\nPRIVATE_PERSONA_CANARY')
        engine = self.engine()
        engine.sync()
        self.assertTrue(engine.store.retrieve('PRIVATE_PERSONA_CANARY')['abstained'])

    def test_semantic_note_create_preserves_existing_source(self):
        engine, note = self.engine(), self.root / 'knowledge/lesson.md'
        engine.note_create('knowledge/lesson.md', 'Learned synthetic lesson.', {'project': 'demo'})
        original = note.read_bytes()
        with self.assertRaises(ValueError):
            engine.note_create('knowledge/lesson.md', 'Overwrite', {})
        self.assertEqual(note.read_bytes(), original)

    def test_receipt_gap_is_only_a_signal_and_closes_on_a_receipt_of_its_own_turn(self):
        engine, now = self.engine(), time.time()

        def turn(at):
            record_checkpoints(engine, [{'event': event, 'harness': 'codex', 'session': 'synthetic', 'at': at + index}
                                        for index, event in enumerate(('UserPromptSubmit', 'Stop'))])

        turn(now - 10)
        engine.sync()
        self.assertEqual(self.missing_receipts(), 1)
        self.assertFalse((self.root / 'daily/v3').exists())
        engine.receipt('turn-one', 'Explicit synthetic outcome.', ['notes/example.md'], 'codex', session='synthetic')
        engine.sync()
        self.assertEqual(self.missing_receipts(), 0)
        turn(now + 60)
        engine.sync()
        self.assertEqual(self.missing_receipts(), 1)

    def test_legacy_lists_become_lists_only_for_tags_and_aliases(self):
        for text, expected in (('tags: a, b, c', {'tags': ['a', 'b', 'c']}),
                               ('tags: [a, b]', {'tags': ['a', 'b']}),
                               ('title: Merhaba, dunya\nproject: Acme, Inc\naliases: Alfa, Beta\ntags: "a, b"',
                                {'title': 'Merhaba, dunya', 'project': 'Acme, Inc', 'aliases': ['Alfa', 'Beta'],
                                 'tags': 'a, b'})):
            with self.subTest(text):
                meta, _ = parse(f'---\n{text}\n---\nbody')
                self.assertEqual({key: meta.get(key) for key in expected}, expected)

    def test_date_conversion(self):
        self.source('t.md', 'body')
        with closing(MemoryStore(self.state, self.root, read_only=False)) as store:
            for dates, expected in (({'updated': '2026/09/20'}, '2026-09-20'),
                                    ({'updated': '20-09-2026'}, '2026-09-20'),
                                    ({'updated': '20.09.2026'}, '2026-09-20'),
                                    ({'updated': '20.09-2026'}, None),
                                    ({'updated': '12/31/2026'}, None),  # month first: unset instead of 2026-31-12
                                    ({'updated': '2026/02/30', 'modified': '2026-02-01'}, '2026-02-01')):
                with self.subTest(dates):
                    record = store._validate({'id': '1', 'text': 't', 'source': 't.md', **dates})
                    self.assertEqual(record.get('updated_at'), expected)


def section_code(markdown, number, language):
    """The code block of one numbered check of the V2 doctor skill."""
    section = markdown.read_text(encoding='utf-8').split(f'\n### {number}', 1)[1].split('\n### ', 1)[0]
    return re.search(rf'```{language}\r?\n(.*?)\r?\n```', section, re.S).group(1)


class V2DoctorChecksTest(unittest.TestCase):
    """The checks of the V2 doctor skill, run from its text over what the V2 writers leave."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v2-doctor-checks-')
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.vault = self.temp / 'vault'
        self.state = self.vault / LEGACY
        self.state.mkdir(parents=True)

    def run_check(self, command, **env):
        env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8', **env)
        done = subprocess.run(command, cwd=self.vault, env=env, capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def posix_check8(self):
        code = re.search(r"python3\s+-\s+<<'PYCHK'\r?\n(.*?)\r?\nPYCHK", section_code(POSIX_DOCTOR, '8.', 'bash'), re.S)
        return self.run_check([sys.executable, '-B', '-c', code.group(1)])

    def windows_check(self, number, **env):
        powershell = shutil.which('pwsh') or shutil.which('powershell')
        if not powershell:
            self.skipTest('PowerShell not available on this host')
        script = self.temp / 'check.ps1'
        script.write_text(section_code(WINDOWS_DOCTOR, number, 'powershell'), encoding='utf-8')
        return self.run_check([powershell, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], **env)

    def check_health_records(self, check8):
        health, now = self.state / 'health.json', int(time.time())
        compiler, flush = load_module(SCRIPTS / 'compile.py'), load_module(SCRIPTS / 'flush.py')
        warning, failure = ({'ts': now, 'component': component, 'error': error} for component, error in
                            (('flush', 'warn:summary-schema-retried'), ('compile', 'fail:timeout')))
        jsonl = json.dumps(warning) + '\n' + json.dumps(failure) + '\n'
        for write, line, counts in (
                (lambda: compiler.write_health(self.state, 'fail:timeout'), 'HATA | compile | fail:timeout |', (1, 0)),
                (lambda: compiler.write_health(self.state, 'warn:summary-schema-retried', warning=True),
                 'UYARI | compile | warn:summary-schema-retried |', (0, 1)),
                (lambda: flush.write_health(self.state, 'claude-exit-1'), 'HATA | flush | claude-exit-1 |', (1, 0)),
                (lambda: health.write_text(jsonl, encoding='utf-8'), 'HATA | compile | fail:timeout |', (1, 1)),
                (lambda: health.write_text('{corrupt json\n', encoding='utf-8'),
                 'HATA | health | okunamayan-json', (1, 0))):
            write()
            with self.subTest(line=line, counts=counts):
                out = check8()
                self.assertIn(line, out)
                self.assertIn('ozet: son 48 saatte %d hata, %d uyari' % counts, out)

    def test_posix_check8_reads_what_the_v2_writers_left(self):
        self.check_health_records(self.posix_check8)
        # A bare string row (an array member or a JSONL line) used to crash on r.get().
        record = json.dumps({'ts': int(time.time()), 'component': 'flush', 'error': 'fail:x'})
        for raw in ('["warn:loose", ' + record + ']', '"warn:loose"\n' + record + '\n{broken\n'):
            with self.subTest(raw=raw):
                (self.state / 'health.json').write_text(raw, encoding='utf-8')
                out = self.posix_check8()
                self.assertIn('HATA | flush | fail:x |', out)
                self.assertIn('ozet: son 48 saatte 1 hata, 0 uyari', out)

    def test_windows_check8_reads_what_the_v2_writers_left(self):
        self.check_health_records(lambda: self.windows_check('8.'))

    def test_windows_check4b_handles_agy_and_missing_cli(self):
        with_agy, empty = self.temp / 'bin-agy', self.temp / 'bin-empty'
        with_agy.mkdir()
        empty.mkdir()
        # Get-Command resolves agy.cmd through PATHEXT only on Windows; PowerShell elsewhere needs an executable.
        stub = with_agy / ('agy.cmd' if os.name == 'nt' else 'agy')
        stub.write_text('@echo off\necho agy-stub\n' if os.name == 'nt' else '#!/bin/sh\necho agy-stub\n',
                        encoding='ascii')
        stub.chmod(0o755)
        self.assertIn("agy kullaniliyor, bu kontrol claude'a ozgu", self.windows_check('4b.', PATH=str(with_agy)))
        self.assertIn('model CLI: YOK', self.windows_check('4b.', PATH=str(empty)))

    def test_windows_check5_reports_timestamp_for_zero_byte_python3_missing_marker(self):
        (self.state / 'python3-missing').write_bytes(b'')
        self.assertRegex(self.windows_check('5.'), r'^isaret VAR, tarih: \d{4}-\d{2}-\d{2} \d{2}:\d{2}$')

    def test_posix_check5_reports_timestamp_for_zero_byte_python3_missing_marker(self):
        bash = shutil.which('bash')
        if os.name == 'nt' or not bash:
            self.skipTest('POSIX shell not available on this host')
        marker, command = self.state / 'python3-missing', [bash, '-c', section_code(POSIX_DOCTOR, '5.', 'bash')]
        marker.write_bytes(b'')
        # GNU stat reads -f as --file-system and prints file-system rows: the date must be the mtime alone.
        self.assertRegex(self.run_check(command), r'^isaret VAR, tarih: \d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$')
        marker.write_text('2026-12-01 10:00\n', encoding='utf-8')
        self.assertEqual(self.run_check(command), 'isaret VAR, tarih: 2026-12-01 10:00')
        marker.unlink()
        self.assertEqual(self.run_check(command), 'isaret yok')

    def test_v3_installer_recognizes_updated_and_previous_v2_doctor_digests(self):
        installer = load_module(ROOT / 'scripts/install_v3.py')
        known = {installer.digest(POSIX_DOCTOR.read_bytes()), installer.digest(WINDOWS_DOCTOR.read_bytes()),
                 # Previous shipped hashes must remain exempt for older V2 vaults.
                 'fd7919c86d140314de82660b2b6f428e2804c4e4d5df35e68d9904dc0ab50df5',
                 '4b0e9aeae1067ae084380f7f179f12b9090213f3990c2973adbef999321e9a87'}
        for root in ('.agents', '.claude'):
            allowed = installer.default_skill_hashes()[root + '/skills/beyin-doktor/SKILL.md']
            self.assertEqual(known - set(allowed), set(), root)


class LegacyLinkCase(unittest.TestCase):
    """The V2 writers stay inside a vault that carries links (a cloned, shared or synced one)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-legacy-links-')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.outside, self.vault = self.home / 'outside', self.home / 'Belgeler/Kasa'
        self.outside.mkdir()
        (self.vault / LEGACY).mkdir(parents=True)
        self.victim = self.outside / 'shellrc'
        self.victim.write_text('export ONEMLI=1\n', encoding='utf-8')
        self.victim.chmod(0o644)

    def link(self, relative, target):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(os.path.relpath(target, path.parent), path, target_is_directory=target.is_dir())
        return path

    def assert_nothing_outside(self):
        self.assertEqual(self.victim.read_text(encoding='utf-8'), 'export ONEMLI=1\n')
        self.assertEqual(self.victim.stat().st_mode & 0o777, 0o644)
        self.assertEqual([path.name for path in self.outside.iterdir()], ['shellrc'])


@unittest.skipIf(sys.platform == 'win32', 'upgrade.sh is the POSIX V2 upgrade; Windows used install.ps1')
@unittest.skipIf(shutil.which('bash') is None, 'needs bash')
class LegacyUpgradeLinkTest(LegacyLinkCase):
    def setUp(self):
        super().setUp()
        self.companion = '🔮 850-Companion'
        for name in (self.companion + '/Core.md', 'CLAUDE.md'):
            (self.vault / name).parent.mkdir(exist_ok=True)
            (self.vault / name).write_text('# kasa\n', encoding='utf-8')
        for folder in ('.claude/hooks', 'knowledge', 'daily'):
            (self.vault / folder).mkdir()
        # upgrade.sh calls a bare python3. Point it at this interpreter so a build that keeps bytecode in a
        # central cache folder (sys.pycache_prefix) cannot hide a write into the vault's __pycache__.
        shim = self.home / 'python-shim/python3'
        shim.parent.mkdir()
        shim.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, encoding='utf-8')
        shim.chmod(0o755)
        self.env = inherited_env(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / '.config'),
                                 GIT_CONFIG_NOSYSTEM='1',
                                 PYTHONDONTWRITEBYTECODE='1', BEYIN_BACKUP_ROOT=str(self.home / 'yedek'),
                                 PATH=str(shim.parent) + os.pathsep + os.environ.get('PATH', ''))
        for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'PYTHONPYCACHEPREFIX'):
            self.env.pop(key, None)

    def upgrade(self, stage, code=0):
        done = subprocess.run(['bash', str(ROOT / 'scripts/upgrade.sh'), '--vault', str(self.vault), '--stage', stage],
                              cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=300)
        output = done.stdout + done.stderr
        self.assertEqual(done.returncode != 0, code != 0, output)
        return output

    def assert_refused(self, stage, name):
        output = self.upgrade(stage, code=1)
        self.assertNotIn('APPLY TAMAM', output)
        self.assertIn('bağlantı', output)
        self.assertIn(name, output)
        self.assert_nothing_outside()

    def test_check_and_apply_refuse_a_link_before_anything_changes(self):
        def names():
            return sorted(str(path.relative_to(self.vault)) for path in self.vault.rglob('*'))

        new = self.outside / 'yeni.md'  # a dangling link
        for name, target in (('.claude/hooks/lib.sh', self.victim), ('.claude/scripts/graf_kontrol.py', self.victim),
                             ('knowledge/log.md', new), (LEGACY + 'upgrade-manifest.txt', self.victim),
                             ('.gitignore', self.victim), (self.companion + '/Kurallar.md', new),
                             ('.beyin-version', self.outside), ('.claude', self.outside)):
            with self.subTest(name):
                if name == '.claude':
                    shutil.rmtree(self.vault / name)
                link = self.link(name, target)
                before = names()
                self.assert_refused('check', name)
                self.assert_refused('apply', name)
                self.assertEqual(names(), before)
                link.unlink()

    def apply_and_fill(self):
        output = self.upgrade('apply')
        # The user fills the placeholders between apply and finalize, as apply asks.
        for folder in ('knowledge', self.companion, '.claude/skills'):
            for path in (self.vault / folder).rglob('*.md'):
                if not path.is_symlink():
                    text = path.read_text(encoding='utf-8')
                    path.write_text(re.sub(r'\{\{[^}]*\}\}', 'dolu', text), encoding='utf-8')
        return output

    def test_finalize_refuses_a_linked_stamp_and_a_broken_script_and_writes_no_bytecode_through_a_link(self):
        self.apply_and_fill()
        stamp, script = self.vault / '.beyin-version', self.vault / '.claude/scripts/compile.py'
        self.link('.beyin-version', self.outside)
        self.assert_refused('finalize', '.beyin-version')
        stamp.unlink()
        whole = script.read_bytes()
        script.write_text('def bozuk(:\n', encoding='utf-8')
        self.assertIn('derlenmiyor', self.upgrade('finalize', code=1))
        self.assertFalse(stamp.exists())
        script.write_bytes(whole)
        self.link('.claude/scripts/__pycache__', self.outside)
        self.assertIn('YÜKSELTME TAMAM', self.upgrade('finalize'))
        self.assert_nothing_outside()
        self.assertTrue(stamp.is_file())
        self.assertFalse(stamp.is_symlink())

    def test_apply_still_upgrades_a_vault_without_links(self):
        self.assertIn('APPLY TAMAM', self.upgrade('apply'))
        self.assertTrue((self.vault / '.claude/scripts/flush.py').is_file())
        self.assertTrue(os.access(self.vault / '.claude/hooks/lib.sh', os.X_OK))
        self.assertTrue((self.vault / 'knowledge/log.md').is_file())
        self.assertTrue((self.vault / 'AGENTS.md').is_symlink())
        self.assert_nothing_outside()
        self.upgrade('apply')


@unittest.skipIf(sys.platform == 'win32', 'the stub model is a POSIX script')
class LegacyFlushLinkTest(LegacyLinkCase):
    DAY = '2026-12-10'

    def flush(self):
        """The status that one V2 session flush records."""
        scripts, stub = self.vault / '.claude/scripts', self.home / 'bin/claude'
        for name in ('flush.py', '_portalock.py'):
            shutil.copy2(SCRIPTS / name, scripts / name)
        summary = ('## Bağlam\nISARET-S49 kalıcı bağlam.\n## Önemli Konuşmalar\n- konuşma\n'
                   '## Alınan Kararlar\n- karar\n## Öğrenilenler\n- ders\n## Yapılacaklar\n- iş\n')
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\nprint({summary!r})\n', encoding='utf-8')
        stub.chmod(0o755)
        transcript, hook = self.home / 'transcript.jsonl', self.home / 'hook.json'
        transcript.write_text('\n'.join(json.dumps({'type': role, 'message': {'role': role, 'content': 'selam'}})
                                        for role in ('user', 'assistant')) + '\n', encoding='utf-8')
        hook.write_text(json.dumps({'session_id': 's49', 'transcript_path': str(transcript)}), encoding='utf-8')
        env = inherited_env(BEYIN_FAKE_NOW=self.DAY + 'T10:00:00+03:00', BEYIN_FAKE_HOUR='0',
                            PATH=str(stub.parent) + os.pathsep + os.environ.get('PATH', ''))
        done = subprocess.run([sys.executable, str(scripts / 'flush.py'), '--hook-input', str(hook),
                               '--reason', 'sessionend'],
                              cwd=self.vault, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads((self.vault / LEGACY / 'last-flush.json').read_text(encoding='utf-8'))['status']

    def test_flush_writes_through_no_link(self):
        for name, target in (('daily', self.outside), ('daily/' + self.DAY + '.md', self.victim)):
            with self.subTest(name):
                link = self.link(name, target)
                self.assertEqual(self.flush(), 'fail')
                self.assert_nothing_outside()
                link.unlink()

    def test_flush_still_appends_to_a_real_daily_log(self):
        self.assertEqual(self.flush(), 'ok')
        body = (self.vault / 'daily' / (self.DAY + '.md')).read_text(encoding='utf-8')
        self.assertTrue(body.startswith('# Günlük Log: ' + self.DAY + '\n\n## Oturumlar\n'), body)
        self.assertEqual(body.count('ISARET-S49'), 1)


if __name__ == '__main__':
    unittest.main()
