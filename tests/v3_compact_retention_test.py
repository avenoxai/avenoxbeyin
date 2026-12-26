"""What compaction moves, what it keeps, and the backups it stores in the monthly archive.

Archive retries, deltas and reuse across months; synthetic vaults and independent state only.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env, run_python

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_parallel as parallel

NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
NEXT = datetime(2026, 11, 1, tzinfo=timezone.utc)
# An archive this command wrote starts private; compaction never appends to one that is not.
PRIVATE_ARCHIVE = '---\n{"kind": "note", "visibility": "private"}\n---\n'
SOURCE = '850-Companion/Threads.md'
OCTOBER, NOVEMBER = '850-Companion/Arşiv/Threads-2026-10.md', '850-Companion/Arşiv/Threads-2026-11.md'
# Nothing in it can move, so every compaction backs it up.
OVERSIZED = ('# Threads\n\n## Active Threads\n'
             '### Thread: DEGİSMEYEN_KONU\n' + 'Sentetik sabit açıklama. ' * 200 + '\n\n'
             '### Thread: DEGİSEN_KONU\n' + 'Sentetik başka açıklama. ' * 200 + '\n')
MOVABLE = ('# Handoff\n\n## 2026-10-01 09:00\nOLD_PAYLOAD_UNIQUE\n'
           '**Karar:** Yalnız yerel çalış.\n' + 'Sentetik eski açıklama. ' * 180 + '\n\n'
           '## 2026-10-26 09:00\nNEW_PAYLOAD_UNIQUE\n')
DETAIL = 'Ayrıntı cümlesi burada duruyor. ' * 6


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-retention-')
        self.addCleanup(tmp.cleanup)
        # Resolved: macOS temp paths sit behind /var -> /private/var, and the archive
        # reader rejects any path that resolves outside the vault it is given.
        self.root = Path(tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.state.mkdir()
        self.target = self.vault / '850-Companion'
        self.target.mkdir(parents=True)
        self.last = self.target / 'Last-Session.md'
        self.threads = self.target / 'Threads.md'

    def write(self, path, text):
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def limits(self, last, threads=8000):
        self.write(self.state / 'companion-limits.json',
                   json.dumps({'schema': 1, 'Last-Session.md': last, 'Threads.md': threads}))

    def run_compact(self, now=NOW, **options):
        return compact.compact(self.vault, self.state, now=now, **options)

    def backup(self, text, now=NOW):
        """Compact this Threads.md, in which nothing can move; the report about its backup."""
        self.write(self.threads, text)
        report = self.run_compact(now)['files']['Threads.md']
        self.assertEqual(report['status'], 'needs_rewrite')
        self.assertEqual(self.threads.read_bytes(), text.encode('utf-8'))
        return report

    def archive(self, name='Threads', month='2026-10'):
        return self.target / 'Arşiv' / f'{name}-{month}.md'

    def versions(self):
        """The texts of Threads.md that the archives can give back."""
        return list(compact._archive_history(self.target, 'Threads.md', self.vault)[1].values())

    def interrupt(self, path, now=NOW):
        """Compact, but stop before the live file is written; the bytes of its archive."""
        original, before = compact._write, path.read_bytes()

        def fail(target, text):
            if Path(target) == path:
                raise OSError('interruption')
            original(target, text)

        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact(now)
        self.assertEqual(path.read_bytes(), before)
        return self.archive(path.stem).read_bytes()


class LastSessionTest(Base):
    def test_last_session_headroom(self):
        cards = [f'## 2026-10-{day:02} 08:00 · Test / Codex · abcdef{day:02}\n'
                 + 'a' * 250 + '\n' for day in range(14, 0, -1)]
        text = '# Last Session\n' + ''.join(cards)
        threads = '# Threads\n## Active Threads\n'
        self.write(self.threads, threads)
        self.limits(5000)
        for size in (4700, 5000):
            self.write(self.last, text.ljust(size, 'x'))
            self.assertEqual(self.run_compact()['status'], 'within_limit')
            self.assertEqual(len(self.last.read_text(encoding='utf-8')), size)
        self.write(self.last, text.ljust(5001, 'x'))
        with patch('beyin_v3_parallel.active_session_keys', return_value={'abcdef01'}):
            self.assertEqual(self.run_compact()['status'], 'compacted')
        kept = self.last.read_text(encoding='utf-8')
        self.assertTrue(3100 < len(kept) <= 3500)
        self.assertIn(cards[0], kept)
        self.assertIn(cards[-1], kept)
        archive = self.archive('Last-Session').read_text(encoding='utf-8')
        for card in cards:
            self.assertEqual((kept + archive).count(card), 1)
        self.assertEqual(self.threads.read_bytes(), threads.encode('utf-8'))
        self.assertEqual(self.run_compact()['status'], 'within_limit')

    def test_a_card_of_a_running_parallel_session_stays_live(self):
        running, newest = (parallel.receipt_session(name) for name in ('session_alpha_12345', 'session_beta_67890'))
        self.write(self.state / 'session-markers' / parallel._marker_name('claude', 'session_alpha_12345'), json.dumps(
            {'schema': 1, 'harness': 'claude', 'session': running, 'announced': [],
             'first_at': NOW.timestamp() - 100, 'last_at': NOW.timestamp() - 50}))
        cards = [f'## {stamp} · Görev · {key[:8]}\n' + 'Sentetik satır.\n' * 80 for stamp, key in (
            ('2026-10-26 11:00', newest), ('2026-10-26 10:00', running), ('2026-10-25 09:00', 'dead1234'))]
        self.write(self.last, '# Son oturum\n\n' + ''.join(cards))
        self.limits(len(cards[0]) + 200)  # without the marker the running session's card would move too
        self.assertEqual(self.run_compact()['files']['Last-Session.md']['status'], 'compacted')
        live = self.last.read_text(encoding='utf-8')
        self.assertEqual([card in live for card in cards], [True, True, False])
        moves, _ = compact._archive_history(self.target, 'Last-Session.md', self.vault)
        [(moved_text, _)] = moves.values()
        self.assertEqual([card in moved_text for card in cards], [False, False, True])

    def test_last_session_headroom_scales_with_limit(self):
        self.limits(4900)
        cards = [f'## 2026-10-{day:02} 08:00\n' + 'a' * 350 + '\n' for day in range(14, 0, -1)]
        self.write(self.last, '# Last Session\n' + ''.join(cards))
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertTrue(3050 < len(self.last.read_text(encoding='utf-8')) <= 3430)

    def test_last_session_protected_card_can_exceed_soft_target(self):
        self.limits(2000)
        latest = '## 2026-10-04 10:00\n' + 'x' * 1500 + '\n'
        self.write(self.last, '# Last Session\n' + latest + '## 2026-10-03 10:00\n' + 'y' * 600)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertIn(latest, self.last.read_text(encoding='utf-8'))
        self.assertEqual(self.run_compact()['status'], 'within_limit')

    def test_threads_over_its_limit_keeps_the_full_limit_as_target(self):
        # The headroom is for Last-Session cards only; Threads.md still stops at its own limit.
        self.limits(5000, 5000)
        updates = ''.join(f'#### 2026-10-{day:02} 08:00\nUPDATE_{day:02} ' + 'b' * 340 + '\n'
                          for day in range(1, 21))
        self.write(self.threads, '# Threads\n## Active Threads\n### Thread: A\n' + updates)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertTrue(3500 < len(self.threads.read_text(encoding='utf-8')) <= 5000)

    @unittest.skipUnless(sys.platform in ('darwin', 'linux'), 'POSIX note metadata')
    def test_compact_preserves_existing_live_archive_and_decision_modes(self):
        def modes():
            return [stat.S_IMODE(path.stat().st_mode) for path in (self.last, archive, ledger)]

        archive, ledger = self.archive('Last-Session'), self.target / 'Kararlar.md'
        self.write(self.last, MOVABLE)
        self.last.chmod(0o640)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertEqual(modes(), [0o640, 0o600, 0o600])
        archive.chmod(0o604)
        ledger.chmod(0o660)
        before = archive.read_bytes(), ledger.read_bytes()
        self.write(self.last, MOVABLE.replace('Yalnız yerel çalış.', 'Another decision.'))
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertEqual(modes(), [0o640, 0o604, 0o660])
        self.assertNotEqual(archive.read_bytes(), before[0])
        self.assertNotEqual(ledger.read_bytes(), before[1])

    def test_metadata_refusal_precedes_archive_and_decision_writes(self):
        ledger, decisions = self.target / 'Kararlar.md', '---\n{"remote_allowed":false}\n---\n# Kararlar\n'
        self.write(self.last, MOVABLE)
        self.write(ledger, decisions)
        for target in (self.last, ledger):
            with self.subTest(target=target.name):
                alias = self.root / 'second-link'
                try:
                    os.link(target, alias)
                except OSError:
                    self.skipTest('hard links unavailable')
                try:
                    report = self.run_compact()
                    self.assertEqual(report['status'], 'needs_attention')
                    self.assertIn('nothing moved', report['files']['Last-Session.md']['reason'])
                    self.assertEqual(self.last.read_bytes(), MOVABLE.encode('utf-8'))
                    self.assertEqual(ledger.read_bytes(), decisions.encode('utf-8'))
                    self.assertFalse(self.archive('Last-Session').exists())
                finally:
                    alias.unlink()
        self.assertEqual(self.run_compact()['status'], 'compacted')

    def test_decision_ledger_keeps_its_own_line_ends(self):
        ledger = self.target / 'Kararlar.md'
        head = '---\n{"kind": "note", "visibility": "internal", "remote_allowed": false}\n---\n# Kararlar\n'
        for ledger_newline, source_newline in (('\r\n', '\n'), ('\n', '\r\n')):
            with self.subTest(ledger=ledger_newline):
                self.write(ledger, head.replace('\n', ledger_newline))
                added = compact._record_decisions(
                    self.target, self.vault, [('## 2026-12-25', '- **Karar:** Satır sonu korunmalı')],
                    '850-Companion/Arşiv/Last-Session-2026-12.md', source_newline,
                    source_relative='850-Companion/Last-Session.md')
                self.assertEqual(added, 1)
                raw = ledger.read_bytes().decode('utf-8')
                self.assertGreater(raw.count('\n'), 4)
                self.assertEqual(raw.count('\r\n'), raw.count('\n') if ledger_newline == '\r\n' else 0)


class InterruptedMoveTest(Base):
    """The archive holds the cards, the live file was not written: a retry makes no second copy."""

    def setUp(self):
        super().setUp()
        self.write(self.last, MOVABLE)
        self.moved = self.archive('Last-Session')

    def test_crash_retry_across_months_and_state_loss(self):
        # With a headroom target the retry has to plan the same move as the first run.
        cards = [f'## 2026-10-{day:02} 08:00\nCARD_{day:02} ' + 'a' * 340 + '\n' for day in range(20, 0, -1)]
        for name, text, limit in (('one card', MOVABLE, 3000), ('headroom', '# Last Session\n' + ''.join(cards), 5000)):
            with self.subTest(name):
                self.moved.unlink(missing_ok=True)
                self.write(self.last, text)
                self.limits(limit)
                before = self.interrupt(self.last)
                self.state = self.root / f'fresh-state-{limit}'
                self.state.mkdir()
                self.limits(limit)
                self.assertEqual(self.run_compact(NEXT)['status'], 'compacted')
                self.assertEqual(self.moved.read_bytes(), before)
                self.assertFalse(self.archive('Last-Session', '2026-11').exists())
                kept = self.last.read_text(encoding='utf-8')
                self.assertIn('Last-Session-2026-10.md', kept)
                self.assertNotIn('Last-Session-2026-11.md', kept)
                for part in cards if name == 'headroom' else ('OLD_PAYLOAD_UNIQUE', 'NEW_PAYLOAD_UNIQUE'):
                    self.assertEqual((kept + before.decode('utf-8')).count(part), 1)
        ledger = (self.target / 'Kararlar.md').read_text(encoding='utf-8')
        self.assertEqual(ledger.count('**Karar:** Yalnız yerel çalış.'), 1)

    def test_process_exit_after_archive_write(self):
        code = '''import sys, os
from pathlib import Path
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1])
import beyin_v3_compact as c
write = c._write
def stop(path, text):
    write(path, text)
    if Path(path).parent.name == 'Arşiv': os._exit(23)
c._write = stop
c.compact(Path(sys.argv[2]), Path(sys.argv[3]), now=datetime(2026,10,26,tzinfo=timezone.utc))
'''
        done = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(SCRIPTS), str(self.vault),
                               str(self.state)], env=inherited_env(), timeout=30)
        self.assertEqual(done.returncode, 23)
        self.assertEqual(self.run_compact(NEXT)['status'], 'compacted')
        self.assertEqual(self.moved.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertTrue((self.vault / '.beyin-note-write/writer.lock').exists())
        ledger = (self.target / 'Kararlar.md').read_text(encoding='utf-8')
        self.assertIn('Last-Session-2026-10.md', ledger)
        self.assertNotIn('Last-Session-2026-11.md', ledger)

    def test_retry_after_unrelated_live_edit_does_not_duplicate_move(self):
        self.interrupt(self.last)
        self.write(self.last, MOVABLE + 'Unrelated new live status\n')
        self.run_compact()
        self.assertEqual(self.moved.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertIn(b'Unrelated new live status', self.last.read_bytes())

    def test_decision_ledger_failure_retry(self):
        with patch.object(compact, '_record_decisions', side_effect=OSError('ledger crash')), \
                self.assertRaises(OSError):
            self.run_compact()
        self.assertEqual(self.last.read_bytes(), MOVABLE.encode('utf-8'))
        self.run_compact()
        self.assertEqual(self.moved.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)

    def test_same_card_heading_with_changed_moved_content_is_new_data(self):
        self.run_compact()
        self.write(self.last, MOVABLE.replace('OLD_PAYLOAD_UNIQUE', 'CHANGED_PAYLOAD_UNIQUE'))
        self.run_compact()
        stored = self.moved.read_bytes()
        self.assertEqual((stored.count(b'OLD_PAYLOAD_UNIQUE'), stored.count(b'CHANGED_PAYLOAD_UNIQUE')), (1, 1))

    def test_retry_reusing_archive_preserves_external_live_edit(self):
        before = self.interrupt(self.last)
        original_history = compact._archive_history

        def change(*args, **kwargs):
            result = original_history(*args, **kwargs)
            self.last.write_bytes(self.last.read_bytes() + b'EXTERNAL_EDIT\n')
            return result

        with patch.object(compact, '_archive_history', change):
            self.assertEqual(self.run_compact()['status'], 'conflict')
        self.assertEqual(self.last.read_bytes(), MOVABLE.encode('utf-8') + b'EXTERNAL_EDIT\n')
        self.assertEqual(self.moved.read_bytes(), before)

    def test_corrupt_move_marker_does_not_authorize_live_removal(self):
        broken = self.interrupt(self.last).replace(b'OLD_PAYLOAD_UNIQUE', b'BAD_PAYLOAD_UNIQUE')
        self.moved.write_bytes(broken)
        self.run_compact()
        self.assertTrue(self.moved.read_bytes().startswith(broken))
        self.assertEqual(self.moved.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)

    def opened_during(self, now):
        opened, real = [], Path.open

        def spy(path, *args, **kwargs):
            opened.append(path.name)
            return real(path, *args, **kwargs)

        with patch.object(Path, 'open', spy):
            self.assertEqual(self.run_compact(now)['status'], 'compacted')
        return opened

    def test_move_retry_lookup_stays_in_the_bounded_window(self):
        # A retry outside the window costs one more archived copy; the old month is never read.
        for now, budget, found in ((datetime(2027, 10, 1, tzinfo=timezone.utc), None, True),
                                   (datetime(2028, 1, 1, tzinfo=timezone.utc), None, False),
                                   (NEXT, 1, False)):
            with self.subTest(now=now, budget=budget):
                shutil.rmtree(self.moved.parent, ignore_errors=True)
                self.write(self.last, MOVABLE)
                stored = self.interrupt(self.last)
                month = f'{now:%Y-%m}'
                with patch.object(compact, 'BACKUP_LOOKBACK_BYTES', budget or compact.BACKUP_LOOKBACK_BYTES):
                    opened = self.opened_during(now)
                self.assertEqual('Last-Session-2026-10.md' in opened, found)
                self.assertEqual(self.moved.read_bytes(), stored)
                second = self.archive('Last-Session', month)
                self.assertEqual(second.exists(), not found)
                if not found:
                    self.assertEqual(second.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)
                live = self.last.read_text(encoding='utf-8')
                self.assertIn('Last-Session-2026-10.md' if found else second.name, live)
                self.assertNotIn('OLD_PAYLOAD_UNIQUE', live)
                self.assertIn('NEW_PAYLOAD_UNIQUE', live)

    def test_year_2000_archive_is_not_read_during_a_normal_move(self):
        self.write(self.archive('Last-Session', '2000-01'),
                   compact._record('move', '850-Companion/Last-Session.md', 'synthetic', MOVABLE, '\n'))
        self.write(self.archive('Threads', '2000-01'), '# synthetic 2000 archive\n')
        self.assertFalse([name for name in self.opened_during(NOW) if '2000-01' in name])


class BackupTest(Base):
    """A backup is written once, restores alone in its month, and damage never passes for one."""

    def test_unchanged_snapshot_is_reused_across_months_without_a_new_archive(self):
        for newline, bom in (('\n', ''), ('\r\n', ''), ('\n', '\ufeff'), ('\r\n', '\ufeff')):
            with self.subTest(newline=repr(newline), bom=bool(bom)):
                self.archive().unlink(missing_ok=True)
                text = bom + OVERSIZED.replace('\n', newline)
                self.assertEqual(self.backup(text)['backup'], 'written')
                stored = self.archive().read_bytes()
                for now in (NOW, NEXT, NEXT):
                    report = self.backup(text, now)
                    self.assertEqual((report['backup'], report['archive']), ('exists', OCTOBER))
                self.assertEqual(self.archive().read_bytes(), stored)
                self.assertFalse(self.archive(month='2026-11').exists())

    def test_current_month_archive_is_unchanged_when_an_older_backup_is_reused(self):
        self.backup(OVERSIZED)
        self.write(self.archive(month='2026-11'), '# Unrelated synthetic moved history\n')
        report = self.backup(OVERSIZED, NEXT)
        self.assertEqual((report['backup'], report['archive']), ('exists', OCTOBER))
        self.assertEqual(self.archive(month='2026-11').read_bytes(), b'# Unrelated synthetic moved history\n')

    def test_changed_text_of_equal_length_gets_a_new_snapshot(self):
        self.backup(OVERSIZED)
        original = self.archive().read_bytes()
        changed = OVERSIZED.replace('Sentetik', 'Yepyeni!', 1)
        self.assertEqual(len(changed), len(OVERSIZED))
        self.assertEqual(self.backup(changed, NEXT)['backup'], 'written')
        self.assertIn(changed, self.versions())
        self.assertEqual(self.archive().read_bytes(), original)
        stored = self.archive(month='2026-11').read_bytes()
        self.assertEqual(self.backup(changed, NEXT)['backup'], 'exists')
        self.assertEqual(self.archive(month='2026-11').read_bytes(), stored)

    def test_changed_across_months_and_clock_rollback(self):
        versions = [OVERSIZED, OVERSIZED + 'Kasım değişikliği\n', OVERSIZED + 'Ekim saat geri alma\n']
        for now, version in zip([NOW, NEXT, NOW], versions):
            self.backup(version, now)
        self.assertCountEqual(self.versions(), versions)
        before = {path.name: path.read_bytes() for path in self.archive().parent.iterdir()}
        self.assertEqual(self.backup(versions[-1], NEXT)['backup'], 'exists')
        self.assertEqual({path.name: path.read_bytes() for path in self.archive().parent.iterdir()}, before)

    def test_unicode_crlf_no_final_newline_duplicate_lines_and_deletion(self):
        text = '# Threads\r\n' + ('aynı 🧠 satır\r\n' * 700) + 'son'
        versions = [text, text.replace('aynı 🧠 satır\r\n', '', 1) + ' yeni', text + '\r\nEK']
        for version in versions:
            self.backup(version)
        self.assertCountEqual(self.versions(), versions)

    def test_small_edits_in_one_month_store_one_full_copy(self):
        versions = [OVERSIZED + ''.join(f'- Oturum {run}: sentetik ek satır, Şifre yok.\n' for run in range(count))
                    for count in range(16)]
        for version in versions:
            self.assertEqual(self.backup(version)['backup'], 'written')
            self.assertEqual(self.backup(version)['backup'], 'exists')
        archived = self.archive().read_text(encoding='utf-8')
        self.assertEqual(archived.count('### Thread: DEGİSMEYEN_KONU'), 1)
        self.assertLess(len(archived), 3 * len(OVERSIZED))
        self.assertCountEqual(self.versions(), versions)

    def test_first_backup_of_each_month_is_complete_and_restores_alone(self):
        versions = [OVERSIZED + line for line in ('', 'Ekim değişikliği\n', 'Kasım değişikliği\n', 'Kasım ikinci\n')]
        formats = [self.backup(version, now)['backup_format']
                   for now, version in zip([NOW, NOW, NEXT, NEXT], versions)]
        self.assertEqual(formats, ['full', 'delta', 'full', 'delta'])
        # An unreadable October does not affect what November restores.
        self.archive().write_bytes(b'\xff')
        self.assertCountEqual(self.versions(), versions[2:])

    def test_missing_corrupt_or_changed_archive_never_suppresses_a_backup(self):
        self.backup(OVERSIZED)
        saved = self.archive().read_bytes()
        november = self.archive(month='2026-11')
        for broken in (None, b'\xff', saved.replace(b'Sentetik', b'BROKENXX', 1)):
            with self.subTest(broken=None if broken is None else len(broken)):
                november.unlink(missing_ok=True)
                self.archive().unlink() if broken is None else self.archive().write_bytes(broken)
                report = self.backup(OVERSIZED, NEXT)
                self.assertEqual((report['backup'], report['backup_format']), ('written', 'full'))
                self.assertIn(OVERSIZED.encode('utf-8'), november.read_bytes())
                self.assertEqual(self.archive().read_bytes() if broken else None, broken)
        # In the damaged month itself the new copy goes below the old text.
        november.unlink()
        self.assertEqual(self.backup(OVERSIZED)['backup'], 'written')
        self.assertTrue(self.archive().read_bytes().startswith(broken))
        self.assertEqual(self.versions(), [OVERSIZED])

    def test_symlinked_prior_archive_is_not_reused(self):
        self.backup(OVERSIZED)
        external = self.root / 'external.md'
        saved = self.archive().read_bytes()
        os.replace(self.archive(), external)
        try:
            self.archive().symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertEqual(self.backup(OVERSIZED, NEXT)['backup'], 'written')
        self.assertEqual(external.read_bytes(), saved)
        self.assertIn(OVERSIZED.encode('utf-8'), self.archive(month='2026-11').read_bytes())

    def test_lookback_and_byte_budget_fall_back_to_a_complete_new_backup(self):
        self.backup(OVERSIZED)
        with patch.object(compact, 'BACKUP_LOOKBACK_BYTES', self.archive().stat().st_size - 1):
            self.assertEqual(self.backup(OVERSIZED, NEXT)['backup'], 'written')
        self.archive(month='2026-11').unlink()
        self.assertEqual(self.backup(OVERSIZED, datetime(2027, 11, 20, tzinfo=timezone.utc))['backup'], 'written')
        self.assertIn(OVERSIZED.encode('utf-8'), self.archive(month='2027-11').read_bytes())

    def test_dry_run_writes_nothing(self):
        def files():
            return {path: path.read_bytes() for path in self.root.rglob('*') if path.is_file()}

        self.write(self.threads, OVERSIZED)
        for now in (NOW, NEXT):
            before = files()
            result = self.run_compact(now, dry_run=True)
            self.assertEqual((result['status'], result['files']['Threads.md']['backup']), ('dry_run', 'planned'))
            self.assertEqual(files(), before)
            self.backup(OVERSIZED)

    def test_edit_during_prior_archive_scan_is_a_conflict_not_a_reused_backup(self):
        self.backup(OVERSIZED)
        stored = self.archive().read_bytes()
        original = compact._previous_backup

        def scan_then_edit(*args):
            found = original(*args)
            self.write(self.threads, OVERSIZED + 'CONCURRENT_EDIT\n')
            return found

        with patch.object(compact, '_previous_backup', scan_then_edit):
            result = self.run_compact(NEXT)
        report = result['files']['Threads.md']
        self.assertEqual((result['status'], report['status']), ('conflict', 'conflict'))
        self.assertNotIn('backup', report)
        self.assertEqual(self.threads.read_bytes(), (OVERSIZED + 'CONCURRENT_EDIT\n').encode('utf-8'))
        self.assertEqual(self.archive().read_bytes(), stored)
        self.assertFalse(self.archive(month='2026-11').exists())
        self.assertEqual(self.backup(OVERSIZED + 'CONCURRENT_EDIT\n', NEXT)['backup'], 'written')
        self.assertIn(OVERSIZED + 'CONCURRENT_EDIT\n', self.versions())

    def test_a_cross_month_retry_reuses_its_delta_backup(self):
        self.assertEqual(self.backup(OVERSIZED)['backup_format'], 'full')
        closed = '\n## Closed Threads\n### Eski konu\n' + 'kapanmış ayrıntı satırı.\n' * 40
        self.write(self.threads, OVERSIZED + closed)
        self.assertIn(b'"kind": "delta"', self.interrupt(self.threads))
        retry = self.run_compact(NEXT)['files']['Threads.md']
        self.assertEqual((retry['backup'], retry['backup_archive']), ('exists', OCTOBER))
        self.assertFalse(self.archive(month='2026-11').exists(), 'no redundant copy in a new month')

    def test_recovery_utility_restores_delta_bytes(self):
        base = OVERSIZED + '\r\nYerel kaynak: [not](./Note.md)\r\n'
        version = base + 'Kurtarılacak 🧠 değişiklik [kaynak](./More.md)\r\n'
        for text in (base, version):
            self.backup(text)
        # The synthetic vault uses precisely the same engine as the copy.
        (self.vault / '.claude/scripts').mkdir(parents=True)
        for source in SCRIPTS.glob('*.py'):
            shutil.copy2(source, self.vault / '.claude/scripts' / source.name)
        recovered = self.root / 'recovered.md'
        args = ['--vault', str(self.vault), '--name', 'Threads.md', '--output', str(recovered)]
        script = ROOT / 'scripts/restore_v3_compact_backup.py'
        result = run_python(script, args, self.root, inherited_env())
        self.assertEqual(result.returncode, 2)
        self.assertIn(b'--output', result.stderr)  # it needs --sha256 beside it
        self.assertFalse(recovered.exists())
        result = run_python(script, [*args, '--sha256', compact._hash(version)], self.root, inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(recovered.read_bytes(), version.encode('utf-8'))

    # Text an older release or a person put into the archive

    def test_legacy_archive_retained_byte_for_byte_prefix(self):
        legacy = PRIVATE_ARCHIVE + '# Old legacy archive\nDO_NOT_REMOVE\n'
        self.write(self.archive(), legacy)
        self.backup(OVERSIZED)
        before = self.archive().read_bytes()
        self.assertTrue(before.startswith(legacy.encode('utf-8')))
        self.backup(OVERSIZED)
        self.assertEqual(self.archive().read_bytes(), before)

    def test_legacy_previous_month_is_reused_but_never_a_delta_base(self):
        legacy = (PRIVATE_ARCHIVE + '# Legacy archive\n\n## 2026-10-26 12:00 UTC, Threads.md, '
                  + compact.BACKUP.format(len(OVERSIZED)) + '\n\n' + OVERSIZED)
        self.write(self.archive(), legacy)
        report = self.backup(OVERSIZED, NEXT)
        self.assertEqual((report['backup'], report['archive']), ('exists', OCTOBER))
        self.assertFalse(self.archive(month='2026-11').exists())
        changed = OVERSIZED + 'New synthetic update\n'
        self.assertEqual(self.backup(changed, NEXT)['backup_format'], 'full')
        self.assertEqual(self.archive().read_bytes(), legacy.encode('utf-8'))
        self.assertEqual(self.versions(), [changed])

    def test_legacy_backup_after_a_record_is_still_recognised(self):
        # A rolled-back release appends plain backups after records; the next update must see them.
        self.backup(OVERSIZED)
        changed = OVERSIZED + 'Eski sürümün eklediği satır\n'
        before = (self.archive().read_bytes().decode('utf-8') + '\n## 2026-10-26 13:00 UTC, Threads.md, '
                  + compact.BACKUP.format(len(changed)) + '\n\n' + changed)
        self.write(self.archive(), before)
        self.assertEqual(self.backup(changed)['backup'], 'exists')
        self.assertEqual(self.archive().read_bytes(), before.encode('utf-8'))

    def test_a_marker_or_a_backup_heading_inside_a_payload_is_no_backup(self):
        text = OVERSIZED + compact._record('full', SOURCE, compact._hash('fake'), 'fake', '\n')
        self.backup(text)
        self.assertEqual(self.versions(), [text])
        # The outer move is verified; its content is not a standalone full backup.
        payload = compact.BACKUP.format(len(OVERSIZED)) + '\n\n' + OVERSIZED
        self.write(self.archive(), compact._record('move', SOURCE, 'synthetic', payload, '\n'))
        self.assertEqual(self.backup(OVERSIZED, NEXT)['backup_format'], 'full')


class DeltaTest(Base):
    def test_delta_with_damaged_base_falls_back_to_complete_backup(self):
        self.backup(OVERSIZED)
        version = OVERSIZED + 'New synthetic update\n'
        self.assertEqual(self.backup(version)['backup_format'], 'delta')
        # Simulate external base damage, without changing the dependent delta.
        damaged = self.archive().read_bytes().replace(b'Sentetik', b'BROKENXX', 1)
        self.archive().write_bytes(damaged)
        self.assertNotIn(version, self.versions())
        self.assertEqual(self.backup(version)['backup_format'], 'full')
        self.assertTrue(self.archive().read_bytes().startswith(damaged))
        self.assertIn(version, self.versions())

    def test_delta_structural_brackets_do_not_form_wikilinks(self):
        prefix, suffix = 'Common first line.\n' * 80, 'Common last line.\n' * 80
        base = prefix + 'Old line.\n' + suffix
        changed = prefix + 'Keep [[Gerçek Not]] and literal [[1, 2]] here.\n' + suffix
        _, full = compact._backup_record(base, SOURCE, None, '\n')
        kind, new = compact._backup_record(changed, SOURCE, full, '\n')
        self.assertEqual(kind, 'delta')
        payload = new.splitlines()[1]
        self.assertNotIn('"parts": [[', payload)
        self.assertFalse(payload.endswith(']]}'))
        self.assertIn('[[Gerçek Not]]', payload)
        self.assertIn('[[1, 2]]', payload)
        delta = dict(base=compact._hash(base), parts=compact._delta_parts(base, changed))
        self.assertEqual(json.loads(payload), delta)
        old = compact._record('delta', SOURCE, compact._hash(changed), json.dumps(delta, ensure_ascii=False), '\n')
        self.assertIn('"parts": [[', old)
        for record in (old, new):
            self.assertEqual(compact._records(full + record, SOURCE)[1][compact._hash(changed)], changed)
        damaged = new.replace('"parts": [ ', '"parts": [\t', 1)
        self.assertNotIn(compact._hash(changed), compact._records(full + damaged, SOURCE)[1])

    def test_delta_cutoff_counts_the_actual_serialized_payload(self):
        base = 'A\n' * 500
        _, full = compact._backup_record(base, SOURCE, None, '\n')
        seen = set()
        for n in range(180, 260, 2):
            changed = 'A\n' * (n // 4) + 'B\n' + 'A\n' * (n // 2 - n // 4 - 1)
            parts = compact._delta_parts(base, changed)
            actual_length = len(json.dumps(dict(base=compact._hash(base), parts=parts))) + 2
            kind, record = compact._backup_record(changed, SOURCE, full, '\n')
            self.assertEqual(kind, 'delta' if 2 * actual_length <= len(changed) else 'full')
            seen.add((kind, len(changed) - 2 * actual_length))
            if kind == 'delta':
                self.assertEqual(len(record.splitlines()[1]), actual_length)
        self.assertIn(('full', -2), seen)
        self.assertIn(('delta', 0), seen)

    def test_bad_delta_ranges_hash_and_metadata_never_suppress_backup(self):
        self.backup(OVERSIZED)
        for number, parts in enumerate(([[0, len(OVERSIZED) + 1]], [[True, 1]], [OVERSIZED + 'wrong'])):
            version = OVERSIZED + f'New update {number}\n'
            bad = compact._record('delta', SOURCE, compact._hash(version),
                                  json.dumps(dict(base=compact._hash(OVERSIZED), parts=parts)), '\n')
            prefix = self.archive().read_bytes() + bad.encode('utf-8')
            self.archive().write_bytes(prefix)
            self.assertNotIn(version, self.versions())
            self.assertEqual(self.backup(version)['backup'], 'written')
            self.assertTrue(self.archive().read_bytes().startswith(prefix))
            self.assertIn(version, self.versions())

    def test_delta_never_resolves_against_another_month(self):
        version = OVERSIZED + 'New synthetic update\n'
        base = compact._record('full', SOURCE, compact._hash(OVERSIZED), OVERSIZED, '\n')
        kind, delta = compact._backup_record(version, SOURCE, base, '\n')
        self.assertEqual(kind, 'delta')
        self.write(self.archive(), delta)
        self.write(self.archive(month='2026-11'), PRIVATE_ARCHIVE + base)
        self.assertEqual(self.versions(), [OVERSIZED])
        report = self.backup(version, NEXT)
        self.assertEqual((report['backup'], report['backup_format']), ('written', 'delta'))
        self.assertCountEqual(self.versions(), [OVERSIZED, version])
        self.assertEqual(self.archive().read_bytes(), delta.encode('utf-8'))

    def test_large_file_delta_does_not_hold_the_lock_for_a_quadratic_diff(self):
        lines = []
        for number in range(20000):
            lines.append('\n' if number % 3 == 0 else '- **Durum:** açık\n' if number % 7 == 0
                         else f'Satır {number} sentetik.\n')
        base = ''.join(lines)
        for position in (5000, 10000, 15000):
            lines.insert(position, f'Yeni satır {position}\n')
        started = time.monotonic()
        parts = compact._delta_parts(base, ''.join(lines))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(compact._apply_delta(base, parts), ''.join(lines))
        self.assertIsNone(compact._delta_parts('', base + 'x\n' * compact.DELTA_MAX_LINES))

    def test_records_verify_after_a_checkout_changed_the_line_ends(self):
        moved = '## 2026-12-01 09:00 · synthetic\n- Line one\n- Line two\n'
        full = '# Threads\n' + ('Synthetic detail line.\n' * 120)
        edited = full + 'Added trailing detail.\n'
        move_record = compact._record('move', SOURCE, 'move-1', moved, '\n')
        full_record = compact._record('full', SOURCE, compact._hash(full), full, '\n')
        kind, delta_record = compact._backup_record(edited, SOURCE, full_record, '\n')
        self.assertEqual(kind, 'delta')
        archive = (move_record + '\n' + full_record + '\n' + delta_record).replace('\n', '\r\n')
        moves, versions, latest_full, _ = compact._records(archive, SOURCE)
        self.assertEqual(moves, {'move-1': moved})
        self.assertEqual(versions, {compact._hash(full): full, compact._hash(edited): edited})
        self.assertEqual(latest_full, compact._hash(full))

        windows = '## 2026-12-01 10:00 · win\r\n- Windows note\r\n'
        record = compact._record('move', SOURCE, 'win-1', windows, '\r\n').replace('\r\n', '\n')
        self.assertEqual(compact._records(record, SOURCE)[0], {'win-1': windows})
        # An edited text or a missing end mark is refused in both forms.
        record = move_record.replace('\n', '\r\n')
        for broken in (record.replace('Line one', 'Line two'), record.replace(compact.RECORD_END, '')):
            self.assertEqual(compact._records(broken, SOURCE)[0], {})


class ArchiveFolderTest(Base):
    def test_archive_month_follows_the_local_day_across_new_year(self):
        class Istanbul(datetime):  # UTC+3 whatever zone the test machine is in
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))

        report = self.backup(OVERSIZED, Istanbul(2026, 12, 31, 22, tzinfo=timezone.utc))
        self.assertEqual(report['archive'], '850-Companion/Arşiv/Threads-2027-01.md')
        archived = (self.vault / report['archive']).read_text(encoding='utf-8')
        self.assertIn('# Threads.md arşivi: 2027-01', archived)
        self.assertIn('## 2026-12-31 22:00 UTC, Threads.md, ', archived)  # the stamp that says UTC stays UTC
        # A checkpoint retried in the same night asks with the UTC time: it finds that archive too.
        locations = {}
        compact._archive_history(self.target, 'Threads.md', self.vault, backup=OVERSIZED, locations=locations,
                                 now=datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(list(locations.values()), ['850-Companion/Arşiv/Threads-2027-01.md'])

    def test_renamed_archive_folder_is_used_instead_of_a_second_one(self):
        # A vault with ASCII folder names keeps its archive in Arsiv/ or Archive/.
        archives = self.target / 'Arşiv'
        for name in ('Arsiv', 'Archive'):
            with self.subTest(name=name):
                self.assertEqual(self.backup(OVERSIZED)['backup'], 'written')
                renamed = self.target / name
                archives.rename(renamed)
                stored = (renamed / 'Threads-2026-10.md').read_bytes()
                october, november = (path.replace('Arşiv', name) for path in (OCTOBER, NOVEMBER))
                planned = self.run_compact(NEXT, dry_run=True)['files']['Threads.md']
                self.assertEqual(planned['archive'], november)
                repeated = self.backup(OVERSIZED, NEXT)  # The backup already there is found, not copied again.
                self.assertEqual((repeated['backup'], repeated['archive']), ('exists', october))
                self.assertEqual((renamed / 'Threads-2026-10.md').read_bytes(), stored)
                changed = self.backup(OVERSIZED + 'One more line.\n', NEXT)
                self.assertEqual(changed['backup_archive'], november)
                self.assertIn('"visibility": "private"', (self.vault / november).read_text(encoding='utf-8'))
                self.assertIn(OVERSIZED + 'One more line.\n', self.versions())
                self.assertFalse(archives.exists())
                shutil.rmtree(renamed)

    def test_archive_folder_choice_never_guesses(self):
        choose = compact.archive_directory
        ascii_name, other_name = self.target / 'Arsiv', self.target / 'Archive'
        self.assertEqual(choose(self.target), 'Arşiv')
        ascii_name.write_text('a file, not a folder', encoding='utf-8')
        self.assertEqual(choose(self.target), 'Arşiv')
        ascii_name.unlink()
        ascii_name.mkdir()
        self.assertEqual(choose(self.target), 'Arsiv')
        other_name.mkdir()
        self.assertEqual(choose(self.target), 'Arşiv')  # two candidates: the stock name
        other_name.rmdir()
        between = self.target / 'gecici'
        ascii_name.rename(between)
        for other in ('archive', 'ARSIV'):  # the same answer on a disk that ignores case and one that does not
            between.rename(self.target / other)
            self.assertEqual(choose(self.target), other)
            (self.target / other).rename(between)
        between.rename(ascii_name)
        self.assertEqual(choose(self.target / 'yok'), 'Arşiv')
        (self.target / 'Arşiv').mkdir()
        self.assertEqual(choose(self.target), 'Arşiv')  # an existing Arşiv/ stays in use

    def test_the_turkish_name_wins_in_any_case_and_unicode_form(self):
        # A Mac writes ş as two characters (NFD); Linux took that folder, `arşiv` and `ARŞİV` for other names.
        (self.target / 'Archive').mkdir()
        for name in (unicodedata.normalize('NFD', 'Arşiv'), 'arşiv', 'ARŞİV'):
            with self.subTest(ascii(name)):
                (self.target / name).mkdir()
                chosen = self.target / compact.archive_directory(self.target)
                self.assertTrue(chosen.exists() and chosen.samefile(self.target / name), ascii(chosen.name))
                # What a disk that keeps the forms apart does: `Arşiv` itself is not there.
                with patch.object(compact.os.path, 'lexists', return_value=False):
                    self.assertEqual(ascii(compact.archive_directory(self.target)), ascii(name))
                (self.target / name).rmdir()

    def test_a_linked_archive_folder_is_not_followed(self):
        outside = self.root / 'outside'
        outside.mkdir()
        try:
            (self.target / 'Arsiv').symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.assertEqual(compact.archive_directory(self.target), 'Arşiv')


class UpcomingDatesTest(Base):
    """A deadline or a planned step in a thread is not old history: later dates stay live."""

    UPCOMING = ('- 2026-12-25: KAPORA yatır\n', '- [ ] 2027-01-03 ELEKTRIK aboneliğini devral\n',
                '- 10 Ocak 2027: ANAHTAR teslimi\n', '- 2027-02-02: DEPOZITO iadesini iste\n')

    def compact_topic(self, updates, filler, newline='\n'):
        self.write(self.threads, (
            '# Threads\n\n## Active Threads\n\n### Taşınma\n**Durum:** Ev tutuldu.\n\n' + ''.join(updates)
            + '\n### Notlar\n**Durum:** ' + 'x' * filler + '\n\n## Closed Threads\n').replace('\n', newline))
        report = self.run_compact(datetime(2026, 12, 24, 12, 0).astimezone())['files']['Threads.md']
        live = self.threads.read_bytes().decode('utf-8').replace('\r\n', '\n')
        for line in self.UPCOMING:
            self.assertIn(line, live)
        return report, live

    def test_later_dates_stay_live_while_older_history_moves(self):
        old = [f'- 2026-12-{day:02}: ESKI_{day:02}. {DETAIL}\n' for day in range(1, 25)]
        for newline in ('\n', '\r\n'):
            for updates in ([*old, *self.UPCOMING], [*self.UPCOMING[::-1], *old[::-1]]):
                with self.subTest(newline=newline, first=updates[0][:16]):
                    # The file stays over its limit even without every update up to today.
                    report, live = self.compact_topic(updates, 7800, newline)
                    self.assertEqual((report['moved_entries'], report['within_limit_after']), (24, False))
                    self.assertNotIn('ESKI_', live)

    def test_a_plan_without_older_history_asks_for_a_rewrite(self):
        report, _ = self.compact_topic(self.UPCOMING, 8000)
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))


NEWEST_FIRST = [f'- 2026-12-{day:02}: Güncelleme {day}. {DETAIL}\n' for day in range(20, 0, -1)]


def topic(updates, below, above='**Durum:** sürüyor\n\n'):
    return ('# Threads\n\n## Active Threads\n\n### Fatura modülü\n' + above + ''.join(updates) + '\n' + below
            + '\n### Başka konu\n**Durum:** bekliyor\n\n## Closed Threads\n')


def moved(text, limit=2000):
    return compact.plan(text, 'Threads.md', limit, 'Arşivlenen metin: `x`')


class TopicFieldTest(unittest.TestCase):
    """A topic's own next step below its dated updates is its current card: it stays live."""

    def test_the_only_next_step_below_the_updates_stays_live(self):
        for below in ('**Sonraki adım:** KDV testi yazılacak.\n', 'Sonraki adım: KDV testi yazılacak.\n',
                      '**Next step:** KDV testi yazılacak,\nardından rapor.\n',
                      '**Sıradaki adım (Ali):** KDV testi yazılacak.\n'):
            for newline in ('\n', '\r\n'):
                for updates in (NEWEST_FIRST, NEWEST_FIRST[::-1]):
                    with self.subTest(below=below, newline=newline, newest_first=updates is NEWEST_FIRST):
                        text = topic(updates, below).replace('\n', newline)
                        result = moved(text)
                        self.assertGreater(result['moved_entries'], 0)
                        self.assertIn(below.replace('\n', newline), result['live'])
                        self.assertNotIn('KDV testi', result['archive'])
                        self.assertIn('2026-12-20', result['live'])
                        self.assertIn('2026-12-01', result['archive'])

    def test_the_opening_shows_the_same_next_step_after_compaction(self):
        text = topic(NEWEST_FIRST, '**Sonraki adım:** KDV testi yazılacak.\n')
        for state in (text, moved(text)['live']):
            self.assertIn('KDV testi', companion.thread_cards(state)[1][0][1])

    def test_a_field_that_belongs_to_an_update_moves_with_it(self):
        step = '**Sonraki adım:** ESKI_ADIM\n'
        paragraphs = [f'2026-12-{day:02}: Güncelleme. {DETAIL}\n\n**Sonraki adım:** ADIM_{day:02}\n\n'
                      for day in range(20, 0, -1)]
        for name, updates, field in (
                ('each update has one', paragraphs, 'ADIM_01'),
                ('no blank line above', [*NEWEST_FIRST, f'- 2026-11-30: En eski.\n{step}'], 'ESKI_ADIM'),
                ('indented under the item', [*NEWEST_FIRST, f'- 2026-11-30: En eski.\n\n  {step}'], 'ESKI_ADIM'),
                ('in a code block', [*NEWEST_FIRST, f'- 2026-11-30: En eski.\n\n```\n\n{step}```\n'], 'ESKI_ADIM')):
            with self.subTest(name):
                self.assertIn(field, moved(topic(updates, ''))['archive'])

    def test_the_next_step_outlives_later_compactions(self):
        for newline in ('\n', '\r\n'):
            text = topic(NEWEST_FIRST, '**Sonraki adım:** KDV testi yazılacak.\n').replace('\n', newline)
            for month in ('2027-01', '2027-02'):
                with self.subTest(newline=newline, before=month):
                    text = moved(text)['live']
                    self.assertIn(f'{newline}{newline}**Sonraki adım:** KDV testi yazılacak.{newline}', text)
                newer = ''.join(NEWEST_FIRST).replace('2026-12', month).replace('\n', newline)
                text = text.replace('- 20', newer + '- 20', 1)
            self.assertIn('KDV testi', moved(text)['live'])

    def test_a_field_with_its_own_date_is_an_entry_that_never_moves(self):
        for name, text in {
            'status newer than the only update': topic([f'- 2026-12-01: En eski. {DETAIL * 12}\n'],
                                                       '**Durum (2026-12-20):** TEK_ALAN\n', ''),
            'old step above the updates': topic(NEWEST_FIRST, '', '\n**Sonraki adım (2026-11-30):** TEK_ALAN\n\n'),
            'old step below the updates': topic(NEWEST_FIRST, '**Sonraki adım (2026-11-30):** TEK_ALAN\n'),
        }.items():
            with self.subTest(name):
                result = moved(text)
                self.assertIn('2026-12-01', result['archive'])
                self.assertLessEqual(len(result['live']), 2000)
                # A later run no longer sees the updates that stood above the field.
                again = moved(result['live'], 100)
                self.assertIn('TEK_ALAN', again['live'] if again else result['live'])

    def test_a_field_of_the_same_day_does_not_send_the_newest_update_away(self):
        for field in ('**Durum (2026-12-20):** sürüyor.\n', '**Durum (2026-12-20 18:30):** sürüyor.\n'):
            for newline in ('\n', '\r\n'):
                with self.subTest(field=field, newline=newline):
                    text = topic(NEWEST_FIRST[:1], field + '\n' + NEWEST_FIRST[-1], '').replace('\n', newline)
                    for _ in range(3):
                        result = moved(text, 100)
                        if result:
                            self.assertNotIn('Güncelleme 20.', result['archive'])
                            text = result['live']
                    self.assertIn('Güncelleme 20.', text)
                    self.assertIn(field.replace('\n', newline), text)
                    self.assertNotIn('Güncelleme 1.', text)


if __name__ == '__main__':
    unittest.main()
