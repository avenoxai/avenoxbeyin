"""Regression tests: triage and recap must fail closed when index exclusions are invalid."""

from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_recap as recap
import beyin_v3_triage as triage


class TriageExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / 'tasks' / 'secret_dir').mkdir(parents=True)
        (self.vault / 'tasks' / 'secret_dir' / 'task.md').write_text(
            '---\nkind: task\ntitle: GizliGorevBaslik\nstatus: active\nupdated_at: 2020-01-01\n---\nBody\n',
            encoding='utf-8',
        )
        (self.vault / 'knowledge' / 'secret_dir').mkdir(parents=True)
        (self.vault / 'knowledge' / 'secret_dir' / 'note.md').write_text(
            '---\ntitle: GizliBilgiBaslik\n---\nBody\n',
            encoding='utf-8',
        )
        comp = self.vault / '🔮 850-Companion'
        comp.mkdir()
        (comp / 'Threads.md').write_text(
            '## Active Threads\n### GizliKonuBaslik\n**Next:** GizliSonrakiAdim\n2020-01-01\n',
            encoding='utf-8',
        )
        self.now = time.time()

    def test_scan_stale_tasks_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        report = triage.scan_stale_tasks(self.vault, self.now, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['open_count'], 0)
        self.assertEqual(report['stale_tasks'], [])
        self.assertNotIn('GizliGorevBaslik', str(report))

    def test_scan_stale_tasks_fails_closed_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        report = triage.scan_stale_tasks(self.vault, self.now, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['open_count'], 0)
        self.assertEqual(report['stale_tasks'], [])

    def test_scan_knowledge_digest_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        report = triage.scan_knowledge_digest(self.vault, self.now, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['count'], 0)
        self.assertEqual(report['items'], [])
        self.assertNotIn('GizliBilgiBaslik', str(report))

    def test_scan_stale_threads_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        report = triage.scan_stale_threads(self.vault, self.now, state=self.state)
        self.assertEqual(report.get('status'), 'unavailable')
        self.assertEqual(report.get('reason'), 'index_exclusions_invalid')
        self.assertEqual(report['open_count'], 0)
        self.assertEqual(report['stale_threads'], [])
        self.assertNotIn('GizliKonuBaslik', str(report))

    def test_recap_collect_thread_nexts_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        items, incomplete = recap._collect_thread_nexts(self.vault, self.state)
        self.assertEqual(items, [])
        self.assertTrue(incomplete)

    def test_triage_human_output_shows_unavailable_without_leaking(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        report = triage.triage(self.vault, state=self.state, now=self.now)
        text = triage.format_human(report)
        self.assertIn('index_exclusions_invalid', text)
        self.assertNotIn('GizliGorevBaslik', text)
        self.assertNotIn('GizliBilgiBaslik', text)
        self.assertNotIn('GizliKonuBaslik', text)

    def test_scan_exclusion_keys_strict_raises_on_root_error(self):
        fake_report = {'excluded_dirs': [], 'root_error': 'bad root config'}
        with patch('beyin_v3_index.exclusions', return_value=(frozenset(), fake_report)):
            with self.assertRaises(ValueError):
                triage._scan_exclusion_keys(self.vault, self.state, strict=True)


if __name__ == '__main__':
    unittest.main()
