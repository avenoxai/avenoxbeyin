"""doctor counts private notes and tasks in its reports, never names them.

`beyin.py doctor` runs through the agent (the beyin-doktor and beyin-kontrol skills), so what it
prints reaches the model provider. In Obsidian a path is the note's title: `tasks/psikiyatri.md`
says what the private task is about. Synthetic data only.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SECRET = 'gizlikonu'  # in every private path and id, in no public one
REJECTED = 'validity: rejected\nrejected_reason: Yanlış.\nrejected_at: 2026-09-24\n'


class DoctorPrivateNamesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='doctor-private-')
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.vault, self.state = base / 'vault', base / 'state'
        self.vault.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(base / 'home'), USERPROFILE=str(base / 'home'))

    def note(self, source, front, body='Metin.'):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + front + '---\n' + body + '\n', encoding='utf-8')
        return path

    def pair(self, folder, name, front, body='Metin.', private='visibility: private\n'):
        """The same note twice: a private one doctor may only count and a shared one it names."""
        return (self.note(f'{folder}/{SECRET}-{name}.md', front + private, body),
                self.note(f'{folder}/{name}.md', front, body))

    def cli(self, *args):
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                                 '--state', str(self.state), *args], capture_output=True, text=True,
                                encoding='utf-8', env=self.env, cwd=self.vault, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def human(self, report):
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        import beyin_entry
        return beyin_entry.human_result(report, 'doctor', '3.4.0') + '\n'

    def test_a_note_sync_refused_stays_unnamed_when_its_header_says_private(self):
        # What the last hook sync could not read: doctor counts it, `sync` names it.
        refused = {'gizli': '---\nvisibility: gizli\n---\nMetin.\n', 'yarim': '---\nvisibility: private\nbaslik'}
        (self.vault / 'notes').mkdir()
        for name, text in refused.items():
            (self.vault / f'notes/{SECRET}-{name}.md').write_text(text, encoding='utf-8')
        self.note('notes/acik.md', 'status: 5\n')
        synced = self.cli('sync')
        self.assertEqual(sum(SECRET in str(row['source']) for row in synced['warnings']), len(refused))
        (self.state / 'hook-health.json').write_text(json.dumps({'sync': synced}), encoding='utf-8')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report) + self.human(report))
        self.assertEqual(report['sync_warnings']['count'], len(refused) + 1)
        self.assertIn('notes/acik.md', [row['source'] for row in report['sync_warnings']['warnings']])

    def test_every_report_counts_a_private_note_and_names_only_the_shared_one(self):
        self.pair('tasks', 'biten', 'kind: task\nstatus: done\n')
        self.pair('tasks', 'kati', 'kind: task\nstatus: done\ncompletion_contract: strict\n')
        self.pair('notes', 'bakilacak', 'review_at: 2026-01-02\n', private='private: true\n')
        self.pair('notes', 'bozuk-tarih', 'review_at: yakında\n', private='tags: [gizli]\n')
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        self.pair('notes', 'etkisiz-ret', REJECTED)
        self.pair('Makaleler', 'uzun', 'kind: note\n', 'kelime ' * 900)
        for path in self.pair('tasks', 'eski', 'kind: task\nstatus: done\n'):
            os.utime(path, (time.time() - 60 * 86400,) * 2)
        self.assertEqual(self.cli('preferences', '--word-cap-warning', 'on')['hygiene']['word_cap_warning'], True)
        self.cli('sync')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        for section, key, count, private, sources in (
                ('task_completion', 'legacy_done', 'legacy_done', 2, ['tasks/biten.md', 'tasks/eski.md']),
                ('task_completion', 'strict_issues', 'strict_issue', 1, ['tasks/kati.md']),
                ('review', 'due', 'due', 1, ['notes/bakilacak.md']),
                ('review', 'invalid', 'invalid', 1, ['notes/bozuk-tarih.md']),
                ('supersedes', 'dead', 'dead', 1, ['notes/yerine.md']),
                ('validity', 'ignored_rejections', 'ignored_rejection', 1, ['notes/etkisiz-ret.md']),
                ('word_cap', 'over', 'over', 1, ['Makaleler/uzun.md']),
                ('closed_tasks', 'closed', 'closed', 1, ['tasks/eski.md'])):
            with self.subTest(report=section, rows=key):
                rows = report[section]
                self.assertEqual(sorted(row.get('source', row.get('file')) for row in rows[key]), sources)
                self.assertEqual((rows[count + '_count'], rows[count + '_private_count'], rows['truncated']),
                                 (len(sources) + private, private, False))
        text = self.human(report)
        self.assertNotIn(SECRET, text)
        for line in ('review_at, bilgi): notes/bakilacak.md (', ' gün), 1 özel not.\n',
                     'Gerçek tarih olmayan review_at (bilgi): notes/bozuk-tarih.md, 1 özel not.\n',
                     'Makaleler/uzun.md (900 kelime), 1 özel not.\n', '1 referans özel notlarda; o notların adını sync yazar.'):
            self.assertIn(line, text)
        self.assertNotIn('tane daha', text)
        self.assertNotIn('referans daha', text)

    def test_a_link_to_a_private_rejected_note_does_not_say_where_it_is(self):
        self.note(f'{SECRET}/iddia.md', 'kind: inference\nvisibility: private\n' + REJECTED)
        self.note('notes/dayanan.md', '', 'Kaynak: [[iddia]]')
        self.note(f'notes/{SECRET}-dayanan.md', 'visibility: private\n', 'Kaynak: [[iddia]]')
        self.note(f'{SECRET}/ortak.md', 'visibility: private\n')
        self.note('a/ortak.md', 'kind: inference\n' + REJECTED)
        self.note('notes/belirsiz.md', '', 'Kaynak: [[ortak]]')
        self.cli('sync')
        report = self.cli('doctor')['validity']
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        self.assertEqual([(row['source'], row['link']) for row in report['rejected_dependents']], [('notes/dayanan.md', '[[iddia]]')])
        self.assertEqual((report['rejected_dependent_count'], report['rejected_dependent_private_count']), (2, 1))
        self.assertEqual([(row['source'], row['candidates']) for row in report['ambiguous_rejected_links']],
                         [('notes/belirsiz.md', ['a/ortak.md'])])

    def test_the_stored_sync_result_and_the_latest_knowledge_note_follow_the_same_rule(self):
        self.pair('notes', 'yerine', 'supersedes: olmayan-not\n')
        for name in ('kopya', f'{SECRET}-kopya'):
            front = 'visibility: private\n' if SECRET in name else 'kind: note\n'
            self.note(f'notes/{name}.md', front)
            self.note(f'notes/{name} 2.md', front)
        os.utime(self.note('knowledge/concepts/kavram.md', 'kind: concept\n'), (time.time() - 5 * 86400,) * 2)
        os.utime(self.note(f'knowledge/concepts/{SECRET}.md', 'visibility: private\n'), (time.time() - 3 * 86400,) * 2)
        subprocess.run([sys.executable, '-B', str(ROOT / 'template/.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                        '--state', str(self.state), '--harness', 'claude', '--worker'], env=self.env, cwd=self.vault, check=True, capture_output=True, timeout=300)
        stored = json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']
        self.assertIn(SECRET, json.dumps(stored), 'the state file keeps what sync found')
        # Homepage rows carry the values of both notes. A note the index no longer holds may have been private.
        conflict = {'reason': 'choose_value', 'field': 'facts.sonuc', 'source_value': 'a', 'homepage_value': 'b'}
        stored['workspace_homepages'] = {'updated': 0, 'warnings': [{'homepage': f'notes/{SECRET}-silinen.md', 'reason': 'x'}],
                                         'conflicts': [dict(conflict, homepage=f'notes/{SECRET}-yerine.md', source='notes/yerine.md'),
                                                       dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]}
        (self.state / 'hook-health.json').write_text(json.dumps({'at': time.time(), 'sync': stored}), encoding='utf-8')
        report = self.cli('doctor')
        self.assertNotIn(SECRET, json.dumps(report, ensure_ascii=False))
        sync = report['hook-health.json']['sync']
        self.assertEqual(([row['source'] for row in sync['supersedes_issues']], sync['supersedes_issues_private_count']),
                         (['notes/yerine.md'], 1))
        self.assertEqual(([row['source'] for row in sync['sync_copy_candidates']], sync['sync_copy_candidates_private_count']),
                         (['notes/kopya 2.md'], 1))
        self.assertEqual(sorted(row.get('source', '') for row in sync['warnings']), ['', 'notes/kopya 2.md'])
        self.assertEqual(sync['workspace_homepages'], {
            'updated': 0, 'warnings': [{'reason': 'x', 'private': True}],
            'conflicts': [{'reason': 'choose_value', 'private': True}, dict(conflict, homepage='notes/kopya.md', source='notes/yerine.md')]})
        self.assertEqual((report['knowledge_freshness']['days_ago'], report['knowledge_freshness']['latest_source']), (3, None))

    def test_a_vault_without_private_notes_keeps_the_report_it_had(self):
        self.note('tasks/biten.md', 'id: g1\nkind: task\nstatus: done\n')
        self.note('notes/bakilacak.md', 'id: n1\nreview_at: 2026-01-02\n')
        self.cli('sync')
        report = self.cli('doctor')
        self.assertEqual(report['task_completion'], {
            'strict_issue_count': 0, 'strict_issues': [], 'legacy_done_count': 1,
            'legacy_done': [{'id': 'g1', 'source': 'tasks/biten.md'}], 'truncated': False})
        self.assertEqual(sorted(report['review']), ['due', 'due_count', 'invalid', 'invalid_count', 'truncated'])
        self.assertNotIn('özel not', self.human(report))


if __name__ == '__main__':
    unittest.main()
