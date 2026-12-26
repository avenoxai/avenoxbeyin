"""Homepage-create replay must treat non-finite JSON values as NoteConflict(UNCONFIRMED)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_homepages import CELL, UNCONFIRMED, create as create_homepage  # noqa: E402
from beyin_v3_notes import NoteConflict  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402


class HomepageCreateReplayNonFiniteTest(unittest.TestCase):
    def test_nonfinite_shown_value_raises_unconfirmed_conflict(self):
        for token in ('NaN', 'Infinity', '-Infinity'):
            with self.subTest(token=token), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                vault = root / 'vault'
                state = root / 'state'
                (vault / 'notes').mkdir(parents=True)
                source = vault / 'notes' / 'kaynak.md'
                front = {'id': 'kaynak', 'kind': 'note', 'project': 'demo', 'facts': {'sayi': 5}}
                source.write_text('---\n' + json.dumps(front) + '\n---\n# Kaynak\n', encoding='utf-8')
                engine = SyncEngine(vault, state)
                engine.sync()
                request = {
                    'source': 'notes/Ana Sayfa.md',
                    'expected_sha256': None,
                    'title': 'Ozet',
                    'project': 'demo',
                    'selections': [{
                        'source': 'notes/kaynak.md',
                        'fields': [{'field': 'facts.sayi', 'label': 'Sayi', 'editable': True}],
                    }],
                }
                created = create_homepage(engine, request)
                self.assertEqual(created['status'], 'written')
                home = vault / 'notes' / 'Ana Sayfa.md'
                content = home.read_text(encoding='utf-8')
                mutated = CELL.sub(lambda m: m.group(0).replace('>' + m.group(2) + '<', '>' + token + '<', 1), content, count=1)
                self.assertNotEqual(mutated, content)
                home.write_text(mutated, encoding='utf-8')
                with self.assertRaises(NoteConflict) as ctx:
                    create_homepage(engine, request)
                self.assertEqual(str(ctx.exception), UNCONFIRMED)


if __name__ == '__main__':
    unittest.main()
