#!/usr/bin/env python3
"""Source-authoritative synchronization contract, synthetic local fixtures only."""
import contextlib
import hashlib
import importlib.util
import json
from datetime import datetime
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unicodedata
from v3_in_process import run_here
from v3_package_helpers import inherited_env
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'template/.claude/scripts/beyin_v3_sync.py'


def load_module():
    spec = importlib.util.spec_from_file_location('beyin_v3_sync_test_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with patch.object(sys, 'path', [str(MODULE.parent), *sys.path]), patch.object(sys, 'dont_write_bytecode', True):
        spec.loader.exec_module(module)
    return module


class SyncCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_module()

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='beyin-sync-test-'))).resolve()
        self.vault = self.root / 'Synthetic Beyin Çalışma'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.engine = self.module.SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, name='notes/task.md', body='Nebula calibration awaits owner Synthetic Reviewer.\n', **changes):
        metadata = {'id': 'nebula-task', 'kind': 'task', 'project': 'nebula', 'revision': 1,
                    'status': 'active', 'visibility': 'internal', 'facts': {'owner': 'Synthetic Reviewer'}}
        return self.note(name, body, **{**metadata, **changes})

    def records(self, query='Nebula calibration', **kwargs):
        return self.engine.store.retrieve(query, project='nebula', **kwargs)['records']

    def note(self, name, body, **frontmatter):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        head = '---\n' + json.dumps(frontmatter, ensure_ascii=False) + '\n---\n' if frontmatter else ''
        path.write_text(head + body, encoding='utf-8')
        return path

    def payload(self, id):
        with self.engine.store._connect() as db:
            return json.loads(db.execute('SELECT payload FROM records WHERE id=?', (id,)).fetchone()[0])

    def snapshot(self):
        return {path.relative_to(self.vault).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.vault.rglob('*') if path.is_file() and '.beyin' not in path.parts}


class SourceSyncTest(SyncCase):
    def test_rejected_or_diverged_write_never_replays_after_manual_restore(self):
        path = self.write()
        source = 'notes/task.md'
        original = path.read_bytes()
        self.engine.sync()
        old_hash = self.module._hash(original)
        self.write(body='A different manual edit.')
        with self.assertRaises(self.module.RevisionConflict):
            self.engine._intent(source, old_hash, 'rejected text', 'task')
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        intent = {'source': source, 'old_hash': old_hash, 'content': 'abandoned text', 'kind': 'task'}
        entry = self.engine.journal / (self.module._hash(source) + '.json')
        entry.write_text(json.dumps(intent))
        self.assertTrue(self.engine.sync()['conflicts'])
        self.assertEqual(len(list(self.engine.journal.glob('*.diverged'))), 1)
        path.write_bytes(original)
        self.assertFalse(self.engine.sync()['conflicts'])
        self.assertEqual(path.read_bytes(), original)

    def test_nested_checkout_is_withheld_and_old_index_entry_retires_without_touching_source(self):
        (self.vault / '.git').mkdir()
        self.write('notes/own.md', id='own')
        relative = 'code/existing/docs/decision.md'
        source = self.write(relative, id='other')
        original = source.read_bytes()
        self.engine.sync()
        self.assertEqual({r['id'] for r in self.records()}, {'own', 'other'})
        (self.vault / 'code/existing/.git').mkdir()
        self.assertEqual([r['id'] for r in self.records()], ['own'])
        from beyin_v3_projections import _hidden_ref_sources
        with self.engine.store._connect() as db:
            self.assertIn(relative, _hidden_ref_sources(db, [relative], self.vault))
        result = self.engine.sync()
        self.assertGreaterEqual(result['deleted'], 1)
        self.assertEqual([r['id'] for r in self.engine.store._records()], ['own'])
        self.assertEqual(source.read_bytes(), original)
        self.note('sibling-worktree/.git', 'gitdir: ../code/existing/.git/worktrees/sibling\n')
        self.note('sibling-worktree/docs/decision.md', 'Nebula calibration.', id='other')
        self.engine.sync()
        self.assertEqual([r['id'] for r in self.engine.store._records()], ['own'])

    def test_sensitive_folder_sources_are_not_read_or_indexed(self):
        safe = self.write('notes/normal.md', id='safe')
        sensitive = ('🔐 Kasa', '410-Şifreler', 'MÜŞTERİLER', 'Private',
                     'notes/Secret', 'Kimlik Belgeleri')
        for index, folder in enumerate(sensitive):
            self.write(folder + '/hidden.md', id='secret-' + str(index), body='Nebula calibration PRIVATE_ONLY.\\n')
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual([record['source'] for record in self.engine.store._records()],
                         [safe.relative_to(self.vault).as_posix()])
        self.assertEqual([record['id'] for record in self.records()], ['safe'])
        for folder in sensitive:
            self.assertTrue((self.vault / folder / 'hidden.md').exists())  # Nothing is deleted.

    def test_sensitive_folder_move_removes_old_index_entry(self):
        path = self.write('notes/task.md')
        self.engine.sync()
        target = self.vault / '🔐 Kasa/task.md'
        target.parent.mkdir()
        path.rename(target)
        result = self.engine.sync()
        self.assertGreaterEqual(result['deleted'], 1)
        self.assertEqual(self.records(), [])
        self.assertTrue(target.is_file())

    def test_previously_indexed_sensitive_source_is_withheld_before_sync(self):
        self.write('notes/normal.md', id='safe')
        self.engine.sync()
        record = dict(self.engine.store._records()[0])
        private = self.write('🔐 Kasa/hidden.md', id='hidden')
        record['source'] = private.relative_to(self.vault).as_posix()
        record['source_sha256'] = hashlib.sha256(private.read_bytes()).hexdigest()
        # Simulate a row indexed by an older release: the file still exists and the hash matches.
        eligible, _ = self.engine.store._eligible(records=[record])
        self.assertEqual(eligible, [])
        from beyin_v3_projections import _hidden_ref_sources
        with self.engine.store._connect() as db:
            self.assertIn(record['source'], _hidden_ref_sources(db, [record['source']]))

    def test_history_keeps_deleted_record_audit_trail_behind_last_snapshot(self):
        path = self.write()
        self.assertEqual(self.engine.sync()['indexed'], 1)
        self.assertEqual(self.records()[0]['facts']['owner'], 'Synthetic Reviewer')
        self.write(body='Nebula calibration approved by New Reviewer.\n', revision=2, facts={'owner': 'New Reviewer'})
        self.engine.sync()
        record, = self.records()
        self.assertEqual((record['revision'], record['facts']['owner']), (2, 'New Reviewer'))
        self.assertNotIn('Synthetic Reviewer', record['text'])
        path.unlink()
        self.assertEqual(self.engine.sync()['deleted'], 1)
        self.assertEqual(self.records(), [])
        history = self.engine.store.history('nebula-task')
        self.assertEqual([e['event_type'] for e in history], ['ingest', 'update', 'delete'])
        self.assertEqual(history[-1]['record'], history[-2]['record'])
        self.write()
        self.engine.sync()
        self.assertEqual([e['event_type'] for e in self.engine.store.history('nebula-task')],
                         ['ingest', 'update', 'delete', 'ingest'])
        private = self.write('notes/private.md', id='hidden', visibility='private', body='Nebula calibration CANARY')
        untrusted = self.write('notes/untrusted.md', id='untrusted', kind='untrusted')
        self.write('notes/public.md', id='visible', visibility='public')
        self.engine.sync()
        response = self.engine.store.retrieve('Nebula calibration', project='nebula', audience='public')
        self.assertEqual([r['id'] for r in response['records']], ['visible'])
        self.assertNotIn('CANARY', json.dumps(response))
        private.unlink()
        untrusted.unlink()
        self.engine.sync()
        self.assertEqual(self.engine.store.history('hidden'), [])
        self.assertEqual(self.engine.store.history('hidden', audience='public'), [])
        self.assertEqual([e['event_type'] for e in self.engine.store.history('hidden', audience='private')],
                         ['ingest', 'delete'])
        self.assertEqual(self.engine.store.history('untrusted', audience='private'), [])

    def test_no_query_snapshot_preserves_visibility_status_and_budget(self):
        self.write('notes/active.md', id='active', status='active', visibility='public')
        self.write('notes/waiting.md', id='waiting', status='waiting')
        self.write('notes/done.md', id='done', status='done')
        self.write('notes/private.md', id='private', visibility='private')
        self.write('notes/untrusted.md', id='untrusted', kind='untrusted')
        self.engine.sync()
        response = self.engine.store.snapshot_context(audience='internal', budget_chars=8000, limit=5)
        self.assertEqual({r['id'] for r in response['records']}, {'active', 'waiting'})
        self.assertLessEqual(response['used_chars'], 8000)
        public = self.engine.store.snapshot_context(audience='public', budget_chars=8000, limit=5)
        self.assertEqual([r['id'] for r in public['records']], ['active'])

    def test_snapshot_includes_plain_notes_and_statusless_facts(self):
        plain = self.vault / 'observatory.md'
        plain.write_text('# Synthetic observatory note\nNebula observatory uses violet calibration.\nNext action: inspect sample.\n', encoding='utf-8')
        fact = self.vault / 'fact.md'
        fact.write_text('---\n' + json.dumps({'id': 'statusless-fact', 'kind': 'fact', 'project': 'nebula', 'visibility': 'internal'}) +
                        '\n---\nNebula spectroscope owner is Synthetic Reviewer.\n', encoding='utf-8')
        self.write('notes/done.md', id='done-task', status='done')
        self.engine.sync()
        snapshot = self.engine.store.snapshot_context(audience='internal', budget_chars=8000, limit=5)
        self.assertEqual({r['source'] for r in snapshot['records']}, {'observatory.md', 'fact.md'})
        self.assertNotIn('done-task', [r['id'] for r in snapshot['records']])
        self.assertIn('Next action: inspect sample.', json.dumps(snapshot))
        self.assertIn('Synthetic Reviewer', json.dumps(snapshot))

    def test_state_regression_warning_is_emitted_when_state_timestamp_is_in_future(self):
        self.engine.sync()
        with self.engine.store._connect() as db:
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_sync_time', ?)", (str(int(time.time()) + 10000),))
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertTrue(any('state regression detected' in w['reason'] for w in report['warnings']))


class ConflictAndCopyTest(SyncCase):
    """#205: what git and file sync services leave behind when two devices change one note."""

    def test_unresolved_git_conflict_markers_are_reported_and_not_indexed(self):
        ours, theirs = 'Nebula calibration awaits owner Synthetic Reviewer.\n', 'Nebula calibration moved.\n'
        fenced = f'{ours}```bash\n<<<<<<< HEAD\necho a\n=======\necho b\n>>>>>>> 3f9a1c2\n```\n'
        diff3 = f'<<<<<<< HEAD\n{ours}||||||| merged common ancestors\nbase\n=======\n{theirs}>>>>>>> 3f9a1c2\n'
        plain = f'<<<<<<< HEAD\n{ours}=======\n{theirs}>>>>>>> 3f9a1c2 (other machine)\n'
        for name, body in (
                ('labeled', plain), ('CRLF, as core.autocrlf checks it out', plain.replace('\n', '\r\n')),
                ('inside a code fence', fenced), ('no labels', f'<<<<<<<\n{ours}=======\n{theirs}>>>>>>>\n'),
                ('diff3', diff3)):
            with self.subTest(name):
                path = self.write(body='')
                path.write_bytes(path.read_bytes() + body.encode())
                report = self.engine.sync()
                self.assertEqual(report['status'], 'degraded')
                self.assertEqual([w['source'] for w in report['warnings']], ['notes/task.md'])
                self.assertIn('conflict markers', report['warnings'][0]['reason'])
                self.assertEqual(self.records(), [])
        self.write(body='Nebula calibration resolved.\n\nSetext heading\n=======\n\nMore text.\n')
        self.assertEqual(self.engine.sync()['warnings'], [], 'a setext heading is not a conflict marker')
        self.assertEqual([r['id'] for r in self.records()], ['nebula-task'])

    def test_bom_prefixed_git_conflict_markers_are_reported_and_hidden(self):
        raw = ('\ufeff<<<<<<< HEAD\n---\nvisibility: private\n---\nSYNTHETIC_BOM_SECRET\n'
               '=======\n---\nvisibility: internal\n---\nOther side.\n>>>>>>> branch\n')
        self.assertTrue(self.module._has_conflict_markers(raw))
        self.assertTrue(self.module.header_hides(raw))
        path = self.vault / 'notes/task.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw.encode('utf-8'))
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual([w['source'] for w in report['warnings']], ['notes/task.md'])
        self.assertIn('conflict markers', report['warnings'][0]['reason'])
        self.assertEqual(self.records(), [])

    def test_receipt_with_conflict_markers_is_not_indexed(self):
        self.write()
        source = 'receipts/' + hashlib.sha256(b'shared').hexdigest() + '.md'
        text = self.module.render_receipt(dict(event_id='shared', harness='codex', refs=['notes/task.md'],
                                               summary='Özet\n' * 80))
        self.note(source, text + '<<<<<<< A\nx\n=======\ny\n>>>>>>> B\n')
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertIn(source, [w['source'] for w in report['warnings']])
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        self.assertFalse(outcomes.exists() and '<<<<<<<' in outcomes.read_text(encoding='utf-8'))

    def test_a_copy_a_sync_service_stamped_is_reported_and_left_out_of_the_index(self):
        self.write()
        copies = ['notes/task' + stamp for stamp in (
            ' (Synthetic Laptop\'s conflicted copy 2026-10-06).md', ' (Case Conflict).md',
            '.sync-conflict-20261006-120000-ABCDEF7.md', '.sync-conflict-20261006-ABCDEF7.md',
            '_conflict-20261006-120000.md', ' (Synthetic MacBook Pro (2)\'s conflicted copy 2026-10-06).md',
            ' (Synthetic Laptop\'s conflicted copy 2026-10-06 (1)).md',
            ' (Synthetic MacBook Pro (2)’s conflicted copy 2024-02-29 (1)).md',
            ' (çakışan kopya 2026-10-06).md', ' (cakisan kopya 2026-10-06).md', ' (tekrarlanan kopya).md')]
        for name in copies:
            self.write(name=name, body='Nebula calibration moved to owner Synthetic Auditor.\n')
        before = self.snapshot()
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(sorted(w['source'] for w in report['warnings']), sorted(copies))
        self.assertTrue(all('file sync conflict copy' in w['reason'] for w in report['warnings']))
        self.assertEqual([r['id'] for r in self.records()], ['nebula-task'], 'only the original is in the index')
        self.assertNotIn('sync_copy_candidates', report)
        self.assertEqual(before, self.snapshot(), 'nothing is moved, renamed or rewritten')
        for name in copies:
            (self.vault / name).unlink()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_conflict_copy_words_in_nested_note_titles_do_not_hide_notes(self):
        names = ('notes/plan (handling conflicted copy reports (draft)).md',
                 'notes/plan (conflicted copy 2026-10-06 (draft)).md',
                 'notes/plan (handling conflicted copy 2026-10-06 (2)).md',
                 'notes/plan (Windows (NTFS) case conflict 2026-10-06).md',
                 'notes/plan (Mac (2)\'s conflicted copy 2026-02-29).md', 'notes/plan (draft (2)).md',
                 'notes/notes about (conflicted copy) handling.md')
        for index, name in enumerate(names):
            self.write(name=name, id=f'guide-{index}')
        report = self.engine.sync()
        self.assertEqual((report['status'], report['warnings']), ('succeeded', []))
        self.assertEqual({record['source'] for record in self.engine.store._records()}, set(names))

    def test_a_turkish_stamp_is_known_in_both_unicode_forms(self):
        for name, stamped in (('not (çakışan kopya).md', True), ('kasa-Şule (çakışma kopyası).md', True),
                              ('rapor (kasa-Şule - çakışan kopya 2026-10-06).md', True),
                              ('dükkan (Ece’nin çakışan kopyası).md', True),
                              ('kasa-Şule toplantı notu.md', False)):
            for form in (name, unicodedata.normalize('NFD', name)):
                with self.subTest(name=form):
                    self.assertEqual(bool(self.module.stamped_copy(form)), stamped)

    def test_numbered_and_computer_named_copies_are_listed_and_stay_indexed(self):
        for name in ('Sezon', 'Sezon 2', 'Plan', 'plan (1)', 'Phase 2', 'Liste 100', 'Liste',
                     'Threads', 'Threads-DESKTOP-4F7K2QX', 'Threads-LAPTOP-9QW3ER7T-2', 'Threads-eski',
                     'Threads-Laptop-Ayarlar', 'Threads-desktop-kurulum', 'kurulum-DESKTOP-4F7K2QX'):
            body = 'different' if name in ('Sezon 2', 'Threads-DESKTOP-4F7K2QX') else 'same'
            self.note(f'notes/{name}.md', 'Nebula ' + body)
        before = self.snapshot()
        report = self.engine.sync()
        self.assertEqual(report['status'], 'succeeded')
        expected = [('Sezon 2', 'Sezon', False), ('plan (1)', 'Plan', True),
                    ('Threads-DESKTOP-4F7K2QX', 'Threads', False), ('Threads-LAPTOP-9QW3ER7T-2', 'Threads', True)]
        self.assertCountEqual(report['sync_copy_candidates'], [
            dict(source=f'notes/{name}.md', original=f'notes/{original}.md', same_content=same)
            for name, original, same in expected])
        self.assertEqual(report['sync_copy_candidate_count'], len(expected))
        self.assertCountEqual([w['source'] for w in report['warnings']], [f'notes/{n}.md' for n, _, _ in expected])
        self.assertLessEqual(set(before), {r['source'] for r in self.engine.store._records()})
        self.assertEqual(before, self.snapshot())

    def test_writing_a_note_with_a_numbered_name_beside_its_name_succeeds(self):
        self.note('notes/Sezon.md', 'Nebula sezon bir ozeti.\n')
        self.engine.sync()
        created = self.engine.note_create('notes/Sezon 2.md', 'Nebula sezon iki ozeti.')
        self.assertEqual(created['status'], 'succeeded')
        self.assertEqual(created['source_sync']['status'], 'succeeded')
        self.assertIn('possible file sync copy', created['source_sync']['warnings'][0]['reason'])
        # Held open by a sync client, the copy may be a private one: an agent is not told its name.
        with patch.object(self.module, '_note_says_private', side_effect=PermissionError(13, 'busy')):
            report = self.engine.note_create('notes/Plan.md', 'Nebula plan.')['source_sync']
        self.assertEqual([(w.get('source'), w.get('kind')) for w in report['warnings']], [(None, 'privacy_refused')])
        snapshot = self.engine.note_read('notes/Sezon 2.md')
        edited = self.engine.note_edit({'source': 'notes/Sezon 2.md', 'expected_sha256': snapshot['sha256'],
                                        'edits': [{'old': 'iki', 'new': 'IKI'}]})
        self.assertEqual(edited['status'], 'written')
        keyed = [self.engine.note_create('notes/Sezon 3.md', 'Nebula sezon uc.', idempotency_key='sezon-3')
                 for _ in range(2)]
        self.assertEqual([r['status'] for r in keyed], ['succeeded', 'succeeded'])
        self.assertTrue(keyed[1].get('idempotent'))
        self.note('tasks/Plan.md', 'Nebula plan.\n')
        task = self.engine.task_create('tasks/Plan 2.md', 'Nebula plan iki.',
                                       {'id': 'plan-2', 'owner': 'Synthetic Reviewer', 'status': 'active'})
        self.assertEqual(task['source'], 'tasks/Plan 2.md')

    def test_a_numbered_copy_that_kept_the_note_id_is_quarantined_and_listed(self):
        self.write(name='notes/task.md')
        self.write(name='notes/task 2.md')
        report = self.engine.sync()
        self.assertEqual((report['status'], report['conflicts']), ('degraded', []))
        both = ['notes/task 2.md', 'notes/task.md']
        self.assertEqual([(w['source'], w['id'], w['sources']) for w in report['warnings'] if w.get('kind') == 'duplicate_id'],
                         [(source, 'nebula-task', both) for source in both])
        self.assertEqual(report['sync_copy_candidates'],
                         [{'source': 'notes/task 2.md', 'original': 'notes/task.md', 'same_content': True}])

    @unittest.skipIf(os.name == 'nt', 'symlink privilege is not guaranteed')
    def test_numbered_copy_comparison_never_reads_outside_vault(self):
        original = self.note('Paylaşım/Özet.md', 'Nebula calibration private canary bytes.\n', project='nebula')
        outside = self.vault.parent / 'outside.md'
        outside.write_bytes(original.read_bytes())
        (original.parent / 'Özet 2.md').symlink_to(outside)
        read_bytes = Path.read_bytes
        def guarded(path):
            if path.is_symlink() or path == outside:
                self.fail('copy reporter followed an outside-vault symlink')
            return read_bytes(path)
        with patch.object(Path, 'read_bytes', guarded):
            report = self.engine.sync()
        self.assertIsNone(report['sync_copy_candidates'][0]['same_content'])
        self.assertEqual([row['source'] for row in self.records()], ['Paylaşım/Özet.md'])

    def test_a_sync_service_copy_of_a_receipt_is_reported_never_indexed(self):
        self.write()
        receipt = self.engine.receipt('shared-topic', 'Calibration done here.', ['notes/task.md'], 'codex')
        source = self.vault / receipt['source']
        stem = source.name[:-3]
        raw = source.read_bytes()
        names = [stem + ' 2.md', stem + ' (conflicted copy 2026-10-06).md', stem + '.sync-conflict-20261006-120000-ABCDEF7.md']
        for name in names:
            (source.parent / name).write_bytes(raw.replace(b'Calibration done here.', b'Calibration done there.'))
        (source.parent / 'README.md').write_text('Not a receipt; ignored as before.\n', encoding='utf-8')
        before = self.snapshot()
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(sorted(w['source'] for w in report['warnings']), sorted('receipts/' + n for n in names))
        self.assertTrue(all('file sync copy of a receipt' in w['reason'] for w in report['warnings']))
        with self.engine.store._connect() as db:
            self.assertEqual([json.loads(row[0])['summary'] for row in db.execute('SELECT payload FROM receipts')],
                             ['Calibration done here.'])
        self.assertEqual(before, self.snapshot())
        for name in names:
            (source.parent / name).unlink()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_human_sync_output_names_both_kinds(self):
        with patch.object(sys, 'path', [*sys.path, str(ROOT / 'scripts')]):
            import beyin_entry as entry
        self.write()
        self.write(name='notes/task.sync-conflict-20261006-120000-ABCDEF7.md', id='other')
        self.note('notes/Sezon.md', 'Bir.\n')
        self.note('notes/Sezon 2.md', 'Iki.\n')
        report, name = self.engine.sync(), 'notes/task.sync-conflict-20261006-120000-ABCDEF7.md'
        text = entry.human_result(report, 'sync')
        # Each side may hold words written on one device only: said once, and never with the advice to delete one.
        line, = [line for line in text.splitlines() if name in line]
        reason, = [w['reason'] for w in report['warnings'] if w['source'] == name]
        from beyin_v3_recap import _UNREADABLE_TR
        for advice in (line, _UNREADABLE_TR['sync_copy']):
            self.assertIn('asıl notta birleştirin', advice)
            self.assertNotIn('sil', advice)
        self.assertNotIn('delete', reason)
        numbered, = [line for line in text.splitlines() if line.startswith('Olası senkron kopyası: notes/Sezon 2.md / notes/Sezon.md')]
        self.assertIn('(içerik farklı)', numbered)
        self.assertIn('iki sürümü asıl notta birleştir', numbered)
        same = entry._human_texts().sync_copy_lines({'sync_copy_candidates': [{'source': 'a 2.md', 'original': 'a.md', 'same_content': True}]})
        self.assertIn('kopyaysa birini sil.', same[0])


class TaskWriteTest(SyncCase):
    def test_manual_edit_without_revision_bump_invalidates_old_expected_revision(self):
        self.write()
        self.engine.sync()
        self.assertEqual(self.records()[0]['revision'], 1)
        self.write(body='Nebula calibration manually changed by source author.\n', status='waiting')
        self.engine.sync()
        effective = self.records()[0]['revision']
        self.assertEqual(effective, 2)
        self.engine.sync()
        self.assertEqual(self.records()[0]['revision'], effective)
        with self.assertRaises(ValueError):
            self.engine.update_task('nebula-task', 1, {'status': 'done'})
        updated = self.engine.update_task('nebula-task', effective, {'status': 'done'})
        self.assertEqual(updated['revision'], 3)
        self.engine.sync()
        self.assertEqual(self.records()[0]['revision'], 3)

    @contextlib.contextmanager
    def interrupted(self, path):
        real_replace = os.replace

        def fail_source(src, dst, *args, **kwargs):
            if Path(dst).resolve() == path.resolve():
                raise OSError('interrupted')
            return real_replace(src, dst, *args, **kwargs)
        with patch.object(os, 'replace', fail_source), self.assertRaisesRegex(OSError, 'interrupted'):
            yield

    def test_task_update_preserves_body_and_rejects_stale_revision(self):
        body = 'Nebula calibration.\n\n- Keep this exact task prose.\n  Unicode: ölçüm 🔭\n'
        path = self.write(body=body)
        self.engine.sync()
        updated = self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual((updated['revision'], updated['status']), (2, 'waiting'))
        self.assertEqual(path.read_text(encoding='utf-8').split('\n---\n', 1)[1], body)
        saved = path.read_bytes()
        with self.assertRaises(ValueError):
            self.engine.update_task('nebula-task', 1, {'status': 'done'})
        self.assertEqual(path.read_bytes(), saved)
        self.engine.sync()
        self.assertEqual(self.records()[0]['status'], 'waiting')

    def test_update_task_refuses_visibility_change_when_privacy_alias_keeps_it_private(self):
        for name, header in (('alias', 'private: true'), ('tag', 'tags: [gizli]'), ('plain', 'visibility: private')):
            (self.vault / f'{name}.md').write_text(f'---\nid: {name}\nkind: task\nstatus: active\n{header}\n---\nbody\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for name in ('alias', 'tag'):
            before = (self.vault / f'{name}.md').read_bytes()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'another privacy field or tag'):
                self.engine.update_task(name, 1, {'visibility': 'internal'})
            self.assertEqual((self.vault / f'{name}.md').read_bytes(), before)
        self.assertEqual(self.engine.update_task('plain', 1, {'visibility': 'internal'})['visibility'], 'internal')

    def test_restored_task_rejects_pre_quarantine_revision_after_event_retention(self):
        self.write()
        self.engine.sync()
        self.write(body='Nebula calibration manual edit.')
        self.engine.sync()
        before = self.records()[0]['revision']
        duplicate = self.write('notes/duplicate.md')
        self.assertEqual({w.get('kind') for w in self.engine.sync()['warnings']}, {'duplicate_id'})
        with self.engine.store._connect() as db:
            db.execute('DELETE FROM events')
        duplicate.unlink()
        self.engine.sync()
        self.assertGreater(self.records()[0]['revision'], before)
        with self.assertRaises(self.module.RevisionConflict):
            self.engine.update_task('nebula-task', before, {'status': 'done'})

    def test_task_update_accepts_a_hand_written_note_without_revision_or_id(self):
        body = 'Nebula calibration by hand.\n'
        for name, front in (('no-revision', 'id: hand-task\nkind: task\nstatus: active\n'),
                            ('no-id', 'kind: task\nstatus: active\n'),
                            ('revision', 'id: own-task\nkind: task\nstatus: active\nrevision: 1\n')):
            with self.subTest(name=name):
                path = self.vault / 'tasks' / (name + '.md')
                path.parent.mkdir(exist_ok=True)
                path.write_text('---\n' + front + '---\n' + body, encoding='utf-8', newline='\n')
                self.engine.sync()
                record, = [item for item in self.engine.store._records() if item['source'] == f'tasks/{name}.md']
                self.assertEqual(record['revision'], 1)
                updated = self.engine.update_task(record['id'], 1, {'status': 'waiting'})
                self.assertEqual((updated['id'], updated['revision'], updated['status']), (record['id'], 2, 'waiting'))
                text = path.read_text(encoding='utf-8')
                self.assertTrue(text.endswith('---\n' + body))
                with self.assertRaises(self.module.RevisionConflict):
                    self.engine.update_task(record['id'], 1, {'status': 'done'})
                self.assertEqual(path.read_text(encoding='utf-8'), text)
                path.write_text(text + 'Bir satır daha.\n', encoding='utf-8', newline='\n')
                self.engine.sync()
                with self.assertRaises(self.module.RevisionConflict):
                    self.engine.update_task(record['id'], 2, {'status': 'done'})
                self.assertEqual(self.engine.update_task(record['id'], 3, {'status': 'done'})['revision'], 4)

    @unittest.skipUnless(sys.platform in ('darwin', 'linux'), 'POSIX note metadata')
    def test_task_write_and_recovery_use_note_permissions_and_private_journal(self):
        path = self.write()
        path.chmod(0o640)
        self.engine.sync()
        self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        with patch('beyin_v3_note_metadata._apply_permissions_and_attributes', side_effect=OSError('refused')):
            with self.assertRaisesRegex(OSError, 'refused'):
                self.engine.update_task('nebula-task', 2, {'status': 'done'})
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        with self.interrupted(path):
            self.engine.update_task('nebula-task', 2, {'status': 'done'})
        journal, = self.engine.journal.glob('*.json')
        self.assertEqual(stat.S_IMODE(journal.stat().st_mode), 0o600)
        path.chmod(0o604)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o604)
        self.assertEqual(self.records()[0]['revision'], 3)
        self.assertFalse(journal.exists())

    @unittest.skipUnless(os.name == 'posix', 'mode change after staging')
    def test_task_metadata_change_after_journaling_does_not_replay_refused_write(self):
        path = self.write()
        path.chmod(0o640)
        self.engine.sync()
        original = path.read_bytes()
        atomic = self.module.atomic

        def change_mode_after_journaling(target, *args, **kwargs):
            atomic(target, *args, **kwargs)
            if target.parent == self.engine.journal:
                path.chmod(0o600)

        with patch.object(self.module, 'atomic', side_effect=change_mode_after_journaling):
            with self.assertRaisesRegex(OSError, 'changed before replacement'):
                self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['revision'], 1)
        self.assertEqual(path.read_bytes(), original)

    def test_source_replace_failure_recovers_consistently(self):
        path = self.write()
        self.engine.sync()
        original = path.read_bytes()
        with self.interrupted(path):
            self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.records()[0]['revision'], 1)
        getattr(self.engine.store, 'close', lambda: None)()
        self.engine = self.module.SyncEngine(self.vault, self.state)
        self.engine.sync()
        recovered = self.records()[0]
        self.assertEqual(recovered['revision'], 2)
        self.assertEqual(recovered['status'], 'waiting')
        self.engine.sync()
        self.assertEqual(self.records()[0]['revision'], 2)

    def test_recovery_does_not_overwrite_intervening_manual_change(self):
        path = self.write()
        self.engine.sync()
        with self.interrupted(path):
            self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.write(body='Nebula calibration manual source revision wins.\n', revision=2, status='done')
        manual = path.read_bytes()
        report = self.engine.sync()
        self.assertTrue(report['conflicts'])
        self.assertEqual(path.read_bytes(), manual)
        self.assertNotEqual(self.records()[0]['status'], 'waiting')


CRITERION = 'A reviewed synthetic result is recorded.'


class CompletionEvidenceTest(SyncCase):
    LIMIT = 1024 * 1024  # bytes of an evidence file that are read
    STRICT = {'id': 'T-1', 'owner': 'Reviewer', 'status': 'active', 'completion_contract': 'strict',
              'completion_criterion': 'Result recorded'}

    def issue(self, ref, **options):
        metadata = dict(self.STRICT, status='done', evidence_refs=[ref])
        return self.engine._completion_issue(metadata, 'task.md', **options)

    def test_the_file_must_name_this_task(self):
        for name, data, accepted in (
                ('named', b'evidence with id T-1 inside', True), ('quoted', b'Result for `T-1`: complete.', True),
                ('sentence', 'Görev tamamlandı: T-1.\n'.encode(), True), ('ellipsis', b'T-1...', True),
                ('possessive', b"T-1'in sonucu.", True), ('brackets', b'Done (T-1).', True),
                ('decimal', b'T-1.2', False), ('filename', b'T-1.md', False), ('dash', b'T-1--b', False),
                ('ends at the limit', b' ' * (self.LIMIT - 3) + b'T-1', True),
                ('no id', b'evidence without id', False), ('binary', b'\x00\xff\x00\xff', False),
                ('longer id', b'Result for T-10 only', False), ('prefixed id', b'Result for OTHER-T-1 only', False),
                ('suffixed id', b'Result for T-1-extra', False),
                ('longer id cut at the limit', b' ' * (self.LIMIT - 3) + b'T-10', False),
                ('letter cut at the limit', b' ' * (self.LIMIT - 4) + 'T-1ş'.encode(), False),
                ('past the limit in bytes, not in characters', 'ş'.encode() * (self.LIMIT // 2) + b' T-1', False)):
            with self.subTest(name):
                (self.vault / 'result.md').write_bytes(data)
                issue = self.issue('result.md', linked=set())
                if accepted:
                    self.assertIsNone(issue)
                else:
                    self.assertIn('must contain the matching task identifier', issue)

    # #494. Previously linked evidence is grandfathered only until the task is reopened.
    def legacy(self, contract='strict'):
        source = 'notes/result.md'
        self.note(source, 'Synthetic result without the identifier.')
        metadata = {'id': 'T-1', 'title': 'Synthetic task', 'owner': 'Synthetic Reviewer',
                    'status': 'done', 'kind': 'task', 'revision': 2,
                    'updated_at': '2026-10-01', 'created_at': '2026-10-01', 'evidence_refs': [source]}
        if contract:
            metadata.update(completion_contract=contract, completion_criterion=CRITERION)
        self.note('tasks/t.md', self.module.render(metadata, 'Synthetic task.\n'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        return source

    def test_completed_strict_task_with_legacy_evidence_stays_valid(self):
        self.legacy()
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)
        result = run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                          self.root, inherited_env(BEYIN_UPDATES_OFF='1'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['task_completion']['strict_issue_count'], 0)
        self.assertEqual(self.engine.update_task('T-1', 2, {'priority': 'low'})['revision'], 3)
        self.assertEqual(self.engine.update_task('T-1', 3, {'evidence_refs': ['notes/./result.md']})['revision'], 4)

    def test_evidence_added_to_a_completed_task_must_name_it(self):
        legacy = self.legacy()
        self.note('notes/other.md', 'Result for T-10 only.\n')
        with self.assertRaisesRegex(ValueError, 'matching task identifier'):
            self.engine.update_task('T-1', 2, {'evidence_refs': [legacy, 'notes/other.md']})
        self.note('notes/named.md', 'Follow-up result for T-1 recorded\n')
        updated = self.engine.update_task('T-1', 2, {'evidence_refs': [legacy, 'notes/named.md']})
        self.assertEqual(updated['evidence_refs'], [legacy, 'notes/named.md'])

    def test_closing_again_judges_every_ref(self):
        self.legacy()
        self.engine.update_task('T-1', 2, {'status': 'active'})
        with self.assertRaisesRegex(ValueError, 'matching task identifier'):
            self.engine.update_task('T-1', 3, {'status': 'done'})
        self.note('notes/result.md', 'Synthetic result for T-1 recorded\n')
        self.assertEqual(self.engine.update_task('T-1', 3, {'status': 'done'})['status'], 'done')

    def test_opting_a_completed_task_in_judges_its_evidence(self):
        self.legacy(contract=None)
        opt_in = {'completion_contract': 'strict', 'completion_criterion': CRITERION}
        with self.assertRaisesRegex(ValueError, 'matching task identifier'):
            self.engine.update_task('T-1', 2, opt_in)
        self.note('notes/result.md', 'Synthetic result for T-1 recorded\n')
        self.assertEqual(self.engine.update_task('T-1', 2, opt_in)['completion_contract'], 'strict')

    def test_task_created_done_must_name_its_evidence(self):
        metadata = {'id': 'T-2', 'owner': 'Synthetic Reviewer', 'status': 'done',
                    'completion_contract': 'strict', 'completion_criterion': CRITERION,
                    'evidence_refs': ['notes/result.md']}
        self.note('notes/result.md', 'Unrelated synthetic note.')
        with self.assertRaisesRegex(ValueError, 'matching task identifier'):
            self.engine.task_create('tasks/t2.md', 'Synthetic task.', metadata)
        self.assertFalse((self.vault / 'tasks/t2.md').exists())
        self.note('notes/result.md', 'Result recorded for T-2 here\n')
        self.assertEqual(self.engine.task_create('tasks/t2.md', 'Synthetic task.', metadata)['status'], 'done')

    def test_future_timestamp_tolerates_time_zone_and_clock_skew(self):
        self.engine.task_create('tasks/t.md', 'Synthetic task.', self.STRICT)
        evidence = self.note('notes/result.md', 'Result recorded for T-1 here\n')
        close = {'status': 'done', 'evidence_refs': ['notes/result.md']}
        os.utime(evidence, (time.time(), time.time() + 30 * 24 * 3600))
        with self.assertRaisesRegex(ValueError, 'future modification time'):
            self.engine.update_task('T-1', 1, close)
        os.utime(evidence, (time.time(), time.time() + 26 * 3600))
        self.assertEqual(self.engine.update_task('T-1', 1, close)['status'], 'done')
        os.utime(evidence, (time.time(), time.time() + 30 * 24 * 3600))
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)
        self.assertEqual(self.engine.update_task('T-1', 2, {'priority': 'low'})['revision'], 3)

    def test_decomposed_evidence_names_a_composed_identifier(self):
        task_id = 'görev-ş1'
        metadata = {'id': task_id, 'owner': 'Synthetic Reviewer', 'status': 'active',
                    'completion_contract': 'strict', 'completion_criterion': CRITERION}
        source = self.vault / 'tasks/turkish.md'
        source.parent.mkdir()
        source.write_text(self.module.render(dict(metadata, kind='task', revision=1), 'Synthetic task.\n'), encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.note('notes/nfd.md', unicodedata.normalize('NFD', 'Sonuç: ' + task_id + ' tamamlandı.\n'))
        self.assertEqual(self.engine.update_task(task_id, 1, {'status': 'done', 'evidence_refs': ['notes/nfd.md']})
                         ['status'], 'done')

    def test_truncated_scan_over_a_long_identifier_run_is_linear(self):
        limit = 1024 * 1024
        self.note('notes/large.md', 'T-1 ' + 'a' * (limit - 6) + '  ' + 'beyond the scan limit\n')
        self.engine.task_create('tasks/t.md', 'Synthetic task.', self.STRICT)
        code = ('import sys; sys.path.insert(0, sys.argv[1]); from beyin_v3_sync import SyncEngine; '
                'e = SyncEngine(sys.argv[2], sys.argv[3]); '
                'print(e.update_task("T-1", 1, {"status": "done", "evidence_refs": ["notes/large.md"]})["status"])')
        result = subprocess.run([sys.executable, '-c', code, str(ROOT / 'template/.claude/scripts'),
                                 str(self.vault), str(self.state)], capture_output=True, text=True,
                                encoding='utf-8', env=inherited_env(BEYIN_UPDATES_OFF='1'), timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'done')

    def assertNoSource(self, ref):
        self.assertIn('must be an existing vault source', self.issue(ref))

    def test_a_missing_file_or_a_path_with_dots_is_no_source(self):
        (self.vault / 'folder').mkdir()
        (self.vault / 'folder/file.txt').write_text('T-1', encoding='utf-8')
        self.assertNoSource('missing.txt')
        self.assertNoSource('folder/../folder/file.txt')

    def test_another_spelling_is_no_source(self):
        (self.vault / 'Evidence.txt').write_text('T-1', encoding='utf-8')
        if (self.vault / 'evidence.txt').exists():
            # NTFS and default APFS: both spellings are one existing source, so no issue is right.
            self.skipTest('case-insensitive volume')
        self.assertNoSource('evidence.txt')

    def test_a_link_out_of_the_vault_or_a_loop_is_no_source(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'evidence.txt').write_text('T-1', encoding='utf-8')
        try:
            for link, target in (('file.txt', outside / 'evidence.txt'), ('folder', outside),
                                 ('loop1.txt', 'loop2.txt'), ('loop2.txt', 'loop1.txt')):
                (self.vault / link).symlink_to(target)
        except OSError:
            self.skipTest('Symlink privilege not held on this system')
        for ref in ('file.txt', 'folder/evidence.txt', 'loop1.txt'):
            with self.subTest(ref=ref):
                self.assertNoSource(ref)


class ReceiptTest(SyncCase):
    REF = 'notes/task.md'

    def setUp(self):
        super().setUp()
        self.note(self.REF, '# Task\nInitial work item.\n')
        self.receipts = self.vault / 'receipts'
        self.outcomes = self.vault / 'knowledge/v3/outcomes.md'

    def reset(self, name='reset'):
        engine = self.module.SyncEngine(self.vault, self.root / name)
        self.addCleanup(engine.store.close)
        return engine

    def submit(self, event_id, summary='Work done.', engine=None, ref=REF, **options):
        return (engine or self.engine).receipt(event_id, summary, [ref], 'codex', **options)

    def file_of(self, event_id):
        return self.receipts / (self.module._hash(event_id) + '.md')

    def warned(self, engine=None):
        return {w['source'] for w in (engine or self.engine).sync()['warnings']}

    def test_receipt_markdown_idempotent_and_collision_rejected(self):
        self.engine.sync()
        first = self.engine.receipt('synthetic-event', 'Nebula reviewed.', [self.REF], 'codex')
        source = self.vault / first['source']
        original = source.read_bytes()
        self.assertEqual(first, self.engine.receipt('synthetic-event', 'Nebula reviewed.', [self.REF], 'claude'))
        self.assertEqual(first['status'], 'succeeded')
        self.assertIn('Nebula reviewed.', original.decode('utf-8'))
        created = json.loads(original.decode('utf-8').split('---', 2)[1])['created_at']
        self.assertIsNotNone(datetime.fromisoformat(created.replace('Z', '+00:00')).tzinfo)
        with self.assertRaises(ValueError):
            self.submit('synthetic-event', 'Different summary.')
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(len(list(self.receipts.glob('*.md'))), 1)
        self.engine.sync()
        found = self.engine.store.retrieve('Nebula reviewed')['records']
        self.assertNotIn('receipt', [record.get('kind') for record in found])

    def test_receipt_manually_mutated_source_never_overwritten(self):
        self.submit('edited-event', 'Original text.')
        source = self.file_of('edited-event')
        from beyin_v3 import ReceiptConflict
        for text in ('User synthetic edit must survive.\n',
                     source.read_text(encoding='utf-8').replace('Original text.', 'Tampered text.')):
            source.write_text(text, encoding='utf-8')
            for engine in (self.engine, self.reset(f'reset-{len(text)}')):
                with self.subTest(text=text), self.assertRaises(ValueError) as refused:
                    self.submit('edited-event', 'Original text.', engine)
                self.assertEqual(source.read_text(encoding='utf-8'), text)
        self.assertIsInstance(refused.exception, ReceiptConflict)

    def test_oversized_receipt_is_rejected_before_reading_the_body(self):
        source = 'receipts/' + self.module._hash('large') + '.md'
        self.write(source, kind='receipt', event_id='large')
        with patch.object(self.module, 'SOURCE_MAX_BYTES', 64), patch.object(Path, 'read_bytes') as read:
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine._receipt_event(source)
            read.assert_not_called()

    def test_a_receipt_is_recovered_after_a_state_reset(self):
        summaries = ('Initial calibration completed.', 'Done.\n', '  Done.', 'Line1\nLine2  ',
                     'Line1\r\nLine2', 'Done.\r')
        for i, summary in enumerate(summaries):
            self.submit(f'event-{i}', summary, session='s1')
        for synced in (False, True):
            engine = self.reset(f'reset-{synced}')
            if synced:
                self.assertEqual(engine.sync()['conflicts'], [])
            for i, summary in enumerate(summaries):
                with self.subTest(summary=summary, synced=synced):
                    self.assertEqual(self.submit(f'event-{i}', summary, engine, session='s1')['status'], 'succeeded')
            later = f'Second phase {synced}.'
            self.assertEqual(self.submit(later, later, engine)['status'], 'succeeded')
            outcomes = self.outcomes.read_text(encoding='utf-8')
            self.assertIn(summaries[0], outcomes)
            self.assertIn(later, outcomes)

    def test_event_id_reused_on_another_device_is_reported_and_fails_no_other_write(self):
        # #205 and #210. The merge keeps the other device's file.
        self.write('notes/work.md', id='work-task')
        self.submit('shared-topic', 'Calibration done here.')
        source = self.file_of('shared-topic')
        own = source.read_bytes()
        source.unlink()
        source.write_bytes(own.replace(b'done here', b'done there'))
        self.assertEqual(self.submit('independent-event')['status'], 'succeeded')
        self.assertEqual(self.engine.update_task('work-task', 1, {'status': 'waiting'})['revision'], 2)
        report = self.engine.sync()
        self.assertEqual(report['status'], 'conflict')
        self.assertIn('receipts/' + source.name, [c.get('source') for c in report['conflicts']])
        source.unlink()
        source.write_bytes(own)
        self.assertNotIn('receipts/' + source.name, [c.get('source') for c in self.engine.sync()['conflicts']])

    def test_malformed_receipts_are_reported_not_fatal(self):
        self.receipts.mkdir()
        valid = {'kind': 'receipt', 'harness': 'codex', 'refs': [self.REF]}
        for number, changes in enumerate((
                {'event_id': 'the file has another name'}, {'harness': 'unsupported'}, {'refs': []}, {'created_at': 5},
                {'created_at': '2026/09/24T10:00:00'}, {'created_at': '../../evil'}, {'session': '../x'})):
            metadata = {**valid, 'event_id': f'bad-{number}', **changes}
            self.file_of(f'bad-{number}').write_text(self.module.render(metadata, 'Crafted.\n'), encoding='utf-8')
        (self.receipts / 'README.md').write_text('Human note about receipts\n', encoding='utf-8')
        self.assertEqual(self.warned(), {'receipts/' + self.file_of(f'bad-{number}').name for number in range(7)})
        self.assertEqual(self.submit('event-ok')['status'], 'succeeded')
        self.assertFalse((self.vault / 'daily/v3/2026').exists())

    def test_receipts_symlink_rejected(self):
        event = {'event_id': 'ev-symlink', 'harness': 'codex', 'refs': [self.REF], 'summary': 'Secret outside content.'}
        outside = self.root / 'outside'
        outside.mkdir()
        link = self.file_of('ev-symlink')
        (outside / link.name).write_text(self.module.render_receipt(event), encoding='utf-8')
        self.receipts.mkdir()
        try:
            link.symlink_to(outside / link.name)
        except OSError:
            self.skipTest('Symlink creation not permitted')
        self.assertIn('receipts/' + link.name, self.warned())
        self.assertFalse(self.outcomes.exists())
        link.unlink()
        self.receipts.rename(self.root / 'empty')
        self.receipts.symlink_to(outside, target_is_directory=True)
        self.assertIn('receipts', self.warned())
        self.assertFalse(self.outcomes.exists())

    def test_renamed_ref_does_not_degrade_sync_or_block_recovery(self):
        old = self.note('notes/old.md', '# Old\n')
        self.submit('event-old', ref='notes/old.md')
        old.rename(old.with_name('renamed.md'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        engine = self.reset()
        self.assertEqual(engine.sync()['conflicts'], [])
        self.assertEqual(self.submit('event-new', engine=engine)['status'], 'succeeded')

    @unittest.skipUnless(os.name == 'nt', 'only Windows has drive-relative and root-relative paths')
    def test_new_receipt_refuses_a_ref_bound_to_a_drive(self):
        """#1497: C:note.md and \\folder\\note.md are not absolute to Path, but mean nothing on another machine."""
        drive = self.vault.drive
        for ref in (drive + 'notes/task.md', drive.lower() + 'notes\\task.md',
                    str(self.vault / 'notes/task.md')[len(drive):]):
            with self.subTest(ref=ref):
                with self.assertRaisesRegex(ValueError, 'without a drive letter or a leading slash'):
                    self.engine.receipt('event ' + ref, 'Work done.', [self.REF, ref], 'codex')
                self.assertEqual(list(self.vault.glob('receipts/*')), [])
                self.assertEqual(list(self.engine.journal.iterdir()), [])
        self.assertEqual(self.submit('event-drive')['status'], 'succeeded')

    @unittest.skipIf(os.name == 'nt', 'C:note.md is an ordinary file name only outside Windows')
    def test_new_receipt_accepts_a_colon_in_a_posix_file_name(self):
        self.note('C:note.md', '# Colon\n')
        source = self.submit('event-colon', ref='C:note.md')['source']
        metadata, _ = self.module.parse((self.vault / source).read_text(encoding='utf-8'))
        self.assertEqual(metadata['refs'], ['C:note.md'])

    def test_stored_receipt_with_a_drive_relative_ref_still_syncs_recovers_and_replays(self):
        """#1497: only new receipts are refused; one an older version wrote or left unfinished is never dropped."""
        ref = (self.vault.drive or 'C:') + 'notes/task.md'
        if os.name != 'nt':
            (self.vault / ref).parent.mkdir()
            (self.vault / ref).write_text('# Colon\n', encoding='utf-8')
        self.engine.sync()
        events = {name: {'event_id': name, 'summary': f'Legacy {name}.', 'refs': [ref], 'harness': 'codex',
                         'created_at': '2026-12-01T10:00:00+00:00'} for name in ('stored', 'interrupted')}
        sources = {name: f'receipts/{self.module._hash(name)}.md' for name in events}
        (self.vault / 'receipts').mkdir()
        stored = self.vault / sources['stored']
        stored.write_bytes(self.module.render_receipt(events['stored']).encode('utf-8'))
        intent = {'source': sources['interrupted'], 'old_hash': None, 'kind': 'receipt',
                  'content': self.module.render_receipt(events['interrupted']), 'event': events['interrupted']}
        journal = self.engine.journal / (self.module._hash(intent['source']) + '.json')
        journal.write_text(json.dumps(intent), encoding='utf-8')
        before = stored.read_bytes()
        with self.assertRaisesRegex(ValueError, 'pending source operation'):  # sync first, not "bad ref"
            self.submit('interrupted', 'Legacy interrupted.', ref=ref)
        for current in (self.engine, self.reset()):
            report = current.sync()
            self.assertEqual((report['status'], report['conflicts'], report['warnings']), ('succeeded', [], []))
            with current.store._connect() as db:
                rows = {row[0]: json.loads(row[1])['refs'] for row in db.execute('SELECT id, payload FROM receipts')}
            self.assertEqual(rows, {'stored': [ref], 'interrupted': [ref]})
            for name in events:
                self.assertEqual(current.receipt(name, f'Legacy {name}.', [ref], 'codex')['status'], 'succeeded')
        self.assertEqual(list(self.engine.journal.glob('*.json')), [])
        self.assertEqual(stored.read_bytes(), before)

    def age_folder(self):
        os.utime(self.receipts, ns=(self.past, self.past))

    def test_warm_sync_skips_receipt_scan_until_a_file_changes(self):
        self.past = (int(time.time()) - 60) * 10**9
        self.submit('event-1', 'First device.')
        self.age_folder()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        with patch.object(self.module, 'render_receipt', side_effect=AssertionError('a warm sync read a receipt')):
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
        crafted = self.file_of('ev-crafted')
        crafted.write_text('Not a receipt.\n', encoding='utf-8')
        self.age_folder()  # the folder looks unchanged, its listing does not
        self.assertIn('receipts/' + crafted.name, self.warned())
        crafted.unlink()
        other = self.reset()
        self.assertEqual(other.sync()['conflicts'], [])
        self.assertEqual(self.submit('event-2', 'Second device.', other)['status'], 'succeeded')
        self.assertEqual(self.engine.sync()['conflicts'], [])
        self.assertIn('Second device.', self.outcomes.read_text(encoding='utf-8'))

        # A receipt is found also where a filesystem keeps the folder's mtime.
        self.age_folder()
        self.engine.sync()
        self.assertEqual(self.submit('event-3', 'Third device.', other)['status'], 'succeeded')
        self.age_folder()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.submit('event-4', 'Back in step.')['status'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
