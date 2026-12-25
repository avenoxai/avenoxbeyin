"""Unchanged needs_rewrite snapshots remain recoverable across monthly rotation.

Only synthetic files are used. These tests call the production command's compact
implementation with real files; no transcript or model call is involved.
"""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest import mock

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402

OCTOBER = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
NOVEMBER = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
BODY = '# Threads\n\n## Active Threads\n### Synthetic topic\n' + 'Unresolved synthetic detail.\n' * 320


class ArchiveReuseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='compact-month-reuse-')
        self.addCleanup(self.tmp.cleanup)
        # Resolved so direct archive reads see the same path as compact() (macOS /var).
        root = Path(self.tmp.name).resolve()
        self.vault = root / 'vault'
        self.target = self.vault / '850-Companion'
        self.target.mkdir(parents=True)
        self.state = root / 'state'
        self.live = self.target / 'Threads.md'
        self.live.write_bytes(BODY.encode('utf-8'))
        self.archives = self.target / 'Arşiv'
        self.october = self.archives / 'Threads-2026-10.md'
        self.november = self.archives / 'Threads-2026-11.md'

    def compact(self, now=OCTOBER, **kwargs):
        result = compact_module.compact(self.vault, self.state, now=now, **kwargs)
        self.assertEqual(result['status'], 'needs_rewrite' if not kwargs.get('dry_run') else 'dry_run')
        return result['files']['Threads.md']

    def test_unchanged_snapshot_is_reused_across_months_without_a_new_archive(self):
        for newline, bom in (('\n', ''), ('\r\n', ''), ('\n', '\ufeff'), ('\r\n', '\ufeff')):
            with self.subTest(newline=repr(newline), bom=bool(bom)):
                for old in self.archives.glob('*.md'):
                    old.unlink()
                raw = (bom + BODY.replace('\n', newline)).encode('utf-8')
                self.live.write_bytes(raw)
                first = self.compact()
                self.assertEqual(first['backup'], 'written')
                stored = self.october.read_bytes()
                for _ in range(20):
                    repeated = self.compact(NOVEMBER)
                    self.assertEqual(repeated['backup'], 'exists')
                    self.assertEqual(repeated['archive'], '850-Companion/Arşiv/Threads-2026-10.md')
                self.assertEqual(self.october.read_bytes(), stored)
                self.assertEqual(self.live.read_bytes(), raw)
                self.assertFalse(self.november.exists())

    def test_archive_month_follows_the_local_day_across_new_year(self):
        class Istanbul(datetime):  # UTC+3 whatever zone the test machine is in
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))

        report = self.compact(now=Istanbul(2026, 12, 31, 22, tzinfo=timezone.utc))
        self.assertEqual(report['archive'], '850-Companion/Arşiv/Threads-2027-01.md')
        archived = (self.vault / report['archive']).read_text(encoding='utf-8')
        self.assertIn('# Threads.md arşivi: 2027-01', archived)
        self.assertIn('## 2026-12-31 22:00 UTC, Threads.md, ', archived)  # the stamp that says UTC stays UTC
        # A checkpoint retried in the same night asks with the UTC time: it finds that archive too.
        locations = {}
        compact_module._archive_history(self.target, 'Threads.md', self.vault, backup=BODY, locations=locations,
                                        now=datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(list(locations.values()), ['850-Companion/Arşiv/Threads-2027-01.md'])

    def test_renamed_archive_folder_is_used_instead_of_a_second_one(self):
        # #1269: a vault with ASCII folder names keeps its archive in Arsiv/ or Archive/.
        for name in ('Arsiv', 'Archive'):
            with self.subTest(name=name):
                self.live.write_bytes(BODY.encode('utf-8'))
                self.assertEqual(self.compact()['backup'], 'written')
                renamed = self.target / name
                self.archives.rename(renamed)
                stored = (renamed / self.october.name).read_bytes()
                expected = f'850-Companion/{name}/Threads-2026-10.md'
                self.assertEqual(self.compact(NOVEMBER, dry_run=True)['archive'],
                                 f'850-Companion/{name}/Threads-2026-11.md')
                repeated = self.compact(NOVEMBER)  # The backup already there is found, not copied again.
                self.assertEqual((repeated['backup'], repeated['archive']), ('exists', expected))
                self.assertEqual((renamed / self.october.name).read_bytes(), stored)
                self.live.write_bytes((BODY + 'One more line.\n').encode('utf-8'))
                changed = self.compact(NOVEMBER)
                self.assertEqual(changed['backup_archive'], f'850-Companion/{name}/Threads-2026-11.md')
                self.assertIn('"visibility": "private"', (renamed / self.november.name).read_text(encoding='utf-8'))
                self.assertIn(BODY + 'One more line.\n',
                              compact_module._archive_history(self.target, 'Threads.md', self.vault)[1].values())
                self.assertFalse(self.archives.exists())
                for path in renamed.iterdir():
                    path.unlink()
                renamed.rmdir()

    def test_archive_folder_choice_never_guesses(self):
        choose = compact_module.archive_directory
        self.assertEqual(choose(self.target), 'Arşiv')
        (self.target / 'Arsiv').write_text('a file, not a folder', encoding='utf-8')
        self.assertEqual(choose(self.target), 'Arşiv')
        (self.target / 'Arsiv').unlink()
        (self.target / 'Arsiv').mkdir()
        self.assertEqual(choose(self.target), 'Arsiv')
        (self.target / 'Archive').mkdir()
        self.assertEqual(choose(self.target), 'Arşiv')  # two candidates: the stock name
        (self.target / 'Archive').rmdir()
        (self.target / 'Arsiv').rename(self.target / 'gecici')
        for other in ('archive', 'ARSIV'):  # the same answer on a disk that ignores case and one that does not
            (self.target / 'gecici').rename(self.target / other)
            self.assertEqual(choose(self.target), other)
            (self.target / other).rename(self.target / 'gecici')
        (self.target / 'gecici').rename(self.target / 'Arsiv')
        self.assertEqual(choose(self.target / 'yok'), 'Arşiv')
        self.archives.mkdir()
        self.assertEqual(choose(self.target), 'Arşiv')  # an existing Arşiv/ stays in use

    def test_the_turkish_name_wins_in_any_case_and_unicode_form(self):
        # A Mac writes ş as two characters (NFD); Linux took that folder, `arşiv` and `ARŞİV` for other names.
        (self.target / 'Archive').mkdir()
        for name in (unicodedata.normalize('NFD', 'Arşiv'), 'arşiv', 'ARŞİV'):
            with self.subTest(ascii(name)):
                (self.target / name).mkdir()
                chosen = self.target / compact_module.archive_directory(self.target)
                self.assertTrue(chosen.exists() and chosen.samefile(self.target / name), ascii(chosen.name))
                # What a disk that keeps the forms apart does: `Arşiv` itself is not there.
                with mock.patch.object(compact_module.os.path, 'lexists', return_value=False):
                    self.assertEqual(ascii(compact_module.archive_directory(self.target)), ascii(name))
                (self.target / name).rmdir()

    def test_a_linked_archive_folder_is_not_followed(self):
        outside = self.vault.parent / 'outside'
        outside.mkdir()
        try:
            (self.target / 'Arsiv').symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest('symlinks unavailable: ' + str(exc))
        self.assertEqual(compact_module.archive_directory(self.target), 'Arşiv')

    def test_changed_text_of_equal_length_gets_a_new_snapshot(self):
        self.compact()
        original = self.october.read_bytes()
        changed = BODY.replace('Unresolved', 'New detail', 1)
        self.assertEqual(len(changed), len(BODY))
        self.live.write_bytes(changed.encode('utf-8'))
        self.assertEqual(self.compact(NOVEMBER)['backup'], 'written')
        self.assertIn(changed, compact_module._archive_history(self.target, 'Threads.md', self.vault)[1].values())
        self.assertEqual(self.october.read_bytes(), original)
        stored = self.november.read_bytes()
        self.assertEqual(self.compact(NOVEMBER)['backup'], 'exists')
        self.assertEqual(self.november.read_bytes(), stored)

    def test_current_month_archive_is_unchanged_when_an_older_backup_is_reused(self):
        self.compact()
        existing = b'# Unrelated synthetic moved history\n'
        self.november.write_bytes(existing)
        report = self.compact(NOVEMBER)
        self.assertEqual(report['backup'], 'exists')
        self.assertEqual(report['archive'], '850-Companion/Arşiv/Threads-2026-10.md')
        self.assertEqual(self.november.read_bytes(), existing)

    def test_edit_during_prior_archive_scan_is_a_conflict_not_a_reused_backup(self):
        self.compact()
        stored = self.october.read_bytes()
        original = compact_module._previous_backup

        def scan_then_edit(*args):
            found = original(*args)
            with self.live.open('ab') as handle:
                handle.write(b'CONCURRENT_EDIT\n')
            return found

        with mock.patch.object(compact_module, '_previous_backup', scan_then_edit):
            result = compact_module.compact(self.vault, self.state, now=NOVEMBER)
        report = result['files']['Threads.md']
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual(report['status'], 'conflict')
        self.assertNotIn('backup', report)
        edited = self.live.read_bytes()
        self.assertTrue(edited.endswith(b'CONCURRENT_EDIT\n'))
        self.assertEqual(self.october.read_bytes(), stored)
        self.assertFalse(self.november.exists())
        retry = self.compact(NOVEMBER)
        self.assertEqual(retry['backup'], 'written')
        self.assertIn(edited.decode('utf-8'),
                      compact_module._archive_history(self.target, 'Threads.md', self.vault)[1].values())

    def test_missing_corrupt_or_changed_prior_archive_never_suppresses_a_backup(self):
        self.compact()
        saved = self.october.read_bytes()
        for broken in (None, b'\xff', saved.replace(b'Unresolved', b'New detail', 1)):
            with self.subTest(broken=None if broken is None else len(broken)):
                self.november.unlink(missing_ok=True)
                if broken is None:
                    self.october.unlink()
                else:
                    self.october.write_bytes(broken)
                report = self.compact(NOVEMBER)
                self.assertEqual(report['backup'], 'written')
                self.assertIn(BODY.encode('utf-8'), self.november.read_bytes())

    def test_symlinked_prior_archive_is_not_reused(self):
        self.compact()
        external = Path(self.tmp.name) / 'external.md'
        saved = self.october.read_bytes()
        external.write_bytes(saved)
        self.october.unlink()
        try:
            self.october.symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertEqual(self.compact(NOVEMBER)['backup'], 'written')
        self.assertEqual(external.read_bytes(), saved)
        self.assertIn(BODY.encode('utf-8'), self.november.read_bytes())

    def test_lookback_and_byte_budget_fall_back_to_a_complete_new_backup(self):
        self.compact()
        previous = self.october.read_bytes()
        with mock.patch.object(compact_module, 'BACKUP_LOOKBACK_BYTES', len(previous) - 1):
            self.assertEqual(self.compact(NOVEMBER)['backup'], 'written')
        self.november.unlink()
        outside_window = datetime(2027, 11, 20, tzinfo=timezone.utc)
        self.assertEqual(self.compact(outside_window)['backup'], 'written')
        self.assertIn(BODY.encode('utf-8'), (self.archives / 'Threads-2027-11.md').read_bytes())

    def test_dry_run_across_months_does_not_change_live_or_archive_files(self):
        self.compact()
        before = {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob('*') if p.is_file()}
        self.assertEqual(self.compact(NOVEMBER, dry_run=True)['backup'], 'planned')
        after = {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob('*') if p.is_file()}
        self.assertEqual(after, before)

    def test_records_verify_move_full_and_delta_after_crlf_checkout(self):
        source = '850-Companion/Threads.md'
        move_payload = '## 2026-12-01 09:00 · synthetic\n- Line one\n- Line two\n'
        full_payload = '# Threads\n' + ('Synthetic detail line.\n' * 120)
        edited_payload = full_payload + 'Added trailing detail.\n'
        move_rec = compact_module._record('move', source, 'move-1', move_payload, '\n')
        full_rec = compact_module._record('full', source, compact_module._hash(full_payload), full_payload, '\n')
        kind, delta_rec = compact_module._backup_record(edited_payload, source, full_rec, '\n')
        self.assertEqual(kind, 'delta')
        lf_archive = move_rec + '\n' + full_rec + '\n' + delta_rec
        crlf_archive = lf_archive.replace('\n', '\r\n')

        moves, versions, latest_full, _ = compact_module._records(crlf_archive, source)
        self.assertEqual(moves.get('move-1'), move_payload)
        self.assertEqual(versions.get(compact_module._hash(full_payload)), full_payload)
        self.assertEqual(versions.get(compact_module._hash(edited_payload)), edited_payload)
        self.assertEqual(latest_full, compact_module._hash(full_payload))

    def test_records_verify_crlf_record_after_lf_normalization(self):
        source = '850-Companion/Last-Session.md'
        crlf_payload = '## 2026-12-01 10:00 · win\r\n- Windows note\r\n'
        crlf_rec = compact_module._record('move', source, 'win-1', crlf_payload, '\r\n')
        lf_archive = crlf_rec.replace('\r\n', '\n')
        moves, _, _, _ = compact_module._records(lf_archive, source)
        self.assertEqual(moves.get('win-1'), crlf_payload)

    def test_records_reject_tampered_payload_or_missing_end_marker_under_crlf(self):
        source = '850-Companion/Last-Session.md'
        payload = '## 2026-12-01 11:00 · guard\n- Original text\n'
        rec = compact_module._record('move', source, 'guard-1', payload, '\n').replace('\n', '\r\n')
        tampered = rec.replace('Original text', 'Modified text')
        self.assertEqual(compact_module._records(tampered, source)[0], {})
        missing_end = rec.replace(compact_module.RECORD_END, '')
        self.assertEqual(compact_module._records(missing_end, source)[0], {})


if __name__ == '__main__':
    unittest.main()
