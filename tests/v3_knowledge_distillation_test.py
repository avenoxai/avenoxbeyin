"""When knowledge was last distilled, and V2 compiler instructions that contradict V3."""
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_entry
import beyin_v3_lint
from beyin_v3_projections import check_instruction_conflicts, is_distilled_note, knowledge_freshness
from beyin_v3_sync import SyncEngine

DAY = 86400


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hook = load('distillation_hook', 'template/.claude/scripts/beyin_v3_hook.py')
cli = load('distillation_cli', 'scripts/beyin_v3.py')


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


class KnowledgeDistillationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir()
        self.engine = SyncEngine(self.vault, self.state)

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
                self.assertIn('Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam 0 oturum kaydı', text)
                self.assertNotIn('bugün', text)
        # A note written by hand in the same template folder counts.
        self.write('🧠 500-Knowledge/elle.md', '# Elle yazılmış not\n')
        self.assertEqual(self.freshness()['latest_source'], '🧠 500-Knowledge/elle.md')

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

    def test_the_latest_note_in_a_sensitive_folder_is_dated_not_named(self):
        self.write('knowledge/Müşteriler/Veli Borcu.md', '# Veli\n')
        found = self.freshness()
        self.assertEqual((found['latest_source'], found['days_ago']), (None, 0))

    def test_a_map_written_by_moc_is_not_a_distillation(self):
        now = time.time()
        self.write('knowledge/concepts/wal.md', '# WAL\n', now - 84 * DAY)
        for folder in ('knowledge', 'knowledge/concepts'):
            beyin_v3_lint.generate_moc(self.vault, folder)
            self.assertTrue((self.vault / folder / 'MOC.md').is_file())
        found = self.freshness(now)
        self.assertEqual((found['latest_source'], found['days_ago']), ('knowledge/concepts/wal.md', 84))

    def test_upper_case_md_note_counts_as_distilled_like_sync_reads_it(self):
        now = time.time()
        self.write('knowledge/concepts/eski.md', mtime=now - 5 * DAY)
        self.write('knowledge/concepts/WAL.MD', mtime=now - DAY)
        self.assertTrue(is_distilled_note('knowledge/concepts/WAL.MD'))
        self.assertFalse(is_distilled_note('knowledge/concepts/WAL.txt'))
        # An old upper-case compiler seed stays a seed, like knowledge/index.md and log.md.
        for seed in ('knowledge/INDEX.MD', 'knowledge/Log.md', 'knowledge/V3/outcomes.MD'):
            self.assertFalse(is_distilled_note(seed), seed)
            self.write(seed, '# Seed\n')
        found = self.freshness(now)
        self.assertEqual((found['latest_source'], found['days_ago']), ('knowledge/concepts/WAL.MD', 1))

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

    def test_the_template_knowledge_root_counts(self):
        self.write('🧠 500-Knowledge/Araştırmalar/wal.md', '# WAL\n')
        found = self.freshness()
        self.assertIsNotNone(found['last_distilled_at'])
        self.assertEqual(found['latest_source'], '🧠 500-Knowledge/Araştırmalar/wal.md')
        text = beyin_entry.human_result({'knowledge_freshness': found}, 'doctor')
        self.assertIn('Son bilgi damıtması: bugün', text)

    def test_stop_hook_and_doctor_count_the_same_notes(self):
        for index, (source, counted) in enumerate((
                ('knowledge/concepts/a.md', True), ('🧠 500-Knowledge/b.md', True), ('500-Knowledge/alan/c.md', True),
                ('knowledge/v3/outcomes.md', False), ('knowledge/index.md', False), ('knowledge/log.md', False),
                ('knowledge/concepts/d.txt', False), ('📥 000-Inbox/e.md', False))):
            with self.subTest(source=source):
                self.vault = self.root / ('case-%d' % index)
                self.vault.mkdir()
                self.engine = SyncEngine(self.vault, self.root / ('state-%d' % index))
                receipt = {'refs': [source]}
                # A citation alone is not a write; the file must exist and be recent.
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=10)
                self.assertEqual(self.freshness()['latest_source'] == source, counted)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 0), counted)
                self.assertFalse(hook._has_knowledge_update(self.vault, receipt, 20))
                self.write(source, mtime=30)
                self.assertEqual(hook._has_knowledge_update(self.vault, receipt, 20), counted)

    def test_doctor_says_unmeasured_and_keeps_conflicts_when_freshness_fails(self):
        self.write('AGENTS.md', '- `knowledge/` (elle düzenleme, derleyici yönetir)\n')
        with patch('beyin_v3_projections.knowledge_freshness', side_effect=OSError('evicted')):
            doc, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor'], return_result=True)
        self.assertEqual(code, 0, doc)
        self.assertEqual(doc['knowledge_freshness'], {'status': 'unavailable', 'error': 'OSError'})
        self.assertEqual(len(doc['instruction_conflicts']), 1)
        self.assertEqual(doc['status'], 'needs_attention')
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
        done = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                               '--state', str(self.state), 'doctor'], capture_output=True, text=True, check=True)
        doc = json.loads(done.stdout)
        self.assertIsNotNone(doc['knowledge_freshness']['last_distilled_at'])
        self.assertEqual(len(doc['instruction_conflicts']), 1)
        self.assertEqual(doc['status'], 'needs_attention')


if __name__ == '__main__':
    unittest.main()
