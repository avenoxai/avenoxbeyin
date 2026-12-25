"""Post-compaction index sync outcome tests for `companion-compact`."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'scripts'
TEMPLATE_SCRIPTS = ROOT / 'template/.claude/scripts'
FILLER = 'Karar gerekçesi, kaynak bağlantısı ve açık kalan adım burada ayrıntılı olarak anlatılıyor. '
COMPANION = '🔮 850-Companion'


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_cli():
    return _load_module('beyin_v3_cli_compact_sync_test', SCRIPTS / 'beyin_v3.py')


def _load_entry():
    return _load_module('beyin_entry_compact_sync_test', SCRIPTS / 'beyin_entry.py')


def _oversized_last_session(count=12):
    cards = ['# Son oturum\n\n']
    for i in range(count):
        day = 25 - i
        cards.append(
            f'## 2026-09-{day:02d} 12:00 · session_{i:02d} · a{i:07x}\n'
            f'CARD_{i:02d}: Oturum sonucu. {FILLER * 6}\n\n'
        )
    return ''.join(cards)


class _FakeSync:
    def __init__(self, outcome):
        self._outcome = outcome

    def sync(self):
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


class CompanionCompactSyncOutcomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'vault'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        self.companion = self.vault / COMPANION
        self.companion.mkdir()
        (self.companion / 'Last-Session.md').write_text(_oversized_last_session(), encoding='utf-8')
        self.cli = _load_cli()
        self.entry = _load_entry()
        if str(TEMPLATE_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(TEMPLATE_SCRIPTS))

    def tearDown(self):
        self.tmp.cleanup()

    def _run_compact_with_sync(self, outcome):
        def fake_load_sync():
            return lambda vault, state: _FakeSync(outcome)

        with mock.patch.object(self.cli, 'load_sync', side_effect=fake_load_sync):
            return self.cli.main(
                ['--vault', str(self.vault), '--state', str(self.state), 'companion-compact'],
                return_result=True,
            )

    def test_post_compact_sync_exception_preserves_compaction_result(self):
        before = (self.companion / 'Last-Session.md').read_text(encoding='utf-8')
        result, code = self._run_compact_with_sync(sqlite3.OperationalError('database is locked'))
        after = (self.companion / 'Last-Session.md').read_text(encoding='utf-8')

        self.assertLess(len(after), len(before), 'compaction already committed on disk')
        self.assertEqual(code, 0, result)
        self.assertEqual(result.get('status'), 'compacted', result)
        self.assertEqual(result['files']['Last-Session.md']['status'], 'compacted')
        self.assertEqual(result.get('sync', {}).get('status'), 'error', result)
        self.assertEqual(result['sync'].get('error'), 'OperationalError', result)
        self.assertIn('hint', result['sync'])

        human = self.entry.human_result(result, 'companion-compact')
        self.assertIn('tasindi', human)
        self.assertIn('sync', human)

    def test_post_compact_sync_degraded_preserves_counts_and_warns_human(self):
        result, code = self._run_compact_with_sync({
            'status': 'degraded',
            'warnings': [{'kind': 'unreadable'}, {'kind': 'unreadable'}],
            'conflicts': [],
        })
        self.assertEqual(code, 0, result)
        self.assertEqual(result['files']['Last-Session.md']['status'], 'compacted')
        self.assertEqual(result['sync']['status'], 'degraded')
        self.assertEqual(result['sync'].get('warning_count'), 2)
        self.assertIn('hint', result['sync'])

        human = self.entry.human_result(result, 'companion-compact')
        self.assertIn('sync', human)
        self.assertIn('2', human)

    def test_post_compact_sync_conflict_preserves_counts_and_warns_human(self):
        result, code = self._run_compact_with_sync({
            'status': 'conflict',
            'warnings': [],
            'conflicts': [{'source': 'notes/a.md'}],
        })
        self.assertEqual(code, 0, result)
        self.assertEqual(result['files']['Last-Session.md']['status'], 'compacted')
        self.assertEqual(result['sync']['status'], 'conflict')
        self.assertEqual(result['sync'].get('conflict_count'), 1)
        self.assertIn('hint', result['sync'])

        human = self.entry.human_result(result, 'companion-compact')
        self.assertIn('sync', human)
        self.assertIn('1', human)

    def test_post_compact_sync_succeeded_stays_clean(self):
        result, code = self._run_compact_with_sync({'status': 'succeeded', 'warnings': [], 'conflicts': []})
        self.assertEqual(code, 0, result)
        self.assertEqual(result['sync'], {'status': 'succeeded'})
        human = self.entry.human_result(result, 'companion-compact')
        self.assertNotIn('indeks guncellenemedi', human)
        self.assertNotIn('uyari', human)
        self.assertNotIn('cakisma', human)


if __name__ == '__main__':
    unittest.main()
