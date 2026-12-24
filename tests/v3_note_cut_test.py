"""A note scoring far below the best one is not delivered with a prompt (#1235)."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'bench')]
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_jev_client as client  # noqa: E402
import beyin_v3_passage as passage  # noqa: E402
import note_cut  # noqa: E402

RIGHT = 'Kuzey deposunda raf etiketi basımı için termal yazıcı kullanılıyor.'
WEAK = 'Depo temizliği cuma günü yapılır, etiket sorusu olursa ofise sorulur.'
QUERY = 'kuzey deposunda raf etiketi basımı hangi termal yazıcı'


class NoteCutTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='v3-note-cut-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / 'vault').mkdir()
        self.store = runtime.MemoryStore(self.root / 'state', self.root / 'vault')
        self.addCleanup(self.store.close)
        # Only a jev.json written by a test may decide, not a switch in this machine's environment.
        clean = patch.dict(os.environ, clear=False)
        clean.start()
        self.addCleanup(clean.stop)
        for name in [name for name in os.environ if name.startswith('BEYIN_V3_')]:
            del os.environ[name]
        for n in range(12):
            self.add(f'dolgu{n}.md', f'Bahçe günlüğü {n}: sulama saati, gübre ve budama notları.')
        self.add('sag.md', RIGHT)
        self.add('zayif.md', WEAK)

    def add(self, source, text, **extra):
        path = self.root / 'vault' / source
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode())
        self.store.ingest(dict(dict(id=source, source=source, text=text, facts={}, kind='note', visibility='internal',
                                    updated_at='2026-10-11T10:00:00Z'), **extra))

    def sources(self, query=QUERY, **options):
        return [r['source'] for r in self.store.context_for('claude', query, strict=True, **options)['records']]

    def test_a_far_weaker_note_is_left_out(self):
        self.assertEqual(self.sources(), ['sag.md'])

    def test_the_best_note_stays_however_weak_it_is(self):
        self.assertEqual(self.sources('depo temizliği hangi gün yapılır, kapıyı kim açar, anahtar nerede durur'),
                         ['zayif.md'])

    def test_a_note_that_answers_another_word_of_the_prompt_stays(self):
        self.assertEqual(set(self.sources(QUERY + ', depo temizliği hangi gün')), {'sag.md', 'zayif.md'})

    def test_a_note_holding_an_exact_name_from_the_prompt_stays(self):
        for n, name in enumerate(('3.28.1', 'v3.28.1', 'A-1250', '6204-2RS', 'TKT-418', 'nginx.conf')):
            with self.subTest(name=name):
                self.add(f'kod{n}.md', WEAK + f' Kayıt {name.removeprefix("v")} için bakıldı.')
                self.assertIn(f'kod{n}.md', self.sources(QUERY + ' ' + name + "'e bak"))

    def test_a_kept_path_stays(self):
        (self.store.state_dir / 'retrieval.json').write_text('{"strict_keep": ["zayif.md"]}', encoding='utf-8')
        self.assertEqual(set(self.sources()), {'sag.md', 'zayif.md'})

    def test_a_finished_task_is_judged_by_its_words_not_its_status(self):
        self.add('gorev.md', RIGHT + ' Yazıcı ayarı bitti.', kind='task', status='done')
        self.assertIn('gorev.md', self.sources())

    def test_nothing_is_cut_while_jev_judges(self):
        client.set_mode(self.store.state_dir, 'on', enable=('auto_context',))
        self.assertEqual(set(self.sources()), {'sag.md', 'zayif.md'})
        client.set_mode(self.store.state_dir, 'off')
        self.assertEqual(self.sources(), ['sag.md'])

    def test_the_fixed_question_set_loses_no_right_note(self):
        groups = note_cut.measure(ROOT)['groups']
        self.assertEqual({name: row['right'] for name, row in groups.items()},
                         {'one': 19, 'two': 28, 'exact': 16, 'chatty': 7, 'closed': 6, 'silent': 0})
        self.assertEqual(groups['silent']['silent'], 12)


if __name__ == '__main__':
    unittest.main()
