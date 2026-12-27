"""Paired query experiments keep the corpus and every target label fixed."""
import copy
from codecs import BOM_UTF8
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env
sys.path.insert(0, str(ROOT / 'scripts'))
import compare_v3_queries as paired

FIXTURE = ROOT / 'tests/fixtures/v3/turkish_query_pairs.json'
VARIANTS = FIXTURE.with_name('turkish_query_variants.json')

class QueryPairsTest(unittest.TestCase):
    def setUp(self):
        self.fixture = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.variants = json.loads(VARIANTS.read_text(encoding='utf-8'))

    def test_complete_rewrites_preserve_labels_and_input(self):
        before = copy.deepcopy(self.fixture)
        cases = paired.paired_cases(self.fixture, self.variants)
        self.assertEqual(self.fixture, before)
        self.assertEqual([dict(case, query='') for case in cases], [dict(case, query='') for case in before['cases']])
        self.assertEqual(cases[0]['query'], 'Redis')

    def test_rejects_missing_extra_duplicate_empty_and_label_changes(self):
        good = self.variants['variants']
        for changes in (good[:-1], good + [{'id': 'extra', 'query': 'x'}], good + [good[0]],
                        [dict(good[0], query='')] + good[1:], [dict(good[0], target_id='other')] + good[1:]):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                paired.paired_cases(self.fixture, {'variants': changes})

    def test_rejects_invalid_labels_and_unsafe_or_duplicate_sources(self):
        taken = self.fixture['records'][1]['source']
        changes = [('records', 'source', source) for source in (
            '../outside.md', '/tmp/outside.md', 'C:/outside.md', 'a\\b.md', 'a/../b.md', 'a//b.md', 'a\x00.md',
            'CON.md', 'a./b.md', 'a?/b.md', taken.upper(), taken)]
        changes += [('records', 'text', None), ('records', 'facts', []), ('records', 'title', {}),
                    ('cases', 'category', []), ('cases', 'target_id', 'unknown'), ('cases', 'target_id', []),
                    ('cases', 'target_id', None)]
        for part, key, value in changes:
            fixture = copy.deepcopy(self.fixture)
            fixture[part][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                paired.paired_cases(fixture, self.variants)

    def test_frozen_fixture_digest_and_actual_paired_execution(self):
        expected = FIXTURE.with_suffix('.sha256').read_text().strip()
        self.assertEqual(expected, '582e5f057d3075951c309400b884639c313dbdb471b8b9173327d3d1aa951307')
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), expected)
        before = (FIXTURE.read_bytes(), VARIANTS.read_bytes())
        report = paired.evaluate(FIXTURE, VARIANTS)
        self.assertEqual((FIXTURE.read_bytes(), VARIANTS.read_bytes()), before)
        self.assertEqual(report['cases'], len(self.fixture['cases']))
        self.assertIn('not precision', ' '.join(report['limits']))
        self.assertEqual(set(report['modes']), {'non_strict', 'context'})
        for mode in report['modes'].values():
            self.assertEqual(len(mode['pairs']), report['cases'])
            for metric in paired.METRICS:
                self.assertEqual(mode['delta'][metric], round(mode['rewritten'][metric] - mode['baseline'][metric], 3))
            for control in ('var', 'about', 'interest', 'filler'):
                pair = next(p for p in mode['pairs'] if p['case_id'] == control)
                self.assertEqual(pair['change'], 'unchanged')

    def test_cli_preserves_bom_and_publishes_only_to_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            variants = Path(tmp) / 'variants.json'
            data = BOM_UTF8 + VARIANTS.read_bytes()
            variants.write_bytes(data)
            output = subprocess.run([sys.executable, str(ROOT / 'scripts/compare_v3_queries.py'),
                                     '--fixture', str(FIXTURE), '--variants', str(variants), '--modes', 'non_strict'],
                                    cwd=tmp, env=inherited_env(), capture_output=True, timeout=60)
            self.assertEqual(output.returncode, 0, output.stderr)
            report = json.loads(output.stdout)
            self.assertEqual(report['cases'], len(self.variants['variants']))
            self.assertEqual(report['variants_digest'], hashlib.sha256(data).hexdigest())
            self.assertEqual(list(Path(tmp).iterdir()), [variants])
        for limit in (1, 10):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, 'must be 5'):
                paired.evaluate(FIXTURE, VARIANTS, limit=limit)

    def test_read_fixture_accepts_bom_and_sha256sum_sidecar(self):
        import evaluate_v3_search as search
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / 'fixture.json'
            data = BOM_UTF8 + FIXTURE.read_bytes()
            fixture.write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            fixture.with_suffix('.sha256').write_bytes(BOM_UTF8 + f'{digest}  fixture.json\n'.encode('utf-8'))
            loaded, actual = search.read_fixture(fixture)
            self.assertEqual(actual, digest)
            self.assertEqual(len(loaded['cases']), len(self.fixture['cases']))
            fixture.with_suffix('.sha256').write_bytes(BOM_UTF8 + f'{"0" * 64}  fixture.json\n'.encode('utf-8'))
            self.assertRaisesRegex(ValueError, 'checksum mismatch', search.read_fixture, fixture)

if __name__ == '__main__':
    unittest.main()
