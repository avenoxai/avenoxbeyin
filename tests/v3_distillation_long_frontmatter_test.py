"""Knowledge freshness and the Stop hook read a note's whole frontmatter, not only its first 4096 bytes."""
from datetime import datetime
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_projections as projections

NOW = datetime(2026, 12, 23, 12).timestamp()
CASES = [(fmt, bom, size) for fmt in ('yaml', 'json') for bom in ('', '\ufeff') for size in (10, 4080, 5000, 70000)]


class DistillationLongFrontmatterTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name)
        self.path = self.vault / 'knowledge' / 'a.md'
        self.path.parent.mkdir()

    def note(self, fmt, bom, size, key, value):
        # The long value comes first, as a description written before the other fields does.
        meta = {'description': 'ş' * size, key: value}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{name}: {str(item).lower()}' for name, item in meta.items()))
        self.path.write_text(f'{bom}---\n{header}\n---\n# Body\n', encoding='utf-8')
        os.utime(self.path, (NOW, NOW))  # a fresh clone or restore: the mtime says nothing

    def test_recorded_update_date_wins_over_the_mtime(self):
        for case in CASES:
            with self.subTest(case=case):
                self.note(*case, 'updated', '2026-09-24')
                self.assertEqual(projections.knowledge_freshness(self.vault, None, now=NOW)['days_ago'], 90)

    def test_generated_note_is_not_distillation(self):
        for case in CASES:
            with self.subTest(case=case):
                self.note(*case, 'generated', True)
                self.assertFalse(projections.is_distillation(self.vault, 'knowledge/a.md'))
                self.assertIsNone(projections.knowledge_freshness(self.vault, None, now=NOW)['latest_source'])

    def test_body_and_unterminated_header_are_not_frontmatter(self):
        for text in ('# Body\ngenerated: true\n' + 'x' * 5000, '---\ngenerated: true\n' + 'x' * 5000, '---', ''):
            with self.subTest(text=text[:20]):
                self.path.write_text(text, encoding='utf-8')
                self.assertTrue(projections.is_distillation(self.vault, 'knowledge/a.md'))

    def test_reading_stays_bounded(self):
        class Note(io.BytesIO):
            def open(self, mode):
                return self

            def close(self):
                self.read_bytes = self.tell()
                super().close()

        for text, limit in (('# Body\n' + 'x' * 100000, 4096), ('---\n' + 'x' * 5000000, 2 * 1024 * 1024)):
            with self.subTest(text=text[:5]):
                note = Note(text.encode())
                self.assertEqual(projections._note_frontmatter(note), '')
                self.assertLessEqual(note.read_bytes, limit)


if __name__ == '__main__':
    unittest.main()
