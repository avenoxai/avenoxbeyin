"""Archive retry/delta regressions; synthetic vaults and independent state only."""
from datetime import datetime, timezone
import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact
NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)


def oversized_threads():
    return ('# Threads\n\n## Active Threads\n'
            '### Thread: DEGİSMEYEN_KONU\n' + 'Sentetik sabit açıklama. ' * 200 + '\n\n'
            '### Thread: DEGİSEN_KONU\n' + 'Sentetik başka açıklama. ' * 200 + '\n')


def movable_handoff():
    return ('# Handoff\n\n## 2026-10-01 09:00\nOLD_PAYLOAD_UNIQUE\n'
            '**Karar:** Yalnız yerel çalış.\n' + 'Sentetik eski açıklama. ' * 180 + '\n\n'
            '## 2026-10-26 09:00\nNEW_PAYLOAD_UNIQUE\n')


NEXT = datetime(2026, 11, 1, tzinfo=timezone.utc)
# An archive this command wrote starts private; compaction never appends to one that is not.
PRIVATE_ARCHIVE = '---\n{"kind": "note", "visibility": "private"}\n---\n'


class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='compact-retention-')
        self.addCleanup(self.tmp.cleanup)
        # Resolved: macOS temp paths sit behind /var -> /private/var, and the archive
        # reader rejects any path that resolves outside the vault it is given.
        self.root = Path(self.tmp.name).resolve()
        self.vault = self.root / 'vault'
        self.state = self.root / 'state'
        self.state.mkdir()
        self.target = self.vault / '850-Companion'
        self.target.mkdir(parents=True)

    def write(self, name, text):
        p = self.target / name
        p.write_bytes(text.encode('utf-8'))
        return p

    def run_compact(self, now=NOW):
        return compact.compact(self.vault, self.state, now=now)

    def test_last_session_headroom(self):
        name = 'Last-Session.md'
        cards = [f'## 2026-10-{day:02} 08:00 · Test / Codex · abcdef{day:02}\n'
                 + 'a' * 250 + '\n' for day in range(14, 0, -1)]
        text = '# Last Session\n' + ''.join(cards)
        threads = self.write('Threads.md', '# Threads\n## Active Threads\n')
        before = threads.read_bytes()
        limits = self.state / 'companion-limits.json'
        limits.write_text(json.dumps({'schema': 1, name: 5000, 'Threads.md': 8000}), encoding='utf8')
        for size in (4700, 5000):
            live = self.write(name, text.ljust(size, 'x'))
            self.assertEqual(self.run_compact()['status'], 'within_limit')
            self.assertEqual(len(live.read_bytes().decode()), size)
        live = self.write(name, text.ljust(5001, 'x'))
        with patch('beyin_v3_parallel.active_session_keys', return_value={'abcdef01'}):
            self.assertEqual(self.run_compact()['status'], 'compacted')
        kept = live.read_bytes().decode()
        self.assertLessEqual(len(kept), 3500)
        self.assertGreater(len(kept), 3100)
        self.assertIn(cards[0], kept)
        self.assertIn(cards[-1], kept)
        archive = self.archive('Last-Session').read_bytes().decode()
        for card in cards:
            self.assertEqual((kept + archive).count(card), 1)
        self.assertEqual(threads.read_bytes(), before)
        self.assertEqual(self.run_compact()['status'], 'within_limit')

    def test_last_session_headroom_scales_with_limit(self):
        name = 'Last-Session.md'
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, name: 4900, 'Threads.md': 8000}), encoding='utf8')
        cards = [f'## 2026-10-{day:02} 08:00\n' + 'a' * 350 + '\n' for day in range(14, 0, -1)]
        live = self.write(name, '# Last Session\n' + ''.join(cards))
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertTrue(3050 < len(live.read_bytes().decode()) <= 3430)

    def test_last_session_protected_card_can_exceed_soft_target(self):
        name = 'Last-Session.md'
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, name: 2000, 'Threads.md': 8000}), encoding='utf8')
        latest = '## 2026-10-04 10:00\n' + 'x' * 1500 + '\n'
        live = self.write(name, '# Last Session\n' + latest + '## 2026-10-03 10:00\n' + 'y' * 600)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertIn(latest, live.read_bytes().decode())
        self.assertEqual(self.run_compact()['status'], 'within_limit')

    def test_last_session_headroom_crash_retry_across_months_reuses_the_archive(self):
        # The retry replans with the moved payload of the first run: a replan with the full limit
        # moved fewer cards, missed the committed archive and wrote a second copy next month.
        name = 'Last-Session.md'
        limits = json.dumps({'schema': 1, name: 5000, 'Threads.md': 8000})
        (self.state / 'companion-limits.json').write_text(limits, encoding='utf8')
        cards = [f'## 2026-10-{day:02} 08:00\nCARD_{day:02} ' + 'a' * 340 + '\n' for day in range(20, 0, -1)]
        live = self.write(name, '# Last Session\n' + ''.join(cards))
        original = compact._write
        def fail(path, text):
            if Path(path) == live:
                raise OSError('interruption')
            original(path, text)
        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact()
        before = self.archive('Last-Session').read_bytes()
        self.state = self.root / 'fresh-state'
        self.state.mkdir()
        (self.state / 'companion-limits.json').write_text(limits, encoding='utf8')
        self.assertEqual(self.run_compact(NEXT)['status'], 'compacted')
        self.assertEqual(self.archive('Last-Session').read_bytes(), before)
        self.assertFalse(self.archive('Last-Session', '2026-11').exists())
        kept = live.read_bytes().decode('utf-8')
        self.assertIn('Last-Session-2026-10.md', kept)
        for card in cards:
            self.assertEqual((kept + before.decode('utf-8')).count(card), 1)

    def test_threads_over_its_limit_keeps_the_full_limit_as_target(self):
        # The headroom is for Last-Session cards only; Threads.md still stops at its own limit.
        (self.state / 'companion-limits.json').write_text(
            json.dumps({'schema': 1, 'Last-Session.md': 5000, 'Threads.md': 5000}), encoding='utf8')
        updates = ''.join(f'#### 2026-10-{day:02} 08:00\nUPDATE_{day:02} ' + 'b' * 340 + '\n'
                          for day in range(1, 21))
        live = self.write('Threads.md', '# Threads\n## Active Threads\n### Thread: A\n' + updates)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertTrue(3500 < len(live.read_bytes().decode('utf-8')) <= 5000)

    def archive(self, name='Threads', month='2026-10'):
        return self.target / 'Arşiv' / f'{name}-{month}.md'

    def history(self, name='Threads.md'):
        return compact._archive_history(self.target, name, self.vault)

    @unittest.skipUnless(sys.platform in ('darwin', 'linux'), 'POSIX note metadata')
    def test_compact_preserves_existing_live_archive_and_decision_modes(self):
        text = movable_handoff()
        live = self.write('Last-Session.md', text)
        live.chmod(0o640)
        self.assertEqual(self.run_compact()['status'], 'compacted')
        archive = self.archive('Last-Session')
        ledger = self.target / 'Kararlar.md'
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (live, archive, ledger)],
                         [0o640, 0o600, 0o600])
        archive.chmod(0o604)
        ledger.chmod(0o660)
        before = [p.read_bytes() for p in (archive, ledger)]
        self.write(live.name, text.replace('Yalnız yerel çalış.', 'Another decision.'))
        self.assertEqual(self.run_compact()['status'], 'compacted')
        self.assertEqual([stat.S_IMODE(p.stat().st_mode) for p in (live, archive, ledger)],
                         [0o640, 0o604, 0o660])
        for previous, p in zip(before, (archive, ledger)):
            self.assertNotEqual(previous, p.read_bytes())

    def test_metadata_refusal_precedes_archive_and_decision_writes(self):
        original = movable_handoff()
        live = self.write('Last-Session.md', original)
        ledger = self.write('Kararlar.md', '---\n{"remote_allowed":false}\n---\n# Kararlar\n')
        before = ledger.read_bytes()
        for target in (live, ledger):
            with self.subTest(target=target.name):
                alias = self.root / 'second-link'
                try:
                    os.link(target, alias)
                except OSError:
                    self.skipTest('hard links unavailable')
                try:
                    report = self.run_compact()
                    self.assertEqual(report['status'], 'needs_attention')
                    self.assertIn('nothing moved', report['files'][live.name]['reason'])
                    self.assertEqual(live.read_bytes(), original.encode())
                    self.assertEqual(ledger.read_bytes(), before)
                    self.assertFalse(self.archive('Last-Session').exists())
                finally:
                    alias.unlink()
        self.assertEqual(self.run_compact()['status'], 'compacted')

    def test_crash_retry_across_months_and_state_loss(self):
        live = self.write('Last-Session.md', movable_handoff())
        raw = live.read_bytes()
        original = compact._write
        def fail(path, text):
            if Path(path) == live:
                raise OSError('interruption')
            original(path, text)
        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact()
        self.assertEqual(live.read_bytes(), raw)
        before = self.archive('Last-Session').read_bytes()
        self.assertEqual(before.count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.state = self.root / 'fresh-state'
        self.state.mkdir()
        self.assertEqual(self.run_compact(NEXT)['status'], 'compacted')
        self.assertEqual(self.archive('Last-Session').read_bytes(), before)
        self.assertFalse(self.archive('Last-Session', '2026-11').exists())
        self.assertIn('Last-Session-2026-10.md', live.read_text(encoding='utf-8'))
        self.assertNotIn('Last-Session-2026-11.md', live.read_text(encoding='utf-8'))
        self.assertNotIn(b'OLD_PAYLOAD_UNIQUE', live.read_bytes())
        self.assertEqual((self.target / 'Kararlar.md').read_text(encoding='utf-8').count('**Karar:** Yalnız yerel çalış.'), 1)

    def test_process_exit_after_archive_write(self):
        self.write('Last-Session.md', movable_handoff())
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
        p = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(SCRIPTS), str(self.vault), str(self.state)], env=inherited_env(), timeout=30)
        self.assertEqual(p.returncode, 23)
        self.assertEqual(self.run_compact(NEXT)['status'], 'compacted')
        self.assertEqual(self.archive('Last-Session').read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertTrue((self.vault / '.beyin-note-write/writer.lock').exists())
        ledger = (self.target / 'Kararlar.md').read_text(encoding='utf-8')
        self.assertIn('Last-Session-2026-10.md', ledger)
        self.assertNotIn('Last-Session-2026-11.md', ledger)

    def test_retry_after_unrelated_live_edit_does_not_duplicate_move(self):
        live = self.write('Last-Session.md', movable_handoff())
        original = compact._write
        def fail(path, text):
            if Path(path) == live: raise OSError('stop')
            original(path, text)
        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact()
        live.write_bytes(live.read_bytes() + b'Unrelated new live status\n')
        self.run_compact()
        self.assertEqual(self.archive('Last-Session').read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertIn(b'Unrelated new live status', live.read_bytes())

    def test_decision_ledger_failure_retry(self):
        live = self.write('Last-Session.md', movable_handoff())
        raw = live.read_bytes()
        with patch.object(compact, '_record_decisions', side_effect=OSError('ledger crash')), self.assertRaises(OSError):
            self.run_compact()
        self.assertEqual(live.read_bytes(), raw)
        self.run_compact()
        self.assertEqual(self.archive('Last-Session').read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)

    def test_same_card_heading_with_changed_moved_content_is_new_data(self):
        text = movable_handoff()
        for version in [text, text.replace('OLD_PAYLOAD_UNIQUE', 'CHANGED_PAYLOAD_UNIQUE')]:
            self.write('Last-Session.md', version)
            self.run_compact()
        stored = self.archive('Last-Session').read_bytes()
        self.assertEqual(stored.count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertEqual(stored.count(b'CHANGED_PAYLOAD_UNIQUE'), 1)

    def test_retry_reusing_archive_preserves_external_live_edit(self):
        live = self.write('Last-Session.md', movable_handoff())
        original_write = compact._write
        def fail(path, text):
            if Path(path) == live: raise OSError('stop')
            original_write(path, text)
        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact()
        before = self.archive('Last-Session').read_bytes()
        original_history = compact._archive_history
        def change(*args, **kwargs):
            result = original_history(*args, **kwargs)
            live.write_bytes(live.read_bytes() + b'EXTERNAL_EDIT\n')
            return result
        with patch.object(compact, '_archive_history', change):
            self.assertEqual(self.run_compact()['status'], 'conflict')
        self.assertIn(b'EXTERNAL_EDIT', live.read_bytes())
        self.assertIn(b'OLD_PAYLOAD_UNIQUE', live.read_bytes())
        self.assertEqual(self.archive('Last-Session').read_bytes(), before)

    def test_recovery_utility_restores_delta_bytes(self):
        base = oversized_threads() + '\r\nYerel kaynak: [not](./Note.md)\r\n'
        version = base + 'Kurtarılacak 🧠 değişiklik [kaynak](./More.md)\r\n'
        for text in [base, version]:
            self.write('Threads.md', text)
            self.run_compact()
        # The synthetic vault uses precisely the same engine as the copy.
        (self.vault / '.claude/scripts').mkdir(parents=True)
        import shutil
        for source in SCRIPTS.glob('*.py'):
            shutil.copy2(source, self.vault / '.claude/scripts' / source.name)
        recovered = self.root / 'recovered.md'
        result = subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'scripts/restore_v3_compact_backup.py'),
                                 '--vault', str(self.vault), '--name', 'Threads.md', '--sha256', compact._hash(version),
                                 '--output', str(recovered)], capture_output=True, env=inherited_env(), timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(recovered.read_bytes(), version.encode('utf-8'))

    def test_recovery_utility_rejects_output_without_sha256(self):
        (self.vault / '.claude/scripts').mkdir(parents=True)
        import shutil
        for source in SCRIPTS.glob('*.py'):
            shutil.copy2(source, self.vault / '.claude/scripts' / source.name)
        recovered = self.root / 'unused.md'
        result = subprocess.run([sys.executable, '-X', 'utf8', str(ROOT / 'scripts/restore_v3_compact_backup.py'),
                                 '--vault', str(self.vault), '--name', 'Threads.md',
                                 '--output', str(recovered)], capture_output=True, text=True,
                                env=inherited_env(), timeout=30)
        self.assertEqual(result.returncode, 2)
        self.assertIn('--output', result.stderr)
        self.assertFalse(recovered.exists())

    def test_small_changes_keep_every_version_and_one_unchanged_heading(self):
        base = oversized_threads()
        versions = []
        for i in range(4):
            version = base + f'Ek sentetik durum: {i}\n'
            versions.append(version)
            self.write('Threads.md', version)
            self.assertEqual(self.run_compact()['status'], 'needs_rewrite')
        archived = self.archive().read_bytes()
        self.assertEqual(archived.count('### Thread: DEGİSMEYEN_KONU'.encode()), 1)
        snapshots = self.history()[1]
        self.assertEqual(set(snapshots.values()), set(versions))
        self.assertLess(len(archived), 16000)

    def test_unchanged_across_months_writes_nothing(self):
        self.write('Threads.md', oversized_threads())
        self.run_compact()
        before = self.archive().read_bytes()
        for now in [NOW, NOW, NEXT]:
            self.assertEqual(self.run_compact(now)['files']['Threads.md']['backup'], 'exists')
        self.assertEqual(self.archive().read_bytes(), before)
        self.assertFalse(self.archive(month='2026-11').exists())

    def test_changed_across_months_and_clock_rollback(self):
        text = oversized_threads()
        versions = [text, text + 'Kasım değişikliği\n', text + 'Ekim saat geri alma\n']
        for now, version in zip([NOW, NEXT, NOW], versions):
            self.write('Threads.md', version)
            self.run_compact(now)
        self.assertEqual(set(self.history()[1].values()), set(versions))
        before = {p.name: p.read_bytes() for p in self.archive().parent.iterdir()}
        self.assertEqual(self.run_compact(NEXT)['files']['Threads.md']['backup'], 'exists')
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.archive().parent.iterdir()})

    def test_same_heading_changed_body_is_preserved(self):
        text = oversized_threads()
        changed = text.replace('Sentetik başka açıklama.', 'Yeni gerçek içerik.', 1)
        for version in [text, changed]:
            self.write('Threads.md', version)
            self.run_compact()
        self.assertEqual(set(self.history()[1].values()), {text, changed})

    def test_unicode_crlf_no_final_newline_duplicate_lines_and_deletion(self):
        text = '# Threads\r\n' + ('aynı 🧠 satır\r\n' * 700) + 'son'
        versions = [text, text.replace('aynı 🧠 satır\r\n', '', 1) + ' yeni', text + '\r\nEK']
        for version in versions:
            live = self.write('Threads.md', version)
            self.run_compact()
            self.assertEqual(live.read_bytes(), version.encode())
        self.assertEqual(set(self.history()[1].values()), set(versions))

    def test_legacy_archive_retained_byte_for_byte_prefix(self):
        self.archive().parent.mkdir()
        legacy = b'# Old legacy archive\nDO_NOT_REMOVE\n'
        self.archive().write_bytes(legacy)
        self.write('Threads.md', oversized_threads())
        self.run_compact()
        self.assertTrue(self.archive().read_bytes().startswith(legacy))
        before = self.archive().read_bytes()
        self.run_compact()
        self.assertEqual(self.archive().read_bytes(), before)

    def test_corrupt_backup_not_used_for_deduplication(self):
        text = oversized_threads()
        self.write('Threads.md', text)
        self.run_compact()
        # Simulated outside corruption; compactor must never erase this archive.
        broken = self.archive().read_bytes().replace(b'Sentetik', b'BROKENXX', 1)
        self.archive().write_bytes(broken)
        self.assertEqual(self.run_compact()['files']['Threads.md']['backup'], 'written')
        self.assertTrue(self.archive().read_bytes().startswith(broken))
        self.assertIn(text, self.history()[1].values())

    def test_corrupt_move_marker_does_not_authorize_live_removal(self):
        live = self.write('Last-Session.md', movable_handoff())
        original = compact._write
        def fail(path, text):
            if Path(path) == live: raise OSError('stop')
            original(path, text)
        with patch.object(compact, '_write', fail), self.assertRaises(OSError): self.run_compact()
        archive = self.archive('Last-Session')
        broken = archive.read_bytes().replace(b'OLD_PAYLOAD_UNIQUE', b'BAD_PAYLOAD_UNIQUE')
        archive.write_bytes(broken)
        self.run_compact()
        self.assertTrue(archive.read_bytes().startswith(broken))
        self.assertEqual(archive.read_bytes().count(b'OLD_PAYLOAD_UNIQUE'), 1)

    def test_marker_text_inside_payload_is_not_a_commit(self):
        source = '850-Companion/Threads.md'
        fake = compact._record('full', source, compact._hash('fake'), 'fake', '\n')
        text = oversized_threads() + fake
        self.write('Threads.md', text)
        self.run_compact()
        self.assertEqual(list(self.history()[1].values()), [text])

    def test_dry_run_no_archive_and_no_state_writes(self):
        self.write('Threads.md', oversized_threads())
        result = compact.compact(self.vault, self.state, dry_run=True, now=NOW)
        self.assertEqual(result['status'], 'dry_run')
        self.assertFalse(self.archive().exists())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_legacy_previous_month_is_reused_but_never_a_delta_base(self):
        text = oversized_threads()
        self.write('Threads.md', text)
        self.archive().parent.mkdir()
        legacy = (PRIVATE_ARCHIVE + '# Legacy archive\n\n## 2026-10-26 12:00 UTC, Threads.md, '
                  + compact.BACKUP.format(len(text)) + '\n\n' + text).encode('utf-8')
        self.archive().write_bytes(legacy)
        report = self.run_compact(NEXT)['files']['Threads.md']
        self.assertEqual(report['backup'], 'exists')
        self.assertEqual(report['archive'], '850-Companion/Arşiv/Threads-2026-10.md')
        self.assertFalse(self.archive(month='2026-11').exists())
        changed = text + 'New synthetic update\n'
        self.write('Threads.md', changed)
        report = self.run_compact(NEXT)['files']['Threads.md']
        self.assertEqual(report['backup_format'], 'full')
        self.assertEqual(self.archive().read_bytes(), legacy)
        self.assertEqual(set(self.history()[1].values()), {changed})

    def interrupted_move(self):
        live = self.write('Last-Session.md', movable_handoff())
        original = compact._write

        def fail(path, text):
            if Path(path) == live:
                raise OSError('interruption')
            original(path, text)

        with patch.object(compact, '_write', fail), self.assertRaises(OSError):
            self.run_compact()
        return live, self.archive('Last-Session').read_bytes()

    def opened_during(self, now):
        opened, real = [], Path.open

        def spy(path, *args, **kwargs):
            opened.append(path.name)
            return real(path, *args, **kwargs)

        with patch.object(Path, 'open', spy):
            result = self.run_compact(now)
        return result, opened

    def test_move_retry_lookup_stays_in_the_bounded_window(self):
        # 29 Oct review: a normal move read every monthly archive under the shared
        # write lock. A retry inside #460's window is still recognised...
        live, stored = self.interrupted_move()
        result, opened = self.opened_during(datetime(2027, 10, 1, tzinfo=timezone.utc))
        self.assertEqual(result['status'], 'compacted')
        self.assertIn('Last-Session-2026-10.md', opened)
        self.assertEqual(self.archive('Last-Session').read_bytes(), stored)
        self.assertFalse(self.archive('Last-Session', '2027-10').exists())
        self.assertIn(b'Last-Session-2026-10.md', live.read_bytes())

    def assert_second_copy_without_reading_old_month(self, now, budget=None):
        # ...and one outside it is never read: it costs one more archived copy, no text.
        live, stored = self.interrupted_move()
        month = now.strftime('%Y-%m')
        with patch.object(compact, 'BACKUP_LOOKBACK_BYTES', budget or compact.BACKUP_LOOKBACK_BYTES):
            result, opened = self.opened_during(now)
        self.assertEqual(result['status'], 'compacted')
        self.assertNotIn('Last-Session-2026-10.md', opened)
        self.assertEqual(self.archive('Last-Session').read_bytes(), stored)
        moved = self.archive('Last-Session', month).read_bytes()
        self.assertEqual(moved.count(b'OLD_PAYLOAD_UNIQUE'), 1)
        self.assertIn(f'Last-Session-{month}.md'.encode(), live.read_bytes())
        self.assertNotIn(b'OLD_PAYLOAD_UNIQUE', live.read_bytes())
        self.assertIn(b'NEW_PAYLOAD_UNIQUE', live.read_bytes())

    def test_move_retry_outside_the_month_window_is_a_second_copy_not_a_scan(self):
        self.assert_second_copy_without_reading_old_month(datetime(2028, 1, 1, tzinfo=timezone.utc))

    def test_move_retry_over_the_byte_budget_is_a_second_copy_not_a_scan(self):
        self.assert_second_copy_without_reading_old_month(datetime(2026, 11, 1, tzinfo=timezone.utc), budget=1)

    def test_year_2000_archive_is_not_read_during_a_normal_move(self):
        self.archive('Last-Session', '2000-01').parent.mkdir()
        old = movable_handoff()
        self.archive('Last-Session', '2000-01').write_bytes(
            compact._record('move', '850-Companion/Last-Session.md', 'synthetic', old, '\n').encode())
        self.archive('Threads', '2000-01').write_bytes(b'# synthetic 2000 archive\n')
        self.write('Last-Session.md', old)
        result, opened = self.opened_during(NOW)
        self.assertEqual(result['status'], 'compacted')
        self.assertFalse([name for name in opened if '2000-01' in name])

    def test_delta_with_damaged_base_falls_back_to_complete_backup(self):
        text = oversized_threads()
        self.write('Threads.md', text)
        self.run_compact()
        version = text + 'New synthetic update\n'
        self.write('Threads.md', version)
        self.assertEqual(self.run_compact()['files']['Threads.md']['backup_format'], 'delta')
        # Simulate external base damage, without changing the dependent delta.
        damaged = self.archive().read_bytes().replace(b'Sentetik', b'BROKENXX', 1)
        self.archive().write_bytes(damaged)
        self.assertNotIn(version, self.history()[1].values())
        self.assertEqual(self.run_compact()['files']['Threads.md']['backup_format'], 'full')
        self.assertTrue(self.archive().read_bytes().startswith(damaged))
        self.assertIn(version, self.history()[1].values())

    def test_first_backup_of_each_month_is_complete_and_restores_alone(self):
        text = oversized_threads()
        versions = [text, text + 'Ekim değişikliği\n', text + 'Kasım değişikliği\n', text + 'Kasım ikinci satır\n']
        formats = []
        for now, version in zip([NOW, NOW, NEXT, NEXT], versions):
            self.write('Threads.md', version)
            formats.append(self.run_compact(now)['files']['Threads.md']['backup_format'])
        self.assertEqual(formats, ['full', 'delta', 'full', 'delta'])
        # An unreadable October does not affect what November restores.
        self.archive().write_bytes(b'\xff')
        self.assertEqual(set(self.history()[1].values()), set(versions[2:]))

    def test_delta_structural_brackets_do_not_form_wikilinks(self):
        source = '850-Companion/Threads.md'
        prefix = 'Common first line.\n' * 80
        suffix = 'Common last line.\n' * 80
        base = prefix + 'Old line.\n' + suffix
        changed = prefix + 'Keep [[Gerçek Not]] and literal [[1, 2]] here.\n' + suffix
        _, full = compact._backup_record(base, source, None, '\n')
        kind, new = compact._backup_record(changed, source, full, '\n')
        self.assertEqual(kind, 'delta')
        payload = new.splitlines()[1]
        self.assertNotIn('"parts": [[', payload)
        self.assertFalse(payload.endswith(']]}'))
        self.assertIn('[[Gerçek Not]]', payload)
        self.assertIn('[[1, 2]]', payload)
        parts = compact._delta_parts(base, changed)
        self.assertEqual(json.loads(payload), dict(base=compact._hash(base), parts=parts))
        old = compact._record('delta', source, compact._hash(changed),
                              json.dumps(dict(base=compact._hash(base), parts=parts),
                                         ensure_ascii=False), '\n')
        self.assertIn('"parts": [[', old)
        for record in (old, new):
            self.assertEqual(compact._records(full + record, source)[1][compact._hash(changed)], changed)
        damaged = new.replace('"parts": [ ', '"parts": [\t', 1)
        self.assertNotIn(compact._hash(changed), compact._records(full + damaged, source)[1])

    def test_delta_cutoff_counts_the_actual_serialized_payload(self):
        source = '850-Companion/Threads.md'
        base = 'A\n' * 500
        _, full = compact._backup_record(base, source, None, '\n')
        seen = set()
        for n in range(180, 260, 2):
            changed = 'A\n' * (n // 4) + 'B\n' + 'A\n' * (n // 2 - n // 4 - 1)
            parts = compact._delta_parts(base, changed)
            legacy_payload = json.dumps(dict(base=compact._hash(base), parts=parts))
            actual_length = len(legacy_payload) + 2
            kind, record = compact._backup_record(changed, source, full, '\n')
            self.assertEqual(kind, 'delta' if 2 * actual_length <= len(changed) else 'full')
            seen.add((kind, len(changed) - 2 * actual_length))
            if kind == 'delta':
                self.assertEqual(len(record.splitlines()[1]), actual_length)
        self.assertIn(('full', -2), seen)
        self.assertIn(('delta', 0), seen)

    def test_bad_delta_ranges_hash_and_metadata_never_suppress_backup(self):
        text = oversized_threads()
        self.write('Threads.md', text)
        self.run_compact()
        source = '850-Companion/Threads.md'
        for number, parts in enumerate(([[0, len(text) + 1]], [[True, 1]], [text + 'wrong'])):
            version = text + f'New update {number}\n'
            self.write('Threads.md', version)
            bad = compact._record('delta', source, compact._hash(version),
                                  json.dumps(dict(base=compact._hash(text), parts=parts)), '\n')
            with self.archive().open('ab') as archive:
                archive.write(bad.encode('utf-8'))
            prefix = self.archive().read_bytes()
            self.assertNotIn(version, self.history()[1].values())
            self.assertEqual(self.run_compact()['files']['Threads.md']['backup'], 'written')
            self.assertTrue(self.archive().read_bytes().startswith(prefix))
            self.assertIn(version, self.history()[1].values())

    def test_delta_never_resolves_against_another_month(self):
        text = oversized_threads()
        version = text + 'New synthetic update\n'
        source = '850-Companion/Threads.md'
        self.archive().parent.mkdir()
        base = compact._record('full', source, compact._hash(text), text, '\n')
        kind, delta = compact._backup_record(version, source, base, '\n')
        self.assertEqual(kind, 'delta')
        self.archive().write_bytes(delta.encode('utf-8'))
        self.archive(month='2026-11').write_bytes((PRIVATE_ARCHIVE + base).encode('utf-8'))
        self.assertEqual(set(self.history()[1].values()), {text})
        self.write('Threads.md', version)
        report = self.run_compact(NEXT)['files']['Threads.md']
        self.assertEqual((report['backup'], report['backup_format']), ('written', 'delta'))
        self.assertEqual(set(self.history()[1].values()), {text, version})
        self.assertEqual(self.archive().read_bytes(), delta.encode('utf-8'))

    def test_issue_596_small_edits_in_one_month_store_one_full_copy(self):
        # #596: 16 compact runs, one new line before each, used to append 16 full copies.
        base = ('# Threads\n\n## Active Threads\n### Thread: SABİT_KONU\n' + 'Sentetik sabit açıklama. ' * 250 + '\n\n'
                '### Thread: DEĞİŞEN_KONU\n' + 'Sentetik başka açıklama. ' * 150 + '\n')
        versions, version = [], base
        for run in range(16):
            self.write('Threads.md', version)
            versions.append(version)
            report = self.run_compact()['files']['Threads.md']
            self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
            self.assertEqual(self.run_compact()['files']['Threads.md']['backup'], 'exists')
            version += f'- Oturum {run}: sentetik ek satır, Şifre yok.\n'
        archived = self.archive().read_text(encoding='utf-8')
        self.assertEqual(archived.count('### Thread: SABİT_KONU'), 1)
        self.assertLess(len(archived), 3 * len(base))  # main: 16 complete copies
        self.assertEqual(set(self.history()[1].values()), set(versions))

    def test_legacy_backup_after_a_record_is_still_recognised(self):
        # A rolled-back release appends plain backups after records; the next update must see them.
        text = oversized_threads()
        self.write('Threads.md', text)
        self.run_compact()
        changed = text + 'Eski sürümün eklediği satır\n'
        legacy = ('\n## 2026-10-26 13:00 UTC, Threads.md, ' + compact.BACKUP.format(len(changed)) + '\n\n' + changed)
        with self.archive().open('ab') as archive:
            archive.write(legacy.encode('utf-8'))
        before = self.archive().read_bytes()
        self.write('Threads.md', changed)
        self.assertEqual(self.run_compact()['files']['Threads.md']['backup'], 'exists')
        self.assertEqual(self.archive().read_bytes(), before)

    def test_large_file_delta_does_not_hold_the_lock_for_a_quadratic_diff(self):
        lines = []
        for number in range(20000):
            lines.append('\n' if number % 3 == 0 else '- **Durum:** açık\n' if number % 7 == 0 else f'Satır {number} sentetik.\n')
        base = ''.join(lines)
        changed = lines[:]
        for position in (5000, 10000, 15000):
            changed.insert(position, f'Yeni satır {position}\n')
        started = time.monotonic()
        parts = compact._delta_parts(base, ''.join(changed))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(compact._apply_delta(base, parts), ''.join(changed))
        over = base + 'x\n' * compact.DELTA_MAX_LINES
        self.assertIsNone(compact._delta_parts('', over))

    def test_unreadable_old_archive_is_cache_miss_not_a_compaction_failure(self):
        text = oversized_threads()
        self.write('Threads.md', text)
        self.archive().parent.mkdir()
        self.archive().write_bytes(b'\xff')
        report = self.run_compact(NEXT)['files']['Threads.md']
        self.assertEqual(report['status'], 'needs_rewrite')
        self.assertEqual(report['backup_format'], 'full')
        self.assertEqual(self.archive().read_bytes(), b'\xff')
        self.assertIn(text, self.history()[1].values())

    def test_legacy_backup_heading_inside_record_payload_is_not_a_snapshot(self):
        text = oversized_threads()
        source = '850-Companion/Threads.md'
        payload = compact.BACKUP.format(len(text)) + '\n\n' + text
        self.archive().parent.mkdir()
        # The outer move is verified; its content is not a standalone full backup.
        self.archive().write_bytes(compact._record('move', source, 'synthetic', payload, '\n').encode())
        self.write('Threads.md', text)
        self.assertEqual(self.run_compact(NEXT)['files']['Threads.md']['backup_format'], 'full')

    def test_compact_protects_cards_of_active_parallel_sessions(self):
        # Issue #759: Active parallel session cards must not be archived when file exceeds limit.
        import beyin_v3_parallel as parallel
        session_a = 'session_alpha_12345'
        session_b = 'session_beta_67890'
        short_a = parallel.receipt_session(session_a)[:8]
        short_b = parallel.receipt_session(session_b)[:8]

        # Write active marker for session A
        now_ts = NOW.timestamp()
        folder = self.state / 'session-markers'
        folder.mkdir(parents=True, exist_ok=True)
        mname_a = parallel._marker_name('claude', session_a)
        mdata_a = {
            'schema': 1, 'harness': 'claude', 'session': parallel.receipt_session(session_a),
            'first_at': now_ts - 100, 'last_at': now_ts - 50, 'announced': []
        }
        (folder / mname_a).write_text(json.dumps(mdata_a), encoding='utf-8')

        # Last-Session.md has:
        # B's card (newest, 2026-10-26 11:00, session short_b)
        # A's card (active, 2026-10-26 10:00, session short_a)
        # Old card (finished, 2026-10-25 09:00, session dead1234)
        card_b = f"## 2026-10-26 11:00 · Görev B · {short_b}\nB oturumu içeriği.\n" + ("B satırı.\n" * 120)
        card_a = f"## 2026-10-26 10:00 · Görev A · {short_a}\nA oturumu içeriği.\n" + ("A satırı.\n" * 120)
        card_old = "## 2026-10-25 09:00 · Eski iş · dead1234\nEski tamamlanmış iş içeriği.\n" + ("Eski satır.\n" * 120)

        content = "# Son oturum\n\n" + card_b + "\n" + card_a + "\n" + card_old
        self.write('Last-Session.md', content)

        # Run compact with tight limit so that old entries must move.
        # But here limit is tight enough that preserving only card B would archive both card A and card_old.
        # Card A must stay protected because session A is active in markers!
        # With card B alone: ~1000 chars. Card A: ~1000 chars. Card old: ~1000 chars. Total ~3000 chars.
        # Set limit to 1500 chars.
        # If card A is NOT protected, card_old moves first; projected() is still > 1500, so card A moves too!
        # If card A IS protected, card A cannot move, only card_old moves.
        limit = len(card_b) + 200
        limits_file = self.state / 'companion-limits.json'
        limits_file.write_text(json.dumps({'schema': 1, 'Last-Session.md': limit, 'Threads.md': 8000}), encoding='utf-8')

        report = self.run_compact(NOW)['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        live = (self.target / 'Last-Session.md').read_text(encoding='utf-8')
        # Live file must retain card B and card A, but dead1234 was moved.
        self.assertIn(short_b, live, "Newest card B must be preserved in live file")
        self.assertIn(short_a, live, "Active session A card must be protected from compaction in live file")
        self.assertNotIn("dead1234", live, "Old inactive card should be archived")

        # In archive, the moved entries payload must contain dead1234, but NOT card A or card B as moved entries.
        archive = self.target / 'Arşiv' / 'Last-Session-2026-10.md'
        self.assertTrue(archive.exists())
        archived_text = archive.read_text(encoding='utf-8')
        moves = [p for p in archived_text.split('<!-- beyin-compact-v1: ') if '"kind": "move"' in p]
        self.assertTrue(moves)
        self.assertIn("dead1234", moves[0])
        self.assertNotIn(short_a, moves[0], "Card A must not be among moved entries")


if __name__ == '__main__':
    unittest.main()
