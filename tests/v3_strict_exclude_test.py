"""An automatic turn honors configured exclusions; what was left out stays available to a search that is asked for."""
import json
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime  # pyright: ignore[reportMissingImports]
import beyin_v3_passage as passage  # pyright: ignore[reportMissingImports]

QUERY = 'quartz observatory calibration'
TEXT = 'Quartz observatory calibration uses a zircon reference.'
ARCHIVE = '📦 900-Archive/'


class AutomaticExclusionsTest(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(runtime.__file__ or "").resolve(), SCRIPTS / 'beyin_v3.py')
        self.tmp = tempfile.TemporaryDirectory(prefix='fallback-regression-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.addCleanup(self.store.close)
        self.ingest('live', 'knowledge/live.md')

    def ingest(self, identifier, source):
        target = self.vault / source
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(TEXT, encoding='utf-8')
        return self.store.ingest({'id': identifier, 'source': source, 'text': TEXT,
                                 'facts': {}, 'kind': 'note', 'status': 'active',
                                 'visibility': 'internal', 'updated_at': '2026-09-20T10:00:00Z'})

    def configure(self, prefixes):
        (self.store.state_dir / 'retrieval.json').write_text(
            json.dumps({'strict_exclude': prefixes, 'strict_floor': 0.47}), encoding='utf-8')

    @staticmethod
    def sources(context):
        return {record['source'] for record in context['records']}

    def strict(self):
        return self.store.retrieve(QUERY, strict=True, limit=20)

    def test_strict_candidates_keep_allowed_records_only(self):
        self.configure([ARCHIVE])
        self.ingest('archive', ARCHIVE + 'snapshot.md')
        candidates = self.store.candidates(QUERY, strict=True)
        self.assertEqual({record['source'] for record in candidates}, {'knowledge/live.md'})

    def test_direct_strict_excludes_runtime_archive_prefix(self):
        self.configure([ARCHIVE])
        self.ingest('archive', ARCHIVE + 'snapshot.md')
        self.assertEqual(self.sources(self.strict()), {'knowledge/live.md'})

    def test_explicit_history_search_remains_available(self):
        self.configure([ARCHIVE])
        historical = ARCHIVE + 'snapshot.md'
        self.ingest('archive', historical)
        self.assertEqual(self.sources(self.store.retrieve(QUERY, strict=False)),
                         {historical, 'knowledge/live.md'})
        self.assertIn(historical, self.sources(self.store.context_for('hermes', QUERY, strict=False)))

    def test_unicode_case_and_separator_normalization_matches_passage_pool(self):
        canonical = '📦 900-Arşiv/'
        forms: list[tuple[Literal['NFC', 'NFD'], Literal['NFC', 'NFD']]] = [('NFC', 'NFD'), ('NFD', 'NFC')]
        for source_form, config_form in forms:
            with self.subTest(source_form=source_form, config_form=config_form):
                source = unicodedata.normalize(source_form, canonical) + source_form + '.md'
                self.ingest(source_form, source)
                prefix = unicodedata.normalize(config_form, canonical).upper().replace('/', '\\')
                self.configure([prefix])
                records, _ = self.store._eligible()
                expected = {record['source'] for record in passage.pool(
                    self.store, records, exclude=passage.settings(self.store.state_dir)['exclude'])}
                self.assertEqual(expected, {'knowledge/live.md'})
                self.assertEqual(self.sources(self.strict()), expected)

    def test_defaults_exclude_daily_and_receipts_without_runtime_config(self):
        for identifier, source in [('daily', 'daily/log.md'), ('receipt', 'receipts/record.md'),
                                   ('case-daily', 'Daily/log.md'), ('case-receipt', 'Receipts/record.md')]:
            self.ingest(identifier, source)
        self.assertEqual(self.sources(self.strict()), {'knowledge/live.md'})

    def test_custom_config_cannot_remove_default_exclusions_or_change_floor(self):
        self.configure([ARCHIVE])
        for identifier, source in [('daily', 'daily/log.md'), ('receipt', 'receipts/record.md'),
                                   ('archive', ARCHIVE + 'snapshot.md')]:
            self.ingest(identifier, source)
        self.assertEqual(self.sources(self.strict()), {'knowledge/live.md'})
        self.assertEqual(passage.settings(self.store.state_dir)['floor'], 0.47)

    def test_invalid_runtime_config_uses_defaults(self):
        self.ingest('receipt', 'receipts/record.md')
        for config in ['{invalid', '{"strict_exclude": [null]}', '[]']:
            with self.subTest(config=config):
                (self.store.state_dir / 'retrieval.json').write_text(config, encoding='utf-8')
                self.assertEqual(self.sources(self.strict()), {'knowledge/live.md'})



if __name__ == '__main__':
    unittest.main()
