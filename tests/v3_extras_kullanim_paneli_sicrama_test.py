"""extras/kullanim-paneli: tek istekte sıçrayan bağlam ölçümü."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extras' / 'kullanim-paneli'))

import usage  # noqa: E402


class ContextJumpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kullanim-paneli-sicrama-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _contexts(self, project, contexts):
        """Her sayı bir isteğin toplam bağlamıdır (input + cache yazma + cache okuma)."""
        path = self.root / 'projects' / project / f'{project}-oturum.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text(''.join(json.dumps(
            {'type': 'assistant', 'timestamp': f'2026-11-30T12:{n:02d}:00Z', 'requestId': f'{project}-{n}',
             'message': {'id': f'{project}-m{n}', 'model': 'claude-haiku-4-5',
                         'usage': {'input_tokens': 10 if context else 0, 'output_tokens': 5, 'cache_creation_input_tokens': 90 if context else 0,
                                   'cache_read_input_tokens': max(context - 100, 0)}}}) + '\n'
            for n, context in enumerate(contexts)), encoding='utf-8')

    def _summary(self, **filters):
        state, projects = self.root / 'state', self.root / 'projects'
        usage.ingest(state, projects_dir=projects)
        now = datetime(2026, 11, 30, 15, 0, 0, tzinfo=timezone.utc).timestamp()
        return usage.summary(state, days=30, projects_dir=projects, now=now, **filters)

    def test_jumps_are_counted_per_project_from_measured_usage(self):
        self._contexts('dokum', [50_000, 180_000, 185_000, 400_000])
        self._contexts('tek', [20_000, 130_000])
        self._contexts('acilis', [300_000, 310_000])           # büyük açılış sıçrama değildir
        self._contexts('sikisma', [400_000, 40_000, 140_000])  # küçülme sayılmaz, tam 100 bin eşikte kalır
        data = self._summary()
        self.assertEqual(data['sicrama'], [
            {'project': 'dokum', 'kez': 2, 'token': 345_000, 'en_buyuk': 215_000},
            {'project': 'tek', 'kez': 1, 'token': 110_000, 'en_buyuk': 110_000}])
        tip = next(t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Tek adımda'))
        self.assertIn('3 istekte', tip)
        self.assertIn('455 K', tip)
        self.assertIn('dokum projesinde: 2 kez', tip)
        self.assertEqual([j['project'] for j in self._summary(project='tek')['sicrama']], ['tek'])
        self.assertEqual(self._summary(day='2026-11-29')['sicrama'], [])

    def test_returning_after_an_empty_or_small_side_request_is_no_jump(self):
        self._contexts('sayacsiz', [150_000, 170_000, 0, 0, 175_000])
        self._contexts('bos-acilis', [0, 130_000])
        self._contexts('yan', [180_000, 20_000, 181_000, 21_000, 182_000])
        self.assertEqual(self._summary()['sicrama'], [])

    def test_tip_says_the_top_project_leads_by_tokens_not_by_count(self):
        self._contexts('buyuk', [10_000, 510_000])
        self._contexts('sik', [10_000, 111_000, 212_000, 313_000, 414_000])
        tip = next(t['metin'] for t in self._summary()['ipuclari'] if t['baslik'].startswith('Tek adımda'))
        self.assertIn('5 istekte', tip)
        self.assertIn('Token olarak en çoğu buyuk projesinde: 1 kez, 500 K.', tip)
        self.assertIn('Neden ölçülmez', tip)
        self.assertIn('önceki iki isteğe göre', tip)

    def test_steady_growth_gives_no_tip(self):
        self._contexts('duz', [50_000, 90_000, 150_000, 249_000])
        data = self._summary()
        self.assertEqual(data['sicrama'], [])
        self.assertFalse([t for t in data['ipuclari'] if t['baslik'].startswith('Tek adımda')])


if __name__ == '__main__':
    unittest.main()
