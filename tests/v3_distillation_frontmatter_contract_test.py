#!/usr/bin/env python3
"""Regression tests for distillation frontmatter parsing parity with sync.parse."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3_projections as proj  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


class DistillationFrontmatterContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name) / 'vault'
        self.state = Path(self.tmp.name) / 'state'
        self.vault.mkdir()
        (self.vault / 'knowledge').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write_note(self, rel, text, mtime=None):
        path = self.vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_comment_and_string_mentions_of_generated_do_not_hide_human_notes(self):
        cases = {
            'knowledge/comment.md': '---\n# generated: true\ntitle: Human Note\n---\nBody\n',
            'knowledge/title.md': '---\ntitle: "How generated: true works"\n---\nBody\n',
            'knowledge/eq.md': '---\ndescription: "generated=true"\n---\nBody\n',
            'knowledge/nested.md': '---\nmetadata:\n  generated: true\n---\nBody\n',
            'knowledge/not_frontmatter.md': '---not-frontmatter\ngenerated: true\n---\nBody\n',
            'knowledge/string_false.md': '---\ngenerated: "true"\n---\nBody\n',
        }
        engine = SyncEngine(self.vault, self.state)
        for rel, content in cases.items():
            with self.subTest(note=rel):
                for existing in (self.vault / 'knowledge').glob('*.md'):
                    existing.unlink()
                self._write_note(rel, content)
                self.assertTrue(proj.is_distillation(self.vault, rel))
                with engine.store._connect() as db:
                    freshness = proj.knowledge_freshness(self.vault, db)
                self.assertEqual(freshness['latest_source'], rel)

    def test_real_generated_frontmatter_is_skipped_in_yaml_and_json(self):
        cases = {
            'knowledge/yaml.md': '---\ngenerated: true\n---\nBody\n',
            'knowledge/yaml_comment.md': '---\ngenerated: true # auto view\n---\nBody\n',
            'knowledge/json.md': '---\n{"generated": true, "kind": "receipt-index"}\n---\nBody\n',
            'knowledge/bom_crlf.md': '\ufeff---\r\ngenerated: true\r\n---\r\nBody\r\n',
        }
        engine = SyncEngine(self.vault, self.state)
        for rel, content in cases.items():
            with self.subTest(note=rel):
                for existing in (self.vault / 'knowledge').glob('*.md'):
                    existing.unlink()
                self._write_note(rel, content)
                self.assertFalse(proj.is_distillation(self.vault, rel))
                with engine.store._connect() as db:
                    freshness = proj.knowledge_freshness(self.vault, db)
                self.assertIsNone(freshness['latest_source'])

    def test_updated_ignores_comments_nested_keys_and_non_frontmatter_lines(self):
        fallback = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc).timestamp()
        cases = {
            'knowledge/comment_upd.md': '---\n# updated: 2099-01-01T00:00:00Z\ntitle: Note\n---\nBody\n',
            'knowledge/string_upd.md': '---\nsummary: "updated: 2099-01-01T00:00:00Z"\n---\nBody\n',
            'knowledge/nested_upd.md': '---\nmetadata:\n  updated: 2099-01-01T00:00:00Z\n---\nBody\n',
            'knowledge/not_fm_upd.md': '---intro\nupdated: 2099-01-01T00:00:00Z\n---\nBody\n',
        }
        engine = SyncEngine(self.vault, self.state)
        for rel, content in cases.items():
            with self.subTest(note=rel):
                for existing in (self.vault / 'knowledge').glob('*.md'):
                    existing.unlink()
                self._write_note(rel, content, mtime=fallback)
                with engine.store._connect() as db:
                    freshness = proj.knowledge_freshness(self.vault, db, now=fallback + 86400)
                self.assertEqual(freshness['last_distilled_at'], fallback)

    def test_delimiter_line_must_match_whole_line(self):
        expected = datetime(2026, 6, 15, 8, 30, tzinfo=timezone.utc).timestamp()
        self._write_note(
            'knowledge/dash_line.md',
            '---\ntitle: "hello"\n---not-a-close\ngenerated: true\nupdated: 2026-06-15T08:30:00Z\n---\nBody\n',
        )
        # sync rejects the stray ---not-a-close line in YAML, while top-level fallback still skips fake closes.
        self.assertFalse(proj.is_distillation(self.vault, 'knowledge/dash_line.md'))
        self._write_note(
            'knowledge/dash_line_upd.md',
            '---\ntitle: "hello"\n---not-a-close\nupdated: 2026-06-15T08:30:00Z\n---\nBody\n',
        )
        engine = SyncEngine(self.vault, self.state)
        with engine.store._connect() as db:
            freshness = proj.knowledge_freshness(self.vault, db, now=expected + 3600)
        self.assertEqual(freshness['last_distilled_at'], expected)


if __name__ == '__main__':
    unittest.main()
