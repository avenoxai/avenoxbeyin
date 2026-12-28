"""Local hook timestamps for session cards (#630); synthetic installed vaults only."""
from datetime import datetime, timedelta, timezone
import re
import unittest
from unittest.mock import patch

from v3_hook_client_header_test import InstalledHook, companion

CLOCK = r'now=(\d{4}-\d{2}-\d{2} \d{2}:\d{2} [+-]\d{4});'


class HookClockTest(InstalledHook):
    def test_installed_context_uses_system_clock(self):
        for harness in ('claude', 'codex'):
            for event, prompt, bridge in [('SessionStart', '', False), ('SessionStart', '', True),
                                          ('UserPromptSubmit', 'son oturum', False),
                                          ('UserPromptSubmit', 'Nebula calibration quartz', False)]:
                with self.subTest(harness=harness, event=event, prompt=prompt, bridge=bridge):
                    before = datetime.now().astimezone()
                    text = self.context(harness, event, prompt, bridge=bridge, now='2099-01-01 00:00 +0000')
                    after = datetime.now().astimezone()
                    stamp, = re.findall(CLOCK, text)
                    now = datetime.strptime(stamp, '%Y-%m-%d %H:%M %z')
                    self.assertIn(now.utcoffset(), (before.utcoffset(), after.utcoffset()))
                    self.assertLessEqual(before.replace(second=0, microsecond=0), now)
                    self.assertLessEqual(now, after)
                    self.assertNotIn('2099-01-01', text)
                    self.assertLessEqual(len(text), 1500 if bridge else 5000)
                    if bridge:
                        self.assertIn('harness=' + harness, text)
                    if 'Nebula' in prompt:
                        self.assertIn('SYNTHETIC_CLOCK_SOURCE', text)
        self.assertEqual(self.context('claude', 'UserPromptSubmit', 'zzqx_unmatched_98431'), '')

    def test_clock_handles_local_offsets(self):
        instants = [datetime(2026, 11, 9, 23, 59, tzinfo=timezone(timedelta(hours=5, minutes=45))),
                    datetime(2026, 11, 10, 0, 0, tzinfo=timezone(timedelta(hours=-3, minutes=-30))),
                    datetime(2026, 11, 10, 0, 1, tzinfo=timezone.utc)]
        with patch.object(companion, 'datetime', create=True) as clock:
            clock.now.return_value.astimezone.side_effect = instants
            for instant in instants:
                expected = 'Receipt session=synthetic; now=' + instant.strftime('%Y-%m-%d %H:%M %z') + '; '
                self.assertEqual(companion.receipt_header('synthetic'), expected)
            self.assertEqual(clock.now.call_count, len(instants))
            clock.now.return_value.astimezone.assert_called_with()


if __name__ == '__main__':
    unittest.main()
