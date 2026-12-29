"""Regression test for hygiene inbox_report and closed_tasks skipping Yakala/Ajan and Arşiv."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_hygiene  # noqa: E402
import beyin_v3_triage  # noqa: E402


class HygieneInboxAjanArsivTest(unittest.TestCase):
    def test_inbox_skips_yakala_ajan_and_archive_keeps_real_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            inbox = vault / 'Gelen Kutusu'
            ajan_job = inbox / 'Yakala' / 'Ajan' / 'job-001'
            archive = inbox / 'Arşiv'
            ajan_job.mkdir(parents=True)
            archive.mkdir(parents=True)

            processed_card = inbox / 'Yakala' / 'islenmis.md'
            processed_card.write_text('---\ntur: yakala\ndurum: islendi\ncreated: 2026-12-01\n---\n# Kart\n',
                                      encoding='utf-8')
            journal = inbox / 'Yakala' / 'Ajan' / 'Gunluk-2026-12.md'
            journal.write_text('---\ntur: yakala-ajan-gunlugu\nvisibility: internal\n---\n# Gunluk\n',
                               encoding='utf-8')
            host_result = ajan_job / '__host-result.md'
            host_result.write_text('---\ntur: yakala-ajan-sonucu\nvisibility: private\najan_isi: job-001\n---\n',
                                   encoding='utf-8')
            archived_note = archive / 'eski-kart.md'
            archived_note.write_text('---\ntur: yakala\ndurum: bekliyor\ncreated: 2020-01-01\n---\n# Eski\n',
                                     encoding='utf-8')

            now = time.time()
            old = now - 10 * 86400
            for path in (processed_card, journal, host_result, archived_note):
                os.utime(path, (old, old))

            rep = beyin_v3_hygiene.inbox_report(vault, now=now)
            self.assertEqual(rep['folders'][0]['notes'], 0)
            self.assertFalse(rep['attention'])

            tr = beyin_v3_triage.scan_inbox(vault, now=now)
            self.assertEqual(tr['count'], 0)
            self.assertFalse(tr['attention'])

            # Negative control: a real pending note in inbox (or Ajan outside Yakala) is still counted.
            pending = inbox / 'bekleyen.md'
            pending.write_text('---\ncreated: 2026-12-01\n---\n# Bekleyen\n', encoding='utf-8')
            os.utime(pending, (old, old))
            rep_after = beyin_v3_hygiene.inbox_report(vault, now=now)
            self.assertEqual(rep_after['folders'][0]['notes'], 1)
            self.assertTrue(rep_after['attention'])

    def test_closed_tasks_skips_archive_subfolder(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            tasks_archive = vault / 'tasks' / 'Arşiv'
            tasks_archive.mkdir(parents=True)
            archived_task = tasks_archive / 'eski.md'
            archived_task.write_text('---\nkind: task\nstatus: done\n---\n# Eski\n', encoding='utf-8')
            active_done = vault / 'tasks' / 'tamam.md'
            active_done.write_text('---\nkind: task\nstatus: done\n---\n# Tamam\n', encoding='utf-8')

            now = time.time()
            old = now - 40 * 86400
            os.utime(archived_task, (old, old))
            os.utime(active_done, (old, old))

            res = beyin_v3_hygiene.closed_tasks(vault, days=30, now=now)
            self.assertEqual([item['source'] for item in res['closed']], ['tasks/tamam.md'])


if __name__ == '__main__':
    unittest.main()
