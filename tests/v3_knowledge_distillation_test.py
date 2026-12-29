"""Knowledge freshness and V2 instruction conflicts (#109, #197)."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_entry
from v3_knowledge_lint_test import LintVault, cli, linter
import beyin_v3_hook as hook
import beyin_v3_hygiene as hygiene
import beyin_v3_triage as triage
from beyin_v3_projections import check_instruction_conflicts, knowledge_freshness
from beyin_v3_sync import SyncEngine

DAY = 86400


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


class KnowledgeDistillationTest(LintVault):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)

    def write(self, source, text='# Not\n', mtime=None):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if mtime is not None:
            os.utime(path, (mtime, mtime))

    def receipt(self, event_id, moment):
        created = datetime.fromtimestamp(moment, timezone.utc).isoformat()
        with self.engine.store._connect() as db:
            db.execute('INSERT INTO receipts VALUES (?,?)',
                       (event_id, json.dumps({'event_id': event_id, 'created_at': created})))

    def freshness(self, now=None):
        with self.engine.store._connect() as db:
            return knowledge_freshness(self.vault, db, **({} if now is None else {'now': now}))

    def test_index_exclusions_and_private_headers(self):
        from beyin_v3_projections import EXCLUDED_DIRS_ROW, EXCLUDED_ROOT_DIRS_ROW
        now = time.time()
        self.write('knowledge/concepts/public.md', mtime=now - 5 * DAY)
        self.write('knowledge/client-x/plan.md', '---\nvisibility: private\n---\nPlan', mtime=now - DAY)
        with self.engine.store._connect() as db:
            for row, names, expected in ((None, [], (None, 1)),
                                         (EXCLUDED_DIRS_ROW, ['client-x'], ('knowledge/concepts/public.md', 5)),
                                         (EXCLUDED_ROOT_DIRS_ROW, ['knowledge'], (None, None))):
                if row:
                    db.execute('INSERT OR REPLACE INTO metadata VALUES (?, ?)', (row, json.dumps(names)))
                found = knowledge_freshness(self.vault, db, now=now)
                self.assertEqual((found['latest_source'], found['days_ago']), expected)

    def test_generated_views_seeds_and_empty_folders_are_no_distillation(self):
        empty = {'last_distilled_at': None, 'days_ago': None, 'latest_source': None, 'receipts_since': 0,
                 'total_receipts': 0}
        for source, text in ((None, ''),
                             ('knowledge/.gitkeep', ''), ('🧠 500-Knowledge/.gitkeep', ''),
                             ('knowledge/v3/outcomes.md', '---\n{"generated": true}\n---\n# Outcomes'),
                             ('knowledge/v3/outcomes.md', '# Outcomes\n'),
                             ('knowledge/index.md', '# Bilgi Tabanı İndeksi\n'),
                             ('knowledge/log.md', '# Derleme Günlüğü\n'),
                             ('🧠 500-Knowledge/özet.md', '---\ngenerated: true\n---\n# Üretilmiş özet\n')):
            with self.subTest(source=source, text=text):
                if source:
                    self.write(source, text)
                found = self.freshness()
                self.assertEqual({key: found[key] for key in empty}, empty)
        text = beyin_entry.human_result({'knowledge_freshness': found}, 'doctor')
        self.assertIn('henüz', text)
        self.assertNotIn('bugün', text)
        source = '🧠 500-Knowledge/Araştırmalar/wal.md'
        self.write(source, '# Elle yazılmış not\n')
        found = self.freshness()
        self.assertEqual((found['latest_source'], found['days_ago']), (source, 0))
        self.assertIn('bugün', beyin_entry.human_result({'knowledge_freshness': found}, 'doctor'))

    def test_receipts_are_counted_since_the_last_knowledge_note(self):
        now = time.time()
        self.write('knowledge/concepts/sqlite-wal.md', '# SQLite WAL\nDetails here.', now - 5 * DAY)
        for days in (6, 3, 1):
            self.receipt('r%d' % days, now - days * DAY)
        found = self.freshness(now)
        self.assertEqual((found['days_ago'], found['receipts_since'], found['total_receipts'], found['latest_source']),
                         (5, 2, 3, 'knowledge/concepts/sqlite-wal.md'))
        text = beyin_entry.human_result({'knowledge_freshness': found}, 'doctor')
        self.assertIn('Son bilgi damıtması: 5 gün önce (o tarihten beri 2 oturum kaydı)', text)

    def test_the_frontmatter_date_wins_over_the_file_time_of_a_fresh_checkout(self):
        now = utc(2026, 9, 25, 12)
        # Notepad saves UTF-8 with a BOM; the frontmatter behind it still counts.
        self.write('knowledge/concepts/view.md', '\ufeff---\n{"generated": true}\n---\n# Görünüm\n', now)
        for name, text, days in (('bom', '\ufeff---\nupdated: 2026-06-01\n---\nx\n', 115),
                                 ('yaml', '---\ntitle: WAL\nupdated: 2026-06-05\n---\nx\n', 111),
                                 ('json', '---\n{"id": "j", "modified": "2026-06-10T08:00:00"}\n---\nx\n', 106)):
            with self.subTest(name=name):
                self.write(f'knowledge/concepts/{name}.md', text, now)
                found = self.freshness(now)
                self.assertEqual(found['latest_source'], f'knowledge/concepts/{name}.md')
                self.assertGreaterEqual(found['days_ago'], days)

    def test_updated_at_and_modified_aliases_win_over_checkout_mtime(self):
        now = utc(2026, 9, 25, 12)
        self.engine.note_create('knowledge/concepts/created-by-v3.md', '# WAL\n',
                                {'id': 'wal-v3', 'updated_at': '2026-06-10T08:00:00+00:00'})
        v3_note = self.vault / 'knowledge/concepts/created-by-v3.md'
        os.utime(v3_note, (now, now))
        found = self.freshness(now)
        self.assertEqual(found['latest_source'], 'knowledge/concepts/created-by-v3.md')
        self.assertEqual(found['days_ago'], 107)
        v3_note.unlink()
        for name, header, days in (
            ('updated-at', 'updated_at: 2026-06-12', 105),
            ('last-modified', 'last_modified: 2026-06-15', 102),
            ('date-modified', 'date_modified: 2026-06-20T09:00:00+00:00', 97),
        ):
            with self.subTest(name=name):
                path = self.vault / f'knowledge/concepts/{name}.md'
                self.write(f'knowledge/concepts/{name}.md', f'---\n{header}\n---\nx\n', now)
                found = self.freshness(now)
                self.assertEqual(found['latest_source'], f'knowledge/concepts/{name}.md')
                self.assertGreaterEqual(found['days_ago'], days - 1)
                path.unlink()

    def test_frontmatter_dates_survive_a_fresh_checkout(self):
        now = utc(2026, 9, 25, 12)
        day = datetime(2026, 4, 5).timestamp()
        self.receipt('later', utc(2026, 6, 1))
        for header in ('modified: 5.4.2026', '{"date_modified":"2026/04/05"}',
                       'modified: 2026-09-25\nupdated_at: 2026-04-05',
                       'title: "Example updated: 2026-09-25"\nupdated: 05/04/2026'):
            with self.subTest(header=header):
                self.write('knowledge/concepts/plan.md', f'---\n{header}\n---\nPlan.\n', now)
                result = self.freshness(now)
                self.assertEqual((result['last_distilled_at'], result['receipts_since']), (day, 1))

    def test_the_latest_note_in_a_sensitive_folder_is_dated_not_named(self):
        self.write('knowledge/Müşteriler/Veli Borcu.md', '# Veli\n')
        found = self.freshness()
        self.assertEqual((found['latest_source'], found['days_ago']), (None, 0))

    def test_new_maps_and_compiler_seeds_do_not_replace_the_last_real_note(self):
        now = time.time()
        self.write('knowledge/concepts/eski.md', mtime=now - 90 * DAY)
        self.write('knowledge/concepts/WAL.MD', mtime=now - 84 * DAY)
        for seed in ('knowledge/INDEX.MD', 'knowledge/Log.md', 'knowledge/V3/outcomes.MD', 'knowledge/WAL.txt'):
            self.write(seed, '# Seed\n')
        for folder in ('knowledge', 'knowledge/concepts'):
            linter.generate_moc(self.vault, folder)
            self.assertTrue((self.vault / folder / 'MOC.md').is_file())
        found = self.freshness(now)
        self.assertEqual((found['latest_source'], found['days_ago']), ('knowledge/concepts/WAL.MD', 84))

    def test_the_frontmatter_utc_offset_is_kept_and_an_invalid_one_uses_the_file_time(self):
        instant, file_time = utc(2026, 9, 25, 10), utc(2026, 9, 25, 8)
        self.receipt('before', instant - 3600)
        self.receipt('after', instant + 3600)
        for value, expected in (('2026-09-25T10:00:00Z', instant), ('2026-09-25T15:45:00+05:45', instant),
                                ('"2026-09-25T10:00:00.250Z"', instant), ('2026-09-25T15:45:00+0545', instant),
                                ('2026-09-25 05:30:00-0430', instant),
                                ('2026-09-25T15:00:00+0360', file_time), ('2026-09-25T15:00:00+03:60', file_time),
                                ('2026-09-25 15:00-2400', file_time), ('2026-09-25 15:00-24:00', file_time)):
            with self.subTest(value=value):
                self.write('knowledge/concepts/wal.md', f'---\nupdated: {value}\n---\nx\n', file_time)
                found = self.freshness(instant + DAY)
                self.assertEqual((found['last_distilled_at'] // 1, found['receipts_since']),
                                 (expected, 1 if expected == instant else 2))

    def test_stop_hook_and_doctor_count_the_same_notes(self):
        for source, counted in (
                ('knowledge/concepts/a.md', True), ('🧠 500-Knowledge/b.md', True), ('500-Knowledge/alan/c.md', True),
                ('knowledge/v3/outcomes.md', False), ('knowledge/index.md', False), ('knowledge/log.md', False),
                ('knowledge/concepts/d.txt', False), ('📥 000-Inbox/e.md', False)):
            with self.subTest(source=source):
                receipt = {'refs': [source]}
                # A citation alone is not a write; the file must exist and be recent.
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=10)
                self.assertEqual(self.freshness()['latest_source'] == source, counted)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 0), counted)
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=30)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 20), counted)
                (self.vault / source).unlink()

    def test_doctor_says_unmeasured_and_keeps_conflicts_when_freshness_fails(self):
        self.write('AGENTS.md', '- `knowledge/` (elle düzenleme, derleyici yönetir)\n')
        with patch('beyin_v3_projections.knowledge_freshness', side_effect=OSError('evicted')):
            doc, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)
        self.assertEqual(code, 0, doc)
        self.assertEqual(doc['knowledge_freshness'], {'status': 'unavailable', 'error': 'OSError'})
        self.assertEqual((len(doc['instruction_conflicts']), doc['status']), (1, 'needs_attention'))
        text = beyin_entry.human_result(doc, 'doctor')
        self.assertIn('Son bilgi damıtması: ölçülemedi (OSError)', text)
        self.assertNotIn('henüz kavram notu damıtılmadı', text)

    def test_only_v2_compiler_wording_outside_the_managed_block_is_a_conflict(self):
        block = ('<!-- beyin-v3:start -->\n## V3 companion\nThe active agent now performs knowledge synthesis.\n'
                 '<!-- beyin-v3:end -->\n')
        for line, count in (
                ('', 0),
                ('knowledge/ notlarına dokunmadan önce knowledge/index.md oku.', 0),
                ('Old compiler is retired; agents write knowledge/concepts directly.', 0),
                ('Operator knowledge base: derleyici çıktısı değil, elle yazılır.', 0),
                ('Gece derleyicisi artık yok; knowledge/ notlarını ajan damıtır.', 0),
                ('- `knowledge/` (elle düzenleme, derleyici yönetir)', 1),
                ('- KNOWLEDGE/ (ELLE DÜZENLEME, DERLEYİCİ YÖNETİR)', 1),
                ('- knowledge/ is compiler-managed; do not edit.', 1),
                ('| Derlenmiş bilgi (makine) | knowledge/ (elle düzenleme, derleyici yönetir) |', 1)):
            with self.subTest(line=line):
                self.write('AGENTS.md', '# Kurallar\n\n' + line + '\n\n' + block)
                conflicts = check_instruction_conflicts(self.vault)
                self.assertEqual([row['file'] for row in conflicts], ['AGENTS.md'] * count)
        self.assertIn('derleyici yönetir', conflicts[0]['snippet'])
        text = beyin_entry.human_result({'instruction_conflicts': conflicts}, 'doctor')
        self.assertIn('Talimat çelişkisi: AGENTS.md içinde V2 derleyici ifadesi var', text)
        self.assertEqual(check_instruction_conflicts(ROOT / 'template'), [])

    def test_doctor_command_includes_freshness_and_conflicts(self):
        self.engine.note_create('knowledge/concepts/sample.md', 'Sample concept note.', {'id': 's-1'})
        self.write('AGENTS.md', 'knowledge/ klasörünü elle düzenleme, derleyici yönetir\n'
                                '<!-- beyin-v3:start -->\n<!-- beyin-v3:end -->\n')
        doc, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)
        self.assertEqual(code, 0)
        self.assertIsNotNone(doc['knowledge_freshness']['last_distilled_at'])
        self.assertEqual((len(doc['instruction_conflicts']), doc['status']), (1, 'needs_attention'))


NOW = time.mktime((2026, 12, 23, 12, 0, 0, 0, 0, -1))
OLD = '2026-09-24'  # 90 days before NOW
CASES = [(fmt, size) for fmt in ('yaml', 'json') for size in (10, 2040, 5000, 70000)]


class LongFrontmatterTest(LintVault):
    def note(self, source, fmt, size, body='# Heading\n', bom='', **meta):
        # The long value comes first, as a facts block or a description written before the dates does.
        meta = {'description': 'x' * size, **meta}
        header = (json.dumps(meta, ensure_ascii=False) if fmt == 'json'
                  else '\n'.join(f'{key}: {value}' for key, value in meta.items()))
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'{bom}---\n{header}\n---\n{body}', encoding='utf-8')
        os.utime(path, (NOW, NOW))  # a fresh sync or clone: the mtime says nothing

    def test_dates_titles_and_card_status_after_a_long_description(self):
        for fmt, size in CASES:
            with self.subTest(fmt=fmt, size=size):
                self.note('tasks/a.md', fmt, size, title='Teklif', status='active', updated_at=OLD)
                report = triage.scan_stale_tasks(self.vault, NOW)
                self.assertEqual(report['undated_tasks'], [])
                self.assertEqual([(row['title'], round(row['age_days'])) for row in report['stale_tasks']],
                                 [('Teklif', 90)])

                self.note('knowledge/old.md', fmt, size, title='Old', created=OLD)
                self.note('knowledge/a.md', fmt, size, title='Kavram', created='2026-12-22')
                self.note('knowledge/b.md', fmt, size, body='# Gövde başlığı\n', created='2026-12-22')
                items = triage.scan_knowledge_digest(self.vault, NOW)['items']
                self.assertEqual({(item['path'], item['title'], item['date_source']) for item in items},
                                 {('knowledge/a.md', 'Kavram', 'created'),
                                  ('knowledge/b.md', 'Gövde başlığı', 'created')})

                self.note('Inbox/done.md', fmt, size, tur='yakala', durum='islendi', created=OLD)
                self.note('Inbox/waiting.md', fmt, size, created=OLD, bom='\ufeff' if size == 5000 else '')
                (row,) = hygiene.inbox_report(self.vault, now=NOW)['folders']
                self.assertEqual((row['notes'], row['oldest_days']), (1, 90))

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
