"""Compaction, archive retries, deltas and recovery across months in synthetic vaults."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import inherited_env, isolated_env, patient_hook, run_python

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
from beyin_v3_checkpoint import run_checkpoint
import beyin_v3_compact as compact
import beyin_v3_companion as companion
import beyin_v3_parallel as parallel
from beyin_v3_sync import SyncEngine

NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
NEXT = datetime(2026, 11, 1, tzinfo=timezone.utc)
# An archive this command wrote starts private; compaction never appends to one that is not.
PRIVATE_ARCHIVE = '---\n{"kind": "note", "visibility": "private"}\n---\n'
SOURCE = '850-Companion/Threads.md'
OCTOBER, NOVEMBER = '850-Companion/Arşiv/Threads-2026-10.md', '850-Companion/Arşiv/Threads-2026-11.md'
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
        self.write(self.threads, text)
        report = self.run_compact(now)['files']['Threads.md']
        self.assertEqual(report['status'], 'needs_rewrite')
        self.assertEqual(self.threads.read_bytes(), text.encode('utf-8'))
        return report

    def archive(self, name='Threads', month='2026-10'):
        return self.target / 'Arşiv' / f'{name}-{month}.md'

    def versions(self):
        return list(compact._archive_history(self.target, 'Threads.md', self.vault)[1].values())

    def interrupt(self, path, now=NOW):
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

    def test_a_card_of_a_running_parallel_session_stays_live(self):  #759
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

class InterruptedMoveTest(Base):

    def setUp(self):
        super().setUp()
        self.write(self.last, MOVABLE)
        self.moved = self.archive('Last-Session')

    def test_crash_retry_across_months_and_state_loss(self):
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

    def test_move_retry_lookup_stays_in_the_bounded_window(self):  #460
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

    def test_small_edits_in_one_month_store_one_full_copy(self):  #596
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
        damaged = self.archive(month='2026-09')
        damaged.parent.mkdir()
        damaged.write_bytes(b'\xff')
        versions = [OVERSIZED + line for line in ('', 'Ekim değişikliği\n', 'Kasım değişikliği\n', 'Kasım ikinci\n')]
        formats = [self.backup(version, now)['backup_format']
                   for now, version in zip([NOW, NOW, NEXT, NEXT], versions)]
        self.assertEqual(formats, ['full', 'delta', 'full', 'delta'])
        self.assertEqual(damaged.read_bytes(), b'\xff')
        self.archive().write_bytes(b'\xff')
        self.assertCountEqual(self.versions(), versions[2:])

    def test_recovery_utility_restores_delta_bytes(self):
        base = OVERSIZED + '\r\nYerel kaynak: [not](./Note.md)\r\n'
        version = base + 'Kurtarılacak 🧠 değişiklik [kaynak](./More.md)\r\n'
        for text in (base, version):
            self.backup(text)
        (self.vault / '.claude/scripts').mkdir(parents=True)
        for source in SCRIPTS.glob('*.py'):
            shutil.copy2(source, self.vault / '.claude/scripts' / source.name)
        recovered = self.root / 'recovered.md'
        args = ['--vault', str(self.vault), '--name', 'Threads.md', '--output', str(recovered)]
        script = ROOT / 'scripts/restore_v3_compact_backup.py'
        # A piped Windows console has a legacy code page, which cannot hold the archive's name.
        listed = run_python(script, args[:4], self.root, inherited_env(PYTHONIOENCODING='cp1252'))
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual([row['archive'] for row in json.loads(listed.stdout)], [OCTOBER, OCTOBER])
        result = run_python(script, args, self.root, inherited_env())
        self.assertEqual(result.returncode, 2)
        self.assertIn(b'--output', result.stderr)  # it needs --sha256 beside it
        self.assertFalse(recovered.exists())
        result = run_python(script, [*args, '--sha256', compact._hash(version)], self.root, inherited_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(recovered.read_bytes(), version.encode('utf-8'))

    def test_an_archive_without_a_private_header_stays_untouched(self):
        legacy = '# Old archive\nKeep this text.\n'
        self.write(self.archive(), legacy)
        self.write(self.threads, OVERSIZED)
        self.assertEqual(self.run_compact()['files']['Threads.md']['status'], 'needs_attention')
        self.assertEqual(self.archive().read_bytes(), legacy.encode('utf-8'))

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
        payload = compact.BACKUP.format(len(OVERSIZED)) + '\n\n' + OVERSIZED
        self.write(self.archive(), compact._record('move', SOURCE, 'synthetic', payload, '\n'))
        self.assertEqual(self.backup(OVERSIZED, NEXT)['backup_format'], 'full')

class DeltaTest(Base):
    def test_delta_with_damaged_base_falls_back_to_complete_backup(self):
        self.backup(OVERSIZED)
        version = OVERSIZED + 'New synthetic update\n'
        self.assertEqual(self.backup(version)['backup_format'], 'delta')
        damaged = self.archive().read_bytes().replace(b'Sentetik', b'BROKENXX', 1)
        self.archive().write_bytes(damaged)
        self.assertNotIn(version, self.versions())
        self.assertEqual(self.backup(version)['backup_format'], 'full')
        self.assertTrue(self.archive().read_bytes().startswith(damaged))
        self.assertEqual(self.backup(OVERSIZED)['backup'], 'written')
        self.assertCountEqual(self.versions(), [version, OVERSIZED])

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

class UpcomingDatesTest(Base):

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

    def test_the_only_next_step_below_the_updates_stays_live(self):
        for below in ('**Sonraki adım:** KDV testi yazılacak.\n', 'Sonraki adım: KDV testi yazılacak.\n',
                      '**Next step:** KDV testi yazılacak,\nardından rapor.\n',
                      '**Sıradaki adım (Ali):** KDV testi yazılacak.\n', '**Sonraki adım**: KDV testi yazılacak.\n',
                      '**Sonraki adımlar:**\n- KDV testi yazılacak.\n- Rapor gönderilecek.\n',
                      '**Sonraki:** KDV testi yazılacak.\n', 'Sıradaki (Ali): KDV testi yazılacak.\n'):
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

    def test_the_only_open_work_below_the_updates_stays_live(self):
        for below in ('**Açık:** KDV testi yazılacak.\n', '**Açık iş**: KDV testi yazılacak.\n',
                      '**Açık:** KDV testi yazılacak.\n**Açık:** Rapor gönderilecek.\n',
                      '**Açık iş:** KDV testi yazılacak.\n\n**Açık iş:** Rapor gönderilecek.\n',
                      '**Open:**\n- KDV testi yazılacak.\n- Rapor gönderilecek.\n', 'Açık: KDV testi yazılacak.\n'):
            with_their_own = [f'{update}  **Açık:** ARA_İŞ\n' for update in NEWEST_FIRST]
            for updates in (NEWEST_FIRST, NEWEST_FIRST[::-1], with_their_own):
                with self.subTest(below=below, updates=updates[0][:80]):
                    result = moved(topic(updates, below))
                    self.assertGreater(result['moved_entries'], 0)
                    self.assertIn(below, result['live'])
        each = [f'2026-12-{day:02}: Güncelleme. {DETAIL}\n\n**Açık:** IS_{day:02}\n\n' for day in range(20, 0, -1)]
        self.assertIn('IS_01', moved(topic(each, ''))['archive'])
        self.assertIn('KOD', moved(topic(NEWEST_FIRST, '**Açık kaynak:** KOD\n'))['archive'])

    def test_the_opening_shows_the_same_next_step_after_compaction(self):
        for label in ('**Sonraki adım:**', '**Sonraki adım**:', '**Sonraki adımlar:**', '**Next steps**:',
                      '**Sonraki:**', 'Sıradaki:'):
            text = topic(NEWEST_FIRST, label + ' KDV testi yazılacak.\n')
            for state in (text, moved(text)['live']):
                self.assertIn('KDV testi', companion.thread_cards(state)[1][0][1])

    def test_a_field_of_an_update_in_another_spelling_leaves_the_last_one_live(self):
        for old, last in (('**Durum**:', '**Durum:**'), ('**Sonraki adımlar:**', '**Sonraki adım:**'),
                          ('**Sonraki:**', '**Sonraki adım:**'), ('**Sonraki:**', '**Sonraki adımlar:**'),
                          ('**Sonraki adım:**', '**Sonraki:**')):
            with self.subTest(old=old, last=last):
                updates = [f'2026-12-{day:02}: Güncelleme. {DETAIL}\n\n{old} ARA_{day:02}\n\n' for day in range(20, 0, -1)]
                result = moved(topic(updates, last + ' SON_HAL\n').replace('**Durum:** sürüyor\n', ''))
                self.assertIn(last + ' SON_HAL', result['live'])
                self.assertIn(old + ' ARA_01', result['archive'])

    def test_the_short_label_of_an_update_gives_way_to_the_step_of_the_topic(self):
        text = topic(['- 2026-12-20: Güncelleme.\n  Sonraki: ARA_ADIM\n'], '**Sonraki adım:** SON_ADIM\n')
        self.assertIn('SON_ADIM', companion.thread_cards(text)[1][0][1])

    def test_turkish_uppercase_dotted_i_short_next_labels_stay_short(self):
        for old, last in (('**SONRAKİ:**', '**SONRAKİ ADIM:**'), ('**SIRADAKİ:**', '**SIRADAKİ ADIM:**'),
                          ('**SONRAKİ:**', '**Sonraki adım:**')):
            with self.subTest(old=old, last=last):
                updates = [f'2026-12-{day:02}: Güncelleme. {DETAIL}\n\n{old} ARA_{day:02}\n\n' for day in range(20, 0, -1)]
                result = moved(topic(updates, last + ' SON_HAL\n').replace('**Durum:** sürüyor\n', ''))
                self.assertIn(last + ' SON_HAL', result['live'])
                self.assertIn(old + ' ARA_01', result['archive'])
        for short_label in ('SONRAKİ:', 'SIRADAKİ:', '**SONRAKİ:**', '**SIRADAKİ:**'):
            with self.subTest(short_label=short_label):
                text = topic([f'- 2026-12-20: Güncelleme.\n  {short_label} ARA_ADIM\n'], '**SONRAKİ ADIM:** SON_ADIM\n')
                overview = companion.thread_cards(text)[1][0][1]
                self.assertIn('SON_ADIM', overview)
                self.assertNotIn('ARA_ADIM', overview)

    def test_dated_topics_under_a_decorated_active_heading_stay_live(self):
        topics = ''.join(f'- 2026-11-{day:02}: Konu {day}. {DETAIL}\n' for day in range(26, 0, -1))
        for title in ('Aktif Konular', '🟢 Aktif Konular', '**Açık**', '1. Active'):
            with self.subTest(title):
                self.assertIsNone(moved(f'# Threads\n\n## {title}\n\n{topics}'))

    def test_a_closed_section_with_a_decorated_heading_moves(self):
        for title in ('🔒 Kapalı Konular', '**Kapanan konular**', '2. Closed Threads', 'Kapali Konular',
                      '✅ Tamamlananlar', 'Biten konular', 'Done'):
            with self.subTest(title):
                result = moved(topic([], '').replace('## Closed Threads', f'## {title}\n### Biten iş\nESKI_KONU'), 50)
                self.assertTrue(result['moved_history'])
                self.assertIn('ESKI_KONU', result['archive'])
                self.assertEqual(result['live'].count('\n## '), 2)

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


CARD_SESSION = 'own-card-session'
CARD_SHORT = hashlib.sha256(CARD_SESSION.encode()).hexdigest()[:8]
CARD_MARKER = 'Next: re-render shot 25 with the arm out of frame (marker otter-own).'
CARD_HEADER = "This session's own handoff card"
CARD_UNIT = 'Çalışma ölçümü ığdır. '
ROOMY_MARKER = 'Next: marker otter-roomy.'
CLOCK_RE = re.compile(r'now=[^;]*; ')
CHECKPOINT_HEADING = (f'## 2026-11-27 01:05 · video · {CARD_SHORT} <!-- beyin-checkpoint:{"a" * 64}:{"b" * 64} -->\n'
                      f'- {CARD_MARKER}\n<!-- /beyin-checkpoint:{"a" * 64} -->\n')


def _last_session(own_first=False, filler=240):
    other = ('## 2026-11-27 01:30 · other · A parallel session wrote this card last · aaaaaaaa\n'
             '- What: parallel work. ' + 'Filler sentence for the newest card. ' * filler + '\n')
    own = (f'## 2026-11-27 01:05 · video · Rendered the second episode · {CARD_SHORT}\n'
           f'- What: rendered and sent the video.\n- {CARD_MARKER}\n')
    return '# Last session\n\n' + (own + '\n' + other if own_first else other + '\n' + own) + '\n## Previous sessions\n- older\n'


def _roomy_last_session():
    return ('# Last session\n\n'
            '## 2026-11-27 01:30 · other · Parallel · aaaaaaaa\n- What: ' + CARD_UNIT * 20 + '\n\n'
            f'## 2026-11-27 01:05 · video · Own · {CARD_SHORT}\n- What: \n- {ROOMY_MARKER}\n\n'
            '## 2026-11-20 00:00 · old · Old 0 · cccccc00\n- ' + CARD_UNIT * 40 + '\n\n'
            '## 2026-11-21 01:00 · old · Old 1 · cccccc11\n- ' + CARD_UNIT * 40 + '\n\n'
            '## Previous sessions\n- older\n')


class OwnHandoffCardTest(unittest.TestCase):
    def test_finds_only_the_card_of_the_session_below_the_top(self):
        checkpoint_card = _last_session().split('## 2026-11-27 01:05', 1)[0] + CHECKPOINT_HEADING
        for text in (_last_session(), checkpoint_card):
            card = companion.own_handoff_card(companion.excerpt('Last-Session.md', text), CARD_SHORT)
            self.assertIsNotNone(card)
            self.assertIn(CARD_MARKER, card)
            self.assertNotIn('parallel session', card)
            self.assertNotIn('Previous sessions', card)
        self.assertIsNone(companion.own_handoff_card(_last_session(own_first=True), CARD_SHORT))
        self.assertIsNone(companion.own_handoff_card(_last_session(), 'bbbbbbbb'))
        self.assertIsNone(companion.own_handoff_card(_last_session(), CARD_SHORT[:4]))

    def test_a_long_card_is_bounded(self):
        text = _last_session().replace(CARD_MARKER, CARD_MARKER + ' ' + 'x' * 5000)
        card = companion.own_handoff_card(text, CARD_SHORT, limit=600)
        self.assertLessEqual(len(card), 700)
        self.assertIn('[truncated: read source]', card)


class CompactHookTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-compact-card-'))).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.companion = self.vault / '🔮 850-Companion'
        self.companion.mkdir(parents=True)
        self.env = isolated_env(root / 'home')
        self.write(_last_session())

    def write(self, text):
        (self.companion / 'Last-Session.md').write_text(text, encoding='utf-8', newline='\n')
        SyncEngine(self.vault, self.state).sync()

    def opening(self, source):
        payload = {'hook_event_name': 'SessionStart', 'session_id': CARD_SESSION, 'source': source,
                   'event_id': 'evt-start', 'cwd': str(self.vault)}
        result = run_here(patient_hook(self.vault.parent, SCRIPTS / 'beyin_v3_hook.py'),
                          ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env,
                          payload=payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_only_compaction_brings_back_the_session_card(self):
        text = self.opening('compact')
        self.assertIn(CARD_HEADER, text)
        self.assertIn(CARD_MARKER, text)
        self.assertLessEqual(len(text.encode('utf-16-le')) // 2, 10000)
        self.assertNotIn(CARD_HEADER, self.opening('startup'))

    def test_compaction_brings_back_the_session_receipt(self):
        self.write(_last_session(filler=2))
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        (self.vault / 'plan.md').write_text('Plan.\n', encoding='utf-8')
        engine.sync()
        engine.receipt('ortak', 'Paralel oturumun işi bitti.', ['plan.md'], 'claude', session='paralel')
        self.assertIn('Paralel oturumun işi bitti.', self.opening('compact'))
        engine.receipt('kendi', 'Menü altta kalacak. Açık: form ekranı.', ['plan.md'], 'claude',
                       session=parallel.receipt_session(CARD_SESSION))
        engine.receipt('ortak-2', 'Paralel oturum bir iş daha bitirdi.', ['plan.md'], 'claude', session='paralel')
        text = self.opening('compact')
        self.assertIn('Menü altta kalacak. Açık: form ekranı.', text)
        self.assertNotIn('Paralel oturum bir iş daha bitirdi.', text)
        self.assertIn('Paralel oturum bir iş daha bitirdi.', self.opening('startup'))

    def test_a_private_last_session_stays_out(self):
        self.write('---\nvisibility: private\n---\n' + _last_session())
        text = self.opening('compact')
        self.assertNotIn(CARD_HEADER, text)
        self.assertNotIn(CARD_MARKER, text)

    def test_a_card_the_opening_already_shows_is_not_repeated(self):
        for newline in ('\n', '\r\n'):
            self.write(_last_session(filler=2).replace('\n', newline))
            text = self.opening('compact')
            self.assertEqual(text.count(CARD_MARKER), 1)
            self.assertNotIn(CARD_HEADER, text)

    def test_a_card_the_opening_already_shows_costs_no_opening_room(self):
        third = '## 2026-11-26 12:00 · older · An older card · cccccccc\n- ' + 'Third card sentence. ' * 400 + '\n'
        self.write(_last_session(filler=2).replace('\n## Previous sessions', '\n' + third + '\n## Previous sessions'))
        startup, comp = self.opening('startup'), self.opening('compact')
        self.assertEqual(comp.count(CARD_MARKER), 1)
        self.assertNotIn(CARD_HEADER, comp)
        self.assertEqual(CLOCK_RE.sub('', comp), CLOCK_RE.sub('', startup))

    def test_a_roomier_opening_over_the_client_measure_keeps_the_copy(self):
        self.budget(9500)
        own = f'## 2026-11-27 01:05 · video · Rendered the second episode · {CARD_SHORT}\n- {CARD_MARKER}\n'
        for filler in (380, 430, 480):
            with self.subTest(filler=filler):
                other = ('## 2026-11-27 01:30 · other · A parallel session wrote this card last · aaaaaaaa\n'
                         '- What: parallel work. ' + ('Filler ' + '\U0001F3AC' * 8 + '. ') * filler + '\n')
                self.write('# Last session\n\n' + other + '\n' + own + '\n## Previous sessions\n- older\n')
                text = self.opening('compact')
                self.assertEqual(text.count(CARD_MARKER), 1)
                self.assertLessEqual(len(text.encode('utf-16-le')) // 2, 10000)

    def budget(self, chars):
        (self.state / 'companion-context.json').write_text(json.dumps({'schema': 1, 'context_chars': chars}),
                                                          encoding='utf-8', newline='\n')

    def test_a_roomier_opening_that_drops_the_card_keeps_the_first_one(self):
        (self.companion / 'Kurallar.md').write_text(
            '# Kurallar\n\n' + ''.join(f'- Kural {k}: {CARD_UNIT.strip()}\n' for k in range(120)),
            encoding='utf-8', newline='\n')
        self.write(_roomy_last_session())
        for chars in range(4943, 5059, 23):
            with self.subTest(chars=chars):
                self.budget(chars)
                self.assertEqual(self.opening('compact').count(ROOMY_MARKER), 1)

    def test_usage_records_belong_to_the_shown_opening(self):
        knowledge = self.vault / 'knowledge'
        knowledge.mkdir()
        (knowledge / 'index.md').write_text('# Index\n\n' + ''.join(f'- [[topic-{k}]] {CARD_UNIT}\n' for k in range(50)),
                                            encoding='utf-8', newline='\n')
        self.write(_roomy_last_session())
        usage = self.state / 'note-usage.sqlite3'
        for chars in range(1463, 1612, 37):
            with self.subTest(chars=chars):
                self.budget(chars)
                if usage.exists():
                    usage.unlink()
                text = self.opening('compact')
                self.assertEqual(text.count(ROOMY_MARKER), 1)
                shown = set(re.findall(r'\n\[(?:Related source|Knowledge map): ([^\]\n]+)\]\n', text))
                recorded = set()
                if usage.exists():
                    with closing(sqlite3.connect(usage)) as db:
                        recorded = {row[0] for row in db.execute('SELECT source FROM notes')}
                self.assertEqual(recorded, shown)

    def test_a_checkpoint_written_card_comes_back(self):
        self.write('# Last session\n\n## Previous sessions\n- older\n')
        engine = SyncEngine(self.vault, self.state)
        run_checkpoint(engine, self.vault, self.state, {'card': {'label': 'video', 'body': '- ' + CARD_MARKER}},
                       harness='claude', session=CARD_SESSION)
        path = self.companion / 'Last-Session.md'
        current = path.read_text(encoding='utf-8')
        newer = ('## 2099-01-01 09:00 · other · A parallel session wrote this card last · aaaaaaaa\n'
                 '- What: parallel work. ' + 'Filler sentence for the newest card. ' * 240 + '\n\n')
        self.write(current.replace('# Last session\n\n', '# Last session\n\n' + newer, 1))
        text = self.opening('compact')
        self.assertIn(CARD_HEADER, text)
        self.assertIn(CARD_MARKER, text)
