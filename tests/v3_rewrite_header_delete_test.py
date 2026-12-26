"""Regression tests: rewrite_header removes deleted keys from YAML headers without losing YAML or comments."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from beyin_v3_sync import SyncEngine, parse, rewrite_header


class RewriteHeaderDeleteTest(unittest.TestCase):
    def _make_engine(self, tmp):
        vault = Path(tmp) / 'vault'
        state = Path(tmp) / 'state'
        (vault / 'tasks').mkdir(parents=True)
        return vault, state, SyncEngine(vault, state)

    def test_reopen_done_task_preserves_yaml_and_unrelated_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            task_path = vault / 'tasks' / 't1.md'
            task_path.write_text(
                '---\n'
                'id: t1\n'
                'kind: task\n'
                'status: done\n'
                'owner: alice # lead owner\n'
                'completed_at: 2026-12-20\n'
                'revision: 1\n'
                '---\n'
                'Task body\n',
                encoding='utf-8',
            )
            engine.sync()

            engine.update_task('t1', 1, {'status': 'active'})
            written = task_path.read_text(encoding='utf-8')
            self.assertNotIn('{\n  "id":', written)
            self.assertIn('owner: alice # lead owner', written)
            self.assertNotIn('completed_at:', written)
            meta, body = parse(written)
            self.assertEqual(meta['status'], 'active')
            self.assertNotIn('completed_at', meta)
            self.assertEqual(meta['revision'], 2)
            self.assertEqual(body, 'Task body\n')

    def test_reopen_done_task_without_comments_stays_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            task_path = vault / 'tasks' / 't2.md'
            task_path.write_text(
                '---\n'
                'id: t2\n'
                'kind: task\n'
                'status: done\n'
                'owner: alice\n'
                'tags:\n'
                '- alpha\n'
                '- beta\n'
                'completed_at: 2026-12-20\n'
                'revision: 1\n'
                '---\n'
                'Body\n',
                encoding='utf-8',
            )
            engine.sync()

            engine.update_task('t2', 1, {'status': 'active'})
            written = task_path.read_text(encoding='utf-8')
            self.assertNotIn('{\n  "id":', written)
            self.assertIn('tags:\n- alpha\n- beta\n', written)
            self.assertNotIn('completed_at:', written)
            meta, _ = parse(written)
            self.assertEqual(meta['tags'], ['alpha', 'beta'])
            self.assertNotIn('completed_at', meta)

    def test_reopen_done_task_with_comment_on_removed_field_still_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, _, engine = self._make_engine(tmp)
            task_path = vault / 'tasks' / 't3.md'
            task_path.write_text(
                '---\n'
                'id: t3\n'
                'kind: task\n'
                'status: done\n'
                'owner: alice\n'
                'completed_at: 2026-12-20 # done note\n'
                'revision: 1\n'
                '---\n'
                'Body\n',
                encoding='utf-8',
            )
            engine.sync()

            with self.assertRaises(ValueError) as ctx:
                engine.update_task('t3', 1, {'status': 'active'})
            self.assertIn('# comments', str(ctx.exception))

    def test_rewrite_header_removes_unindented_list_and_mapping_blocks(self):
        text = (
            '---\n'
            'title: Keep me\n'
            'obsolete_list:\n'
            '- one\n'
            '- two\n'
            'obsolete_map:\n'
            '  a: 1\n'
            '  b: 2\n'
            'owner: bob # keep comment\n'
            '---\n'
            'Body\n'
        )
        meta, body = parse(text)
        meta.pop('obsolete_list')
        meta.pop('obsolete_map')
        out = rewrite_header(text, body, meta)
        self.assertIn('title: Keep me', out)
        self.assertIn('owner: bob # keep comment', out)
        self.assertNotIn('obsolete_list', out)
        self.assertNotIn('obsolete_map', out)
        self.assertNotIn('{\n  "title":', out)
        parsed, rest = parse(out + body)
        self.assertEqual(parsed, meta)
        self.assertEqual(rest, body)

    def test_rewrite_header_removes_quoted_key_and_preserves_crlf(self):
        text = (
            '---\r\n'
            'title: Keep\r\n'
            'completed_at: "2026-12-20"\r\n'
            'owner: bob # note\r\n'
            '---\r\n'
            'Body\r\n'
        )
        meta, body = parse(text)
        meta.pop('completed_at')
        out = rewrite_header(text, body, meta)
        self.assertIn('\r\n', out)
        self.assertNotIn('completed_at', out)
        self.assertIn('owner: bob # note\r\n', out)
        parsed, rest = parse(out + body)
        self.assertEqual(parsed, meta)
        self.assertEqual(rest, body)


if __name__ == '__main__':
    unittest.main()
