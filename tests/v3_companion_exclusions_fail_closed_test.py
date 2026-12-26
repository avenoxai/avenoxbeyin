"""Regression tests: companion project discovery must fail closed on invalid index exclusions."""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_companion as companion


class CompanionExclusionsFailClosedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.proj = self.vault / 'projects' / 'excluded_proj'
        self.proj.mkdir(parents=True)
        (self.proj / 'Threads.md').write_text('# Threads\n' + 'x' * 9000, encoding='utf-8')
        (self.proj / 'Kurallar.md').write_text('# Rules\n', encoding='utf-8')

    def test_project_companion_dirs_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        self.assertEqual(companion._project_companion_dirs(self.vault, self.state), [])

    def test_project_companion_dirs_fails_closed_on_corrupt_index_root_json(self):
        (self.state / 'index-root.json').write_text('{corrupt', encoding='utf-8')
        self.assertEqual(companion._project_companion_dirs(self.vault, self.state), [])

    def test_project_companion_dirs_fails_closed_when_exclusions_raises(self):
        with patch('beyin_v3_index.exclusions', side_effect=OSError('unreadable')):
            self.assertEqual(companion._project_companion_dirs(self.vault, self.state), [])

    def test_project_rule_candidates_fails_closed_on_corrupt_index_json(self):
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        self.assertEqual(companion._project_rule_candidates(self.vault, self.state), [])

    def test_project_rule_candidates_fails_closed_when_exclusions_raises(self):
        with patch('beyin_v3_index.exclusions', side_effect=OSError('unreadable')):
            self.assertEqual(companion._project_rule_candidates(self.vault, self.state), [])

    def test_hygiene_include_projects_omits_excluded_when_index_json_corrupt(self):
        comp = self.vault / '🔮 850-Companion'
        comp.mkdir()
        (comp / 'Last-Session.md').write_text('## Session\nok\n', encoding='utf-8')
        (self.state / 'index.json').write_text('{corrupt', encoding='utf-8')
        rep = companion.hygiene(self.vault, self.state, include_projects=True)
        self.assertNotIn('projects/excluded_proj', rep.get('project_directories', []))
        self.assertNotIn('projects/excluded_proj/Threads.md', rep.get('over_limit', []))


if __name__ == '__main__':
    unittest.main()
