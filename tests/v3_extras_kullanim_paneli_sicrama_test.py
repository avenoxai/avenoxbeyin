import unittest

from v3_extras_kullanim_paneli_test import PanelCase, assistant, write_jsonl

class ContextJumpTest(PanelCase):
    def _contexts(self, project, contexts):
        write_jsonl(self.projects / project / f'{project}-oturum.jsonl', *(
            assistant(f'{project}-{n}', ts=f'2026-11-30T12:{n:02d}:00Z', inp=10 if context else 0,
                      cache_creation_input_tokens=90 if context else 0, cache_read_input_tokens=max(context - 100, 0))
            for n, context in enumerate(contexts)))

    def _jumps(self, **filters):
        self.ingest()
        data = self.summary(days=30, **filters)
        return data['sicrama'], [t['metin'] for t in data['ipuclari'] if t['baslik'].startswith('Tek adımda')]

    def test_jumps_are_counted_per_project_from_measured_usage(self):
        self._contexts('dokum', [50_000, 180_000, 185_000, 400_000])
        self._contexts('tek', [20_000, 130_000])
        self._contexts('acilis', [300_000, 310_000])           # büyük açılış sıçrama değildir
        self._contexts('sikisma', [400_000, 40_000, 140_000])  # küçülme sayılmaz, tam 100 bin eşikte kalır
        jumps, (tip,) = self._jumps()
        self.assertEqual(jumps, [{'project': 'dokum', 'kez': 2, 'token': 345_000, 'en_buyuk': 215_000},
                                 {'project': 'tek', 'kez': 1, 'token': 110_000, 'en_buyuk': 110_000}])
        for part in ('3 istekte', '455 K', 'dokum projesinde: 2 kez'):
            self.assertIn(part, tip)
        self.assertEqual([jump['project'] for jump in self._jumps(project='tek')[0]], ['tek'])
        self.assertEqual(self._jumps(day='2026-11-29')[0], [])

    def test_tip_leads_with_total_tokens_even_if_another_project_jumps_more_often(self):
        self._contexts('buyuk', [10_000, 510_000])
        self._contexts('sik', [10_000, 111_000, 212_000])
        _, (tip,) = self._jumps()
        self.assertIn('Token olarak en çoğu buyuk projesinde: 1 kez, 500 K', tip)

    def test_steady_growth_and_a_return_after_a_small_side_request_are_no_jump(self):
        self._contexts('duz', [50_000, 90_000, 150_000, 249_000])
        self._contexts('sayacsiz', [150_000, 170_000, 0, 0, 175_000])
        self._contexts('bos-acilis', [0, 130_000])
        self._contexts('yan', [180_000, 20_000, 181_000, 21_000, 182_000])
        self.assertEqual(self._jumps(), ([], []))

if __name__ == "__main__":
    unittest.main()
