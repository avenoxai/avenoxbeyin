"""Triage and the inbox report read a note's whole frontmatter, not only its first 4096 characters."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template' / '.claude' / 'scripts'))

import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage

NOW = time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1))
OLD = '2026-09-24'  # 90 days before NOW
CASES = [(fmt, size) for fmt in ('yaml', 'json') for size in (10, 2040, 5000, 70000)]


class LongFrontmatterTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name)

    def note(self, source, fmt, size, body='# Heading\n', **meta):
        # The long value comes first, as a facts block or a description written before the dates does.
        meta = {'description': 'x' * size, **meta}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{key}: {value}' for key, value in meta.items()))
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'---\n{header}\n---\n{body}', encoding='utf-8')
        os.utime(path, (NOW, NOW))  # a fresh sync or clone: the mtime says nothing

    def test_stale_task_keeps_its_date_and_title(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('tasks/a.md', fmt, size, title='Teklif', status='active', updated_at=OLD)
                report = triage.scan_stale_tasks(self.vault, NOW)
                self.assertEqual(report['undated_tasks'], [])
                self.assertEqual([(row['title'], round(row['age_days'])) for row in report['stale_tasks']],
                                 [('Teklif', 90)])

    def test_old_knowledge_note_is_not_recent(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('knowledge/a.md', fmt, size, title='Kavram', created=OLD)
                self.assertEqual(triage.scan_knowledge_digest(self.vault, NOW)['items'], [])

    def test_recent_knowledge_note_keeps_its_title_or_heading(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('knowledge/a.md', fmt, size, title='Kavram', created='2026-12-22')
                self.note('knowledge/b.md', fmt, size, body='# Gövde başlığı\n', created='2026-12-22')
                items = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual({(item['path'], item['title'], item['date_source']) for item in items},
                                 {('knowledge/a.md', 'Kavram', 'created'),
                                  ('knowledge/b.md', 'Gövde başlığı', 'created')})

    def test_inbox_report_reads_the_card_state_and_date(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('Inbox/done.md', fmt, size, tur='yakala', durum='islendi', created=OLD)
                self.note('Inbox/waiting.md', fmt, size, created=OLD)
                (row,) = hygiene.inbox_report(self.vault, now=NOW)['folders']
                self.assertEqual((row['notes'], row['oldest_days']), (1, 90))

    def test_byte_order_mark_does_not_shorten_the_read(self):
        self.note('Inbox/waiting.md', 'yaml', 5000, created=OLD)
        path = self.vault / 'Inbox/waiting.md'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        os.utime(path, (NOW, NOW))
        (row,) = hygiene.inbox_report(self.vault, now=NOW)['folders']
        self.assertEqual(row['oldest_days'], 90)

    def test_heading_is_read_when_the_header_ends_at_the_end_of_a_chunk(self):
        fixed = len('---\ndescription: \ncreated: 2026-12-22\n---')
        for length in (4096, 8192):
            with self.subTest(length=length):
                self.note('knowledge/b.md', 'yaml', length - fixed, body='# Gövde başlığı\n', created='2026-12-22')
                (item,) = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual(item['title'], 'Gövde başlığı')

    def test_reading_stays_bounded(self):
        path = self.vault / 'note.md'
        path.write_text('# Heading\n' + 'x' * 100000, encoding='utf-8')
        self.assertEqual(len(hygiene.read_head(path)), 4096)  # no frontmatter: only the peek
        path.write_text('---\n' + 'x' * (3 * hygiene.FRONT_LIMIT), encoding='utf-8')
        self.assertLessEqual(len(hygiene.read_head(path)), 2 * hygiene.FRONT_LIMIT)


if __name__ == '__main__':
    unittest.main()
