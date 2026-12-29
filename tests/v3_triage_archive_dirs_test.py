"""Regression test for triage skipping archive subfolders under tasks and knowledge."""
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_triage  # noqa: E402


class TriageArchiveDirsTest(unittest.TestCase):
    def test_triage_skips_archive_subfolders_keeps_active_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            (vault / 'tasks' / 'Arşiv').mkdir(parents=True)
            (vault / 'tasks' / 'Arşiv' / 'eski-gorev.md').write_text(
                '---\nkind: task\nstatus: open\ncreated: 2020-01-01\n---\n# Eski Gorev\n', encoding='utf-8')
            (vault / 'tasks' / 'acik-gorev.md').write_text(
                '---\nkind: task\nstatus: open\ncreated: 2020-01-01\n---\n# Acik Gorev\n', encoding='utf-8')

            (vault / 'knowledge' / 'Arşiv').mkdir(parents=True)
            (vault / 'knowledge' / 'Arşiv' / 'eski-bilgi.md').write_text(
                '---\ntitle: Eski Bilgi\ncreated: 2026-12-20\n---\n# Eski Bilgi\n', encoding='utf-8')
            (vault / 'knowledge' / 'guncel-bilgi.md').write_text(
                '---\ntitle: Guncel Bilgi\ncreated: 2026-12-20\n---\n# Guncel Bilgi\n', encoding='utf-8')

            now = 1798000000.0
            tasks_report = beyin_v3_triage.scan_stale_tasks(vault, now)
            self.assertEqual([item['path'] for item in tasks_report['stale_tasks']], ['tasks/acik-gorev.md'])

            digest_report = beyin_v3_triage.scan_knowledge_digest(vault, now, digest_days=30)
            self.assertEqual([item['path'] for item in digest_report['items']], ['knowledge/guncel-bilgi.md'])


if __name__ == '__main__':
    unittest.main()
