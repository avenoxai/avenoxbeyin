"""Tests for knowledge distillation recency and V2 instruction conflicts (Issue #109)."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
import importlib.util
import io
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_entry
from beyin_v3_projections import knowledge_freshness, check_instruction_conflicts
from beyin_v3_sync import SyncEngine


class KnowledgeDistillationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.state.mkdir()

    def test_knowledge_freshness_clean_vault_without_knowledge(self):
        """When no knowledge notes exist, last_distilled_at is None and total receipts are reported."""
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db)
        self.assertIsNone(freshness['last_distilled_at'])
        self.assertIsNone(freshness['days_ago'])
        self.assertEqual(freshness['receipts_since'], 0)
        self.assertEqual(freshness['total_receipts'], 0)

        # Human rendering check
        text = beyin_entry.human_result({'knowledge_freshness': freshness}, 'doctor')
        self.assertIn('Son bilgi damıtması: henüz kavram notu damıtılmadı (toplam 0 oturum kaydı', text)

    def test_knowledge_freshness_counts_receipts_since_last_knowledge_update(self):
        """Knowledge freshness calculates days ago and counts only receipts created since."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        five_days_ago = now - 5 * 86400

        # Create knowledge note with mtime 5 days ago
        kn_dir = self.vault / 'knowledge/concepts'
        kn_dir.mkdir(parents=True)
        note = kn_dir / 'sqlite-wal.md'
        note.write_text('# SQLite WAL\nDetails here.', encoding='utf-8')
        os.utime(note, (five_days_ago, five_days_ago))

        # Receipt 1: created 6 days ago (before knowledge note)
        t_6d = datetime.fromtimestamp(now - 6 * 86400, timezone.utc).isoformat()
        # Receipt 2: created 3 days ago (after knowledge note)
        t_3d = datetime.fromtimestamp(now - 3 * 86400, timezone.utc).isoformat()
        # Receipt 3: created 1 day ago (after knowledge note)
        t_1d = datetime.fromtimestamp(now - 1 * 86400, timezone.utc).isoformat()

        with engine.store._connect() as db:
            db.execute("INSERT INTO receipts VALUES (?,?)", ('r1', json.dumps({'event_id': 'r1', 'created_at': t_6d})))
            db.execute("INSERT INTO receipts VALUES (?,?)", ('r2', json.dumps({'event_id': 'r2', 'created_at': t_3d})))
            db.execute("INSERT INTO receipts VALUES (?,?)", ('r3', json.dumps({'event_id': 'r3', 'created_at': t_1d})))

            freshness = knowledge_freshness(self.vault, db, now=now)

        self.assertEqual(freshness['days_ago'], 5)
        self.assertEqual(freshness['receipts_since'], 2)
        self.assertEqual(freshness['total_receipts'], 3)
        self.assertEqual(freshness['latest_source'], 'knowledge/concepts/sqlite-wal.md')

        text = beyin_entry.human_result({'knowledge_freshness': freshness}, 'doctor')
        self.assertIn('Son bilgi damıtması: 5 gün önce (o tarihten beri 2 oturum kaydı)', text)

    def test_knowledge_freshness_ignores_generated_projections_and_gitkeep(self):
        """knowledge/v3/outcomes.md (generated receipt view) and .gitkeep must not count as knowledge distillation."""
        engine = SyncEngine(self.vault, self.state)
        now = time.time()

        # Add .gitkeep and generated outcomes
        v3_dir = self.vault / 'knowledge/v3'
        v3_dir.mkdir(parents=True)
        (self.vault / 'knowledge/.gitkeep').touch()
        outcomes = v3_dir / 'outcomes.md'
        outcomes.write_text('---\n{"generated": true}\n---\n# Outcomes', encoding='utf-8')

        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)

        self.assertIsNone(freshness['last_distilled_at'])
        self.assertIsNone(freshness['latest_source'])

    def test_knowledge_freshness_reads_frontmatter_after_a_bom(self):
        """Notepad saves UTF-8 with a BOM; sync still reads the frontmatter, so freshness must too."""
        engine = SyncEngine(self.vault, self.state)
        now = datetime(2026, 9, 25, 12, tzinfo=timezone.utc).timestamp()
        concepts = self.vault / 'knowledge/concepts'
        concepts.mkdir(parents=True)
        (concepts / 'wal.md').write_text('\ufeff---\nupdated: 2026-06-01\n---\nx\n', encoding='utf-8')
        (concepts / 'view.md').write_text('\ufeff---\n{"generated": true}\n---\n# Görünüm\n', encoding='utf-8')
        for note in concepts.iterdir():
            os.utime(note, (now, now))  # a fresh checkout
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual(freshness['latest_source'], 'knowledge/concepts/wal.md')
        self.assertGreaterEqual(freshness['days_ago'], 115)

    def test_knowledge_freshness_ignores_template_seed_files(self):
        """A fresh install ships knowledge/index.md and log.md; they are not a distillation."""
        engine = SyncEngine(self.vault, self.state)
        (self.vault / 'knowledge/concepts').mkdir(parents=True)
        (self.vault / 'knowledge/concepts/.gitkeep').touch()
        (self.vault / 'knowledge/index.md').write_text('# Bilgi Tabanı İndeksi\n', encoding='utf-8')
        (self.vault / 'knowledge/log.md').write_text('# Derleme Günlüğü\n', encoding='utf-8')
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db)
        self.assertIsNone(freshness['last_distilled_at'])
        text = beyin_entry.human_result({'knowledge_freshness': freshness}, 'doctor')
        self.assertIn('henüz kavram notu damıtılmadı', text)
        self.assertNotIn('bugün', text)

    def test_knowledge_freshness_prefers_frontmatter_date_over_checkout_mtime(self):
        """git checkout and iCloud restore reset mtime; the recorded updated/modified date wins."""
        engine = SyncEngine(self.vault, self.state)
        now = datetime(2026, 9, 25, 12, tzinfo=timezone.utc).timestamp()
        concepts = self.vault / 'knowledge/concepts'
        concepts.mkdir(parents=True)
        (concepts / 'yaml.md').write_text('---\ntitle: WAL\nupdated: 2026-06-01\n---\nx\n', encoding='utf-8')
        (concepts / 'json.md').write_text('---\n{"id": "j", "modified": "2026-06-10T08:00:00"}\n---\nx\n', encoding='utf-8')
        for note in concepts.iterdir():
            os.utime(note, (now, now))  # what a fresh checkout looks like
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual(freshness['latest_source'], 'knowledge/concepts/json.md')
        self.assertGreaterEqual(freshness['days_ago'], 106)

    def test_the_latest_note_in_a_sensitive_folder_is_dated_not_named(self):
        engine = SyncEngine(self.vault, self.state)
        note = self.vault / 'knowledge/Müşteriler/Veli Borcu.md'
        note.parent.mkdir(parents=True)
        note.write_text('# Veli\n', encoding='utf-8')
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db)
        self.assertEqual((freshness['latest_source'], freshness['days_ago']), (None, 0))

    def test_knowledge_freshness_skips_index_excluded_dirs(self):
        from beyin_v3_projections import EXCLUDED_DIRS_ROW, EXCLUDED_ROOT_DIRS_ROW
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        secret = self.vault / 'knowledge/client-x/acquisition-plan.md'
        secret.parent.mkdir(parents=True)
        secret.write_text('# Acquisition Plan\n', encoding='utf-8')
        os.utime(secret, (now - 86400, now - 86400))

        with engine.store._connect() as db:
            db.execute('INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)',
                       (EXCLUDED_DIRS_ROW, json.dumps(['client-x'])))
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['last_distilled_at'], freshness['days_ago']),
                         (None, None, None))

        public = self.vault / 'knowledge/concepts/public.md'
        public.parent.mkdir(parents=True)
        public.write_text('# Public\n', encoding='utf-8')
        os.utime(public, (now - 5 * 86400, now - 5 * 86400))
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['days_ago']), ('knowledge/concepts/public.md', 5))

        with engine.store._connect() as db:
            db.execute('INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)',
                       (EXCLUDED_DIRS_ROW, json.dumps([])))
            db.execute('INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?)',
                       (EXCLUDED_ROOT_DIRS_ROW, json.dumps(['knowledge'])))
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['last_distilled_at'], freshness['days_ago']),
                         (None, None, None))

    def test_knowledge_freshness_does_not_name_unclosed_private_frontmatter(self):
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        note = self.vault / 'knowledge/client-x-unclosed.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        for name, raw in (
            ('unclosed-utf8', '---\nvisibility: private\nbody'.encode('utf-8')),
            ('unclosed-bom', '\ufeff---\nvisibility: private\nbody'.encode('utf-8')),
            ('unclosed-utf16', '---\nvisibility: private\nbody'.encode('utf-16')),
            ('unclosed-crlf', '---\r\nvisibility: private\r\nbody'.encode('utf-8')),
        ):
            with self.subTest(name=name):
                note.write_bytes(raw)
                os.utime(note, (now - 2 * 86400, now - 2 * 86400))
                with engine.store._connect() as db:
                    freshness = knowledge_freshness(self.vault, db, now=now)
                self.assertEqual((freshness['latest_source'], freshness['days_ago']), (None, 2))
        note.write_text('# Public note\n', encoding='utf-8')
        os.utime(note, (now - 2 * 86400, now - 2 * 86400))
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['days_ago']), ('knowledge/client-x-unclosed.md', 2))

    def test_a_map_written_by_moc_is_not_a_distillation(self):
        import beyin_v3_lint
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        note = self.vault / 'knowledge/concepts/wal.md'
        note.parent.mkdir(parents=True)
        note.write_text('# WAL\n', encoding='utf-8')
        os.utime(note, (now - 84 * 86400,) * 2)
        for folder in ('knowledge', 'knowledge/concepts'):
            beyin_v3_lint.generate_moc(self.vault, folder)
            self.assertTrue((self.vault / folder / 'MOC.md').is_file())
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['days_ago']), ('knowledge/concepts/wal.md', 84))

    def test_upper_case_md_note_counts_as_distilled_like_sync_reads_it(self):
        from beyin_v3_projections import is_distilled_note
        engine = SyncEngine(self.vault, self.state)
        now = time.time()
        old, new = self.vault / 'knowledge/concepts/eski.md', self.vault / 'knowledge/concepts/WAL.MD'
        old.parent.mkdir(parents=True)
        for path, age in ((old, 5), (new, 1)):
            path.write_text('# Not\n', encoding='utf-8')
            os.utime(path, (now - age * 86400, now - age * 86400))
        self.assertTrue(is_distilled_note('knowledge/concepts/WAL.MD'))
        self.assertFalse(is_distilled_note('knowledge/concepts/WAL.txt'))
        # An old upper-case compiler seed stays a seed, like knowledge/index.md and log.md.
        for seed in ('knowledge/INDEX.MD', 'knowledge/Log.md', 'knowledge/V3/outcomes.MD'):
            self.assertFalse(is_distilled_note(seed), seed)
            (self.vault / seed).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / seed).write_text('# Seed\n', encoding='utf-8')
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db, now=now)
        self.assertEqual((freshness['latest_source'], freshness['days_ago']), ('knowledge/concepts/WAL.MD', 1))

    def test_knowledge_freshness_keeps_the_frontmatter_utc_offset(self):
        """updated: ...Z or ...+05:45 is one instant; dropping the suffix read it as local wall time."""
        engine = SyncEngine(self.vault, self.state)
        instant = datetime(2026, 9, 25, 10, tzinfo=timezone.utc).timestamp()
        note = self.vault / 'knowledge/concepts/wal.md'
        note.parent.mkdir(parents=True)
        with engine.store._connect() as db:
            for event_id, hour in (('before', 9), ('after', 11)):
                created = datetime(2026, 9, 25, hour, tzinfo=timezone.utc).isoformat()
                db.execute('INSERT INTO receipts VALUES (?,?)',
                           (event_id, json.dumps({'event_id': event_id, 'created_at': created})))
            for value in ('2026-09-25T10:00:00Z', '2026-09-25T15:45:00+05:45',
                          '"2026-09-25T10:00:00.250Z"', '2026-09-25T15:45:00+0545',
                          '2026-09-25 05:30:00-0430'):
                note.write_text(f'---\nupdated: {value}\n---\nx\n', encoding='utf-8')
                freshness = knowledge_freshness(self.vault, db, now=instant + 86400)
                self.assertEqual((value, freshness['last_distilled_at'] // 1, freshness['receipts_since']),
                                 (value, instant, 1))

    def test_knowledge_freshness_uses_mtime_for_invalid_offsets(self):
        engine = SyncEngine(self.vault, self.state)
        note = self.vault / 'knowledge/concepts/wal.md'
        note.parent.mkdir(parents=True)
        fallback = datetime(2026, 9, 25, 9, tzinfo=timezone.utc).timestamp()
        for value in ('2026-09-25T15:00:00+0360', '2026-09-25T15:00:00+03:60',
                      '2026-09-25 15:00-2400', '2026-09-25 15:00-24:00'):
            with self.subTest(value=value):
                note.write_text(f'---\nupdated: {value}\n---\nx\n', encoding='utf-8')
                os.utime(note, (fallback, fallback))
                with engine.store._connect() as db:
                    freshness = knowledge_freshness(self.vault, db, now=fallback + 86400)
                self.assertEqual(freshness['last_distilled_at'], fallback)

    def test_knowledge_freshness_counts_template_knowledge_root(self):
        """The official template keeps notes in 🧠 500-Knowledge/; the Stop hook already counts them (#197)."""
        engine = SyncEngine(self.vault, self.state)
        note = self.vault / '🧠 500-Knowledge/Araştırmalar/wal.md'
        note.parent.mkdir(parents=True)
        note.write_text('# WAL\n', encoding='utf-8')
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db)
        self.assertIsNotNone(freshness['last_distilled_at'])
        self.assertEqual(freshness['latest_source'], '🧠 500-Knowledge/Araştırmalar/wal.md')
        text = beyin_entry.human_result({'knowledge_freshness': freshness}, 'doctor')
        self.assertIn('Son bilgi damıtması: bugün', text)

    def test_knowledge_freshness_still_skips_generated_views_with_all_roots(self):
        engine = SyncEngine(self.vault, self.state)
        (self.vault / 'knowledge/v3').mkdir(parents=True)
        (self.vault / 'knowledge/v3/outcomes.md').write_text('# Outcomes\n', encoding='utf-8')
        (self.vault / 'knowledge/index.md').write_text('# İndeks\n', encoding='utf-8')
        (self.vault / '🧠 500-Knowledge').mkdir()
        (self.vault / '🧠 500-Knowledge/.gitkeep').touch()
        with engine.store._connect() as db:
            freshness = knowledge_freshness(self.vault, db)
        self.assertIsNone(freshness['last_distilled_at'])
        self.assertIsNone(freshness['latest_source'])

    def test_knowledge_freshness_skips_generated_frontmatter_in_template_root(self):
        """Doctor reads the frontmatter, so a generated: true note is no distillation in any root; a hand-edited one is."""
        engine = SyncEngine(self.vault, self.state)
        root = self.vault / '🧠 500-Knowledge'
        root.mkdir()
        (root / 'özet.md').write_text('---\ngenerated: true\n---\n# Üretilmiş özet\n', encoding='utf-8')
        with engine.store._connect() as db:
            self.assertIsNone(knowledge_freshness(self.vault, db)['latest_source'])
            (root / 'elle.md').write_text('# Elle yazılmış not\n', encoding='utf-8')
            self.assertEqual(knowledge_freshness(self.vault, db)['latest_source'], '🧠 500-Knowledge/elle.md')

    def test_stop_hook_and_doctor_count_the_same_notes(self):
        spec = importlib.util.spec_from_file_location('v3_distillation_hook', ROOT / 'template/.claude/scripts/beyin_v3_hook.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        cases = {
            'knowledge/concepts/a.md': True,
            '🧠 500-Knowledge/b.md': True,
            '500-Knowledge/alan/c.md': True,
            'knowledge/v3/outcomes.md': False,
            'knowledge/index.md': False,
            'knowledge/log.md': False,
            'knowledge/concepts/d.txt': False,
            '📥 000-Inbox/e.md': False,
        }
        for index, (relative, counted) in enumerate(cases.items()):
            with self.subTest(relative=relative):
                vault = Path(self.tmp.name) / ('case-%d' % index)
                note = vault / relative
                note.parent.mkdir(parents=True)
                note.write_text('# not\n', encoding='utf-8')
                engine = SyncEngine(vault, Path(self.tmp.name) / ('state-%d' % index))
                with engine.store._connect() as db:
                    doctor_counts = knowledge_freshness(vault, db)['latest_source'] == relative
                hook_counts = hook._has_knowledge_update(vault, {'refs': [relative]}, 0)
                self.assertEqual((doctor_counts, hook_counts), (counted, counted))

    def test_stop_hook_receipt_refs_need_a_recent_file_and_the_shared_filter(self):
        """A citation alone is not a write; real recent files still use the shared filter."""
        spec = importlib.util.spec_from_file_location('v3_distillation_hook_refs', ROOT / 'template/.claude/scripts/beyin_v3_hook.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        cases = {
            'knowledge/concepts/a.md': True,
            '🧠 500-Knowledge/b.md': True,
            'knowledge/concepts/d.txt': False,
            'knowledge/v3/outcomes.md': False,
            'knowledge/log.md': False,
            '📥 000-Inbox/e.md': False,
        }
        for index, (ref, counted) in enumerate(cases.items()):
            with self.subTest(ref=ref):
                vault = Path(self.tmp.name) / f'ref-vault-{index}'
                vault.mkdir()
                receipt = {'refs': [ref]}
                self.assertFalse(hook._has_knowledge_update(vault, receipt, 20))
                note = vault / ref
                note.parent.mkdir(parents=True, exist_ok=True)
                note.write_text('# Knowledge\n', encoding='utf-8')
                os.utime(note, (10, 10))
                self.assertFalse(hook._has_knowledge_update(vault, receipt, 20))
                os.utime(note, (30, 30))
                self.assertEqual(hook._has_knowledge_update(vault, receipt, 20), counted)

    def test_doctor_renders_unavailable_freshness_as_unmeasured(self):
        text = beyin_entry.human_result(
            {'knowledge_freshness': {'status': 'unavailable', 'error': 'OperationalError'}}, 'doctor')
        self.assertIn('Son bilgi damıtması: ölçülemedi (OperationalError)', text)
        self.assertNotIn('henüz kavram notu damıtılmadı', text)

    def test_doctor_keeps_conflicts_when_freshness_fails(self):
        (self.vault / 'AGENTS.md').write_text('- `knowledge/` (elle düzenleme, derleyici yönetir)\n', encoding='utf-8')
        spec = importlib.util.spec_from_file_location('v3_distillation_cli', ROOT / 'scripts/beyin_v3.py')
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        out = io.StringIO()
        with patch('beyin_v3_projections.knowledge_freshness', side_effect=OSError('evicted')), redirect_stdout(out):
            self.assertEqual(cli.main(['--vault', str(self.vault), '--state', str(self.state), 'doctor']), 0)
        doc = json.loads(out.getvalue())
        self.assertEqual(doc['knowledge_freshness'], {'status': 'unavailable', 'error': 'OSError'})
        self.assertEqual(len(doc['instruction_conflicts']), 1)
        self.assertEqual(doc['status'], 'needs_attention')

    def test_instruction_conflicts_detected_outside_managed_block(self):
        """Legacy V2 compiler instructions outside the managed block are detected and flagged."""
        agents_md = self.vault / 'AGENTS.md'
        agents_md.write_text(
            "# Kurallar\n\n"
            "| Derlenmiş bilgi (makine) | knowledge/ (elle düzenleme, derleyici yönetir) |\n\n"
            "<!-- beyin-v3:start -->\n"
            "## V3 companion\n"
            "The active agent now performs knowledge synthesis.\n"
            "<!-- beyin-v3:end -->\n",
            encoding='utf-8'
        )

        conflicts = check_instruction_conflicts(self.vault)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]['file'], 'AGENTS.md')
        self.assertIn('derleyici yönetir', conflicts[0]['snippet'])

        # Doctor output test
        text = beyin_entry.human_result({'instruction_conflicts': conflicts}, 'doctor')
        self.assertIn('Talimat çelişkisi: AGENTS.md içinde V2 derleyici ifadesi var', text)

    def test_instruction_conflicts_clean_managed_vault(self):
        """Standard clean V3 vaults without legacy compiler warnings produce no conflicts."""
        agents_md = self.vault / 'AGENTS.md'
        agents_md.write_text(
            "# Proje\n\n"
            "<!-- beyin-v3:start -->\n"
            "The active agent now performs knowledge synthesis.\n"
            "<!-- beyin-v3:end -->\n",
            encoding='utf-8'
        )

        conflicts = check_instruction_conflicts(self.vault)
        self.assertEqual(conflicts, [])

    def test_instruction_conflicts_ignore_unrelated_rules(self):
        """Only V2 wording that hands knowledge/ to the compiler counts; ordinary rules do not."""
        clean = [
            'knowledge/ notlarına dokunmadan önce knowledge/index.md oku.',
            'Old compiler is retired; agents write knowledge/concepts directly.',
            'Operator knowledge base: derleyici çıktısı değil, elle yazılır.',
            'Gece derleyicisi artık yok; knowledge/ notlarını ajan damıtır.',
        ]
        for line in clean:
            with self.subTest(line=line):
                (self.vault / 'AGENTS.md').write_text('# Kurallar\n' + line + '\n', encoding='utf-8')
                self.assertEqual(check_instruction_conflicts(self.vault), [])
        for line in ('- `knowledge/` (elle düzenleme, derleyici yönetir)',
                     '- KNOWLEDGE/ (ELLE DÜZENLEME, DERLEYİCİ YÖNETİR)',
                     '- knowledge/ is compiler-managed; do not edit.'):
            with self.subTest(line=line):
                (self.vault / 'AGENTS.md').write_text(line + '\n', encoding='utf-8')
                self.assertEqual(len(check_instruction_conflicts(self.vault)), 1)

    def test_shipped_template_instructions_have_no_conflict(self):
        template = ROOT / 'template'
        self.assertEqual(check_instruction_conflicts(template), [])

    def test_doctor_cli_includes_freshness_and_conflicts(self):
        """Full CLI 'doctor' command includes knowledge_freshness and instruction_conflicts in JSON output."""
        engine = SyncEngine(self.vault, self.state)
        engine.note_create('knowledge/concepts/sample.md', 'Sample concept note.', {'id': 's-1'})

        agents_md = self.vault / 'AGENTS.md'
        agents_md.write_text(
            "knowledge/ klasörünü elle düzenleme, derleyici yönetir\n"
            "<!-- beyin-v3:start -->\n"
            "<!-- beyin-v3:end -->\n",
            encoding='utf-8'
        )

        cmd = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), 'doctor']
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
        doc = json.loads(proc.stdout)

        self.assertIn('knowledge_freshness', doc)
        self.assertIsNotNone(doc['knowledge_freshness']['last_distilled_at'])
        self.assertIn('instruction_conflicts', doc)
        self.assertEqual(len(doc['instruction_conflicts']), 1)
        self.assertEqual(doc['status'], 'needs_attention')


if __name__ == '__main__':
    unittest.main()
