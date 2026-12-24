"""A partly delivered note names its unread headings that hold the prompt's missing words (#1596)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'bench')]
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
import dated_evidence as probe  # noqa: E402

FILLER = ' Taş değirmen ununa her sabah ölçülü su ekleniyor.' * 42


class OmittedHeadingsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='v3-omitted-')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.turns = 0

    def turn(self, text, query=probe.QUESTION, limit=5000, **extra):
        """(whole context, its envelope) of a standalone prompt turn over one note."""
        self.turns += 1
        root = self.folder / str(self.turns)
        (root / 'vault').mkdir(parents=True)
        (root / 'vault/atlas.md').write_bytes(text.encode())
        store = runtime.MemoryStore(root / 'state', root / 'vault')
        store.ingest(dict(dict(id='atlas', source='atlas.md', text=text, facts={}, kind='note', visibility='internal',
                               updated_at='2026-10-11T10:00:00Z'), **extra))
        store.context_for('claude', query, strict=True)  # the index a read-only turn uses
        store.close()
        reader = runtime.MemoryStore(root / 'state', root / 'vault', read_only=True)
        self.addCleanup(reader.close)
        shown = hook.prompt_context(reader, 'claude', {'prompt': query, 'session_id': 's'}, limit).text
        self.assertLessEqual(len(shown), limit)
        return shown, json.JSONDecoder().raw_decode(shown[shown.index('{"records"'):])[0]

    def test_every_long_case_of_the_dated_example_names_its_unread_section(self):
        for case, heading in [('late', 'açılış tarihi'), ('mention', 'rota seçimi'),
                              ('revised', 'açılış tarihi'), ('reversed', 'rota seçimi')]:
            with self.subTest(case=case):
                hint = self.turn(probe.note(case))[1]['omitted_sections']
                self.assertEqual(list(hint), ['atlas.md'])
                self.assertTrue(hint['atlas.md'].startswith('bu notta ayrıca: '))
                self.assertIn(heading, hint['atlas.md'])

    def test_no_hint_without_an_unread_heading_that_answers(self):
        for case in ('early', 'short'):
            with self.subTest(case=case):
                self.assertNotIn('omitted_sections', self.turn(probe.note(case))[1])

    def test_the_hint_is_short(self):
        sections = ''.join(f'## Açılış tarihi {n} {"uzun " * 40}\nGün {n}.{FILLER}\n' for n in range(9))
        hint = self.turn('# Limon fırını\n## Teslim\nKutu teslim edildi, rota seçimi belli.' + FILLER + '\n' + sections,
                         'Limon fırını kutu teslim edildi rota seçimi belli mi, açılış ne zaman')[1]['omitted_sections']
        self.assertLessEqual(len(hint['atlas.md']), 270)

    def test_the_records_are_the_same_with_and_without_the_hint(self):
        text = probe.note('late')
        shown, envelope = self.turn(text)
        plain, bare = self.turn(text.replace('açılış tarihi', 'kapı boyası'))
        self.assertNotIn('omitted_sections', bare)
        self.assertEqual([r['text'] for r in envelope['records']], [r['text'] for r in bare['records']])
        self.assertLess(len(shown) - len(plain), 120)

    def test_a_full_turn_drops_the_hint_not_a_record(self):
        text = probe.note('late')
        roomy = self.turn(text)[0]
        shown, envelope = self.turn(text, limit=len(roomy) - 1)
        self.assertEqual([r['source'] for r in envelope['records']], ['atlas.md'])

    def test_a_chat_trace_never_names_other_sessions(self):
        self.assertNotIn('omitted_sections', self.turn(probe.note('late'), chat_trace=1)[1])


if __name__ == '__main__':
    unittest.main()
