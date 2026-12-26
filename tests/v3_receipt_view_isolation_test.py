"""Receipt projections preserve local bytes without blocking healthy sources."""
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, run_here
from v3_package_helpers import ROOT, inherited_env, isolated_env, patient_hook, run_installer, run_python
from v3_sync_test import load_module

SCRIPTS = ROOT / 'template/.claude/scripts'
VIEW = 'knowledge/v3/outcomes.md'
TASK = 'notes/task.md'
KEPT = b'Preserved local view edit.\r\n'
subject = load_module()


def receipt_path(event_id):
    return 'receipts/' + hashlib.sha256(event_id.encode()).hexdigest() + '.md'


def view_warnings(result):
    return [w for w in result['warnings'] if w.get('kind') == 'receipt_view']


class ReceiptViewFixture(unittest.TestCase):
    def setUp(self):
        # load_module() imports SyncEngine by path, then removes its temporary
        # path. Installed clients retain this directory for lazy policy imports.
        if str(SCRIPTS) not in sys.path:
            sys.path.insert(0, str(SCRIPTS))
            self.addCleanup(sys.path.remove, str(SCRIPTS))
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-view-isolation-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.write(TASK, subject.render(
            {'id': 'calibration-task', 'kind': 'task', 'revision': 1, 'status': 'active'},
            'Nebula calibration SYNTHETIC_HEALTHY_CANARY.\n'))
        self.use_state('state')
        self.engine.sync()
        self.view = self.vault / VIEW

    def use_state(self, name):
        """Another device, or the same one after its state folder was lost, when name is new."""
        self.state = self.root / name
        self.engine = subject.SyncEngine(self.vault, self.state)

    def write(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))
        return path

    def link(self, name):
        """A second name of the view file."""
        alias = self.vault / name
        try:
            os.link(self.view, alias)
        except OSError as exc:
            self.skipTest('Hard links unavailable: ' + str(exc))
        return alias

    def receipt(self, event_id, summary='Independent outcome.', ref=TASK):
        return self.engine.receipt(event_id, summary, [ref], 'codex')

    def seed_view(self):
        return self.receipt('initial', 'Initial synthetic outcome.')

    def damage_view(self, raw=KEPT):
        self.seed_view()
        self.view.write_bytes(raw)
        return raw

    def damage_receipt(self):
        """The receipt behind the view differs from its indexed row."""
        path = self.vault / receipt_path('initial')
        path.write_bytes(path.read_bytes().replace(b'Initial synthetic outcome.', b'Another device wrote this.'))

    def incoming(self, event_id, ref=TASK, summary='Incoming synthetic outcome.\n'):
        return self.write(receipt_path(event_id), subject.render(
            {'kind': 'receipt', 'event_id': event_id, 'harness': 'codex', 'refs': [ref],
             'visibility': 'internal', 'created_at': '2026-09-28T12:00:00+00:00'}, summary))

    def rows(self, query, *values):
        with self.engine.store._connect() as db:
            return db.execute(query, values).fetchall()

    def sources(self):
        return [json.loads(payload)['source'] for payload, in self.rows('SELECT payload FROM records')]

    def indexed(self, event_id):
        return bool(self.rows('SELECT 1 FROM receipts WHERE id=?', event_id))

    def tracked(self):
        return self.rows('SELECT hash FROM receipt_views WHERE path=?', VIEW)

    def assert_view_warning(self, result):
        self.assertEqual(result['status'], 'degraded', result)
        self.assertEqual(result.get('conflicts', []), [])
        self.assertTrue(view_warnings(result), result)
        return view_warnings(result)

    def cli(self, *args, run=run_here):
        """run=run_python starts a real process; the default runs the same script in this one."""
        return as_text(run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args],
                           ROOT, inherited_env()))

    def context(self, query='Nebula calibration'):
        result = self.cli('context', query)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def prompt_hook(self, prompt, *flags, scripts=SCRIPTS, vault=None, state=None, env=None, run=run_here):
        """What the hook prints for this prompt. A detached refresh could outlive the vault, so none starts."""
        vault, state = vault or self.vault, state or self.state
        result = as_text(run(
            patient_hook(self.root, scripts / 'beyin_v3_hook.py'),
            ['--vault', vault, '--state', state, '--harness', 'codex', *flags], ROOT,
            env or inherited_env(BEYIN_V3_NO_SPAWN='1'),
            {'hook_event_name': 'UserPromptSubmit', 'session_id': 'view-isolation', 'event_id': 'prompt',
             'cwd': str(vault), 'prompt': prompt}))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout


class ReceiptViewIsolationTest(ReceiptViewFixture):
    def test_edited_view_is_preserved_with_typed_warning_and_healthy_context(self):
        original = self.damage_view()
        result = self.engine.sync()
        self.assert_view_warning(result)
        self.assertEqual(result['warnings'], [
            {'source': VIEW, 'reason': 'manual receipt view edit preserved', 'kind': 'receipt_view'}])
        self.assertEqual(self.view.read_bytes(), original)
        context = self.engine.store.context_for('codex', 'Nebula calibration', strict=True)
        self.assertEqual([record['id'] for record in context['records']], ['calibration-task'])
        self.assertEqual(self.sources(), [TASK])

    def test_fresh_state_with_incoming_receipt_preserves_untracked_view(self):
        self.seed_view()
        original = self.view.read_bytes()
        self.incoming('remote')
        self.use_state('fresh-state')
        warnings = self.assert_view_warning(self.engine.sync())
        self.assertIn(VIEW, [w['source'] for w in warnings])
        self.assertEqual({w['reason'] for w in warnings}, {'untracked receipt view preserved'})
        self.assertEqual(self.view.read_bytes(), original)
        self.assertEqual(self.sources(), [TASK])
        self.assertEqual(self.receipt('next')['status'], 'succeeded')

    def test_stripped_private_and_untrusted_views_never_become_context(self):
        for label, metadata in (('private', {'visibility': 'private'}),
                                ('untrusted', {'trust': 'untrusted'})):
            ref = 'notes/' + label + '.md'
            self.write(ref, subject.render(dict(id=label, **metadata), label + ' reference.\n'))
            self.engine.sync()
            self.receipt(label, 'Nebula calibration HIDDEN_' + label, ref)
        preserved = {}
        for path in [*(self.vault / 'daily/v3').glob('*.md'), self.view]:
            path.write_text(subject.parse(path.read_text(encoding='utf-8'))[1], encoding='utf-8')
            preserved[path] = path.read_bytes()
        for state in ('state', 'fresh-state'):
            with self.subTest(state=state):
                self.use_state(state)
                report = self.engine.sync()
                self.assertFalse(any(source.startswith(('knowledge/v3/', 'daily/v3/')) for source in self.sources()))
                self.assert_view_warning(report)
                context = self.engine.store.context_for('codex', 'Nebula calibration', strict=True)
                self.assertEqual([r['id'] for r in context['records']], ['calibration-task'])
                self.assertNotIn('HIDDEN_', json.dumps(context))
                for shown in (self.context(), self.prompt_hook('Nebula calibration')):
                    self.assertIn('SYNTHETIC_HEALTHY_CANARY', shown)
                    self.assertNotIn('HIDDEN_', shown)
                for path, original in preserved.items():
                    self.assertEqual(path.read_bytes(), original)

    def test_plain_user_note_at_view_path_is_indexed_until_receipts_claim_it(self):
        path = self.write(VIEW, 'Nebula calibration ORDINARY_CANARY.\n')
        old_ns = time.time_ns() - 10_000_000_000
        os.utime(path, ns=(old_ns, old_ns))
        self.engine.sync()
        with patch.object(subject.time, 'time_ns', return_value=time.time_ns() + 10_000_000_000):
            self.engine.sync()
        self.assertIn(VIEW, self.sources())
        original = path.read_bytes()
        (signature,), = self.rows('SELECT payload_sha256 FROM source_signatures WHERE source=?', VIEW)
        self.assertTrue(signature)
        self.rows('DROP TABLE receipt_views')
        self.incoming('new-owner')
        report = self.engine.sync()
        self.assertNotIn(VIEW, self.sources())
        self.assert_view_warning(report)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.rows('SELECT 1 FROM source_signatures WHERE source=?', VIEW), [])

    def test_another_spelling_of_the_same_view_is_not_a_source(self):
        original = self.damage_view()
        alias = self.vault / 'knowledge/v3/OUTCOMES.md'
        # A hard link exercises the same file identity on a case-sensitive CI volume.
        if not alias.exists():
            self.link('knowledge/v3/OUTCOMES.md')
        self.assertTrue(alias.samefile(self.view))
        self.engine.sync()
        self.assertNotIn('knowledge/v3/OUTCOMES.md', self.sources())
        self.assertEqual(alias.read_bytes(), original)

    def test_different_case_is_still_a_distinct_user_note_on_sensitive_volumes(self):
        self.damage_view()
        if (self.vault / 'knowledge/v3/OUTCOMES.md').exists():
            self.skipTest('This volume treats the two spellings as one file')
        self.write('knowledge/v3/OUTCOMES.md', 'Nebula calibration DISTINCT_USER_NOTE.\n')
        self.engine.sync()
        self.assertIn('knowledge/v3/OUTCOMES.md', self.sources())

    def test_case_renamed_view_on_insensitive_volume_stays_excluded(self):
        original = self.damage_view()
        alias = self.vault / 'knowledge/v3/OUTCOMES.md'
        if not alias.exists() or not alias.samefile(self.view):
            self.skipTest('Requires a case-insensitive volume')
        intermediate = self.view.with_name('rename-in-progress.md')
        self.view.rename(intermediate)
        intermediate.rename(alias)
        self.engine.sync()
        self.assertNotIn(VIEW, [source.lower() for source in self.sources()])
        self.assertEqual(alias.read_bytes(), original)

    def test_receipt_success_readback_and_idempotence_keep_view_diagnostics(self):
        original = self.damage_view()
        result = self.receipt('new', 'Verified new outcome.')
        self.assertEqual(result['status'], 'succeeded')
        self.assert_view_warning(result['source_sync'])
        source = self.vault / result['source']
        before = source.read_bytes()
        self.assertIn(b'Verified new outcome.', before)
        (payload,), = self.rows("SELECT payload FROM receipts WHERE id='new'")
        self.assertEqual(json.loads(payload)['summary'], 'Verified new outcome.')
        self.assertEqual(self.receipt('new', 'Verified new outcome.'), result)
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual(self.view.read_bytes(), original)

    def test_task_success_readback_and_revision_keep_view_diagnostics(self):
        original = self.damage_view()
        result = self.engine.update_task('calibration-task', 1, {'status': 'waiting'})
        self.assertEqual((result['revision'], result['status']), (2, 'waiting'))
        self.assert_view_warning(result['source_sync'])
        metadata, _ = subject.parse((self.vault / TASK).read_text(encoding='utf-8'))
        self.assertEqual((metadata['revision'], metadata['status']), (2, 'waiting'))
        self.assertEqual(self.view.read_bytes(), original)
        with self.assertRaises(subject.RevisionConflict):
            self.engine.update_task('calibration-task', 1, {'status': 'active'})

    def test_view_warning_does_not_hide_duplicate_source_warning(self):
        original = self.damage_view()
        self.write('notes/duplicate.md', (self.vault / TASK).read_text(encoding='utf-8'))
        result = self.engine.sync()
        self.assert_view_warning(result)
        self.assertIn('duplicate_id', [w.get('kind') for w in result['warnings']])
        with self.assertRaises(subject.ReceiptConflict):
            self.receipt('blocked')
        self.assertEqual(self.view.read_bytes(), original)

    def test_unrelated_duplicate_id_does_not_mask_committed_task_and_receipt(self):
        text = subject.render({'id': 'duplicate', 'kind': 'note'}, 'Synthetic copy.')
        self.write('notes/one.md', text)
        self.write('notes/two.md', text)
        task = self.engine.update_task('calibration-task', 1, {'status': 'waiting'})
        receipt = self.receipt('independent')
        self.assertEqual((task['status'], task['revision'], receipt['status']), ('waiting', 2, 'succeeded'))
        for result in (task, receipt):
            self.assertEqual({issue['id'] for issue in result['source_sync']['warnings']}, {'duplicate'})
            self.assertNotIn('conflicts', result['source_sync'])

    def test_unrelated_receipt_divergence_writes_keep_conflict_diagnostics(self):
        self.damage_view()
        self.damage_receipt()
        for result in (self.receipt('independent'),
                       self.engine.update_task('calibration-task', 1, {'status': 'waiting'})):
            self.assertEqual(result['source_sync']['status'], 'conflict')
            self.assertEqual([c['kind'] for c in result['source_sync']['conflicts']], ['receipt_divergence'])
            self.assertTrue(view_warnings(result['source_sync']))
        self.assertNotEqual(self.cli('context', 'Nebula calibration').returncode, 0)
        self.assertNotEqual(self.cli('history', 'calibration-task').returncode, 0)
        drained = self.drain_session_start()
        self.assertEqual((drained['processed'], drained['pending']), (1, 0))
        health = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))
        self.assertEqual(health['sync']['conflicts'][0]['kind'], 'receipt_divergence')

    def drain_session_start(self):
        from beyin_v3_hook import drain_queue, enqueue_event
        enqueue_event(self.vault, self.state, {'hook_event_name': 'SessionStart', 'session_id': 'local'}, 'codex')
        return drain_queue(self.vault, self.state)

    def test_an_id_of_another_writer_blocks_the_queue_but_a_copied_note_does_not(self):
        for name in ('a', 'b'):
            self.write(f'notes/copy_{name}.md', subject.render({'id': 'copied'}, '# Note ' + name))
        drained = self.drain_session_start()
        self.assertEqual((drained['processed'], drained['failed'], drained['pending']), (1, 0, 0))

        self.write('notes/owner.md', '# Owner\n')
        self.engine.store.ingest({'id': 'collision-id', 'text': 'Another writer.', 'source': 'notes/owner.md'})
        self.write('notes/collision.md', subject.render({'id': 'collision-id', 'kind': 'fact'}, '# Note'))
        result = self.engine.sync()
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual([c['reason'] for c in result['conflicts']], ['id already owned by another record'])
        self.assertEqual(self.drain_session_start()['failed'], 1)
        self.assertEqual(len(list((self.state / 'hook-queue').glob('*.json'))), 1)

    def test_write_diagnostics_are_bounded_with_malformed_sources_and_view_warning(self):
        self.damage_view()
        for n in range(24):
            self.write('notes/broken%d.md' % n, '---\nrevision: invalid\n---\nInvalid note')
        diag = self.engine.update_task('calibration-task', 1, {'status': 'waiting'})['source_sync']
        self.assertEqual(diag['status'], 'degraded')
        self.assertGreater(diag['warning_count'], 20)
        self.assertEqual(len(diag['warnings']), 20)
        self.assertTrue(diag['truncated'])
        report = self.engine.sync()
        self.assertTrue(view_warnings(report))
        self.assertIn('notes/broken0.md', [w['source'] for w in report['warnings']])
        diag = self.receipt('bounded')['source_sync']
        self.assertEqual(len(diag['warnings']), 20)
        self.assertTrue(diag['truncated'])

    def test_cli_context_recap_and_list_history_keep_warning(self):
        self.damage_view()
        shown = self.context()
        self.assertIn('SYNTHETIC_HEALTHY_CANARY', shown)
        self.assert_view_warning(json.loads(shown)['source_sync'])
        history = self.cli('history', 'calibration-task', run=run_python)
        self.assertEqual(history.returncode, 0, history.stderr)
        self.assertIsInstance(json.loads(history.stdout), list)
        self.assertTrue(json.loads(history.stdout))
        self.assertIn('receipt_view', history.stderr)
        self.assertIn(VIEW, history.stderr)
        recap = self.cli('recap')
        self.assertEqual(recap.returncode, 0, recap.stderr)
        recap = json.loads(recap.stdout)
        self.assertEqual(recap['source_sync']['status'], 'degraded')
        self.assertEqual([item['summary'] for item in recap['items']], ['Initial synthetic outcome.'])

        spec = importlib.util.spec_from_file_location('followup_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        text = entry.human_result(recap, 'recap')
        self.assertIn('Uyarı:', text)
        self.assertIn('receipt view', text)

    def test_cli_invalid_source_and_view_report_both_warnings(self):
        self.damage_view()
        self.write('notes/invalid.md', '---\nrevision: invalid\n---\nHIDDEN_INVALID_BODY')
        for args in (('context', 'Nebula calibration'), ('recap',)):
            result = self.cli(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertTrue(data['partial'])
            self.assert_view_warning(data['source_sync'])
            self.assertIn('notes/invalid.md', [w['source'] for w in data['source_sync']['warnings']])
            self.assertNotIn('HIDDEN_INVALID_BODY', result.stdout)

    def test_no_match_hook_keeps_operational_view_warning_without_receipt(self):
        self.damage_view()
        self.engine.sync()
        # This exercises warning delivery, not worker latency: finish the worker first.
        self.prompt_hook('', '--worker', run=run_python)
        shown = self.prompt_hook('zxqvnonmatchingword', run=run_python)
        self.assertIn('receipt view', shown)
        self.assertNotIn('Initial synthetic outcome', shown)
        self.assertNotIn('SYNTHETIC_HEALTHY_CANARY', shown)

    def test_installed_cli_and_hook_deliver_turkish_source_with_preserved_view(self):
        vault, state = self.root / 'installed', self.root / 'installed-state'
        env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1')
        vault.mkdir()
        installed = run_installer(vault, state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        note = vault / 'Paylaşım/Özet.md'
        note.parent.mkdir()
        note.write_text('---\nkind: fact\nvisibility: internal\n---\n# Nebula memory canary\n'
                        'Nebula memory canary code is NC-7319.\n', encoding='utf-8')

        def beyin(*args, payload=None):
            result = run_python(vault / 'beyin.py', args, self.root, env, payload)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

        beyin('receipt', payload={'event_id': 'installed-seed', 'summary': 'Installed outcome',
                                  'refs': ['Paylaşım/Özet.md']})
        view = vault / VIEW
        view.write_bytes(view.read_bytes() + b'\nInstalled user annotation')
        before = view.read_bytes()
        result = beyin('context', 'Nebula memory canary')
        self.assertIn('Paylaşım/Özet.md', [row['source'] for row in result['records']])
        self.assertEqual(result['source_sync']['warnings'][0]['source'], VIEW)

        scripts = vault / '.claude/scripts'
        worker = run_python(scripts / 'beyin_v3_hook.py',
                            ['--vault', vault, '--state', state, '--harness', 'codex', '--worker'], self.root, env)
        self.assertEqual(worker.returncode, 0, worker.stderr)
        self.assertTrue((state / 'hook-health.json').is_file(), worker.stdout)
        self.assertFalse((state / 'hook-error.json').exists(), worker.stdout)

        def prompt(*flags):
            return self.prompt_hook('What is the Nebula memory canary code?', *flags, scripts=scripts, vault=vault,
                                    state=state, env=env, run=run_python)
        # Queue the event, drain it, and send it again: the same event is not queued a second time.
        prompt('--metadata-only')
        self.assertEqual(len(list((state / 'hook-queue').glob('*.json'))), 1)
        drained = json.loads(prompt('--drain-queue'))
        self.assertEqual((drained['processed'], drained['failed']), (1, 0))
        shown = prompt()
        self.assertEqual(list((state / 'hook-queue').glob('*.json')), [])
        for text in ('NC-7319', 'V3 sync needs attention', 'V3 receipt view preserved'):
            self.assertIn(text, shown)
        self.assertEqual(view.read_bytes(), before)

    def test_explicit_empty_projection_retires_tracked_views_without_rerendering(self):
        self.seed_view()
        from beyin_v3_projections import project_receipts
        with self.engine.store._connect() as db:
            self.assertEqual(project_receipts(self.engine, db, desired={}), [])
            self.assertEqual(db.execute('SELECT path FROM receipt_views').fetchall(), [])
        self.assertFalse(self.view.exists())

    def test_rogue_tracking_does_not_hide_an_ordinary_source_or_downgrade_conflict(self):
        self.rows('INSERT INTO receipt_views VALUES (?,?)', TASK, 'rogue')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'conflict')
        self.assertIn(TASK, self.sources())
        self.assertIn('unexpected receipt view path; preserved', [c['reason'] for c in result['conflicts']])
        self.assertNotIn(TASK, [w.get('source') for w in result['warnings']])

    def test_view_classification_requires_both_known_path_and_reason(self):
        from beyin_v3_projections import is_receipt_view_conflict
        for issue in ({'source': 'daily/v3/user.md', 'reason': 'manual receipt view edit preserved'},
                      {'source': VIEW, 'reason': 'receipt divergence'},
                      {'kind': 'receipt_view_conflict', 'source': 'notes/source.md'}):
            self.assertFalse(is_receipt_view_conflict(issue), issue)

    def test_rendering_has_no_file_or_database_side_effects(self):
        from beyin_v3_projections import _receipt_view_contents
        self.seed_view()
        before = {p: p.read_bytes() for p in self.vault.rglob('*') if p.is_file()}
        with self.engine.store._connect() as db:
            db.execute('DROP TABLE receipt_views')
            changes = db.total_changes
            self.assertTrue(_receipt_view_contents(self.engine, db))
            self.assertEqual(changes, db.total_changes)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='receipt_views'").fetchone())
        self.assertEqual(before, {p: p.read_bytes() for p in self.vault.rglob('*') if p.is_file()})


class ReceiptScanTest(ReceiptViewFixture):
    """A kept view edit must neither rescan the receipts on every sync nor hide a new one."""

    def settle(self, syncs=3):
        """The scan signature is only kept once the directory mtime is older than a timestamp tick."""
        old_ns = time.time_ns() - 10_000_000_000
        os.utime(self.vault / 'receipts', ns=(old_ns, old_ns))
        for _ in range(syncs):
            self.engine.sync()

    def hide(self, event_id):
        """A receipt that arrives without moving the directory mtime, as a settled two-way rsync -a leaves it."""
        directory = self.vault / 'receipts'
        before = directory.stat()
        self.incoming(event_id)
        os.utime(directory, ns=(before.st_atime_ns, before.st_mtime_ns))

    def reads(self):
        """Receipt files the next sync parses, with its report."""
        with patch.object(self.engine, '_receipt_event', wraps=self.engine._receipt_event) as read:
            report = self.engine.sync()
        return read.call_count, report

    def signature(self):
        return self.rows("SELECT value FROM metadata WHERE key='receipt_scan_signature'")

    def test_view_warning_invalidates_receipt_cache_even_when_directory_mtime_stays(self):
        self.seed_view()
        self.settle(syncs=1)
        self.assertTrue(self.signature())
        self.hide('mtime-hidden')
        self.view.write_bytes(KEPT)
        self.assert_view_warning(self.engine.sync())
        self.assertFalse(self.indexed('mtime-hidden'))
        self.assertFalse(self.signature())
        self.engine.sync()
        self.assertTrue(self.indexed('mtime-hidden'))

    def test_a_kept_view_edit_rescans_the_receipts_once(self):
        self.damage_view()
        self.settle(syncs=0)
        reads = []
        for _ in range(4):
            count, report = self.reads()
            self.assert_view_warning(report)
            reads.append(count)
        self.assertEqual(reads[-2:], [0, 0], reads)
        self.assertGreater(sum(reads), 0, reads)

    def test_a_changed_view_edit_rescans_and_finds_a_hidden_receipt(self):
        self.damage_view()
        self.settle()
        self.assertEqual(self.reads()[0], 0)
        self.hide('mtime-hidden')
        self.view.write_bytes(b'Another device merged this view.\n')
        self.engine.sync()
        self.engine.sync()
        self.assertTrue(self.indexed('mtime-hidden'))

    def test_recovering_a_view_rescans_the_receipts(self):
        self.damage_view()
        self.settle()
        self.hide('mtime-hidden')
        self.engine.sync(recover_views=True)
        self.assertTrue(self.indexed('mtime-hidden'))
        self.assertIn('Incoming synthetic outcome.', self.view.read_text(encoding='utf-8'))

    def test_a_directory_mtime_put_back_after_a_recent_scan_is_not_a_known_one(self):
        self.damage_view()
        self.settle()
        directory = self.vault / 'receipts'
        settled = directory.stat().st_mtime_ns
        self.incoming('just-now')
        self.engine.sync()
        self.incoming('mtime-put-back')
        os.utime(directory, ns=(settled, settled))
        self.engine.sync()
        self.assertTrue(self.indexed('just-now'))
        self.assertTrue(self.indexed('mtime-put-back'))

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'named pipes unavailable')
    def test_a_view_that_became_a_pipe_is_not_opened(self):
        self.seed_view()
        self.view.unlink()
        os.mkfifo(self.view)
        answers = []
        reader = threading.Thread(daemon=True, target=lambda: answers.append(
            self.engine._view_issue_state([{'source': VIEW, 'reason': 'kept'}])))
        reader.start()
        reader.join(10)
        self.assertEqual(answers, [None])

    def test_a_missing_receipts_directory_does_not_settle_a_new_view_edit(self):
        self.damage_view()
        self.settle()
        self.hide('mtime-hidden')
        self.view.write_bytes(b'Another device merged this view.\n')
        directory, away = self.vault / 'receipts', self.root / 'receipts-away'
        directory.rename(away)
        self.engine.sync()
        away.rename(directory)
        self.engine.sync()
        self.engine.sync()
        self.assertTrue(self.indexed('mtime-hidden'))

    def test_a_kept_view_edit_does_not_hide_a_diverged_receipt(self):
        self.damage_view()
        self.damage_receipt()
        self.settle(syncs=0)
        self.engine.sync(full=True)
        for _ in range(3):
            report = self.engine.sync()
            self.assertIn('receipt_divergence', [c.get('kind') for c in report['conflicts']], report)

    def test_a_broken_receipt_found_by_a_full_sync_stays_reported(self):
        path = self.vault / receipt_path('initial')
        for label, damage, recover in (('clean views', False, False), ('kept view edit', True, False),
                                       ('recovered view edit', True, True)):
            with self.subTest(label):
                self.seed_view()
                original = path.read_bytes()
                if damage:
                    self.view.write_bytes(KEPT)
                self.settle()
                path.write_bytes(b'no frontmatter\n')  # in place: the directory mtime does not move
                self.engine.sync(full=True, recover_views=recover)
                for _ in range(3):
                    report = self.engine.sync()
                    self.assertIn('receipts/' + path.name, [w['source'] for w in report['warnings']], report)
                path.write_bytes(original)
                self.assertEqual(self.engine.sync(full=True, recover_views=True)['status'], 'succeeded')


class ReceiptSubmissionTest(ReceiptViewFixture):
    """A receipt that the reader would refuse is stopped at the door; an older one never blocks the rest."""

    def test_receipt_that_cannot_be_read_back_is_refused_before_writing(self):
        for summary, message in (
            ('Summary\n<<<<<<< HEAD\nfirst\n=======\nsecond\n>>>>>>> branch', 'unresolved git conflict markers'),
            ('é' * (8 * 1024 * 1024), 'source too large to index'),
        ):
            with self.subTest(message):
                with self.assertRaisesRegex(ValueError, message):
                    self.receipt('invalid', summary)
                self.assertFalse((self.vault / receipt_path('invalid')).exists())
                self.assertFalse(self.indexed('invalid'))
                self.assertEqual(list(self.engine.journal.glob('*.json')), [])

    def interrupt(self, event_id, summary):
        """Leave a receipt pending, as an earlier version did: written without the present validation."""
        from beyin_v3_projections import render_receipt
        event = {'event_id': event_id, 'summary': summary, 'refs': [TASK], 'harness': 'codex'}
        with patch('beyin_v3_note_metadata.publish_new', side_effect=OSError('interrupted before publish')):
            with self.assertRaisesRegex(OSError, 'interrupted before publish'):
                self.engine._intent(receipt_path(event_id), None, render_receipt(event), 'receipt', event)
        return self.vault / receipt_path(event_id)

    def test_an_oversized_receipt_pending_since_an_earlier_version_does_not_block_later_ones(self):
        source = self.interrupt('legacy-oversized', 'é' * (8 * 1024 * 1024))
        journal, = self.engine.journal.glob('*.json')
        self.assertFalse(source.exists())
        # Refusing it here would leave a conflict in every sync, and with it no other receipt
        # could be submitted on this machine.
        self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertEqual((source.exists(), journal.exists()), (True, False))
        self.assertEqual(self.receipt('after-update')['status'], 'succeeded')

    def test_a_pending_receipt_that_cannot_be_read_back_is_set_aside_and_does_not_block_later_ones(self):
        # 3.1.0 accepted this summary; the reader has refused such text since.
        unreadable = self.interrupt('legacy-markers', 'Example\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> branch')
        journal, = self.engine.journal.glob('*.json')
        before = journal.read_bytes()
        healthy = self.interrupt('legacy-healthy', 'Ordinary pending summary')

        result = self.engine.sync()
        self.assertEqual(result['conflicts'], [])
        warning, = result['warnings']
        self.assertEqual((warning['source'], warning['kind']),
                         (receipt_path('legacy-markers'), 'receipt_journal_unreadable'))
        self.assertIn('unresolved git conflict markers', warning['reason'])
        self.assertEqual((self.engine.journal / warning['journal']).read_bytes(), before)
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.assertEqual((unreadable.exists(), healthy.exists()), (False, True))

        # Said once; the event can be recorded again with a readable summary.
        self.assertEqual(self.engine.sync()['warnings'], [])
        for event_id in ('after-update', 'legacy-markers'):
            self.assertEqual(self.receipt(event_id)['status'], 'succeeded')


class ReceiptViewPrivacyTest(ReceiptViewFixture):
    def assert_only_public_receipts(self, *summaries):
        from beyin_v3_projections import latest_receipts, recent_receipts
        with self.engine.store._connect() as db:
            self.assertEqual([event['summary'] for _, event in latest_receipts(db, self.vault)], list(summaries))
            return recent_receipts(db, vault=self.vault)['items']

    def test_claimed_view_and_its_aliases_never_export_receipt_summary(self):
        from beyin_v3_hook import receipt_context
        self.write(VIEW, subject.render({'id': 'private-view', 'visibility': 'private'}, 'PRIVATE_SOURCE_CANARY'))
        claimed = 'notes/Özel-İ-ı.md'
        self.link(claimed)
        self.write('notes/public.md', subject.render({'id': 'public-control', 'visibility': 'public'}, 'Public.'))
        self.engine.sync()
        self.receipt('claimed-view', 'PRIVATE_VIEW_CANARY', VIEW)
        self.receipt('claimed-exact', 'PRIVATE_EXACT_CANARY', claimed)
        self.incoming('restored-exact', claimed, 'PRIVATE_RESTORED_CANARY')
        # An immutable receipt restored from another device can retain an old spelling;
        # the live writer correctly requires a currently existing path on this volume.
        self.incoming('claimed-folded', unicodedata.normalize('NFD', 'NOTES/ÖZEL-i-I.MD'), 'PRIVATE_FOLDED_CANARY')
        self.incoming('public-control', 'notes/public.md', 'PUBLIC_RECEIPT_CANARY')
        before = {path: path.read_bytes() for path in
                  (self.view, self.vault / claimed, *(self.vault / 'receipts').glob('*.md'))}
        for state in ('state', 'fresh-state'):
            with self.subTest(state=state):
                self.use_state(state)
                self.engine.sync()
                self.assertEqual(set(self.sources()), {TASK, 'notes/public.md'})
                self.assert_only_public_receipts('PUBLIC_RECEIPT_CANARY')
                opening = receipt_context(self.vault, self.state)
                self.assertNotIn('PRIVATE_', opening)
                self.assertIn('PUBLIC_RECEIPT_CANARY', opening)
                for path, content in before.items():
                    self.assertEqual(path.read_bytes(), content)

    def test_retired_view_receipt_stays_hidden_after_clean_path_reuse_and_database_reset(self):
        self.write(VIEW, subject.render({'visibility': 'private'}, 'Private source'))
        self.engine.sync()
        result = self.receipt('private-ref', 'HIDDEN_RETIRED_RECEIPT', VIEW)
        # Adopt regenerated views, then retire them through the historical migration boundary.
        self.engine.sync(recover_views=True)
        retire(self, result['source'])
        self.engine.sync()
        self.write(VIEW, 'Nebula calibration CLEAN_REUSED_NOTE')
        # A state transfer may retain migration metadata but rebuild its SQLite
        # index. The immutable receipt must not regain its private summary.
        for state in ('state', 'rebuilt-state'):
            with self.subTest(state=state):
                self.use_state(state)
                self.engine.sync()
                self.assertIn(VIEW, self.sources())
                self.assertEqual(self.assert_only_public_receipts(), [])
                self.assertNotIn('HIDDEN_RETIRED_RECEIPT', self.cli('recap').stdout)

    def hidden_view_without_header(self, summary):
        """A view of a private receipt that looks like an ordinary note, as its generated header is gone."""
        self.write('notes/private.md', subject.render({'id': 'private-source', 'visibility': 'private'}, 'Private.'))
        self.engine.sync()
        self.receipt('private-alias', summary, 'notes/private.md')
        self.view.write_text(subject.parse(self.view.read_text(encoding='utf-8'))[1], encoding='utf-8')

    def test_recovered_view_hardlink_alias_remains_excluded(self):
        hidden, name = 'HIDDEN_ALIAS_AFTER_RECOVERY', 'notes/view-alias.md'
        self.hidden_view_without_header(hidden)
        # A hard link retains its old inode after the canonical path is replaced during explicit recovery.
        alias, removed_alias = self.link(name), self.link('notes/a-missing-alias.md')
        original = alias.read_bytes()
        self.engine.sync()
        self.assertEqual(self.engine.sync(recover_views=True)['status'], 'succeeded')
        self.assertNotEqual(self.view.stat().st_ino, alias.stat().st_ino)
        self.engine.sync()
        self.assertEqual(alias.read_bytes(), original)
        self.assertNotIn(name, self.sources())
        self.assertNotIn(hidden, self.context(hidden))
        removed_alias.unlink()
        self.use_state('alias-rebuilt-state')
        self.engine.sync()
        self.assertNotIn(name, self.sources())
        self.assertNotIn(hidden, self.context(hidden))

        removed_alias.write_bytes(original)
        old_read_bytes = Path.read_bytes

        def unreadable_first(path):
            if path == removed_alias:
                raise OSError('injected unreadable first alias')
            return old_read_bytes(path)
        self.use_state('alias-unreadable-state')
        with patch.object(Path, 'read_bytes', unreadable_first):
            self.engine.sync()
        self.assertNotIn(name, self.sources())
        removed_alias.unlink()
        alias.unlink()
        alias.write_text('Nebula calibration CLEAN_REUSED_ALIAS', encoding='utf-8')
        self.engine.sync()
        self.assertIn(name, self.sources())
        self.assertIn('CLEAN_REUSED_ALIAS', self.context('CLEAN_REUSED_ALIAS'))

    def test_recycled_alias_inode_does_not_hide_new_source(self):
        self.damage_view()
        alias = self.link('notes/recycled-alias.md')
        old_identity = self.engine._source_identity(alias)
        self.engine.sync()
        self.assertEqual(self.engine.sync(recover_views=True)['status'], 'succeeded')
        alias.unlink()
        alias.write_text('Nebula calibration CLEAN_RECYCLED_INODE', encoding='utf-8')
        identity = subject.SyncEngine._source_identity

        def recycled(path):
            return old_identity if path.resolve() == alias.resolve() else identity(path)
        # Model the inode reuse observed on CI without depending on the local allocator.
        with patch.object(subject.SyncEngine, '_source_identity', staticmethod(recycled)):
            self.engine.sync()
        self.assertIn('notes/recycled-alias.md', self.sources())
        self.assertIn('CLEAN_RECYCLED_INODE', self.context('CLEAN_RECYCLED_INODE'))

    def test_legacy_alias_identity_without_digest_does_not_hide_source(self):
        source = self.write('notes/legacy-alias.md', 'Nebula calibration CLEAN_LEGACY_ALIAS')
        self.rows('INSERT INTO receipt_view_aliases(source,identity) VALUES (?,?)',
                  'notes/legacy-alias.md', subject._json(self.engine._source_identity(source)))
        self.engine.sync()
        self.assertIn('notes/legacy-alias.md', self.sources())

    @unittest.skipUnless(Path('/proc/self/fd').is_dir(), 'Requires Linux fd path inspection')
    def test_alias_provenance_fsync_failure_keeps_original_view(self):
        self.hidden_view_without_header('HIDDEN_ALIAS_FSYNC')
        alias = self.link('notes/view-alias.md')
        self.engine.sync()
        original, tracked = self.view.read_bytes(), self.tracked()
        fsync = os.fsync

        def fail_sidecar(fd):
            if os.readlink('/proc/self/fd/%d' % fd).endswith('.provenance.json'):
                raise OSError('injected provenance durability failure')
            return fsync(fd)
        with patch('os.fsync', fail_sidecar):
            result = self.engine.sync(recover_views=True)
        self.assertEqual(result['status'], 'degraded')
        self.assertIn('receipt view recovery failed; preserved', [w['reason'] for w in result['warnings']])
        self.assertEqual(self.view.read_bytes(), original)
        self.assertEqual(alias.read_bytes(), original)
        self.assertEqual(self.tracked(), tracked)


def retire(test, source):
    """Keep a receipt out of the views, as the V2 history does; a V3 receipt is never on that list."""
    retired = patch('beyin_v3_projections.historical_receipts', return_value={source})
    retired.start()
    test.addCleanup(retired.stop)
    return retired


class ReceiptViewRecoveryTest(ReceiptViewFixture):
    """recover-views archives an edited view before a new one takes its place."""

    def annotate(self, text):
        """The view with a line of the user's at its end."""
        self.seed_view()
        self.view.write_bytes(self.view.read_bytes() + b'\n' + text)
        return self.view.read_bytes()

    def archives(self):
        return [path.read_bytes() for path in (self.view.parent / '.archive').iterdir()]

    def test_repeated_recovery_keeps_every_archive_and_regenerates_the_view(self):
        self.receipt('second', 'Second seed outcome')
        archived = []
        with patch('beyin_v3_projections.datetime', wraps=datetime) as clock:  # both in the same second
            clock.now.return_value = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)
            for text in (b'First user annotation', b'Second user annotation'):
                raw = self.annotate(text)
                result = self.engine.sync(recover_views=True)
                self.assertEqual((result['status'], result['conflicts']), ('succeeded', []))
                entry, = result['recovered_views']
                self.assertEqual(entry['source'], VIEW)
                archived.append((self.vault / entry['archive'], raw))
        self.assertNotEqual(archived[0][0], archived[1][0])
        for path, raw in archived:
            self.assertEqual(path.read_bytes(), raw)
        clean = self.view.read_text(encoding='utf-8')
        self.assertNotIn('user annotation', clean)
        self.assertIn('Initial synthetic outcome.', clean)
        self.assertIn('Second seed outcome', clean)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_cli_recover_views_command(self):
        for run, command in ((run_python, ('recover-views',)), (run_here, ('sync', '--recover-views'))):
            with self.subTest(command=command):
                raw = self.annotate(b'Manual CLI modification.')
                result = self.cli(*command, run=run)
                self.assertEqual(result.returncode, 0, result.stderr)
                data = json.loads(result.stdout)
                self.assertEqual((data['status'], data['conflicts']), ('succeeded', []))
                self.assertEqual(len(data['recovered_views']), 1)
                self.assertIn(raw, self.archives())

    def assert_not_recovered(self, result):
        self.assertEqual(result['status'], 'degraded')
        self.assertTrue(view_warnings(result))

    def test_recovery_rejects_archive_symlink_without_touching_user_data(self):
        before = self.annotate(b'User annotation')
        outside = self.root / 'outside-archive'
        outside.mkdir()
        try:
            (self.view.parent / '.archive').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        result = self.engine.sync(recover_views=True)
        self.assert_not_recovered(result)
        self.assertEqual(self.view.read_bytes(), before)
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(result['recovered_views'], [])

    def test_recovery_preserves_user_edit_during_archive(self):
        raw = self.annotate(b'First user annotation')
        fsync = os.fsync

        def editing(fd):
            fsync(fd)
            self.view.write_bytes(raw + b'\nConcurrent user annotation')
        with patch('beyin_v3_projections.os.fsync', editing):
            self.assert_not_recovered(self.engine.sync(recover_views=True))
        self.assertTrue(self.view.read_bytes().endswith(b'Concurrent user annotation'))
        self.assertEqual(self.archives()[0], raw)

    def test_stale_recovery_unlink_failure_keeps_tracking_and_conflict(self):
        raw = self.annotate(b'User annotation')
        (self.vault / receipt_path('initial')).unlink()
        self.rows('DELETE FROM receipts')
        unlink = os.unlink

        def deny(path, *args, **kwargs):
            if Path(path) == self.view:
                raise PermissionError('User view cannot be removed')
            return unlink(path, *args, **kwargs)
        with patch('os.unlink', deny):
            self.assert_not_recovered(self.engine.sync(recover_views=True))
        self.assertEqual(self.view.read_bytes(), raw)
        self.assertTrue(self.tracked())

    def drop_archives(self):
        for archive in self.vault.glob('*/v3/.archive'):
            shutil.rmtree(archive)

    def assert_barriers_precede_the_change(self, view):
        for retired in (False, True):
            with self.subTest(retired=retired):
                self.drop_archives()
                original = self.damage_view()
                if retired:
                    retire(self, receipt_path('initial'))
                events = []
                fsync, replace, unlink = os.fsync, os.replace, os.unlink

                def flush(fd):
                    info = os.fstat(fd)
                    events.append(('directory' if stat.S_ISDIR(info.st_mode) else 'file', info.st_ino))
                    return fsync(fd)

                def before_destroy(path):
                    if Path(path).resolve() != view.resolve():
                        return
                    events.append(('destroy', None))
                    folder = view.parent / '.archive'
                    archive = next(p for p in folder.iterdir() if p.read_bytes() == original)
                    order = [events.index(('file', archive.stat().st_ino)),
                             events.index(('directory', folder.stat().st_ino)),
                             events.index(('directory', view.parent.stat().st_ino))]
                    self.assertEqual(order, sorted(order))

                def replacing(source, target):
                    before_destroy(target)
                    return replace(source, target)

                def removing(path, *args, **kwargs):
                    before_destroy(path)
                    return unlink(path, *args, **kwargs)
                with patch('os.fsync', flush), patch('os.replace', replacing), patch('os.unlink', removing):
                    result = self.engine.sync(recover_views=True)
                self.assertEqual(result['status'], 'succeeded', result)
                self.assertIn(('destroy', None), events)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_archive_directory_barriers_precede_replacement_and_retirement(self):
        self.assert_barriers_precede_the_change(self.view)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_archive_barriers_with_alternate_vault_spelling(self):
        alias = self.root / 'vault-spelling'
        try:
            alias.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:
            self.skipTest('Directory symlinks unavailable: ' + str(exc))
        self.assert_barriers_precede_the_change(alias / VIEW)

    @unittest.skipUnless(os.name == 'posix', 'Directory fsync barriers require POSIX')
    def test_failed_archive_directory_barrier_preserves_original_and_tracking(self):
        fsync = os.fsync
        for folder in ('.archive', '.'):
            for retired in (False, True):
                with self.subTest(folder=folder, retired=retired):
                    self.drop_archives()
                    original = self.damage_view()
                    history = retire(self, receipt_path('initial')) if retired else None
                    tracked = self.tracked()

                    def fail(fd):
                        target = self.view.parent / folder
                        if stat.S_ISDIR(os.fstat(fd).st_mode) and os.fstat(fd).st_ino == target.stat().st_ino:
                            raise OSError('injected directory durability failure')
                        return fsync(fd)
                    with patch('os.fsync', fail):
                        result = self.engine.sync(recover_views=True)
                    self.assertEqual(self.view.read_bytes(), original)
                    self.assertIn('receipt view recovery failed; preserved', [w['reason'] for w in result['warnings']])
                    self.assertEqual(self.tracked(), tracked)
                    if history:
                        history.stop()


if __name__ == '__main__':
    unittest.main()
