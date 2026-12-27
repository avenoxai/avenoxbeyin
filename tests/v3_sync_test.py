#!/usr/bin/env python3
"""Source-authoritative synchronization contract, synthetic local fixtures only."""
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
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'template/.claude/scripts/beyin_v3_sync.py'


def load_module():
    if not MODULE.is_file():
        raise AssertionError('SyncEngine not implemented')
    spec = importlib.util.spec_from_file_location('beyin_v3_sync_test_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    scripts = str(MODULE.parent)
    sys.path.insert(0, scripts)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
        sys.path.remove(scripts)
    return module


class SourceSyncTest(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Synthetic Beyin Çalışma'
        self.vault.mkdir()
        self.state = self.root / 'runtime'
        self.engine = self.module.SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())

    def write(self, name='notes/task.md', body='Nebula calibration awaits owner Synthetic Reviewer.\n', **changes):
        metadata = {'id': 'nebula-task', 'kind': 'task', 'project': 'nebula', 'revision': 1,
                    'status': 'active', 'visibility': 'internal', 'facts': {'owner': 'Synthetic Reviewer'}}
        metadata.update(changes)
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + json.dumps(metadata, ensure_ascii=False) + '\n---\n' + body, encoding='utf-8')
        return path

    def records(self, query='Nebula calibration', **kwargs):
        return self.engine.store.retrieve(query, project='nebula', **kwargs)['records']

    def test_receipt_scans_the_whole_text_for_merge_markers_once(self):
        event = dict(event_id='shared', harness='codex', refs=['notes/task.md'], summary='Özet\n' * 80)
        source = 'receipts/' + self.module._hash('shared') + '.md'
        text = self.module.render_receipt(event)
        with patch.object(self.module, '_has_conflict_markers', wraps=self.module._has_conflict_markers) as scan:
            self.assertEqual(self.engine._receipt_event(source, raw=text.encode()), event)
            scan.assert_called_once_with(text)
        with self.assertRaisesRegex(ValueError, 'unresolved git conflict'):
            self.engine._receipt_event(source, raw=(text + '<<<<<<< A\nx\n=======\ny\n>>>>>>> B\n').encode())

    def test_add_edit_delete_follow_authoritative_source(self):
        path = self.write()
        result = self.engine.sync()
        self.assertEqual(result['status'], 'succeeded')
        self.assertGreaterEqual(result['indexed'], 1)
        self.assertEqual(self.records()[0]['facts']['owner'], 'Synthetic Reviewer')
        self.write(body='Nebula calibration approved by New Reviewer.\n', revision=2, facts={'owner': 'New Reviewer'})
        self.engine.sync()
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['revision'], 2)
        self.assertEqual(records[0]['facts']['owner'], 'New Reviewer')
        self.assertNotIn('Synthetic Reviewer', records[0]['text'])
        path.unlink()
        deleted = self.engine.sync()
        self.assertGreaterEqual(deleted['deleted'], 1)
        self.assertEqual(self.records(), [])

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
        git = ['git', '-C', str(self.vault)]
        subprocess.run([*git, 'init', '-q'], check=True)
        self.write('notes/own.md', id='own')
        relative = 'code/existing/docs/decision.md'
        source = self.write(relative, id='other')
        original = source.read_bytes()
        self.engine.sync()
        self.assertEqual({r['id'] for r in self.records()}, {'own', 'other'})
        subprocess.run(['git', 'init', '-q', str(self.vault / 'code/existing')], check=True)
        self.assertEqual([r['id'] for r in self.records()], ['own'])
        from beyin_v3_projections import _hidden_ref_sources
        with self.engine.store._connect() as db:
            self.assertIn(relative, _hidden_ref_sources(db, [relative], self.vault))
        result = self.engine.sync()
        self.assertGreaterEqual(result['deleted'], 1)
        self.assertEqual([r['id'] for r in self.engine.store._records()], ['own'])
        self.assertEqual(source.read_bytes(), original)
        repo = self.vault / 'code/existing'
        subprocess.run(['git', '-C', str(repo), 'add', 'docs'], check=True)
        subprocess.run(['git', '-C', str(repo), '-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                        'commit', '-qm', 'fixture'], check=True)
        worktree = self.vault / 'sibling-worktree'
        subprocess.run(['git', '-C', str(repo), 'worktree', 'add', '--quiet', '--detach', str(worktree)], check=True)
        self.assertTrue((worktree / '.git').is_file())
        self.engine.sync()
        self.assertEqual([r['id'] for r in self.engine.store._records()], ['own'])

    def test_sensitive_folder_sources_are_not_read_or_indexed(self):
        # These directories were already skipped by hygiene, but not by the sync reader.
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

    def test_unresolved_git_conflict_markers_are_reported_and_not_indexed(self):
        # #205: a pull --rebase that stops on a conflict leaves markers the agent would read as content.
        body = ('<<<<<<< HEAD\nNebula calibration awaits owner Synthetic Reviewer.\n=======\n'
                'Nebula calibration moved to owner Synthetic Auditor.\n>>>>>>> 3f9a1c2 (other machine)\n')
        path = self.write(body=body)
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual([w['source'] for w in report['warnings']], ['notes/task.md'])
        self.assertIn('conflict markers', report['warnings'][0]['reason'])
        self.assertEqual(self.records(), [])
        self.write()
        report = self.engine.sync()
        self.assertEqual(report['warnings'], [])
        self.assertEqual([r['id'] for r in self.records()], ['nebula-task'])

    def test_setext_heading_is_not_a_conflict_marker(self):
        body = 'Nebula calibration awaits owner Synthetic Reviewer.\n\nSetext heading\n=======\n\nMore text.\n'
        self.write(body=body)
        report = self.engine.sync()
        self.assertEqual(report['warnings'], [])
        self.assertEqual([r['id'] for r in self.records()], ['nebula-task'])

    def test_parse_rejects_real_conflict_but_accepts_normal_text(self):
        with self.assertRaisesRegex(ValueError, 'conflict markers'):
            self.module.parse('<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> branch\n')
        metadata, body = self.module.parse('Setext heading\n=======\n\nNormal text.\n')
        self.assertEqual(metadata, {})
        self.assertIn('Normal text.', body)

    def test_conflict_inside_code_fence_and_unlabeled_markers_are_reported(self):
        for body in ('Nebula calibration awaits owner Synthetic Reviewer.\n```bash\n<<<<<<< HEAD\necho a\n'
                     '=======\necho b\n>>>>>>> 3f9a1c2\n```\n',
                     '<<<<<<<\nNebula calibration awaits owner Synthetic Reviewer.\n=======\nother\n>>>>>>>\n'):
            with self.subTest(body=body):
                self.write(body=body)
                report = self.engine.sync()
                self.assertEqual([w['source'] for w in report['warnings']], ['notes/task.md'])
                self.assertEqual(self.records(), [])

    def test_crlf_and_diff3_conflicts_are_reported(self):
        # core.autocrlf=true checks markers out with CRLF; merge.conflictStyle=diff3 adds a ||||||| base section.
        for eol, body in (('\r\n', '<<<<<<< HEAD\nNebula calibration awaits owner Synthetic Reviewer.\n=======\nother\n'
                                   '>>>>>>> 3f9a1c2\n'),
                          ('\n', '<<<<<<< HEAD\nNebula calibration awaits owner Synthetic Reviewer.\n'
                                 '||||||| merged common ancestors\nbase\n=======\nother\n>>>>>>> 3f9a1c2\n')):
            with self.subTest(body=body):
                path = self.write(body=body)
                # Bytes, not write_text: the platform newline would hide which line ending is under test.
                path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', eol.encode()))
                report = self.engine.sync()
                self.assertEqual([w['source'] for w in report['warnings']], ['notes/task.md'])
                self.assertEqual(self.records(), [])

    def test_oversized_receipt_is_rejected_before_reading_the_body(self):
        source = 'receipts/' + self.module._hash('large') + '.md'
        self.write(source, kind='receipt', event_id='large')
        with patch.object(self.module, 'SOURCE_MAX_BYTES', 64), patch.object(Path, 'read_bytes') as read:
            with self.assertRaisesRegex(ValueError, 'source too large'):
                self.engine._receipt_event(source)
            read.assert_not_called()

    def test_receipt_with_conflict_markers_is_not_indexed(self):
        # A device that first sees a receipt after an unresolved add/add merge must not index the markers.
        self.write()
        receipt = self.engine.receipt('shared-topic', 'Calibration done here.', ['notes/task.md'], 'codex')
        raw = (self.vault / receipt['source']).read_text(encoding='utf-8')
        fresh = self.root / 'fresh'
        (fresh / 'receipts').mkdir(parents=True)
        (fresh / 'notes').mkdir()
        (fresh / 'notes/task.md').write_text((self.vault / 'notes/task.md').read_text(encoding='utf-8'), encoding='utf-8')
        (fresh / receipt['source']).write_text(raw.replace(
            'Calibration done here.\n',
            '<<<<<<< HEAD\nCalibration done here.\n=======\nCalibration done there.\n>>>>>>> 3f9a1c2\n'), encoding='utf-8')
        engine = self.module.SyncEngine(fresh, self.root / 'fresh-state')
        report = engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertIn(receipt['source'], [w['source'] for w in report['warnings']])
        outcomes = fresh / 'knowledge/v3/outcomes.md'
        self.assertFalse(outcomes.exists() and '<<<<<<<' in outcomes.read_text(encoding='utf-8'))

    def snapshot(self):
        return {path.relative_to(self.vault).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.vault.rglob('*') if path.is_file() and '.beyin' not in path.parts}

    def note(self, name, body, **frontmatter):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        head = '---\n' + json.dumps(frontmatter) + '\n---\n' if frontmatter else ''
        path.write_text(head + body, encoding='utf-8')
        return path

    def test_a_copy_a_sync_service_stamped_is_reported_and_left_out_of_the_index(self):
        # #205: Dropbox and Nextcloud, Dropbox case clash, Syncthing keep the other side under their own stamp.
        self.write()
        copies = ['notes/task (Synthetic Laptop\'s conflicted copy 2026-10-06).md',
                  'notes/task (Case Conflict).md',
                  'notes/task.sync-conflict-20261006-120000-ABCDEF7.md']
        for name in copies:
            self.write(name=name, body='Nebula calibration moved to owner Synthetic Auditor.\n', id='nebula-copy-' + str(len(name)))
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

    def test_a_stamped_copy_with_parentheses_inside_its_stamp_keeps_the_original_indexed(self):
        # macOS renames a Mac whose name is taken to "MacBook Pro (2)", and Dropbox numbers a repeated
        # clash "(… conflicted copy 2026-10-06 (1))". Such a copy carries the original's own id.
        self.write()
        copies = ['notes/task (Synthetic MacBook Pro (2)\'s conflicted copy 2026-10-06).md',
                  'notes/task (Synthetic Laptop\'s conflicted copy 2026-10-06 (1)).md',
                  'notes/task (Synthetic MacBook Pro (2)’s conflicted copy 2024-02-29 (1)).md']
        for name in copies:
            self.write(name=name, body='Nebula calibration moved to owner Synthetic Auditor.\n')
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(sorted(w['source'] for w in report['warnings']), sorted(copies))
        self.assertTrue(all('file sync conflict copy' in w['reason'] for w in report['warnings']))
        self.assertEqual([r['id'] for r in self.records()], ['nebula-task'], 'the original stays in the index')
        # A name a person writes with nested parentheses is still an ordinary note.
        for name in ('notes/plan (draft (2)).md', 'notes/notes about (conflicted copy) handling.md'):
            self.assertFalse(self.module.stamped_copy(name.rsplit('/', 1)[1]), name)

    def test_conflict_copy_words_in_nested_note_titles_do_not_hide_notes(self):
        names = ('notes/plan (handling conflicted copy reports (draft)).md',
                 'notes/plan (conflicted copy 2026-10-06 (draft)).md',
                 'notes/plan (handling conflicted copy 2026-10-06 (2)).md',
                 'notes/plan (Windows (NTFS) case conflict 2026-10-06).md',
                 'notes/plan (Mac (2)\'s conflicted copy 2026-02-29).md')
        for index, name in enumerate(names):
            self.write(name=name, id=f'guide-{index}')
        report = self.engine.sync()
        self.assertEqual(report['status'], 'succeeded')
        self.assertEqual(report['warnings'], [])
        self.assertEqual({record['source'] for record in self.records()}, set(names))

    def test_turkish_and_nextcloud_sync_copies_are_reported_and_left_out_of_index(self):
        # #205: Turkish locale Dropbox/OneDrive clash and Nextcloud conflict patterns
        self.write()
        copies = [
            'notes/task (çakışan kopya 2026-10-06).md',
            'notes/task (cakisan kopya 2026-10-06).md',
            'notes/task (tekrarlanan kopya).md',
            'notes/task.sync-conflict-20261006-ABCDEF7.md',
            'notes/task_conflict-20261006-120000.md',
        ]
        for name in copies:
            self.write(name=name, body='Conflict copy body.\n', id='copy-' + str(len(name)))
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(sorted(w['source'] for w in report['warnings']), sorted(copies))
        self.assertTrue(all('file sync conflict copy' in w['reason'] for w in report['warnings']))
        for name in copies:
            (self.vault / name).unlink()
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def test_state_regression_warning_is_emitted_when_state_timestamp_is_in_future(self):
        # #205: State regression / foreign state rewind warning
        import time
        self.engine.sync()
        with self.engine.store._connect() as db:
            future = int(time.time()) + 10000
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('last_sync_time', ?)", (str(future),))
        report = self.engine.sync()
        self.assertEqual(report['status'], 'degraded')
        self.assertTrue(any('state regression detected' in w['reason'] for w in report['warnings']))

    def test_a_numbered_file_beside_its_name_is_listed_and_both_stay_in_the_index(self):
        # iCloud ("Sezon 2.md") and Drive/Windows ("plan (1).md") number the copy; people name notes like that too.
        self.note('notes/Sezon.md', 'Nebula sezon bir ozeti.\n')
        self.note('notes/Sezon 2.md', 'Nebula sezon iki ozeti, ayri bir not.\n')
        self.note('notes/Plan.md', 'Nebula plan.\n')
        self.note('notes/plan (1).md', 'Nebula plan.\n')  # case differs: a case-insensitive volume names it so
        self.note('notes/Phase 2.md', 'Nebula phase two, no sibling.\n')
        self.note('notes/Liste 100.md', 'Nebula list, number out of range.\n')
        self.note('notes/Liste.md', 'Nebula list.\n')
        before = self.snapshot()
        report = self.engine.sync()
        self.assertEqual(report['status'], 'succeeded', 'a numbered name alone never degrades a sync')
        # Numbered copies now produce warnings so doctor and automation can detect them.
        self.assertEqual(len(report['warnings']), 2)
        warn_sources = {w['source'] for w in report['warnings']}
        self.assertEqual(warn_sources, {'notes/Sezon 2.md', 'notes/plan (1).md'})
        for w in report['warnings']:
            self.assertIn('possible file sync copy', w['reason'])
        self.assertEqual(report['sync_copy_candidate_count'], 2)
        self.assertEqual(sorted(report['sync_copy_candidates'], key=lambda c: c['source']), [
            {'source': 'notes/Sezon 2.md', 'original': 'notes/Sezon.md', 'same_content': False},
            {'source': 'notes/plan (1).md', 'original': 'notes/Plan.md', 'same_content': True}])
        sources = {r['source'] for r in self.engine.store.retrieve('Nebula', limit=20)['records']}
        self.assertTrue({'notes/Sezon.md', 'notes/Sezon 2.md', 'notes/Plan.md', 'notes/plan (1).md'} <= sources,
                        'no numbered file is dropped from the index')
        self.assertEqual(before, self.snapshot())

    def test_the_copy_onedrive_names_after_a_computer_is_listed(self):
        self.note('Companion/Threads.md', 'Nebula boya.\n')
        self.note('Companion/Threads-DESKTOP-4F7K2QX.md', 'Nebula fatura, yalniz burada.\n')
        self.note('Companion/Threads-LAPTOP-9QW3ER7T-2.md', 'Nebula boya.\n')
        self.note('Companion/Threads-eski.md', 'Nebula eski.\n')
        self.note('Companion/Threads-Laptop-Ayarlar.md', 'Nebula ayar, bir insanin verdigi ad.\n')
        self.note('Companion/Threads-desktop-kurulum.md', 'Nebula kurulum, bir insanin verdigi ad.\n')
        self.note('Companion/kurulum-DESKTOP-4F7K2QX.md', 'Nebula kurulum, yaninda asil not yok.\n')
        report = self.engine.sync()
        self.assertEqual(report['status'], 'succeeded')
        self.assertEqual(sorted(report['sync_copy_candidates'], key=lambda c: c['source']), [
            {'source': 'Companion/Threads-DESKTOP-4F7K2QX.md', 'original': 'Companion/Threads.md', 'same_content': False},
            {'source': 'Companion/Threads-LAPTOP-9QW3ER7T-2.md', 'original': 'Companion/Threads.md', 'same_content': True}])

    def test_writing_a_note_with_a_numbered_name_beside_its_name_succeeds(self):
        # The numbered-copy hint keeps the sync succeeded, so it must not fail the write that made the note.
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
        # The copy carries the original frontmatter id: the duplicate rule already holds both back.
        self.write(name='notes/task.md')
        self.write(name='notes/task 2.md')
        report = self.engine.sync()
        # A copied note costs its own copies, not the rest of the vault: a warning, no conflict.
        self.assertEqual((report['status'], report['conflicts']), ('degraded', []))
        both = ['notes/task 2.md', 'notes/task.md']
        self.assertEqual([(w['source'], w['id'], w['sources']) for w in report['warnings'] if w.get('kind') == 'duplicate_id'],
                         [(source, 'nebula-task', both) for source in both])
        self.assertEqual(report['sync_copy_candidates'],
                         [{'source': 'notes/task 2.md', 'original': 'notes/task.md', 'same_content': True}])

    @unittest.skipIf(os.name == 'nt', 'symlink privilege is not guaranteed')
    def test_numbered_copy_comparison_never_reads_outside_vault(self):
        from unittest.mock import patch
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
        self.assertEqual(self.engine.sync()['status'], 'succeeded', 'the next sync rescans receipts/ and is clean')

    def test_human_sync_output_names_both_kinds(self):
        spec = importlib.util.spec_from_file_location('beyin_entry_copy_test', Path(__file__).resolve().parents[1] / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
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
        self.assertFalse([w['reason'] for w in report['warnings'] if 'delete' in w['reason']])
        same = entry.sync_copy_lines({'sync_copy_candidates': [{'source': 'a 2.md', 'original': 'a.md', 'same_content': True}]})
        self.assertIn('kopyaysa birini sil.', same[0])

    def test_history_keeps_deleted_record_audit_trail_behind_last_snapshot(self):
        path = self.write()
        self.engine.sync()
        self.write(body='Nebula calibration approved by New Reviewer.\n', revision=2)
        self.engine.sync()
        path.unlink()
        self.engine.sync()
        history = self.engine.store.history('nebula-task')
        self.assertEqual([e['event_type'] for e in history], ['ingest', 'update', 'delete'])
        self.assertEqual(history[-1]['record'], history[-2]['record'])
        self.write()
        self.engine.sync()
        self.assertEqual([e['event_type'] for e in self.engine.store.history('nebula-task')],
                         ['ingest', 'update', 'delete', 'ingest'])
        private = self.write('notes/private.md', id='hidden', visibility='private', body='SYNTHETIC_PRIVATE_CANARY\n')
        untrusted = self.write('notes/untrusted.md', id='untrusted', kind='untrusted')
        self.engine.sync()
        private.unlink()
        untrusted.unlink()
        self.engine.sync()
        self.assertEqual(self.engine.store.history('hidden'), [])
        self.assertEqual(self.engine.store.history('hidden', audience='public'), [])
        self.assertEqual([e['event_type'] for e in self.engine.store.history('hidden', audience='private')],
                         ['ingest', 'delete'])
        self.assertEqual(self.engine.store.history('untrusted', audience='private'), [])

    def test_duplicate_source_id_quarantined_without_winner(self):
        self.write()
        self.engine.sync()
        self.write('notes/conflicting.md', body='Nebula calibration has different owner.\n')
        report = self.engine.sync()
        self.assertEqual([w['source'] for w in report['warnings'] if w.get('kind') == 'duplicate_id'],
                         ['notes/conflicting.md', 'notes/task.md'])
        self.assertEqual(self.records(), [])
        self.assertTrue((self.vault / 'notes/task.md').exists())
        self.assertTrue((self.vault / 'notes/conflicting.md').exists())

    def test_source_rename_updates_citation_without_duplicate(self):
        path = self.write()
        self.engine.sync()
        destination = path.with_name('renamed.md')
        path.rename(destination)
        self.engine.sync()
        records = self.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]['id'], 'nebula-task')
        self.assertEqual(records[0]['source'], 'notes/renamed.md')

    def test_plain_markdown_full_thread_body_preserved(self):
        path = self.vault / 'Threads.md'
        body = '# Threads\n## Active\n### Thread: Spectroscope\n**Status:** waiting\nSpectroscope decision belongs to Synthetic Reviewer.\nNext action: inspect violet calibration sample.\n'
        path.write_text(body, encoding='utf-8')
        self.engine.sync()
        response = self.engine.store.retrieve('Spectroscope decision reviewer')
        self.assertEqual(len(response['records']), 1)
        self.assertIn('Next action: inspect violet calibration sample.', response['records'][0]['text'])
        self.assertIn('decision belongs to Synthetic Reviewer.', response['records'][0]['text'])
        self.assertEqual(response['records'][0]['source'], 'Threads.md')

    def test_companion_source_snapshot_pins_all_sources_and_keeps_latest_journal_tail(self):
        companion = self.vault / '🔮 850-Companion'
        companion.mkdir()
        values = {
            'Last-Session.md': 'Previous verified outcome.\n' + ('L' * 900),
            'Threads.md': 'Active owner Synthetic Reviewer.\n' + ('T' * 900),
            'Kurallar.md': ('K' * 900) + '\nLATEST_RULE_SENTINEL',
            'Journal.md': ('J' * 900) + '\nLATEST_JOURNAL_SENTINEL',
        }
        for name, body in values.items():
            (companion / name).write_text(body, encoding='utf-8')
        self.engine.sync()
        snapshot = self.engine.store.source_snapshot(list(values), budget_chars=2200)
        self.assertEqual([Path(record['source']).name for record in snapshot['records']], list(values))
        self.assertEqual(snapshot['missing_sources'], [])
        rendered = json.dumps(snapshot, ensure_ascii=False)
        self.assertIn('LATEST_RULE_SENTINEL', rendered)
        self.assertIn('LATEST_JOURNAL_SENTINEL', rendered)
        self.assertLessEqual(len(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(',', ':'))), 2200)

    def test_public_boundary_excludes_private_and_untrusted_source(self):
        self.write('notes/public.md', id='visible', visibility='public')
        self.write('notes/private.md', id='hidden', visibility='private', body='Nebula calibration SYNTHETIC_PRIVATE_CANARY\n')
        self.write('notes/untrusted.md', id='untrusted', kind='untrusted')
        self.engine.sync()
        response = self.engine.store.retrieve('Nebula calibration', project='nebula', audience='public')
        self.assertEqual([r['id'] for r in response['records']], ['visible'])
        self.assertNotIn('SYNTHETIC_PRIVATE_CANARY', json.dumps(response))

    def test_receipt_markdown_idempotent_and_collision_rejected(self):
        self.write()
        self.engine.sync()
        first = self.engine.receipt('synthetic-event', 'Nebula reviewed.', ['notes/task.md'], 'codex')
        second = self.engine.receipt('synthetic-event', 'Nebula reviewed.', ['notes/task.md'], 'claude')
        self.assertEqual(first, second)
        self.assertEqual(first['status'], 'succeeded')
        source = self.vault / first['source']
        self.assertTrue(source.is_file())
        self.assertIn('Nebula reviewed.', source.read_text(encoding='utf-8'))
        original = source.read_bytes()
        with self.assertRaises(ValueError):
            self.engine.receipt('synthetic-event', 'Different summary.', ['notes/task.md'], 'codex')
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(len(list((self.vault / 'receipts').glob('*.md'))), 1)
        self.engine.sync()
        self.assertFalse(any(r.get('kind') == 'receipt' for r in self.records('Nebula reviewed')))

    def test_receipt_manually_mutated_source_never_overwritten(self):
        self.write()
        self.engine.sync()
        receipt = self.engine.receipt('edited-event', 'Nebula reviewed.', ['notes/task.md'], 'codex')
        source = self.vault / receipt['source']
        source.write_text('User synthetic edit must survive.\n', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.engine.receipt('edited-event', 'Nebula reviewed.', ['notes/task.md'], 'codex')
        self.assertEqual(source.read_text(encoding='utf-8'), 'User synthetic edit must survive.\n')

    def test_task_update_preserves_body_and_rejects_stale_revision(self):
        body = 'Nebula calibration.\n\n- Keep this exact task prose.\n  Unicode: ölçüm 🔭\n'
        path = self.write(body=body)
        self.engine.sync()
        updated = self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(updated['status'], 'waiting')
        self.assertEqual(path.read_text(encoding='utf-8').split('\n---\n', 1)[1], body)
        saved = path.read_bytes()
        with self.assertRaises(ValueError):
            self.engine.update_task('nebula-task', 1, {'status': 'done'})
        self.assertEqual(path.read_bytes(), saved)
        self.engine.sync()
        self.assertEqual(self.records()[0]['status'], 'waiting')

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

    def test_manual_edit_without_revision_bump_invalidates_old_expected_revision(self):
        self.write()
        self.engine.sync()
        self.assertEqual(self.records()[0]['revision'], 1)
        # Human editor changes authoritative content but leaves frontmatter revision 1.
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

    def test_task_update_accepts_a_hand_written_note_without_revision_or_id(self):
        body = 'Nebula calibration by hand.\n'
        for name, front in (('no-revision', 'id: hand-task\nkind: task\nstatus: active\n'),
                            ('no-id', 'kind: task\nstatus: active\n')):
            with self.subTest(name=name):
                path = self.vault / 'tasks' / (name + '.md')
                path.parent.mkdir(exist_ok=True)
                path.write_text('---\n' + front + '---\n' + body, encoding='utf-8', newline='\n')
                self.engine.sync()
                with self.engine.store._connect() as db:
                    record = next(item for item in (json.loads(row[0]) for row in db.execute('SELECT payload FROM records'))
                                  if item['source'] == 'tasks/' + name + '.md')
                self.assertEqual(record['revision'], 1)
                updated = self.engine.update_task(record['id'], 1, {'status': 'waiting'})
                self.assertEqual((updated['id'], updated['revision'], updated['status']), (record['id'], 2, 'waiting'))
                text = path.read_text(encoding='utf-8')
                self.assertTrue(text.endswith('---\n' + body))
                with self.assertRaises(self.module.RevisionConflict):
                    self.engine.update_task(record['id'], 1, {'status': 'done'})
                self.assertEqual(path.read_text(encoding='utf-8'), text)
                # A hand edit is still protected: the old revision no longer fits.
                path.write_text(text + 'Bir satır daha.\n', encoding='utf-8', newline='\n')
                self.engine.sync()
                with self.assertRaises(self.module.RevisionConflict):
                    self.engine.update_task(record['id'], 2, {'status': 'done'})
                self.assertEqual(self.engine.update_task(record['id'], 3, {'status': 'done'})['revision'], 4)

    def test_task_update_never_deletes_the_comments_of_a_hand_written_header(self):
        path = self.vault / 'tasks' / 'elle.md'
        path.parent.mkdir(exist_ok=True)
        for line in ('# önce teklifi bitir', 'owner: ben  # Ayşe cuma arayacak', "owner: 'ben'  # yarın", 'owner: \u00a0[A # yarın]',
                     'owner: "ben # sen"', 'owner: C#', 'tags: ["a # b", c]', 'tags:\n  - "a # b"', 'tags: #ev #iş',
                     'açıklama: |\n  # Plan\n  a: b # c'):
            with self.subTest(line=line):
                path.write_text('---\nid: elle\nkind: task\nstatus: active\n' + line + '\n---\nGövde\n',
                                encoding='utf-8', newline='\n')
                self.engine.sync()
                with self.engine.store._connect() as db:
                    record = json.loads(db.execute("SELECT payload FROM records WHERE id='elle'").fetchone()[0])
                self.assertEqual(self.engine.update_task('elle', record['revision'], {'status': 'waiting'})['status'], 'waiting')
                self.assertIn('\n' + line + '\n', path.read_text(encoding='utf-8'))

    def test_unsupported_metadata_reports_degraded_not_succeeded(self):
        source = self.vault / 'unsupported.md'
        source.write_text('---\nid: unsupported\nfacts:\n  owner:\n    name: Synthetic Reviewer\n---\nNebula calibration metadata fixture.\n', encoding='utf-8')
        report = self.engine.sync()
        self.assertTrue(report['warnings'])
        self.assertEqual(report['status'], 'degraded')
        self.assertEqual(self.records(), [])

    def test_yaml_scalar_lists_and_empty_values_round_trip(self):
        cases = [
            ('tags: [ikinci-beyin, obsidian]', {'tags': ['ikinci-beyin', 'obsidian']}),
            ('tags: []', {'tags': []}),
            ('tags: [  ]', {'tags': []}),
            ('aliases: ["Foo, Bar", \'baz\', \'it\'\'s fine\']',
             {'aliases': ['Foo, Bar', 'baz', "it's fine"]}),
            (r'aliases: ["quote: \"x\"", "back\\slash", "line\nfeed", "\u00e7"]',
             {'aliases': ['quote: "x"', 'back\\slash', 'line\nfeed', 'ç']}),
            ('tags: [1, true, null, word]', {'tags': ['1', 'true', 'null', 'word']}),
            ('tags: [1, true, null]', {'tags': [1, True, None]}),
            ('tags:\n  - a\n  - "b c"', {'tags': ['a', 'b c']}),
            ('aliases:\n    - "Foo, Bar"\n    - \'it\'\'s fine\'\n    - plain, comma',
             {'aliases': ['Foo, Bar', "it's fine", 'plain, comma']}),
            (r'aliases:' + '\n  - "line\\nfeed"\n  - "\\u00e7"',
             {'aliases': ['line\nfeed', 'ç']}),
            ('tags:\n  - 1\n  - true\n  - null', {'tags': ['1', 'true', 'null']}),
            ('tags:\n  - a\naliases:\n    - b\ntitle:',
             {'tags': ['a'], 'aliases': ['b'], 'title': None}),
            ('title:\naliases: []', {'title': None, 'aliases': []}),
            ('title:   ', {'title': None}),
            ('tags:\naliases:', {'tags': None, 'aliases': None}),
            ('aliases: ["", \'\', " # literal", "&literal", "[literal]"]',
             {'aliases': ['', '', ' # literal', '&literal', '[literal]']}),
            ('tags:\n  - ""\n  - \' # literal\'\n  - "!literal"',
             {'tags': ['', ' # literal', '!literal']}),
            ('title: "Example"\nscore: 1\nenabled: true\nempty: null',
             {'title': 'Example', 'score': 1, 'enabled': True, 'empty': None}),
        ]
        source = self.vault / 'lists.md'
        body = 'Nebula calibration YAML fixture.\n'
        for header, expected in cases:
            with self.subTest(header=header):
                metadata = dict(expected, id='yaml-note', project='nebula')
                source.write_text('---\nid: yaml-note\nproject: nebula\n' + header + '\n---\n' + body, encoding='utf-8')
                self.assertEqual(self.module.parse(source.read_text(encoding='utf-8')), (metadata, body))
                report = self.engine.sync()
                self.assertEqual(report['status'], 'succeeded', report)
                record = self.records()[0]
                for key, value in expected.items():
                    self.assertEqual(record[key], value)
                self.assertEqual(self.module.parse(self.module.render(metadata, body)), (metadata, body))

    def test_yaml_single_level_mapping_round_trip(self):
        """#179: Single-level nested mapping (e.g. Claude Code metadata: with type/modified) indexes cleanly."""
        cases = [
            ('metadata:\n  type: project\n  modified: 2026-09-26T12:00:00.000Z',
             {'metadata': {'type': 'project', 'modified': '2026-09-26T12:00:00.000Z'}}),
            ('facts:\n  owner: Synthetic Reviewer\n  priority: 1\n  verified: true\n  notes: null',
             {'facts': {'owner': 'Synthetic Reviewer', 'priority': 1, 'verified': True, 'notes': None}}),
            ('custom:\n  quoted: "value with spaces"\n  single: \'another value\'\n  tags: [a, b]',
             {'custom': {'quoted': 'value with spaces', 'single': 'another value', 'tags': ['a', 'b']}}),
            ('metadata:\n  empty:\n  active: true',
             {'metadata': {'empty': None, 'active': True}}),
            ('info:\n    indented_4_spaces: value\n    another: 123',
             {'info': {'indented_4_spaces': 'value', 'another': 123}}),
        ]
        source = self.vault / 'mapping.md'
        body = 'Nebula calibration nested mapping fixture.\n'
        for header, expected in cases:
            with self.subTest(header=header):
                metadata = dict(expected, id='mapping-note', project='nebula')
                source.write_text('---\nid: mapping-note\nproject: nebula\n' + header + '\n---\n' + body, encoding='utf-8')
                self.assertEqual(self.module.parse(source.read_text(encoding='utf-8')), (metadata, body))
                report = self.engine.sync()
                self.assertEqual(report['status'], 'succeeded', report)
                self.assertEqual(report['warnings'], [])
                record = self.records()[0]
                for key, value in expected.items():
                    self.assertEqual(record[key], value)
                self.assertEqual(self.module.parse(self.module.render(metadata, body)), (metadata, body))

    def test_nested_gate_keys_keep_source_excluded(self):
        """#179: a privacy or trust key nested under a mapping is never applied, so the
        source stays out of the index (as before nested mappings were read) instead of
        being served with the default internal visibility."""
        cases = [
            ('metadata:\n  visibility: private', 'visibility'),
            ('metadata:\n  type: project\n  visibility: public', 'visibility'),
            ('metadata:\n  trust: untrusted', 'trust'),
            ('metadata:\n  trusted: false', 'trusted'),
            ('metadata:\n  remote_allowed: false', 'remote_allowed'),
            ('metadata:\n  status: untrusted', 'status'),
            ('metadata:\n  kind: untrusted', 'kind'),
        ]
        source = self.vault / 'nested-gate.md'
        for header, key in cases:
            with self.subTest(header=header):
                source.write_text('---\nid: nested-gate\nproject: nebula\n' + header +
                                  '\n---\nNebula calibration nested gate fixture.\n', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'nested ' + key + ' is not applied'):
                    self.module.parse(source.read_text(encoding='utf-8'))
                report = self.engine.sync()
                self.assertEqual(report['status'], 'degraded', report)
                self.assertEqual([w['source'] for w in report['warnings']], ['nested-gate.md'])
                self.assertEqual(self.records(), [])
        # Ordinary values under the same names stay readable.
        source.write_text('---\nid: nested-gate\nproject: nebula\nmetadata:\n  status: draft\n  kind: memory\n'
                          '---\nNebula calibration nested gate fixture.\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'status': 'draft', 'kind': 'memory'})

    def test_nested_capitalised_untrusted_marker_keeps_source_excluded(self):
        source = self.vault / 'nested-gate.md'
        for header, key in (('metadata:\n  status: Untrusted', 'status'), ('metadata:\n  kind: UNTRUSTED', 'kind')):
            with self.subTest(header=header):
                source.write_text('---\nid: nested-gate\nproject: nebula\n' + header +
                                  '\n---\nNebula calibration nested gate fixture.\n', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'nested ' + key + ' is not applied'):
                    self.module.parse(source.read_text(encoding='utf-8'))
                self.assertEqual(self.engine.sync()['status'], 'degraded')
                self.assertEqual(self.records(), [])

    def test_nested_mapping_crlf_and_turkish_keys(self):
        source = self.vault / 'crlf.md'
        source.write_bytes('---\r\nid: crlf-map\r\nproject: nebula\r\nmetadata:\r\n  öncelik: yüksek\r\n'
                           '  Şifre_notu: "yok"\r\n  boş:\r\n---\r\nNebula calibration Arşiv fixture.\r\n'.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.records()[0]['metadata'], {'öncelik': 'yüksek', 'Şifre_notu': 'yok', 'boş': None})

    def test_inline_json_and_plain_values_keep_existing_behaviour(self):
        body = 'Nebula calibration inline JSON fixture.\n'
        header = ('id: inline-json\nfacts: {"nested": [1, true]}\ntags: [["a"], {"b": "c"}]\n'
                  "title: Karar: V3\nnote: 'it'quote'")
        expected = {'id': 'inline-json', 'facts': {'nested': [1, True]}, 'tags': [['a'], {'b': 'c'}],
                    'title': 'Karar: V3', 'note': "it'quote"}
        self.assertEqual(self.module.parse('---\n' + header + '\n---\n' + body), (expected, body))

    def test_inline_comments_and_template_placeholders_are_indexed(self):
        cases = [
            ('kaynak: olcum   # not', {'kaynak': 'olcum'}),
            ('kaynak: olcum\t# not', {'kaynak': 'olcum'}),
            ('kaynak: Karar: V3 # not', {'kaynak': 'Karar: V3'}),
            ('created: {{TODAY}}', {'created': '{{TODAY}}'}),
            ('created: {{date:YYYY-MM-DD}}', {'created': '{{date:YYYY-MM-DD}}'}),
            ('created: {{}}', {'created': '{{}}'}),
            ('kaynak: "olcum" # not', {'kaynak': 'olcum'}),
            ("kaynak: 'olcum' # not", {'kaynak': 'olcum'}),
            ('kaynak: "a # b" # not', {'kaynak': 'a # b'}),
            ("kaynak: 'olcum'  # eskisi 'taslak'", {'kaynak': 'olcum'}),
            ("kaynak: 'a # b' # 'not'", {'kaynak': 'a # b'}),
            # A space after the closing quote is not part of the value.
            ("kaynak: 'olcum' \nseviye: 2", {'kaynak': 'olcum', 'seviye': 2}),
            ("kaynak: 'Ali''nin' \nseviye: 2", {'kaynak': "Ali'nin", 'seviye': 2}),
            ('kaynak: c#sharp', {'kaynak': 'c#sharp'}),
            ('kaynak: "a # b"', {'kaynak': 'a # b'}),
            ("note: 'it'quote'", {'note': "it'quote"}),
            ("baslik: 'Rock 'n' Roll'", {'baslik': "Rock 'n' Roll"}),
            ('aliases: ["", \'\', " # literal"]', {'aliases': ['', '', ' # literal']}),
            # A trailing comment never changes the type the bare value would have had.
            ('seviye: 2 # yuksek', {'seviye': 2}),
            ('acik: true # evet', {'acik': True}),
            ('bos: null # yok', {'bos': None}),
            ('adres: https://example.com/#bolum', {'adres': 'https://example.com/#bolum'}),
        ]
        source = self.vault / 'comments.md'
        body = 'Nebula calibration comment fixture.\n'
        for header, expected in cases:
            with self.subTest(header=header):
                metadata = dict(expected, id='comment-note', project='nebula')
                source.write_text('---\nid: comment-note\nproject: nebula\n' + header + '\n---\n' + body, encoding='utf-8')
                self.assertEqual(self.module.parse(source.read_text(encoding='utf-8')), (metadata, body))
                report = self.engine.sync()
                self.assertEqual(report['status'], 'succeeded', report)
                self.assertEqual(report['warnings'], [])
                record = self.records()[0]
                for key, value in expected.items():
                    self.assertEqual(record[key], value)

    def test_unicode_property_keys_may_start_with_localized_letters(self):
        header = ('özet: karar\nşirket: Avenox\nüberblick: bereit\n'
                  'étiquette: memoire\nключ: значение\n_internal: true')
        metadata, body = self.module.parse('---\n' + header + '\n---\nLocalized keys.\n')
        self.assertEqual(metadata['özet'], 'karar')
        self.assertEqual(metadata['şirket'], 'Avenox')
        self.assertEqual(metadata['überblick'], 'bereit')
        self.assertEqual(metadata['étiquette'], 'memoire')
        self.assertEqual(metadata['ключ'], 'значение')
        self.assertTrue(metadata['_internal'])
        self.assertEqual(body, 'Localized keys.\n')
        for key in ('1özet', '-özet', '.özet'):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    self.module.parse(f'---\n{key}: test\n---\nBody\n')

    def test_canonical_json_still_preserves_complex_metadata(self):
        metadata = {'id': 'json-note', 'project': 'nebula', 'title': None,
                    'facts': {'nested': {'values': [1, True, None]}}, 'tags': [['a'], {'b': 'c'}]}
        body = 'Nebula calibration canonical JSON fixture.\n'
        source = self.vault / 'canonical.md'
        source.write_text(self.module.render(metadata, body), encoding='utf-8')
        self.assertEqual(self.module.parse(source.read_text(encoding='utf-8')), (metadata, body))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record = self.records()[0]
        for key, value in metadata.items():
            self.assertEqual(record[key], value)

    def test_unsupported_yaml_forms_warn_and_exclude_source(self):
        headers = [
            'field:\n  nested:\n    deeper: value', 'field:\n  nested: value\n  - item',
            'field:\n  nested: value\n    extra: value', 'field:\n\tnested: value',
            'field:\n  nested: value\n  nested: duplicate',
            'field: {nested: value}', 'field: [a, [b]]',
            'field:\n  - [nested]', 'field:\n  - {nested: value}',
            'field:\n  - - nested', 'field:\n  - nested: value',
            'field:\n  - a\n    - b', 'field:\n    - a\n  - b',
            'field: |2\n  multiline', 'field: > folded', 'field: [a,\n  b]',
            'field:\n  - |\n    multiline', 'field:\n  - >\n    folded',
            'field: &anchor value', 'field: *alias', 'field: !tag value',
            'field: [a, &anchor b]', 'field: [*alias]', 'field: [!tag value]',
            'field:\n  - &anchor a', 'field:\n  - *alias', 'field:\n  - !tag a',
            'field: [a # comment, b]', 'field:\n  - a # comment',
            'field: [# comment]', 'field: [a\t# comment]',
            'field: [a]\nfield: [b]', 'field:\nfield: value',
            'field:\n\t- a', 'field:\n \t- a', 'field:\n  - a\n\t- b',
            '  field: value', '\tfield: value', 'field:\n- a\n  - b',
            'field:\n  - ', 'field:\n  - a\n  continuation',
            'field: [a,,b]', 'field: [a,]', 'field: [a', 'field: [a] trailing',
            'field: ["a" trailing]', "field: ['unclosed]", 'field: ["unclosed]',
            r'field: ["bad\q"]', "field: ['bad'quote']",
            'field: [a: b]', 'field: [a:]', 'field: [? a]', 'field: [- a]',
            'field: # comment', 'field: {{a}} {{b}}', 'field: {{a}}}',
            'field: {{nested: {value}}}', 'field: "unclosed # comment',
            "field: 'unclosed # comment", 'field: "a" trailing # comment',
            'field: [a, b] # comment',
            "field: 'a', 'b'", "field: 'a' 'b'", "field: 'a', b, 'c'",
        ]
        source = self.vault / 'unsupported.md'
        for header in headers:
            with self.subTest(header=header):
                source.write_text('---\nid: unsupported\nproject: nebula\n' + header +
                                  '\n---\nNebula calibration rejected fixture.\n', encoding='utf-8')
                report = self.engine.sync()
                self.assertEqual(report['status'], 'degraded', report)
                self.assertEqual(report['indexed'], 0)
                self.assertEqual([w['source'] for w in report['warnings']], ['unsupported.md'])
                self.assertEqual(self.records(), [])

    def test_yaml_null_and_list_values_respect_record_validation(self):
        source = self.vault / 'invalid.md'
        for field in ('id', 'kind', 'status', 'project', 'updated_at', 'revision', 'visibility', 'facts', 'supersedes'):
            for value in ('', '[public, internal]', '\n  - public\n  - internal'):
                # Supersedes explicitly accepts a sequence of record IDs.
                if field == 'supersedes' and value:
                    continue
                # An empty optional text field is an unset one, see the next test.
                if field in ('kind', 'status', 'project', 'updated_at') and not value:
                    continue
                with self.subTest(field=field, value=value):
                    source.write_text('---\n' + field + ': ' + value +
                                      '\n---\nNebula calibration invalid metadata.\n', encoding='utf-8')
                    report = self.engine.sync()
                    self.assertEqual(report['status'], 'degraded', report)
                    self.assertEqual(report['indexed'], 0)
                    self.assertEqual(len(report['warnings']), 1)
                    self.assertEqual(self.engine.store.snapshot_context()['records'], [])

    def test_empty_optional_text_fields_are_read_as_unset(self):
        # An Obsidian template leaves every property the user did not fill in as "project:".
        source = self.vault / 'template.md'
        headers = [field + ':' for field in ('kind', 'status', 'project', 'updated_at')]
        headers += ['\n'.join(headers), 'project: null\nstatus: null', '{"kind": null, "project": null}']
        for header in headers:
            with self.subTest(header=header):
                source.write_text('---\n' + header + '\n---\nNebula calibration template note.\n', encoding='utf-8')
                report = self.engine.sync()
                self.assertEqual((report['status'], report['indexed'], report['warnings']), ('succeeded', 1, []))
                record, = self.engine.store.retrieve('Nebula calibration')['records']
                self.assertEqual((record['source'], record['kind']), ('template.md', 'note'))
                for field in ('status', 'project', 'updated_at'):
                    self.assertNotIn(field, record)

    def test_empty_fields_fall_back_like_missing_ones(self):
        (self.vault / 'work').mkdir()
        (self.vault / '.beyin-projects.json').write_text('{"folders": {"work": "nebula"}}', encoding='utf-8')
        (self.vault / 'work/template.md').write_text(
            '---\nproject:\nupdated_at:\nupdated: 2026-12-20\n---\nNebula calibration template note.\n', encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        record, = self.records()
        self.assertEqual((record['source'], record['updated_at']), ('work/template.md', '2026-12-20'))

    def test_task_with_an_empty_project_can_be_updated_but_not_given_one(self):
        path = self.vault / 'task.md'
        path.write_text('---\nid: t-1\nkind: task\nrevision: 1\nstatus: active\nproject:\n---\nNebula task.\n',
                        encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.assertEqual(self.engine.update_task('t-1', 1, {'status': 'done'})['status'], 'done')
        before = path.read_bytes()
        for field in ('project', 'updated_at'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field + ' must be a string'):
                self.engine.update_task('t-1', 2, {field: None})
        self.assertEqual(path.read_bytes(), before)

    def test_update_task_refuses_visibility_change_when_privacy_alias_keeps_it_private(self):
        for name, header in (('alias', 'private: true'), ('tag', 'tags: [private]')):
            with self.subTest(name=name):
                path = self.vault / f'{name}.md'
                path.write_text(
                    f'---\nid: {name}\nkind: task\nstatus: active\nowner: ali\n{header}\n---\nbody\n',
                    encoding='utf-8',
                )
        plain = self.vault / 'plain_priv.md'
        plain.write_text(
            '---\nid: plain_priv\nkind: task\nstatus: active\nowner: ali\nvisibility: private\n---\nbody\n',
            encoding='utf-8',
        )
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        for name in ('alias', 'tag'):
            with self.subTest(name=name):
                path = self.vault / f'{name}.md'
                before = path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'another privacy field or tag'):
                    self.engine.update_task(name, 1, {'visibility': 'internal'})
                self.assertEqual(path.read_bytes(), before)
        updated = self.engine.update_task('plain_priv', 1, {'visibility': 'internal'})
        self.assertEqual(updated['visibility'], 'internal')

    def test_block_list_vault_sync_and_context_cli_succeed(self):
        (self.vault / 'plain.md').write_text('Nebula calibration plain note.\n', encoding='utf-8')
        (self.vault / 'flow.md').write_text('---\ntags: [nebula, calibration]\n---\nNebula calibration flow note.\n', encoding='utf-8')
        (self.vault / 'block.md').write_text('---\ntags:\n  - nebula\n  - "calibration"\ntitle:\n---\nNebula calibration block note.\n', encoding='utf-8')
        for command in (('sync',), ('context', 'Nebula calibration')):
            result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
                                     '--vault', str(self.vault), '--state', str(self.state), *command],
                                    capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            if command[0] == 'sync':
                self.assertEqual(output['status'], 'succeeded')
                self.assertEqual(output['indexed'], 3)
                self.assertEqual(output['warnings'], [])
            else:
                self.assertEqual({record['source'] for record in output['records']}, {'plain.md', 'flow.md', 'block.md'})
                self.assertFalse(output['abstained'])

    def test_block_list_task_update_moves_only_changed_lines_and_preserves_body(self):
        for label, newline in (('LF', '\n'), ('CRLF', '\r\n')):
            with self.subTest(newline=label):
                self._assert_block_list_task_update(newline)

    def _assert_block_list_task_update(self, newline):
        body = '# Nebula calibration\n\n- Keep exact prose.\n  Unicode: ölçüm 🔭\n'.replace('\n', newline)
        header = ('id: yaml-task\nkind: task\nrevision: 1\nproject: nebula\nstatus: active\n'
                  'tags:\n  - a\n  - "b c"\naliases: ["Foo, Bar", \'baz\']\ntitle:')
        source = self.vault / 'task.md'
        # Write exact bytes so the newline style is the one under test on every platform.
        source.write_bytes(('---\n' + header + '\n---\n').replace('\n', newline).encode('utf-8') + body.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        original, parsed_body = self.module.parse(source.read_bytes().decode('utf-8'))
        self.assertEqual(parsed_body, body)
        before = source.read_bytes()
        revision = self.records()[0]['revision']
        for field in ('status', 'visibility'):
            for value in (None, ['waiting']):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        self.engine.update_task('yaml-task', revision, {field: value})
                    self.assertEqual(source.read_bytes(), before)
        updated = self.engine.update_task('yaml-task', revision, {'status': 'waiting'})
        expected = dict(original, status='waiting', revision=revision + 1)
        rendered = source.read_bytes().decode('utf-8')
        self.assertEqual(self.module.parse(rendered), (expected, body))
        self.assertEqual(rendered, before.decode('utf-8').replace('status: active', 'status: "waiting"')
                         .replace('revision: 1', 'revision: %d' % (revision + 1)))
        for key, value in expected.items():
            self.assertEqual(updated[key], value)
        source.unlink()
        self.engine.sync()

    def test_task_update_keeps_the_persons_comments_bom_and_line_endings(self):
        header = ('---\n# belgeler Drive klasöründe\nid: teklif\nkind: task\nrevision: 1\nproject:\nstatus: active  # cuma sor\n  # ya da pazartesi\n'
                  "owner: 'ben # biz'  # Ayşe devralacak\ntags:\n  - iş\n  - teklif\nfacts:\n  kira: 5  # aylık\n  yer: Ankara\n---\n")
        body = '# Teklif\n\nMetin.\n'
        source = self.vault / 'teklif.md'
        for bom, newline in (('', '\n'), ('\ufeff', '\r\n')):
            with self.subTest(newline=newline):
                source.write_bytes((bom + header + body).replace('\n', newline).encode('utf-8'))
                self.engine.sync()
                with self.engine.store._connect() as db:
                    revision = json.loads(db.execute("SELECT payload FROM records WHERE id='teklif'").fetchone()[0])['revision']
                self.engine.update_task('teklif', revision, {
                    'owner': 'Ayşe', 'status': 'waiting', 'project': 'nebula', 'due_at': '2027-01-15',
                    'facts': {'kira': 6, 'yer': 'Ankara', 'kat': 2}})
                expected = header
                for old, new in (("owner: 'ben # biz'", 'owner: "Ayşe"'), ('status: active', 'status: "waiting"'),
                                 ('project:\n', 'project: "nebula"\n'), ('kira: 5', 'kira: 6'),
                                 ('revision: 1', 'revision: %d' % (revision + 1)),
                                 ('  yer: Ankara\n', '  yer: Ankara\n  kat: 2\ndue_at: "2027-01-15"\n')):
                    expected = expected.replace(old, new)
                self.assertEqual(source.read_bytes().decode('utf-8'), (bom + expected + body).replace('\n', newline))

    def test_a_blank_line_or_comment_inside_a_header_list_does_not_keep_the_note_out(self):
        """Obsidian reads these headers, and the same line between two properties was already fine."""
        plain = self.module.parse('---\naliases:\n  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a\n---\nm\n')
        for gap in ('\n', '  \n', '# eski\n', '  # eski\n', '\n# eski\n\n'):
            for text in (f'aliases:\n{gap}  - Kira\n  - Ev sahibi\nfacts:\n  kira: 5\n  yer: Ankara\ntitle: a',
                         f'aliases:\n  - Kira\n{gap}  - Ev sahibi\nfacts:\n  kira: 5\n{gap}  yer: Ankara\ntitle: a',
                         f'aliases:\n- Kira\n{gap}- Ev sahibi\n{gap}facts:\n{gap}  kira: 5\n  yer: Ankara\n{gap}title: a'):
                with self.subTest(text=text):
                    self.assertEqual(self.module.parse(f'---\n{text}\n---\nm\n'), plain)
        self.assertEqual(self.module.parse('---\nproje:\n\n# yok\ntitle: a\n---\nm\n')[0], {'proje': None, 'title': 'a'})
        # The gap opens no way around the other rules, and the reported line is the wrong one.
        for text, line in (('tags:\n  - a\n\n    - b', 5), ('facts:\n  a: 1\n  # x\n  - b', 5), ('tags:\n  # x\n\t- a', 4),
                           ('kişisel:\n  # x\n  - yalnız ben', 2)):
            with self.subTest(refused=text), self.assertRaisesRegex(ValueError, f'line {line}\\b'):
                self.module.parse(f'---\n{text}\n---\nm\n')

    def test_a_private_hashtag_below_tags_without_a_dash_still_keeps_the_note_out(self):
        for lines in ('tags:\n  #gizli\n  #sağlık', 'tags:\n  - sağlık\n  #gizli', 'tags:\n#gizli\n  - sağlık', 'etiketler:\n  #özel',
                      'tags:\n  #iş #özel', 'tags:\n  #kişisel #özel', 'tags:\n  - sağlık\n  #ÖZEL #iş'):
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, 'private'):
                self.module.parse(f'---\n{lines}\n---\nm\n')
        for lines in ('tags:\n  #iş\n  - ev', 'tags:\n  - ev\n  # gizli değil', 'tags:\n  #iş #okul\n  - ev',
                      'tags:\n  #kişisel #günlük\n  - ev', 'tags:\n  #kişisel\n  - ev', 'tags:\n  #personal\n  - ev',
                      'visibility: internal\ntags:\n  #gizli\n  - ev'):
            with self.subTest(lines=lines):
                self.assertEqual(self.module.parse(f'---\n{lines}\n---\nm\n')[0]['tags'], ['ev'])

    def test_a_change_keeps_the_comments_and_blank_lines_inside_a_header_list(self):
        text = ('---\ntags:\n  - iş\n\n  # eski\n  - teklif\nfacts:\n  # Drive\n  kira: 5  # aylık\n\n  yer: Ankara\n'
                'status: active\n---\nm\n')
        metadata, body = self.module.parse(text)
        rewrite = lambda **changes: self.module.rewrite_header(text, body, dict(metadata, **changes)) + body
        self.assertEqual(rewrite(status='waiting'), text.replace('active', '"waiting"'))
        self.assertEqual(rewrite(facts={'kira': 6, 'yer': 'Ankara', 'kat': 2}),
                         text.replace('kira: 5', 'kira: 6').replace('Ankara\n', 'Ankara\n  kat: 2\n'))
        self.assertEqual(rewrite(tags=['yeni']),
                         text.replace('tags:\n  - iş\n\n  # eski\n  - teklif\n', 'tags: ["yeni"]\n  # eski\n'))

    def test_a_field_that_goes_takes_only_its_own_lines(self):
        note = "---\nid: %s\nkind: task\nstatus: %s\nowner: 'Ayla'  # ev\n%stags:\n- iş\n\n- ev\nrevision: %d\n---\nZirkon.\n"
        for id, newline in (('fatura', '\n'), ('kira', '\r\n')):
            source = self.vault / (id + '.md')
            source.write_bytes((note % (id, 'done', 'completed_at: 2026-12-20\n', 1)).replace('\n', newline).encode('utf-8'))
            self.engine.sync()
            self.engine.update_task(id, 1, {'status': 'active'})
            self.assertEqual(source.read_bytes().decode('utf-8'),
                             (note % (id, '"active"', '', 2)).replace('\n', newline))
        text = '---\ntitle: a\neski:\n- b\n\n- c\nharita:\n  d: 1\nözet: |\n  # e\n# not\nowner: f\n---\nmetin\n'
        metadata, body = self.module.parse(text)
        self.assertEqual(self.module.rewrite_header(text, body, {'title': 'a', 'owner': 'f'}),
                         '---\ntitle: a\n# not\nowner: f\n---\n')
        with self.assertRaisesRegex(ValueError, '# comments'):  # its own comment
            text = text.replace('- c', '- c\n# g\n- h')
            self.module.rewrite_header(text, body, {'title': 'a', 'owner': 'f'})

    def test_a_rewritten_header_never_reads_more_open(self):
        for lines, changes in (('Visibility: private\ntitle: Kira', {'visibility': 'internal'}),
                               ('gizli: evet\ntitle: Kira', {'title': 'Yeni'}),
                               ('visibility: Private\ntitle: Kira', {'visibility': 'private', 'title': 'Yeni'}),
                               ('trusted: hayır\ntitle: Kira', {'title': 'Yeni', 'facts': {'a': 1}})):
            with self.subTest(lines=lines):
                text = '---\n' + lines + '\n---\nmetin\n'
                metadata, body = self.module.parse(text)
                wanted = dict(metadata, **changes)
                header = self.module.rewrite_header(text, body, wanted)
                self.assertEqual(self.module.parse(header + body), self.module.parse(self.module.render(wanted, body)))

    def test_comments_that_cannot_stay_refuse_the_change(self):
        for lines, changes in (('Visibility: private  # aile\ntitle: Kira', {'visibility': 'internal'}),
                               ('title: Kira\ntags: ev  # tek etiket', {'tags': ['ev', 'iş']})):
            text = '---\n' + lines + '\n---\nmetin\n'
            metadata, body = self.module.parse(text)
            with self.subTest(lines=lines), self.assertRaisesRegex(ValueError, '# comments'):
                self.module.rewrite_header(text, body, dict(metadata, **changes))
        text = '---\nfacts:\n  rent: 15 # aylık\n  city: Bursa # yeni\naçıklama: |\n  # Plan\n  bekle\n---\nmetin\n'
        metadata, body = self.module.parse(text)
        with self.assertRaisesRegex(ValueError, '# comments'):  # the comment of a field that goes
            self.module.rewrite_header(text, body, dict(metadata, facts={'rent': 17}))
        header = self.module.rewrite_header(text, body, dict(metadata, facts={'rent': 17, 'city': 'Bursa'}))
        self.assertIn('  rent: 17 # aylık\n  city: Bursa # yeni\n', header)
        header = self.module.rewrite_header(text, body, dict(metadata, **{'açıklama': 'kısa'}))  # its # is text
        self.assertIn('  city: Bursa # yeni\naçıklama: "kısa"\n---\n', header)
        text = '---\n# sözleşme 2027\ntags:\n- a\n- b\ntitle: Kira\n---\nmetin\n'  # a list without indentation
        metadata, body = self.module.parse(text)
        self.assertEqual(self.module.rewrite_header(text, body, dict(metadata, tags=['c'])),
                         '---\n# sözleşme 2027\ntags: ["c"]\ntitle: Kira\n---\n')

    def test_a_text_block_of_several_paragraphs_moves_as_one(self):
        for marker in ('|', '|-', '>-'):
            for gap, above in (('', ''), ('\n', '# üst yorum\n')):
                with self.subTest(marker=marker, above=above):
                    text = (f'---\nid: t2\nkind: task\nnext_action: {marker}\n  İlk paragraf\n\n  # blok içi metin\n\n'
                            f'  Son paragraf\n{gap}{above}status: open\n---\nGövde\n')
                    metadata, body = self.module.parse(text)
                    self.assertEqual(self.module.rewrite_header(text, body, dict(metadata, next_action='Yeni')),
                                     f'---\nid: t2\nkind: task\nnext_action: "Yeni"\n{gap}{above}status: open\n---\n')
                    del metadata['next_action']
                    self.assertEqual(self.module.rewrite_header(text, body, metadata),
                                     f'---\nid: t2\nkind: task\n{gap}{above}status: open\n---\n')

    def test_receipt_has_immutable_iso_created_at(self):
        self.write()
        self.engine.sync()
        receipt = self.engine.receipt('dated-receipt', 'Synthetic dated evidence.', ['notes/task.md'], 'codex')
        path = self.vault / receipt['source']
        original = path.read_bytes()
        frontmatter = path.read_text(encoding='utf-8').split('---', 2)[1]
        metadata = json.loads(frontmatter)
        self.assertIn('created_at', metadata)
        timestamp = datetime.fromisoformat(metadata['created_at'].replace('Z', '+00:00'))
        self.assertIsNotNone(timestamp.tzinfo)
        self.assertEqual(receipt, self.engine.receipt('dated-receipt', 'Synthetic dated evidence.', ['notes/task.md'], 'claude'))
        self.assertEqual(path.read_bytes(), original)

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
        plain.write_text('# Synthetic observatory note\nNebula observatory uses violet calibration.\n', encoding='utf-8')
        fact = self.vault / 'fact.md'
        fact.write_text('---\n' + json.dumps({'id': 'statusless-fact', 'kind': 'fact', 'project': 'nebula', 'visibility': 'internal'}) +
                        '\n---\nNebula spectroscope owner is Synthetic Reviewer.\n', encoding='utf-8')
        self.write('notes/done.md', id='done-task', status='done')
        self.engine.sync()
        snapshot = self.engine.store.snapshot_context(audience='internal', budget_chars=8000, limit=5)
        self.assertEqual({r['source'] for r in snapshot['records']}, {'observatory.md', 'fact.md'})
        self.assertNotIn('done-task', [r['id'] for r in snapshot['records']])
        self.assertIn('violet calibration', json.dumps(snapshot))
        self.assertIn('Synthetic Reviewer', json.dumps(snapshot))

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
        replace = os.replace
        def interrupt(src, dst):
            if Path(dst).resolve() == path.resolve():
                raise OSError('interrupted')
            replace(src, dst)
        with patch.object(os, 'replace', side_effect=interrupt):
            with self.assertRaisesRegex(OSError, 'interrupted'):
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
        real_replace = os.replace
        def fail_source(src, dst, *args, **kwargs):
            if Path(dst).resolve() == path.resolve():
                raise OSError('Synthetic source replace failure')
            return real_replace(src, dst, *args, **kwargs)
        with patch.object(self.module.os, 'replace', side_effect=fail_source):
            with self.assertRaises(OSError):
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
        real_replace = os.replace
        def fail_source(src, dst, *args, **kwargs):
            if Path(dst).resolve() == path.resolve():
                raise OSError('Synthetic source replace failure')
            return real_replace(src, dst, *args, **kwargs)
        with patch.object(self.module.os, 'replace', side_effect=fail_source):
            with self.assertRaises(OSError):
                self.engine.update_task('nebula-task', 1, {'status': 'waiting'})
        self.write(body='Nebula calibration manual source revision wins.\n', revision=2, status='done')
        manual = path.read_bytes()
        report = self.engine.sync()
        self.assertTrue(report['conflicts'])
        self.assertEqual(path.read_bytes(), manual)
        self.assertNotEqual(self.records()[0]['status'], 'waiting')

    def test_utf8_bom_frontmatter_preserves_visibility_and_metadata(self):
        """BOM-prefixed markdown files parse frontmatter cleanly without leaking private visibility."""
        source = self.vault / 'private_bom.md'
        body = 'Nebula calibration secret private content.\n'
        content = '\ufeff---\nvisibility: private\nid: secret-note\nproject: nebula\n---\n' + body
        source.write_bytes(content.encode('utf-8'))
        metadata, parsed_body = self.module.parse(source.read_text(encoding='utf-8'))
        self.assertEqual(metadata.get('visibility'), 'private')
        self.assertEqual(metadata.get('id'), 'secret-note')
        self.assertEqual(parsed_body, body)
        report = self.engine.sync()
        self.assertEqual(report['status'], 'succeeded')
        # Private records are not leaked to default internal audience
        self.assertEqual(len(self.records(audience='internal')), 0)
        # But are visible when explicitly querying private audience
        private_records = self.records(audience='private')
        self.assertEqual(len(private_records), 1)
        self.assertEqual(private_records[0].get('visibility'), 'private')


class ReceiptStateResetTest(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-receipt-reset-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/task.md').write_text('# Task\nInitial work item.\n', encoding='utf-8')
        from beyin_v3 import ReceiptConflict
        self.ReceiptConflict = ReceiptConflict
        self._hash = self.module._hash

    def test_receipt_submission_after_state_reset_does_not_deadlock(self):
        """State reset or multi-device vault sync must not cause receipt projection deadlock."""
        state1 = self.root / 'state1'
        engine1 = self.module.SyncEngine(self.vault, state1)
        engine1.sync()
        engine1.receipt('event-1', 'Initial calibration completed.', ['notes/task.md'], 'codex', session='s1')

        outcomes1 = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        self.assertIn('Initial calibration completed.', outcomes1)

        # Simulate state reset (wiped cache, new machine, Obsidian Sync)
        state2 = self.root / 'state2'
        engine2 = self.module.SyncEngine(self.vault, state2)
        engine2.sync()

        res = engine2.receipt('event-2', 'Second phase verified.', ['notes/task.md'], 'codex', session='s2')
        self.assertEqual(res['status'], 'succeeded')

        outcomes2 = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        self.assertIn('Initial calibration completed.', outcomes2)
        self.assertIn('Second phase verified.', outcomes2)

    def test_event_id_reused_on_another_device_is_reported(self):
        # #205: two devices write the same event_id; the merge keeps the other device's file.
        other = self.root / 'other'
        (other / 'notes').mkdir(parents=True)
        (other / 'notes/task.md').write_text('# Task\nInitial work item.\n', encoding='utf-8')
        here = self.module.SyncEngine(self.vault, self.root / 'state-here')
        there = self.module.SyncEngine(other, self.root / 'state-there')
        mine = here.receipt('shared-topic', 'Calibration done here.', ['notes/task.md'], 'codex')
        there.receipt('shared-topic', 'Calibration done there.', ['notes/task.md'], 'claude')
        source = self.vault / mine['source']
        own = source.read_bytes()
        source.unlink()
        source.write_bytes((other / mine['source']).read_bytes())
        report = here.sync()
        self.assertEqual(report['status'], 'conflict')
        self.assertIn(mine['source'], [c.get('source') for c in report['conflicts']])
        source.unlink()
        source.write_bytes(own)
        report = here.sync()
        self.assertNotIn(mine['source'], [c.get('source') for c in report['conflicts']])

    def test_receipt_divergence_does_not_fail_unrelated_writes(self):
        # #210 review: another receipt's divergence must not turn a completed, unrelated write into an exception.
        other = self.root / 'other'
        (other / 'notes').mkdir(parents=True)
        (other / 'notes/task.md').write_text('# Task\nInitial work item.\n', encoding='utf-8')
        (self.vault / 'notes/work.md').write_text('---\n' + json.dumps(
            {'id': 'work-task', 'kind': 'task', 'project': 'nebula', 'revision': 1, 'status': 'active',
             'visibility': 'internal'}) + '\n---\nNebula work.\n', encoding='utf-8')
        here = self.module.SyncEngine(self.vault, self.root / 'state-here')
        there = self.module.SyncEngine(other, self.root / 'state-there')
        mine = here.receipt('shared-topic', 'Calibration done here.', ['notes/task.md'], 'codex')
        there.receipt('shared-topic', 'Calibration done there.', ['notes/task.md'], 'claude')
        source = self.vault / mine['source']
        source.unlink()
        source.write_bytes((other / mine['source']).read_bytes())
        self.assertEqual(here.receipt('independent-event', 'Unrelated work.', ['notes/task.md'], 'codex')['status'],
                         'succeeded')
        self.assertEqual(here.update_task('work-task', 1, {'status': 'waiting'})['revision'], 2)
        report = here.sync()
        self.assertEqual(report['status'], 'conflict')
        self.assertIn(mine['source'], [c.get('source') for c in report['conflicts']])

    def test_receipt_with_whitespace_and_newlines_recovers_cleanly(self):
        """Review Point 1 & 2: Summaries with trailing newlines or spaces must not cause false event id collision."""
        summaries = ['Done.\n', '  Done.', 'Line1\nLine2  ']
        for i, s in enumerate(summaries):
            state1 = self.root / f'ws_state1_{i}'
            engine1 = self.module.SyncEngine(self.vault, state1)
            engine1.sync()
            eid = f'event-ws-{i}'
            engine1.receipt(eid, s, ['notes/task.md'], 'codex', session=f's{i}')

            # Reset state and re-sync
            state2 = self.root / f'ws_state2_{i}'
            engine2 = self.module.SyncEngine(self.vault, state2)
            report = engine2.sync()
            self.assertEqual(report['conflicts'], [])

            # Reasserting same receipt on reset state must succeed without conflict
            res = engine2.receipt(eid, s, ['notes/task.md'], 'codex', session=f's{i}')
            self.assertEqual(res['status'], 'succeeded')

            # Following with another receipt must succeed without projection conflict
            res_next = engine2.receipt(f'event-next-{i}', 'Next step.', ['notes/task.md'], 'codex', session=f's{i}')
            self.assertEqual(res_next['status'], 'succeeded')

    def test_receipt_validation_reports_warnings(self):
        """Review Point 4: At-rest receipt files with bad filename hash, harness or refs report warnings."""
        state = self.root / 'state_val'
        engine = self.module.SyncEngine(self.vault, state)
        engine.sync()

        receipts_dir = self.vault / 'receipts'
        receipts_dir.mkdir(exist_ok=True)

        # 1. Filename does not match hash of event_id
        bad_hash_file = receipts_dir / f'{self._hash("another-event")}.md'
        bad_hash_file.write_text('---\n{"kind": "receipt", "event_id": "ev-1", "refs": ["notes/task.md"], "harness": "codex"}\n---\nSummary\n', encoding='utf-8')

        # 2. Invalid harness
        harness_eid = 'ev-bad-harness'
        bad_harness_file = receipts_dir / f'{self._hash(harness_eid)}.md'
        bad_harness_file.write_text(f'---\n{{"kind": "receipt", "event_id": "{harness_eid}", "refs": ["notes/task.md"], "harness": "unsupported"}}\n---\nSummary\n', encoding='utf-8')

        # 3. Missing refs
        refs_eid = 'ev-bad-refs'
        bad_refs_file = receipts_dir / f'{self._hash(refs_eid)}.md'
        bad_refs_file.write_text(f'---\n{{"kind": "receipt", "event_id": "{refs_eid}", "refs": [], "harness": "codex"}}\n---\nSummary\n', encoding='utf-8')

        report = engine.sync()
        warn_sources = {w['source'] for w in report['warnings']}
        self.assertIn(f'receipts/{self._hash("another-event")}.md', warn_sources)
        self.assertIn(f'receipts/{self._hash(harness_eid)}.md', warn_sources)
        self.assertIn(f'receipts/{self._hash(refs_eid)}.md', warn_sources)

    def test_existing_receipt_reassertion_after_state_reset(self):
        """Calling receipt() on an existing receipt after state reset must not trigger false source change conflict."""
        state1 = self.root / 'state_reassert1'
        engine1 = self.module.SyncEngine(self.vault, state1)
        engine1.sync()
        engine1.receipt('event-1', 'Initial calibration completed.', ['notes/task.md'], 'codex', session='s1')

        state2 = self.root / 'state_reassert2'
        engine2 = self.module.SyncEngine(self.vault, state2)
        engine2.sync()

        res = engine2.receipt('event-1', 'Initial calibration completed.', ['notes/task.md'], 'codex', session='s1')
        self.assertEqual(res['status'], 'succeeded')

    def test_direct_receipt_call_without_prior_sync_recovers_receipt(self):
        """Calling receipt() before sync() on fresh state must recover on-disk receipt without conflict."""
        state1 = self.root / 'state_direct1'
        engine1 = self.module.SyncEngine(self.vault, state1)
        engine1.sync()
        engine1.receipt('event-1', 'Initial calibration completed.', ['notes/task.md'], 'codex', session='s1')

        state3 = self.root / 'state_direct3'
        engine3 = self.module.SyncEngine(self.vault, state3)
        res = engine3.receipt('event-1', 'Initial calibration completed.', ['notes/task.md'], 'codex', session='s1')
        self.assertEqual(res['status'], 'succeeded')

    def test_manual_receipt_tampering_still_fails(self):
        """Genuine manual tampering with receipt content must still raise ReceiptConflict."""
        state1 = self.root / 'state_tamper1'
        engine1 = self.module.SyncEngine(self.vault, state1)
        engine1.sync()
        res1 = engine1.receipt('event-1', 'Original text.', ['notes/task.md'], 'codex', session='s1')

        receipt_file = self.vault / res1['source']
        receipt_file.write_text(receipt_file.read_text(encoding='utf-8').replace('Original text.', 'Tampered text.'), encoding='utf-8')

        state2 = self.root / 'state_tamper2'
        engine2 = self.module.SyncEngine(self.vault, state2)
        with self.assertRaises(self.ReceiptConflict):
            engine2.receipt('event-1', 'Original text.', ['notes/task.md'], 'codex', session='s1')

    def test_receipts_symlink_rejected(self):
        """Review Point 3: A symlinked receipts/ directory or file inside must be rejected and not projected."""
        outside = self.root / 'outside'
        outside.mkdir()
        secret_receipt = outside / f'{self._hash("ev-symlink")}.md'
        secret_receipt.write_text(f'---\n{{"kind": "receipt", "event_id": "ev-symlink", "refs": ["notes/task.md"], "harness": "codex"}}\n---\nSecret Outside Content\n', encoding='utf-8')
        engine = self.module.SyncEngine(self.vault, self.root / 'state_sym')
        outcomes = self.vault / 'knowledge/v3/outcomes.md'
        (self.vault / 'receipts').mkdir()
        file_link = self.vault / 'receipts' / secret_receipt.name
        try:
            file_link.symlink_to(secret_receipt)
        except OSError:
            self.skipTest('Symlink creation not permitted')
        report = engine.sync()
        self.assertIn(f'receipts/{secret_receipt.name}', {w['source'] for w in report['warnings']})
        self.assertFalse(outcomes.exists())
        file_link.unlink()
        (self.vault / 'receipts').rmdir()
        (self.vault / 'receipts').symlink_to(outside, target_is_directory=True)
        report = engine.sync()
        self.assertIn('receipts', {w['source'] for w in report['warnings']})
        self.assertFalse(outcomes.exists())

    def test_carriage_return_summary_does_not_block_later_receipts(self):
        """Windows CRLF summaries are written, read back and recovered byte-exact, never as a journal collision."""
        engine = self.module.SyncEngine(self.vault, self.root / 'state_cr1')
        engine.sync()
        summaries = {'event-crlf': 'Line1\r\nLine2', 'event-cr': 'Done.\r'}
        for event_id, summary in summaries.items():
            self.assertEqual(engine.receipt(event_id, summary, ['notes/task.md'], 'codex')['status'], 'succeeded')
        self.assertEqual(engine.receipt('event-after-cr', 'Next.', ['notes/task.md'], 'codex')['status'], 'succeeded')
        self.assertEqual(engine.sync()['conflicts'], [])
        reset = self.module.SyncEngine(self.vault, self.root / 'state_cr2')
        self.assertEqual(reset.sync()['conflicts'], [])
        for event_id, summary in summaries.items():
            self.assertEqual(reset.receipt(event_id, summary, ['notes/task.md'], 'codex')['status'], 'succeeded')
        self.assertEqual(reset.receipt('event-after-reset', 'Later.', ['notes/task.md'], 'codex')['status'], 'succeeded')

    def test_renamed_ref_does_not_degrade_sync_or_block_recovery(self):
        """Refs were valid at write time; a later rename must not warn on every sync or break recovery."""
        (self.vault / 'notes/old.md').write_text('# Old\n', encoding='utf-8')
        engine = self.module.SyncEngine(self.vault, self.root / 'state_ref1')
        engine.sync()
        engine.receipt('event-old', 'Worked on old note.', ['notes/old.md'], 'codex')
        (self.vault / 'notes/old.md').rename(self.vault / 'notes/renamed.md')
        self.assertEqual(engine.sync()['status'], 'succeeded')
        reset = self.module.SyncEngine(self.vault, self.root / 'state_ref2')
        self.assertEqual(reset.sync()['conflicts'], [])
        self.assertEqual(reset.receipt('event-new', 'After reset.', ['notes/task.md'], 'codex')['status'], 'succeeded')

    @unittest.skipUnless(os.name == 'nt', 'only Windows has drive-relative and root-relative paths')
    def test_new_receipt_refuses_a_ref_bound_to_a_drive(self):
        """#1497: C:note.md and \\folder\\note.md are not absolute to Path, but mean nothing on another machine."""
        engine = self.module.SyncEngine(self.vault, self.root / 'state_drive')
        engine.sync()
        drive = self.vault.drive
        for ref in (drive + 'notes/task.md', drive.lower() + 'notes\\task.md',
                    str(self.vault / 'notes/task.md')[len(drive):]):
            with self.subTest(ref=ref):
                with self.assertRaisesRegex(ValueError, 'without a drive letter or a leading slash'):
                    engine.receipt('event ' + ref, 'Work done.', ['notes/task.md', ref], 'codex')
                self.assertEqual(list(self.vault.glob('receipts/*')), [])
                self.assertEqual(list(engine.journal.iterdir()), [])
        self.assertEqual(engine.receipt('event-drive', 'Work done.', ['notes/task.md'], 'codex')['status'], 'succeeded')

    @unittest.skipIf(os.name == 'nt', 'C:note.md is an ordinary file name only outside Windows')
    def test_new_receipt_accepts_a_colon_in_a_posix_file_name(self):
        (self.vault / 'C:note.md').write_text('# Colon\n', encoding='utf-8')
        engine = self.module.SyncEngine(self.vault, self.root / 'state_colon')
        source = engine.receipt('event-colon', 'Work done.', ['C:note.md'], 'codex')['source']
        metadata, _ = self.module.parse((self.vault / source).read_text(encoding='utf-8'))
        self.assertEqual(metadata['refs'], ['C:note.md'])

    def test_stored_receipt_with_a_drive_relative_ref_still_syncs_recovers_and_replays(self):
        """#1497: only new receipts are refused; one an older version wrote or left unfinished is never dropped."""
        ref = (self.vault.drive or 'C:') + 'notes/task.md'
        if os.name != 'nt':
            (self.vault / ref).parent.mkdir()
            (self.vault / ref).write_text('# Colon\n', encoding='utf-8')
        engine = self.module.SyncEngine(self.vault, self.root / 'state_legacy')
        engine.sync()
        events = {name: {'event_id': name, 'summary': f'Legacy {name}.', 'refs': [ref], 'harness': 'codex',
                         'created_at': '2026-12-01T10:00:00+00:00'} for name in ('stored', 'interrupted')}
        sources = {name: f'receipts/{self._hash(name)}.md' for name in events}
        (self.vault / 'receipts').mkdir()
        stored = self.vault / sources['stored']
        stored.write_bytes(self.module.render_receipt(events['stored']).encode('utf-8'))
        intent = {'source': sources['interrupted'], 'old_hash': None, 'kind': 'receipt',
                  'content': self.module.render_receipt(events['interrupted']), 'event': events['interrupted']}
        (engine.journal / (self._hash(intent['source']) + '.json')).write_text(json.dumps(intent), encoding='utf-8')
        before = stored.read_bytes()
        with self.assertRaisesRegex(ValueError, 'pending source operation'):  # sync first, not "bad ref"
            engine.receipt('interrupted', 'Legacy interrupted.', [ref], 'codex')
        for current in (engine, self.module.SyncEngine(self.vault, self.root / 'state_legacy_reset')):
            report = current.sync()
            self.assertEqual((report['status'], report['conflicts'], report['warnings']), ('succeeded', [], []))
            with current.store._connect() as db:
                rows = {row[0]: json.loads(row[1])['refs'] for row in db.execute('SELECT id, payload FROM receipts')}
            self.assertEqual(rows, {'stored': [ref], 'interrupted': [ref]})
            for name in events:
                self.assertEqual(current.receipt(name, f'Legacy {name}.', [ref], 'codex')['status'], 'succeeded')
        self.assertEqual(list(engine.journal.glob('*.json')), [])
        self.assertEqual(stored.read_bytes(), before)

    def test_malformed_receipt_metadata_is_reported_not_fatal(self):
        """Disk metadata is untrusted: bad created_at or session is a warning, never a crash or a new path."""
        engine = self.module.SyncEngine(self.vault, self.root / 'state_meta')
        engine.sync()
        receipts_dir = self.vault / 'receipts'
        receipts_dir.mkdir()
        bad = {'ev-int-date': {'created_at': 5}, 'ev-slash-date': {'created_at': '2026/09/24T10:00:00'},
               'ev-dots-date': {'created_at': '../../evil'}, 'ev-bad-session': {'session': '../x'}}
        for event_id, extra in bad.items():
            metadata = dict({'kind': 'receipt', 'event_id': event_id, 'harness': 'codex', 'refs': ['notes/task.md']}, **extra)
            (receipts_dir / f'{self._hash(event_id)}.md').write_text(self.module.render(metadata, 'Crafted.\n'), encoding='utf-8')
        report = engine.sync()
        self.assertEqual({w['source'] for w in report['warnings']}, {f'receipts/{self._hash(e)}.md' for e in bad})
        self.assertEqual(engine.receipt('event-ok', 'Still writable.', ['notes/task.md'], 'codex')['status'], 'succeeded')
        self.assertFalse((self.vault / 'daily/v3/2026').exists())

    def test_non_receipt_files_in_receipts_dir_are_ignored(self):
        """Human notes and V2 historical files under receipts/ were never indexed and must not degrade sync."""
        (self.vault / 'receipts').mkdir()
        (self.vault / 'receipts/README.md').write_text('Human note about receipts\n', encoding='utf-8')
        engine = self.module.SyncEngine(self.vault, self.root / 'state_foreign')
        engine.receipt('event-1', 'Done.', ['notes/task.md'], 'codex')
        self.assertEqual(engine.sync()['status'], 'succeeded')

    def test_warm_sync_skips_receipt_scan_until_directory_changes(self):
        """A warm sync stops at one stat of receipts/; any new entry changes its signature and is scanned."""
        engine = self.module.SyncEngine(self.vault, self.root / 'state_warm')
        engine.receipt('event-1', 'First device.', ['notes/task.md'], 'codex')
        receipts_dir = self.vault / 'receipts'
        past = (int(datetime.now().timestamp()) - 60) * 10**9
        os.utime(receipts_dir, ns=(past, past))  # Older than the same-tick window, so the signature is stored.
        self.assertEqual(engine.sync()['status'], 'succeeded')
        crafted = receipts_dir / f'{self._hash("ev-crafted")}.md'
        crafted.write_text('Not a receipt.\n', encoding='utf-8')
        os.utime(receipts_dir, ns=(past, past))  # Same signature: nothing is listed or parsed.
        self.assertEqual(engine.sync()['status'], 'succeeded')
        os.utime(receipts_dir)
        self.assertIn(f'receipts/{crafted.name}', {w['source'] for w in engine.sync()['warnings']})
        crafted.unlink()
        other = self.module.SyncEngine(self.vault, self.root / 'state_warm_other')
        self.assertEqual(other.sync()['conflicts'], [])
        self.assertEqual(other.receipt('event-2', 'Second device.', ['notes/task.md'], 'codex')['status'], 'succeeded')
        self.assertEqual(engine.sync()['conflicts'], [])
        self.assertIn('Second device.', (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8'))

    def test_receipt_hidden_by_unchanged_directory_mtime_heals_on_next_sync(self):
        """Where a filesystem keeps the directory mtime, a missed receipt costs one degraded sync, not a deadlock."""
        engine = self.module.SyncEngine(self.vault, self.root / 'state_heal')
        engine.receipt('event-1', 'First device.', ['notes/task.md'], 'codex')
        receipts_dir = self.vault / 'receipts'
        past = (int(datetime.now().timestamp()) - 60) * 10**9
        os.utime(receipts_dir, ns=(past, past))
        self.assertEqual(engine.sync()['status'], 'succeeded')
        other = self.module.SyncEngine(self.vault, self.root / 'state_heal_other')
        self.assertEqual(other.sync()['conflicts'], [])
        self.assertEqual(other.receipt('event-2', 'Second device.', ['notes/task.md'], 'codex')['status'], 'succeeded')
        os.utime(receipts_dir, ns=(past, past))
        self.assertTrue(any(w.get('kind') == 'receipt_view' for w in engine.sync()['warnings']))
        self.assertEqual(engine.sync()['conflicts'], [])
        self.assertEqual(engine.receipt('event-3', 'Back in step.', ['notes/task.md'], 'codex')['status'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
