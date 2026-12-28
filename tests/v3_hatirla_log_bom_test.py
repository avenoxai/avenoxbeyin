import contextlib
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import types
import unittest
from unittest.mock import patch

from v3_hatirla_test import hatirla, log_lines, ScratchDirectory

class LogTest(unittest.TestCase):
    RESULT = {'id': 'festival-karar', 'surum': 'h' * 64}

    def setUp(self):
        self.state = Path(self.enterContext(ScratchDirectory())).resolve() / 'state'
        self.state.mkdir()
        self.path = hatirla.log_path(self.state)

    def release(self, result=RESULT):
        hatirla.settle(self.state, hatirla.reserve(self.state, result), hatirla.COPIED)

    def lines(self):
        return log_lines(self.state)

    def test_an_id_with_a_unicode_line_separator_keeps_one_line(self):
        self.release(dict(self.RESULT, id='kart\u2028iki'))
        self.assertEqual([(e['kayit'], e['eylem']) for e in self.lines()], [('kart\u2028iki', 'panoya_kopyalandi')])

    def test_the_first_copy_makes_its_folder_entry_durable(self):
        flushed, real = [], hatirla._fsync_directory
        with patch.object(hatirla, '_fsync_directory', lambda folder: flushed.append(folder) or real(folder)):
            hatirla.reserve(self.state, self.RESULT)
        self.assertEqual(flushed[0], self.state)  # the new hatirla/ entry inside the state folder
        self.assertIn(self.path.parent, flushed)

    def test_copy_waits_for_a_slow_log_writer(self):
        slow, clock = contextlib.ExitStack(), [0.0]
        slow.enter_context(hatirla._locked(self.path))
        self.addCleanup(slow.close)

        def sleep(seconds):  # the clock of the waiting window; the writer needs six seconds
            clock[0] += seconds
            if clock[0] >= 6:
                slow.close()
        with patch.object(hatirla, 'time', types.SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)):
            self.release()
        self.assertGreaterEqual(clock[0], 6)
        self.assertEqual([entry['eylem'] for entry in self.lines()], ['panoya_kopyalandi'])

    def test_two_windows_keep_each_others_lines(self):
        errors = []

        def many():
            try:
                for _ in range(15):
                    self.release()
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)
        threads = [threading.Thread(target=many) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        entries = self.lines()
        self.assertEqual((len(entries), {e['eylem'] for e in entries}), (45, {'panoya_kopyalandi'}))
        self.assertEqual(len({e['islem'] for e in entries}), 45)

    def test_log_retention_on_the_next_copy(self):
        self.path.parent.mkdir()
        now = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
        old = {'zaman': (now - timedelta(days=hatirla.LOG_DAYS + 1)).isoformat(), 'eylem': 'panoya_kopyalandi'}
        fresh = [json.dumps({'zaman': (now - timedelta(minutes=i)).isoformat(), 'eylem': 'panoya_kopyalandi', 'n': i})
                 for i in range(hatirla.LOG_KEEP + 30, 0, -1)]
        self.path.write_text('\n'.join([json.dumps(old)] + fresh) + '\n', encoding='utf-8')
        hatirla.reserve(self.state, self.RESULT, now=now)
        lines = self.path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(json.loads(lines[-1])['kayit'], 'festival-karar')
        self.assertEqual(json.loads(lines[0])['n'], hatirla.LOG_KEEP - 1)
        self.assertNotIn(json.dumps(old), lines)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name, self.path.name + '.lock'])

    def test_a_live_reservation_outlasts_later_copies_and_settles_only_itself(self):
        waiting = hatirla.reserve(self.state, self.RESULT)  # a window paused between reserve and settle
        with patch.object(hatirla, 'LOG_KEEP', 20):
            for _ in range(30):
                self.release()
        self.assertIn(waiting, [e['islem'] for e in self.lines()])
        hatirla.settle(self.state, waiting, hatirla.COPIED)
        self.assertEqual(next(e for e in self.lines() if e['islem'] == waiting)['eylem'], 'panoya_kopyalandi')
        self.assertLessEqual(len(self.lines()), 21)
        for operation in ('bilinmeyen', waiting):  # unknown, or already settled: never a silent success
            with self.assertRaises(OSError):
                hatirla.settle(self.state, operation, hatirla.COPIED)

    def test_a_first_line_after_a_utf8_bom_is_settled_and_expires(self):
        now = datetime(2026, 12, 25, 10, tzinfo=timezone.utc)
        self.path.parent.mkdir()

        def write(when, action):
            entry = {'zaman': when.isoformat(), 'eylem': action, 'kayit': 'rec-1', 'surum': 'abc', 'islem': 'op1'}
            self.path.write_bytes(('\ufeff' + json.dumps(entry) + '\n').encode('utf-8'))
        write(now, hatirla.RESERVED)
        hatirla.settle(self.state, 'op1', hatirla.COPIED)
        self.assertEqual([entry['eylem'] for entry in self.lines()], [hatirla.COPIED])
        write(now - timedelta(days=hatirla.LOG_DAYS + 5), hatirla.COPIED)
        hatirla.reserve(self.state, {'id': 'rec-new', 'surum': 'newhash'}, now=now)
        self.assertEqual([entry['kayit'] for entry in self.lines()], ['rec-new'])

if __name__ == "__main__":
    unittest.main()
