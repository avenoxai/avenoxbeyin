"""A deadline or a planned step in a thread is not old history: compaction leaves later dates live (yoldas-2).

Synthetic text only.
"""
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from beyin_v3_compact import compact  # noqa: E402

NOW = datetime(2026, 12, 24, 12, 0).astimezone()
DETAIL = 'Ayrıntı cümlesi burada duruyor. ' * 6
UPCOMING = ('- 2026-12-25: KAPORA yatır\n', '- [ ] 2027-01-03 ELEKTRIK aboneliğini devral\n',
            '- 10 Ocak 2027: ANAHTAR teslimi\n', '- 2027-02-02: DEPOZITO iadesini iste\n')


class UpcomingDatesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='v3-compact-upcoming-')
        self.addCleanup(temporary.cleanup)
        self.vault = Path(temporary.name).resolve() / 'vault'
        self.state = self.vault.parent / 'state'
        self.threads = self.vault / '🔮 850-Companion' / 'Threads.md'
        self.threads.parent.mkdir(parents=True)
        self.state.mkdir()

    def run_compact(self, updates, filler, newline='\n'):
        text = ('# Threads\n\n## Active Threads\n\n### Taşınma\n**Durum:** Ev tutuldu.\n\n' + ''.join(updates)
                + '\n### Notlar\n**Durum:** ' + 'x' * filler + '\n\n## Closed Threads\n')
        self.threads.write_bytes(text.replace('\n', newline).encode('utf-8'))
        result = compact(self.vault, self.state, now=NOW)
        live = self.threads.read_bytes().decode('utf-8').replace('\r\n', '\n')
        return result['files']['Threads.md'], live

    def test_later_dates_stay_live_while_older_history_moves(self):
        old = [f'- 2026-12-{day:02}: ESKI_{day:02}. {DETAIL}\n' for day in range(1, 25)]
        for newline in ('\n', '\r\n'):
            for updates in (old + list(UPCOMING), [*UPCOMING[::-1], *old[::-1]]):
                with self.subTest(newline=newline, first=updates[0][:16]):
                    # The file stays over its limit even without every update up to today.
                    report, live = self.run_compact(updates, 7800, newline)
                    self.assertEqual((report['moved_entries'], report['within_limit_after']), (24, False))
                    self.assertNotIn('ESKI_', live)
                    for line in UPCOMING:
                        self.assertIn(line, live)

    def test_a_plan_without_older_history_asks_for_a_rewrite(self):
        report, live = self.run_compact(UPCOMING, 8000)
        self.assertEqual(report['status'], 'needs_rewrite')
        self.assertEqual(report['backup'], 'written')
        for line in UPCOMING:
            self.assertIn(line, live)


if __name__ == '__main__':
    unittest.main()
