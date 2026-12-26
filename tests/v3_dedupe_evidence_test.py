"""Synthetic evidence: what still reaches the answer, what a date resolves, and what may close a strict task."""
import json
import os
import sys
import time
import unicodedata
import unittest

from v3_evidence_helpers import EvidenceFixture, ROOT, rt, dedupe
from v3_in_process import run_here
from v3_package_helpers import inherited_env, run_python

sys.path.insert(0, str(ROOT / 'bench'))
import dated_evidence as probe
from beyin_v3_sync import SyncEngine, render

CRITERION = 'A reviewed synthetic result is recorded.'
STRICT = {'completion_contract': 'strict', 'completion_criterion': CRITERION}
UNNAMED = 'matching task identifier'


class DedupeEvidenceTest(EvidenceFixture):
    def test_dedupe_preserves_wider_for_the_final_envelope(self):
        a = self.note('seen', 'Previously delivered synthetic material.')
        b = self.note('new', 'Quartz rollback instructions.')
        wide = dict(b, text=b['text'] + '\n\nThe switch is amber.')
        context = rt.pack_widened([a, b], {'new': wide}, budget_chars=5000)
        (self.store.state_dir / dedupe.SETTINGS_FILE).write_text('{"enabled": true}', encoding='utf-8')
        dedupe.record_delivered(self.store.state_dir, 'claude', 'session', [a], now=100)
        novel, duplicates = dedupe.drop_delivered(self.store.state_dir, 'claude', 'session', context, now=101)
        self.assertEqual([r['id'] for r in duplicates], ['seen'])
        self.assertIn('The switch is amber.', rt.render_context(novel, 5000)[0])


class DatedEvidenceTest(unittest.TestCase):
    """Contracts for the offline example in bench/, not a requirement to keep missing evidence."""

    def test_only_a_later_dated_section_of_the_same_subject_resolves_it(self):
        early = probe.note('early')
        other_subject = f'## 2032-04-20 · Erik fırını rota seçimi\n{probe.CLOSED}\n'
        same_day = f'## 2032-04-09 · Limon fırını rota seçimi\n{probe.CLOSED}\n'
        for case, source, expected in (
            ('early', early, {'box', 'open'}),
            ('late', probe.note('late'), {'box', 'open', 'date'}),
            ('short', probe.note('short'), {'box', 'open', 'date'}),
            ('revised', probe.note('revised'), {'box', 'closed', 'date'}),
            ('reversed', probe.note('reversed'), {'box', 'closed', 'date'}),
            ('other subject', early + other_subject, {'box', 'open'}),
            ('same day, last', early + same_day, {'box'}),
            ('same day, first', same_day + early, {'box'}),
        ):
            with self.subTest(case=case):
                self.assertEqual(set(probe.labels(probe.check_sections(source, probe.TOPICS))), expected)


class StrictEvidenceUpgradeTest(EvidenceFixture):
    """Strict evidence identity is checked when evidence is linked, never retroactively (#494)."""

    def setUp(self):
        super().setUp()
        self.state = self.store.state_dir
        self.engine = SyncEngine(self.vault, self.state)

    def note(self, source, text):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return source

    def closed_before_upgrade(self, **contract):
        """The task source and its evidence, without the task's id, as an earlier task-update left them."""
        refs = [self.note('notes/result.md', 'Synthetic result without the identifier.\n')]
        metadata = {'id': 'T-1', 'title': 'Synthetic task', 'owner': 'Synthetic Reviewer',
                    'status': 'done', 'kind': 'task', 'revision': 2,
                    'updated_at': '2026-10-01', 'created_at': '2026-10-01', 'evidence_refs': refs, **contract}
        self.note('tasks/t.md', render(metadata, 'Synthetic task.\n'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')

    def create_task(self, status='active', **fields):
        return self.engine.task_create('tasks/t.md', 'Synthetic task.', {
            'id': 'T-1', 'owner': 'Synthetic Reviewer', 'status': status, **STRICT, **fields})

    def assert_refused(self, *update):
        with self.assertRaisesRegex(ValueError, UNNAMED):
            self.engine.update_task(*update)

    def beyin(self, command, payload=None, run=run_here, **options):
        result = run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, command],
                     ROOT, inherited_env(BEYIN_UPDATES_OFF='1'), payload, **options)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_completed_strict_task_with_legacy_evidence_stays_valid(self):
        self.closed_before_upgrade(**STRICT)
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)
        self.assertEqual(self.beyin('doctor')['task_completion']['strict_issue_count'], 0)
        # An unrelated edit, or restating the refs it already has, links no new evidence.
        self.assertEqual(self.engine.update_task('T-1', 2, {'priority': 'low'})['revision'], 3)
        self.assertEqual(self.engine.update_task('T-1', 3, {'evidence_refs': ['notes/./result.md']})['revision'], 4)

    def test_evidence_added_to_a_completed_task_must_name_it(self):
        self.closed_before_upgrade(**STRICT)
        self.note('notes/other.md', 'Result for T-10 only.\n')
        self.assert_refused('T-1', 2, {'evidence_refs': ['notes/result.md', 'notes/other.md']})
        self.note('notes/named.md', 'Follow-up result for T-1 recorded\n')
        refs = ['notes/result.md', 'notes/named.md']
        self.assertEqual(self.engine.update_task('T-1', 2, {'evidence_refs': refs})['evidence_refs'], refs)

    def test_closing_again_judges_every_ref(self):
        self.closed_before_upgrade(**STRICT)
        self.engine.update_task('T-1', 2, {'status': 'active'})
        self.assert_refused('T-1', 3, {'status': 'done'})
        self.note('notes/result.md', 'Synthetic result for T-1 recorded\n')
        self.assertEqual(self.engine.update_task('T-1', 3, {'status': 'done'})['status'], 'done')

    def test_opting_a_completed_task_in_judges_its_evidence(self):
        self.closed_before_upgrade()
        self.assert_refused('T-1', 2, STRICT)
        self.note('notes/result.md', 'Synthetic result for T-1 recorded\n')
        self.assertEqual(self.engine.update_task('T-1', 2, STRICT)['completion_contract'], 'strict')

    def test_task_created_done_must_name_its_evidence(self):
        refs = [self.note('notes/result.md', 'Unrelated synthetic note.\n')]
        with self.assertRaisesRegex(ValueError, UNNAMED):
            self.create_task(status='done', evidence_refs=refs)
        self.assertFalse((self.vault / 'tasks/t.md').exists())
        self.note('notes/result.md', 'Result recorded for T-1 here\n')
        self.assertEqual(self.create_task(status='done', evidence_refs=refs)['status'], 'done')

    def test_future_timestamp_tolerates_time_zone_and_clock_skew(self):
        self.create_task()
        evidence = self.vault / self.note('notes/result.md', 'Result recorded for T-1 here\n')
        close = {'status': 'done', 'evidence_refs': ['notes/result.md']}
        os.utime(evidence, (time.time(), time.time() + 30 * 24 * 3600))
        with self.assertRaisesRegex(ValueError, 'future modification time'):
            self.engine.update_task('T-1', 1, close)
        # A local-time FAT stamp read 26 hours across UTC offsets, or a skewed synced copy.
        os.utime(evidence, (time.time(), time.time() + 26 * 3600))
        self.assertEqual(self.engine.update_task('T-1', 1, close)['status'], 'done')
        # A later skewed stamp on accepted evidence does not reopen the question.
        os.utime(evidence, (time.time(), time.time() + 30 * 24 * 3600))
        self.assertEqual(self.engine.completion_health()['strict_issue_count'], 0)
        self.assertEqual(self.engine.update_task('T-1', 2, {'priority': 'low'})['revision'], 3)

    def test_sentence_punctuation_ends_an_identifier(self):
        metadata = {'id': 'T-1', 'status': 'done', 'evidence_refs': ['notes/result.md'], **STRICT}
        self.note('tasks/t.md', 'Synthetic task.\n')
        for text, accepted in (('Görev tamamlandı: T-1.\n', True), ('Sonuç T-1...', True),
                               ("T-1'in sonucu kaydedildi.\n", True), ('Done (T-1).\n', True),
                               ('Result for T-1.2 only.\n', False), ('See T-1.md for details.\n', False),
                               ('Result for T-1--b only.\n', False), ('Result for T-10.\n', False)):
            self.note('notes/result.md', text)
            issue = self.engine._completion_issue(metadata, 'tasks/t.md', linked=set())
            with self.subTest(text=text):
                if accepted:
                    self.assertIsNone(issue)
                else:
                    self.assertIn(UNNAMED, issue)

    def test_decomposed_evidence_names_a_composed_identifier(self):
        task_id = 'görev-ş1'
        self.note('tasks/turkish.md', render({'id': task_id, 'owner': 'Synthetic Reviewer', 'status': 'active',
                                              'kind': 'task', 'revision': 1, **STRICT}, 'Synthetic task.\n'))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.note('notes/nfd.md', unicodedata.normalize('NFD', 'Sonuç: ' + task_id + ' tamamlandı.\n'))
        close = {'status': 'done', 'evidence_refs': ['notes/nfd.md']}
        self.assertEqual(self.engine.update_task(task_id, 1, close)['status'], 'done')

    def test_truncated_scan_over_a_long_identifier_run_is_linear(self):
        """A long [\\w.-] run ending before the scan limit must not backtrack quadratically."""
        limit = 1024 * 1024
        self.note('notes/large.md', 'T-1 ' + 'a' * (limit - 6) + '  ' + 'beyond the scan limit\n')
        self.create_task()
        changes = {'status': 'done', 'evidence_refs': ['notes/large.md']}
        updated = self.beyin('task-update', {'id': 'T-1', 'expected_revision': 1, 'changes': changes},
                             run=run_python, timeout=60)
        self.assertEqual(updated['status'], 'done')


if __name__ == '__main__':
    unittest.main()
