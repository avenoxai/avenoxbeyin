"""Opt-in completion contracts of tasks; synthetic vault sources only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, inherited_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse

CLOSING = 'marks a strict task done'


class TaskCompletionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-task-completion-')
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.state = Path(self.tmp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        self.metadata = {'id': 'synthetic-task', 'title': 'Inspect calibration',
                         'owner': 'Synthetic Reviewer', 'status': 'active',
                         'completion_contract': 'strict',
                         'completion_criterion': 'A reviewed calibration result is recorded.'}
        self.task = self.vault / 'tasks/synthetic.md'

    def create(self, **fields):
        return self.engine.task_create('tasks/synthetic.md', 'Inspect calibration.', dict(self.metadata, **fields))

    def other_task(self, ident, status='active', **fields):
        return self.engine.task_create(f'tasks/{ident}.md', 'Another task.',
                                       {'id': ident, 'owner': 'Synthetic Reviewer', 'status': status, **fields})

    def evidence(self, source='notes/result.md'):
        """A note that names every task it can close."""
        result = self.engine.note_create(source, 'Synthetic calibration result reviewed.\nsynthetic-task\ndone-task\n'
                                                 'legacy-task\npreset-task\n', {'kind': 'fact'})
        self.assertEqual(result['status'], 'succeeded')

    def close(self, refs, revision=1, **fields):
        return self.engine.update_task('synthetic-task', revision,
                                       {'status': 'done', 'evidence_refs': refs, **fields})

    def edit_by_hand(self, **fields):
        metadata, body = parse(self.task.read_text(encoding='utf-8'))
        self.task.write_text('---\n' + json.dumps(dict(metadata, **fields)) + '\n---\n' + body, encoding='utf-8')
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def assertRefused(self, message, call, path=None):
        """The change is refused and leaves the task and its history as they were."""
        path = path or self.task
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, message):
            call()
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(len(self.engine.store.history(parse(before.decode('utf-8'))[0]['id'])), 1)

    def doctor(self, start=run_here):
        result = start(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                       self.vault, inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        return report['status'], report['task_completion']

    def assertOneIssue(self, reason, **options):
        status, report = self.doctor(**options)
        self.assertEqual((status, report['strict_issue_count']), ('needs_attention', 1))
        self.assertIn(reason, report['strict_issues'][0]['reason'])
        return report

    def test_strict_create_requires_criterion_and_done_evidence_before_write(self):
        for fields, message in (({'completion_criterion': ''}, 'completion_criterion'),
                                ({'status': 'done'}, 'evidence_refs'),
                                ({'completion_contract': 'unknown'}, 'completion_contract')):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, message):
                self.create(**fields)
            self.assertFalse(self.task.exists())
        created = self.create()
        self.assertEqual((created['completion_contract'], created['revision']), ('strict', 1))

    def test_strict_done_rejects_missing_or_invalid_refs_without_mutation(self):
        self.create()
        for refs in ([], ['notes/missing.md'], ['../outside.md'],
                     ['notes/missing.md'] * 2, ['tasks/synthetic.md']):
            with self.subTest(refs=refs):
                self.assertRefused('', lambda: self.close(refs))
        self.assertRefused('cannot be removed', lambda: self.close([], completion_contract=None))
        self.assertEqual(list((self.state / 'markdown-journal').glob('*.json')), [])
        self.evidence()
        self.assertRefused('repeat a source', lambda: self.close(['notes/result.md', 'notes/./result.md']))
        updated = self.close(['notes/result.md'])
        self.assertEqual((updated['revision'], updated['status'], updated['evidence_refs']),
                         (2, 'done', ['notes/result.md']))
        metadata, body = parse(self.task.read_text(encoding='utf-8'))
        self.assertEqual(metadata['completion_criterion'], self.metadata['completion_criterion'])
        self.assertEqual(body, 'Inspect calibration.\n')
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)

    def test_criterion_cannot_change_in_the_update_that_marks_strict_task_done(self):
        self.create()
        self.evidence()
        refs, criterion = ['notes/result.md'], 'A reviewed result is recorded.'
        self.assertRefused(CLOSING, lambda: self.close(refs, completion_criterion='Any result exists.'))
        # Opting in on the closing update would define the criterion after the work, also when the
        # task already carries one.
        done = {'status': 'done', 'evidence_refs': refs, 'completion_contract': 'strict'}
        for ident, preset, change in (
                ('legacy-task', {}, dict(done, completion_criterion='Any result exists.')),
                ('preset-task', {'completion_criterion': 'Any result exists.'}, done)):
            self.other_task(ident, **preset)
            self.assertRefused(CLOSING, lambda: self.engine.update_task(ident, 1, change),
                               self.vault / f'tasks/{ident}.md')
        revised = self.engine.update_task('synthetic-task', 1, {'completion_criterion': criterion})
        self.assertEqual(revised['revision'], 2)
        closed = self.close(refs, 2, completion_criterion=criterion)
        self.assertEqual((closed['status'], closed['completion_criterion']), ('done', criterion))

    def test_cancelled_and_legacy_tasks_keep_existing_status_behavior(self):
        self.create()
        self.evidence()
        self.close(['notes/result.md'])
        (self.vault / 'notes/result.md').unlink()  # a cancelled task may leave a missing evidence source
        self.assertEqual(self.engine.update_task('synthetic-task', 2, {'status': 'cancelled'})['status'], 'cancelled')
        self.assertEqual(self.other_task('legacy-task', 'done')['status'], 'done')
        report = self.doctor(start=run_python)[1]
        self.assertEqual((report['strict_issue_count'], report['legacy_done_count']), (0, 1))
        self.assertEqual(report['legacy_done'][0]['id'], 'legacy-task')
        reopened = self.engine.update_task('legacy-task', 1, {'status': 'waiting'})
        self.assertEqual((reopened['revision'], reopened['status']), (2, 'waiting'))

    def test_doctor_flags_what_was_edited_by_hand(self):
        self.create()
        self.edit_by_hand(completion_contract='strcit')
        self.assertEqual(self.assertOneIssue('completion_contract')['legacy_done_count'], 0)
        self.edit_by_hand(completion_contract='strict', status='done')
        self.assertOneIssue('evidence_refs')
        source = self.vault / 'notes/result.md'
        source.write_text('Synthetic result.\nsynthetic-task\n', encoding='utf-8')
        self.edit_by_hand(evidence_refs=['notes/result.md'])
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)
        source.unlink()
        self.assertOneIssue('existing vault source')
        current = self.engine.store.retrieve('Inspect calibration')['records'][0]
        reopened = self.engine.update_task('synthetic-task', current['revision'],
                                           {'status': 'active', 'evidence_refs': []})
        self.assertEqual(reopened['status'], 'active')
        self.assertEqual(self.doctor()[1]['strict_issue_count'], 0)

    def test_doctor_reports_corrupt_index_without_changing_source(self):
        self.create()
        before = self.task.read_bytes()
        with self.engine.store._connect() as db:
            db.execute('UPDATE records SET payload=? WHERE id=?', ('{broken', 'synthetic-task'))
        status, report = self.doctor()
        self.assertEqual(status, 'needs_attention')
        self.assertIn('JSONDecodeError', report['error'])
        self.assertEqual(self.task.read_bytes(), before)

    def test_doctor_reports_unavailable_task_source_without_crashing(self):
        self.evidence()
        self.create()
        self.close(['notes/result.md'])
        original_path = self.engine._path

        def unavailable_task_source(relative, existing=False):
            if relative == 'tasks/synthetic.md':
                raise ValueError('symlink source rejected')
            return original_path(relative, existing=existing)

        with patch.object(self.engine, '_path', side_effect=unavailable_task_source):
            report = self.engine.completion_health()
        self.assertEqual(report['strict_issue_count'], 1)
        self.assertIn('task source is unavailable', report['strict_issues'][0]['reason'])

    def test_evidence_refs_are_stored_as_canonical_vault_paths(self):
        self.create()
        self.evidence()
        self.evidence('notes/other.md')
        # Windows accepts a backslash separator; a POSIX reader of the same vault needs '/'.
        second = 'notes\\other.md' if os.name == 'nt' else 'notes/other.md/'
        updated = self.close(['notes/./result.md', second])
        created = self.other_task('done-task', 'done', completion_contract='strict', completion_criterion='Reviewed.',
                                  evidence_refs=['./notes/result.md'])
        for record, name, expected in ((updated, 'synthetic', ['notes/result.md', 'notes/other.md']),
                                       (created, 'done-task', ['notes/result.md'])):
            self.assertEqual(record['evidence_refs'], expected)
            metadata, _ = parse((self.vault / f'tasks/{name}.md').read_text(encoding='utf-8'))
            self.assertEqual(metadata['evidence_refs'], expected)

    def test_case_variant_refs_are_one_source_on_case_insensitive_volumes(self):
        self.create()
        self.evidence()
        if not (self.vault / 'NOTES/RESULT.md').exists():
            self.skipTest('case-sensitive volume')
        for refs, message in ((['TASKS/synthetic.md'], 'task source itself'),
                              (['notes/result.md', 'NOTES/Result.md'], 'repeat a source')):
            with self.subTest(refs=refs):
                self.assertRefused(message, lambda: self.close(refs))

    def test_legacy_task_unrelated_update_ignores_its_own_completion_like_fields(self):
        (self.vault / 'tasks').mkdir()
        legacy = {'id': 'legacy-task', 'kind': 'task', 'revision': 1, 'status': 'active',
                  'owner': 'Synthetic Reviewer', 'evidence_refs': 'see the weekly note'}
        source = '---\n' + json.dumps(legacy) + '\n---\nLegacy task.\n'
        (self.vault / 'tasks/legacy.md').write_bytes(source.encode('utf-8'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        updated = self.engine.update_task('legacy-task', 1, {'priority': 'high'})
        self.assertEqual(updated['evidence_refs'], 'see the weekly note')
        with self.assertRaisesRegex(ValueError, 'list of source paths'):
            self.engine.update_task('legacy-task', 2, {'evidence_refs': 'still text'})
        self.evidence()
        self.engine.update_task('legacy-task', 2, {'evidence_refs': ['notes/result.md']})
        (self.vault / 'notes/result.md').unlink()
        self.assertEqual(self.engine.update_task('legacy-task', 3, {'priority': 'low'})['revision'], 4)
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)

    def test_both_unicode_forms_of_a_name_are_one_source(self):
        composed, decomposed = (self.engine._source_identity(self.vault / unicodedata.normalize(form, 'notes/café.md'))
                                for form in ('NFC', 'NFD'))
        self.assertEqual(composed, decomposed)

    def test_symlink_loop_is_no_evidence_and_only_a_sync_warning(self):
        # Python 3.11/3.12 resolve() raises RuntimeError on a loop; it stopped the whole sync, not one ref.
        notes = self.vault / 'notes'
        try:
            os.symlink(notes / 'b.md', notes / 'a.md')
            os.symlink(notes / 'a.md', notes / 'b.md')
        except (OSError, NotImplementedError):
            self.skipTest('symlinks not supported in this environment')
        (notes / 'gercek.md').write_text('# Gercek\n\nKalibrasyon notu.\n', encoding='utf-8')
        result = self.engine.sync()
        self.assertEqual(result['indexed'], 1)
        reasons = {warning['source']: warning['reason'] for warning in result['warnings']}
        # The invariant is that each looped link becomes one rejected source. On Windows,
        # Python 3.13+ resolves a loop without raising and lands outside the vault, so the
        # same rejection is reported with the outside-vault reason there.
        rejected = {'symlink source rejected'} | ({'source outside vault'} if os.name == 'nt' else set())
        self.assertIn(reasons.get('notes/a.md'), rejected)
        self.assertIn(reasons.get('notes/b.md'), rejected)
        self.create()
        self.assertRefused('existing vault source', lambda: self.close(['notes/a.md']))


if __name__ == '__main__':
    unittest.main()
