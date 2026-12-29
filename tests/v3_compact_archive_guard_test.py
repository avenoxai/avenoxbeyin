"""Compaction must respect privacy, concurrent edits and the work budget for archive recovery."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest import mock
from urllib.parse import unquote

from v3_package_helpers import snapshot

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402

COMPANION = '🔮 850-Companion'
NOW = datetime(2026, 9, 25, 4, 30, tzinfo=timezone.utc)
NEXT_MONTH = datetime(2026, 10, 2, 4, 30, tzinfo=timezone.utc)
FILLER = 'Yapılan işin ayrıntısı, gerekçesi ve kaynak bağlantısı burada anlatılıyor. '
THREADS = '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n## Closed Threads\n### Eski konu\nbitti\n'
PRIVATE = '---\n{"visibility": "private"}\n---\n'
WORK_FLOOR = 16 * 1024 * 1024


def card(day, hour, key, *lines):
    return (f'## 2026-09-{day:02d} {hour:02d}:00 · iş {key} · {key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


def cards(front=''):
    return (front + '# Son oturum\n\n'
            + card(24, 18, 'a0000001', 'NEWEST_CARD stays live.')
            + card(23, 10, 'b0000002', 'PRIVATE_MOVED_B', '**Karar:** DECISION_B yalnız yerelde kalsın.',
                   '**Açık:** OPEN_B render the second shot again.')
            + card(22, 9, 'c0000003', 'PRIVATE_MOVED_C')
            + card(21, 8, 'd0000004', 'PRIVATE_MOVED_D'))


class ArchiveFixture(unittest.TestCase):
    folder = "850-Companion"

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.target = self.vault / self.folder
        self.target.mkdir(parents=True)
        self.state.mkdir()


class Base(ArchiveFixture):
    folder = COMPANION

    def setUp(self):
        super().setUp()
        self.directory = self.target
        companion_module.save_limits(self.state, {'Last-Session.md': 1000})
        self.last = self.directory / 'Last-Session.md'
        self.threads = self.directory / 'Threads.md'
        self.ledger = self.directory / 'Kararlar.md'
        self.archive = self.directory / 'Arşiv' / 'Last-Session-2026-09.md'

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def compact(self, now=NOW):
        return compact_module.compact(self.vault, self.state, now=now)

    def refuse_write(self, target, error):
        real = compact_module._write

        def held(path, text):
            if path == target:
                raise error
            return real(path, text)
        return mock.patch.object(compact_module, '_write', held)


class ArchivePrivacyTest(Base):
    def test_no_moves_without_explicit_private_visibility(self):
        for head in ('', '{"kind":"note"}', '{"visibility":"public"}', '{"visibility":"internal"}'):
            with self.subTest(head=head):
                planted = (f'---\n{head}\n---\n' if head else '') + '# Arşiv\n\nönceki metin\n'
                text = cards(PRIVATE if 'kind' in head else '')
                self.write(self.last, text)
                self.write(self.archive, planted)
                result = self.compact()
                self.assertEqual(result['status'], 'needs_attention')
                self.assertIn('private', result['files'][self.last.name]['reason'])
                self.assertEqual(self.archive.read_bytes(), planted.encode())
                self.assertEqual(self.last.read_bytes(), text.encode())
                self.assertFalse(self.ledger.exists() or self.threads.exists())

    def test_explicitly_private_archive_keeps_its_contents_and_receives_moves(self):
        quoted = '<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> diğer\n'
        for head in (PRIVATE + '# eski\n', '---\n{"private": true}\n---\n# eski\n', PRIVATE + '# eski\n' + quoted):
            with self.subTest(head=head):
                self.write(self.last, cards(PRIVATE))
                self.write(self.archive, head)
                self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')
                archive = self.archive.read_bytes()
                self.assertTrue(archive.startswith(head.encode()))
                self.assertIn(b'PRIVATE_MOVED_D', archive)

    def test_a_retry_does_not_reuse_an_archive_that_is_no_longer_private(self):
        text = cards(PRIVATE)
        self.write(self.last, text)
        with self.refuse_write(self.last, OSError('live write crash')), self.assertRaises(OSError):
            self.compact()
        self.assertEqual(self.last.read_text(encoding='utf-8'), text)
        committed = self.archive.read_text(encoding='utf-8')
        self.assertIn('PRIVATE_MOVED_D', committed)
        widened = committed.replace('"visibility": "private"', '"visibility": "internal"', 1)
        self.assertNotEqual(widened, committed)
        self.write(self.archive, widened)
        report = self.compact(now=NEXT_MONTH)['files'][self.last.name]
        self.assertEqual(report['status'], 'needs_attention')
        self.assertEqual(self.last.read_text(encoding='utf-8'), text, 'the private cards stay live')
        self.assertFalse((self.directory / 'Arşiv' / 'Last-Session-2026-10.md').exists())


class HeldFileTest(Base):
    """A file another program holds (Windows editor, scanner, sync client) is one line of the report."""

    THREADS_LONG = THREADS + ''.join(f'### Kapalı {n}\n' + FILLER * 4 + '\n\n' for n in range(20))

    def setUp(self):
        super().setUp()
        companion_module.save_limits(self.state, {'Last-Session.md': 1000, 'Threads.md': 1000})
        self.write(self.last, cards(PRIVATE))
        self.write(self.threads, PRIVATE + self.THREADS_LONG)

    def test_a_refused_live_write_keeps_the_report_of_the_other_file(self):
        before = self.last.read_bytes()
        with self.refuse_write(self.last, PermissionError(13, 'Access is denied', '.beyin-note-x.tmp')):
            result = self.compact()
        report = result['files'][self.last.name]
        self.assertEqual((result['status'], report['status']), ('needs_attention', 'needs_attention'))
        self.assertIn('Access is denied', report['reason'])
        self.assertNotIn('.tmp', report['reason'])
        self.assertEqual(self.last.read_bytes(), before, 'the cards stay live')
        self.assertEqual(result['files']['Threads.md']['status'], 'compacted')
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')
        archived = self.archive.read_text(encoding='utf-8')
        self.assertEqual(archived.count('<!-- beyin-compact-v1: {"kind": "move"'), 1, 'the retry reuses the copy')

    def test_held_live_or_archive_does_not_prevent_threads_compaction(self):
        real = Path.read_bytes
        # Refused at planning or at each later recheck of the live file.
        for target, nth in ((self.archive, 1), (self.last, 1), (self.last, 2), (self.last, 3), (self.last, 4)):
            with self.subTest(target=target.name, nth=nth):
                self.archive.unlink(missing_ok=True)
                if target == self.archive:
                    self.write(target, PRIVATE)
                self.write(self.threads, PRIVATE + self.THREADS_LONG)
                before, reads = self.last.read_bytes(), []

                def read(path):
                    if path == target:
                        reads.append(path)
                        if len(reads) == nth:
                            raise PermissionError(13, 'Permission denied', str(path))
                    return real(path)

                with mock.patch.object(Path, 'read_bytes', read):
                    files = self.compact()['files']
                report = files[self.last.name]
                self.assertEqual(self.last.read_bytes(), before)
                self.assertEqual(files[self.threads.name]['status'], 'compacted')
                self.assertEqual(report['status'], 'needs_attention' if nth == 1 else 'conflict')
                if nth > 1:
                    self.assertFalse(self.archive.exists())
                else:
                    self.assertIn('Permission denied', report['reason'])

    def test_an_archive_that_appears_and_is_held_is_never_replaced(self):
        # A sync client brings the other computer's archive while this one is planning, and still holds it.
        self.write(self.last, cards(PRIVATE))
        self.write(self.threads, PRIVATE + THREADS)
        before, other = self.last.read_bytes(), PRIVATE + 'BASKA_BILGISAYAR\n'
        history, real, held = compact_module._archive_history, Path.read_bytes, []

        def arrives(*args, **kwargs):
            result = history(*args, **kwargs)
            self.write(self.archive, other)
            return result

        def read_bytes(path):
            if path == self.archive and path.exists() and not held:
                held.append(path)
                raise PermissionError(13, 'Permission denied', str(path))
            return real(path)

        with mock.patch.object(compact_module, '_archive_history', arrives), \
                mock.patch.object(Path, 'read_bytes', read_bytes):
            result = self.compact()
        self.assertEqual(len(held), 1)
        self.assertEqual(result['files'][self.last.name]['status'], 'conflict')
        self.assertEqual(self.archive.read_bytes(), other.encode('utf-8'))
        self.assertEqual(self.last.read_bytes(), before)

    def test_a_refused_backup_is_not_reported_as_written(self):
        self.write(self.last, PRIVATE + '# Son oturum\n\nTek uzun metin.\n' + FILLER * 40 + '\n')
        with self.refuse_write(self.archive, PermissionError(13, 'Access is denied')):
            report = self.compact()['files'][self.last.name]
        self.assertEqual(report['status'], 'needs_attention')
        self.assertFalse({'backup', 'backup_format', 'backup_archive'} & set(report), report)


class ArchiveScanTest(Base):
    PREFIX = '<!-- beyin-compact-v1: {'
    BAD_HEADER = PREFIX + '"chars": 999999999, "sha256": "%s"} -->\n' % ('0' * 64)
    SOURCE = COMPANION + '/Last-Session.md'

    def test_crafted_archive_line_does_not_stall_compaction(self):
        self.write(self.last, cards())
        self.archive_of(self.PREFIX * (1024 * 1024 // len(self.PREFIX)) + '\n')
        started = time.process_time()
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')
        self.assertLess(time.process_time() - started, 8.0)

    def archive_of(self, body):
        text = '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\n' + body
        self.write(self.archive, text)
        return len(text)

    def compact_counting_hashes(self):
        real, hashed = compact_module._hash, []
        with mock.patch.object(compact_module, '_hash', lambda text: hashed.append(len(text)) or real(text)):
            report = self.compact()['files'][self.last.name]
        return report, sum(hashed), max(hashed)

    def test_headers_that_never_verify_do_not_stall_compaction(self):
        self.write(self.last, cards())
        length = self.archive_of(self.BAD_HEADER * (512 * 1024 // len(self.BAD_HEADER)))
        real, scanned = compact_module._newline_equivalent_record, []

        def counting(content, start, size, digest):
            end = min(len(content), start + 2 * size + 2 + len(compact_module.RECORD_END))
            scanned.append(max(0, end - start))
            return real(content, start, size, digest)

        with mock.patch.object(compact_module, '_newline_equivalent_record', counting):
            report = self.compact()['files'][self.last.name]
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(sum(scanned), WORK_FLOOR + 16 * length)

    def test_a_header_with_an_impossible_size_does_not_stop_compaction(self):
        self.write(self.last, cards())
        self.archive_of(self.BAD_HEADER.replace('999999999', '9' * 20))
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')

    def test_headers_aimed_at_one_closing_do_not_hash_the_archive_once_each(self):
        # Every header ends at the same closing line and has the wrong digest.
        self.write(self.last, cards())
        line = '<!-- beyin-compact-v1: {"chars": %-10d, "sha256": "' + '0' * 64 + '"} -->\n'
        width, count = len(line % 0), 256 * 1024 // len(line % 0)
        closing = count * width
        body = ''.join(line % (closing - (index + 1) * width) for index in range(count))
        length = self.archive_of(body + '\n' + compact_module.RECORD_END + '\n')
        report, total, _ = self.compact_counting_hashes()
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(total, WORK_FLOOR + 16 * length,
                        'failed record checks must not hash the archive once per header')

    def oversized_card(self):
        text = '# Son oturum\n\n' + card(24, 18, 'a0000001', 'ONLY_CARD') + FILLER * 20
        self.write(self.last, text)
        return text

    def delta(self, base, identity, parts):
        payload = '{"base": "%s", "parts": [%s]}' % (compact_module._hash(base), ', '.join(parts))
        return compact_module._record('delta', self.SOURCE, identity, payload, '\n')

    def full(self, base):
        return compact_module._record('full', self.SOURCE, compact_module._hash(base), base, '\n')

    def test_delta_records_cannot_multiply_their_base(self):
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        whole = '[0, %d]' % len(base)
        length = self.archive_of(self.full(base) + self.delta(base, wanted, [whole] * 300)
                                 + ''.join(self.delta(base, wanted, [whole, '"%d"' % salt]) for salt in range(200)))
        report, total, largest = self.compact_counting_hashes()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(largest, WORK_FLOOR, 'one delta rebuilt many copies of its base')
        self.assertLess(total, WORK_FLOOR + 16 * length, 'deltas rebuilt without a bound')
        # The offline recovery tool rebuilds every delta, but none longer than its base and payload.
        real, hashed = compact_module._hash, []
        with mock.patch.object(compact_module, '_hash', lambda text: hashed.append(len(text)) or real(text)):
            compact_module._records(self.full(base) + self.delta(base, wanted, [whole] * 300), self.SOURCE, restore=None)
        self.assertLess(max(hashed), 4 * len(base), 'the recovery path rebuilt many copies of a base')

    def compact_counting_copies(self):
        real, copied, wrapped = compact_module._apply_delta, [], {}

        class Counting(str):
            def __getitem__(self, key):
                piece = str.__getitem__(self, key)
                if isinstance(key, slice):
                    copied.append(len(piece))
                return piece

        def counting(base, parts, limit=None):
            if id(base) not in wrapped:
                wrapped[id(base)] = (base, Counting(base))
            return real(wrapped[id(base)][1], parts, limit)

        with mock.patch.object(compact_module, '_apply_delta', counting):
            report = self.compact()['files'][self.last.name]
        return report, sum(copied)

    def test_deltas_refused_while_built_cost_nothing_or_are_charged(self):
        # Rejected at the second slice. The first slice must count toward the copy budget.
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        almost = '[0, %d]' % (len(base) - 1)
        length = self.archive_of(self.full(base) + ''.join(
            self.delta(base, wanted, [almost, almost, '"%d"' % salt]) for salt in range(2000)))
        report, copied = self.compact_counting_copies()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(copied, WORK_FLOOR + 16 * length, 'refused deltas copied their base once each')

    def test_a_real_delta_backup_is_still_found(self):
        text = self.oversized_card()
        base = text.replace('ONLY_CARD', 'OLDER_CARD')
        start = text.index('ONLY_CARD')
        exact = ['[0, %d]' % start, json.dumps('ONLY_CARD'), '[%d, %d]' % (start + len('OLDER_CARD'), len(base))]
        others = ''.join(self.delta(base, compact_module._hash(base + str(i)), ['[0, %d]' % len(base), '"%d"' % i])
                         for i in range(300))
        self.archive_of(self.full(base) + others + self.delta(base, compact_module._hash(text), exact))
        report, total, _ = self.compact_counting_hashes()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'exists'))
        self.assertLess(total, 40 * len(text), 'deltas of other versions were rebuilt too')

    def test_budget_never_drops_records_of_a_real_archive(self):
        source = self.SOURCE
        damaged = ''.join(compact_module._record('move', source, 'old%d' % i, 'kayıt ' * 400 + str(i), '\n')
                          .replace('kayıt', 'KAYIT', 1) for i in range(200))
        converted = compact_module._record('move', source, 'crlf', 'satır\nsatır\n', '\n').replace('\n', '\r\n')
        intact = compact_module._record('move', source, 'kept', 'sonuç', '\n')
        moves, _, _, _ = compact_module._records(damaged + converted + intact, source)
        self.assertEqual(sorted(moves), ['crlf', 'kept'])
        moves, _, _, _ = compact_module._records(intact + self.BAD_HEADER * 20000, source)
        self.assertEqual(moves, {'kept': 'sonuç'})
        # The offline recovery tool still rebuilds every delta of a month, however many.
        base = 'satır\n' * 2000
        versions = [base + 'ek %d\n' % i for i in range(40)]
        deltas = ''.join(self.delta(base, compact_module._hash(text), [f'[0, {len(base)}]', json.dumps(text[len(base):])])
                         for text in versions)
        full = self.full(base)
        _, restored, _, _ = compact_module._records(full + deltas, source, restore=None)
        self.assertCountEqual(restored.values(), [base, *versions])
        # A delta whose identity is not a string is skipped, never a crash.
        odd = compact_module._record('delta', source, 'x', '{}', '\n').replace('"id": "x"', '"id": ["x"]')
        for restore in (None, (), ('x',)):
            self.assertEqual(compact_module._records(full + odd, source, restore)[1].keys(), {compact_module._hash(base)})

    def test_a_cross_month_retry_reuses_its_delta_backup(self):
        october = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
        november = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        active = '# Threads\n\n## Active Threads\n### Örnek konu\n' + 'Çözülmemiş örnek ayrıntı burada duruyor.\n' * 320
        closed = '\n## Closed Threads\n### Eski konu\n' + 'kapanmış ayrıntı satırı.\n' * 40
        self.write(self.threads, active)
        first = self.compact(october)['files']['Threads.md']
        self.assertEqual((first['status'], first.get('backup'), first.get('backup_format')),
                         ('needs_rewrite', 'written', 'full'))
        self.write(self.threads, active + closed)
        with self.refuse_write(self.threads, OSError('live write crash')), self.assertRaises(OSError):
            self.compact(october)
        archives = self.directory / 'Arşiv'
        self.assertIn('"kind": "delta"', (archives / 'Threads-2026-10.md').read_text(encoding='utf-8'))
        retry = self.compact(november)['files']['Threads.md']
        self.assertEqual((retry['backup'], retry['backup_archive']),
                         ('exists', f'{COMPANION}/Arşiv/Threads-2026-10.md'))
        self.assertFalse((archives / 'Threads-2026-11.md').exists(), 'no redundant copy in a new month')


class LateSaveTest(Base):
    def race(self, operation, edited):
        self.write(self.last, cards())
        real = getattr(compact_module, operation)

        def save_after(*args, **kwargs):
            result = real(*args, **kwargs)
            self.write(self.last, edited)
            return result

        with mock.patch.object(compact_module, operation, save_after):
            self.assertEqual(self.compact()['status'], 'conflict')
        self.assertEqual(self.last.read_bytes(), edited.encode())

    def test_save_during_decision_ledger_write_survives_rollback_and_retry(self):
        self.race('_record_decisions', cards() + 'SAVED_DURING_COMPACTION\n')
        self.assertFalse(self.archive.exists() or self.ledger.exists())
        self.assertEqual(self.compact()['status'], 'compacted')
        self.assertIn(b'SAVED_DURING_COMPACTION', self.archive.read_bytes())
        self.assertEqual(self.ledger.read_bytes().count(b'DECISION_B'), 1)

    def test_rollback_keeps_an_existing_ledger_and_archive(self):
        ledger = ('---\n{"kind": "note", "visibility": "internal", "remote_allowed": false, "title": "Kararlar"}\n'
                  '---\n# Kararlar\n\neski karar\n')
        archive = '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\neski\n'
        self.write(self.ledger, ledger)
        self.write(self.archive, archive)
        self.race('_record_decisions', cards().replace('NEWEST_CARD', 'NEWEST_CARD_EDITED'))
        self.assertEqual(self.ledger.read_bytes(), ledger.encode())
        self.assertEqual(self.archive.read_bytes(), archive.encode())

    def test_a_save_in_the_ledger_or_threads_while_its_append_is_built_is_kept(self):
        for name, builder in (('ledger', '_new_decisions'), ('threads', '_new_open_items')):
            with self.subTest(name):
                path, real = getattr(self, name), getattr(compact_module, builder)
                self.archive.unlink(missing_ok=True)
                self.write(self.last, cards())
                self.write(self.threads, THREADS)
                self.write(self.ledger, '---\n{"kind": "note", "visibility": "private"}\n---\n# Kararlar\n')
                saved = path.read_text(encoding='utf-8') + 'SAVED_MEANWHILE\n'
                before, built = self.last.read_bytes(), []

                def build_then_save(*args):
                    built.append(real(*args))
                    if len(built) == 2:  # the first call only plans
                        self.write(path, saved)
                    return built[-1]

                with mock.patch.object(compact_module, builder, build_then_save):
                    report = self.compact()['files']['Last-Session.md']
                self.assertEqual(path.read_text(encoding='utf-8'), saved)
                self.assertEqual((report['status'], self.last.read_bytes()), ('needs_attention', before), report)
                self.assertEqual(self.compact()['status'], 'compacted')
                self.assertIn('SAVED_MEANWHILE', path.read_text(encoding='utf-8'))

    def test_save_during_open_item_carry_is_not_overwritten(self):
        self.write(self.threads, THREADS)
        self.race('_carry_open_items', cards() + 'SAVED_DURING_CARRY\n')


class ConflictedSourceTest(Base):
    HUNK = ('<<<<<<< HEAD\n### 2026-09-24 A kapattı\nfatura onaylandı\n=======\n'
            '### 2026-09-24 B kapattı\nfatura reddedildi\n>>>>>>> b\n')

    def test_a_conflicted_file_is_not_moved_into_the_archive(self):
        text = THREADS + ('### 2026-09-01 eski\n' + FILLER * 20 + '\n') * 8 + self.HUNK
        self.write(self.threads, text)
        report = self.compact()
        self.assertEqual(report['status'], 'needs_attention', report)
        self.assertIn('conflict markers', report['files']['Threads.md']['reason'])
        self.assertEqual(self.threads.read_bytes(), text.encode('utf-8'))
        self.assertFalse((self.directory / 'Arşiv' / 'Threads-2026-09.md').exists())

    def test_nothing_moves_into_an_archive_that_is_in_conflict(self):
        self.write(self.last, cards())
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')
        archive = self.archive.read_text(encoding='utf-8')
        start = archive.index('## ', archive.index('---', 4))
        conflicted = (archive[:start] + '<<<<<<< HEAD\n' + archive[start:] + '=======\n' +
                      archive[start:].replace('b0000002', 'e0000005') + '>>>>>>> b\n')
        self.write(self.archive, conflicted)
        live = cards().replace('PRIVATE_MOVED', 'LATER')
        self.write(self.last, live)
        report = self.compact()['files'][self.last.name]
        self.assertEqual(report['status'], 'needs_attention', report)
        self.assertIn('conflict markers in the archive', report['reason'])
        self.assertEqual(self.last.read_bytes(), live.encode('utf-8'))
        self.assertEqual(self.archive.read_bytes(), conflicted.encode('utf-8'))
        self.write(self.archive, archive)  # resolved
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')

    def test_a_retry_does_not_count_on_a_copy_in_a_conflicted_archive(self):
        # The archive was written, the live file was not; before the retry a pull left that archive in conflict.
        self.write(self.last, cards())
        self.assertEqual(self.compact()['files'][self.last.name]['status'], 'compacted')
        archive = self.archive.read_text(encoding='utf-8')
        start = archive.index('## ', archive.index('---', 4))
        for quoted in ('', '<<<<<<< alıntı\n'):  # also when the last record quotes a marker of its own
            with self.subTest(quoted=quoted):
                body = archive[start:].rstrip('\n') + '\n' + quoted
                self.write(self.archive, archive[:start] + '<<<<<<< HEAD\nöbür bilgisayar\n=======\n' + body + '>>>>>>> b\n')
                self.write(self.last, cards())
                later = self.archive.with_name('Last-Session-2026-10.md')
                self.write(later, PRIVATE + '# Arşiv\n')
                self.assertEqual(self.compact(now=NEXT_MONTH)['files'][self.last.name]['status'], 'compacted')
                self.assertNotIn('PRIVATE_MOVED_D', self.last.read_text(encoding='utf-8'))
                self.assertIn('PRIVATE_MOVED_D', later.read_text(encoding='utf-8'))

    def test_a_lone_separator_line_does_not_stop_the_move(self):
        self.write(self.threads, THREADS + ('### 2026-09-01 eski\n' + FILLER * 20 + '\n') * 8 + 'Başlık\n=======\n')
        self.assertEqual(self.compact()['files']['Threads.md']['status'], 'compacted')


class CarryPathPolicyTest(Base):
    def test_carry_only_to_an_equally_private_destination(self):
        local = '---\n{"remote_allowed": false}\n---\n'
        cases = [
            ('', {'local_only_files': [f'{COMPANION}/Last-Session.md']}, False),
            ('', {'local_only_files': [f'{COMPANION}/LAST-SESSİON.MD']}, False),
            ('', {'local_only_files': 'invalid'}, False),
            ('', {'local_only_folders': [COMPANION]}, True),
            (local, {'local_only_files': [f'{COMPANION}/Threads.md']}, True),
            ('', {'local_only_folders': ['Özel']}, True),
        ]
        for front, policy, carry in cases:
            with self.subTest(policy=policy):
                self.archive.unlink(missing_ok=True)
                self.write(self.last, cards(front))
                self.write(self.threads, THREADS)
                self.write(self.vault / '.beyin-remote.json', json.dumps(policy))
                report = self.compact()['files'][self.last.name]
                self.assertEqual(report['status'], 'compacted')
                self.assertIn(b'OPEN_B', self.archive.read_bytes())
                self.assertEqual(report.get('open_items_carried', 0), int(carry))
                if carry:
                    self.assertIn(b'OPEN_B', self.threads.read_bytes())
                else:
                    self.assertEqual(self.threads.read_bytes(), THREADS.encode())


class CompactKararlarEolTest(unittest.TestCase):
    def test_decision_append_uses_the_ledgers_own_line_endings(self):
        vault = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        target = vault / 'companion'
        target.mkdir()
        ledger = target / 'Kararlar.md'
        for eol, source in (('\r\n', '\n'), ('\n', '\r\n')):
            with self.subTest(eol=eol):
                head = '---\n{"kind":"note","visibility":"internal","remote_allowed":false}\n---\n# Kararlar\n'
                before = head.replace('\n', eol).encode()
                ledger.write_bytes(before)
                added = compact_module._record_decisions(
                    target, vault, [('## 2026-12-25', '- **Karar:** deneme')],
                    'companion/Arşiv/Last-Session-2026-12.md', source,
                    source_relative='companion/Last-Session.md')
                raw = ledger.read_bytes()
                self.assertEqual(added, 1)
                self.assertTrue(raw.startswith(before))
                self.assertIn(b'deneme', raw)
                self.assertGreater(raw.count(eol.encode()), 4)
                self.assertNotRegex(raw.replace(eol.encode(), b''), rb'[\r\n]')


ITEM_FILLER = 'Yapılan işin ayrıntısı burada anlatılıyor. ' * 12


class ItemCodeTest(Base):
    def setUp(self):
        super().setUp()
        companion_module.save_limits(self.state, {'Last-Session.md': 1000, 'Threads.md': 1000})

    def compact_text(self, name, text):
        path = self.directory / name
        self.write(path, text)
        return self.compact()['files'][name], path.read_bytes().decode()

    def thread_text(self, code):
        return ('# Threads\n\n## Active Threads\n\n### Site\n- 2026-09-20: taşındı\n- 2026-08-01: kurulum ' + ITEM_FILLER + '\n'
                + code + '\n### Tez\n- 2026-09-18: bölüm teslimi\n- **Sonraki adım:** danışmana yaz\n\n### Fatura\n'
                '- 2026-09-19: ödeme yarın\n- 2026-08-02: ' + ITEM_FILLER + '\n')

    def test_topics_below_a_closed_block_keep_their_newest_update(self):
        for code in ('- ```sh\n  npm i\n  ```\n', '1. ~~~\n   npm i\n   ~~~\n', '- a\n  - ```sh\n    npm i\n    ```\n',
                     '-\t```sh\n\tnpm i\n\t```\n', '- ```sh\n  npm i\n'):
            for newline in ('\n', '\r\n'):
                with self.subTest(code=code, newline=newline):
                    result, live = self.compact_text('Threads.md', self.thread_text(code).replace('\n', newline))
                    self.assertEqual(result['status'], 'compacted')
                    for current in ('### Tez', 'bölüm teslimi', 'danışmana yaz', '### Fatura', 'ödeme yarın', 'taşındı'):
                        self.assertIn(current, live)
                    self.assertNotIn('kurulum', live)

    def test_an_entry_whose_block_never_closes_stays_with_the_topics_it_hides(self):
        _, live = self.compact_text('Threads.md', self.thread_text('```sh\nnpm i\n'))
        for current in ('### Tez', 'danışmana yaz', 'ödeme yarın'):
            self.assertIn(current, live)

    def test_a_block_after_one_that_never_closes_keeps_its_own_end(self):
        text = '# Threads\n\n### Kurulum\n- ```sh\n  npm i\n\nÇıktı:\n```\nhata\n```\n\n### Tez\n- yaz\n'
        for shown in ('hata', '- hata', '# hata'):
            for first in ('  npm i\n', 'npm i\n```\n'):
                with self.subTest(shown=shown, first=first):
                    case = text.replace('  npm i\n', first).replace('hata', shown)
                    self.assertEqual([case[at:].splitlines()[0] for at in companion_module.headings(case, 3)],
                                     ['### Kurulum', '### Tez'])

    def test_open_work_of_a_card_below_a_block_is_carried(self):
        cards_text = [f'## 2026-09-{day} 10:00 · iş · a000000{day % 10}\n{body}\n{ITEM_FILLER}\n\n' for day, body in (
            (24, 'son'), (23, '- ```sh\n  npm i\n  ```'), (22, '**Açık:** kira faturası ödenecek'))]
        _, live = self.compact_text('Last-Session.md', '# Son oturum\n\n' + ''.join(cards_text))
        self.assertNotIn('kira', live)
        self.assertIn('kira faturası ödenecek', (self.directory / 'Threads.md').read_text(encoding='utf-8'))

    def test_a_heading_about_work_that_must_be_closed_is_open_work(self):
        for heading in ('Kapanması gereken işler', 'Kapanmayanlar', 'Kapanmamış konular', 'Kapanacak işler',
                        'Kapanması bekleyen işler', 'Kapanmadı'):
            with self.subTest(heading):
                section = f'## {heading}\n\n### Vergi\n- 31 Aralık beyanı\n\n'
                text = self.thread_text('').replace('### Tez', section + '### Tez')
                self.assertIn('31 Aralık beyanı', companion_module.excerpt('Threads.md', text))
                _, live = self.compact_text('Threads.md', text)
                self.assertIn('31 Aralık beyanı', live)


CARRY_HEADING = "### Last-Session'dan taşınan açık işler"
SEPARATORS = ('\u2028', '\u2029', '\x0c', '\x0b', '\x85', '\x1c', '\x1d', '\x1e', '\r')
USER_TOPIC = '### USERTOPIC ödeme takibi\n**Durum:** fatura bekleniyor.\n\n'


def carry_card(day, key, *lines, label=None):
    return (f'## 2026-09-{day:02d} 10:00 · iş {key} · {label or key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


class CarryLineSeparatorTest(Base):
    def carry(self, day, items):
        self.write(self.last, '# Son oturum\n\n' + items)
        report = self.compact(NOW.replace(day=day))['files'][self.last.name]
        return report.get('open_items_carried', 0)

    def carry_again(self):
        new = carry_card(26, 'c0000003', '**Sonuç:** tamam.') + carry_card(25, 'd0000004', '**Açık:** Taslağı editöre gönder.')
        self.assertEqual(self.carry(27, new), 1)
        return self.threads.read_bytes().decode()

    def assert_opening_intact(self, text):
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening, 'an active topic left the section the opening shows')
        self.assertIn('Taslağı editöre gönder.', opening)
        self.assertEqual([line for line in text.split('\n') if line.startswith('## Closed')], ['## Closed Threads'])
        self.assertEqual(text.count(CARRY_HEADING), 1)

    def test_separators_in_items_and_labels_do_not_end_active_topics(self):
        for sep, in_label in [(c, False) for c in SEPARATORS] + [('\u2028', True)]:
            with self.subTest(separator=repr(sep), label=in_label):
                self.write(self.threads, THREADS)
                suffix = sep + '## Closed Threads'
                item = '**Açık:** Sayfadaki adımları uygula' + ('' if in_label else suffix)
                label = 'b0000002' + (suffix if in_label else '')
                items = carry_card(24, 'a0000001', 'tamam.') + carry_card(23, 'b0000002', item, label=label)
                self.assertEqual(self.carry(25, items), 1)
                if sep == '\u2028' and not in_label:
                    self.assertFalse(self.carry(25, items))
                    self.assertEqual(self.threads.read_bytes().decode().count('Sayfadaki adımları uygula'), 1)
                text = self.threads.read_bytes().decode()
                _, closed = companion_module.thread_section(text)
                self.write(self.threads, text[:closed] + USER_TOPIC + text[closed:])
                text = self.carry_again()
                self.assertNotIn(sep, text)
                if not in_label:
                    self.assertIn('Sayfadaki adımları uygula ## Closed Threads', text)
                self.assert_opening_intact(text)

    def test_existing_pseudo_heading_in_threads_is_not_promoted_by_a_later_carry(self):
        sep = '\u2028'
        self.write(self.threads, '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
                   + CARRY_HEADING + '\n'
                   + f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n'
                   + f'- Not: örnek{sep}{CARRY_HEADING}\n\n'
                   + USER_TOPIC + '## Closed Threads\n')
        text = self.carry_again()
        self.assertIn(f'- Açık: Eski madde{sep}## Closed Threads (kart: eski)\n', text, 'the old line stays whole')
        self.assertIn(f'- Not: örnek{sep}{CARRY_HEADING}\n', text)
        self.assert_opening_intact(text.replace(f'{sep}{CARRY_HEADING}', ''))
        opening = companion_module.excerpt('Threads.md', text)
        self.assertIn('USERTOPIC', opening)
        self.assertLess(opening.index('Taslağı editöre gönder.'), opening.index('USERTOPIC'),
                        'the new item joins the carried topic, not a pseudo-heading')


LINK_NOW = datetime(2026, 10, 26, 12, tzinfo=timezone.utc)
LINK_RE = re.compile(r'\]\((<[^>]+>|[^\s)]+)\)')
RECORD_RE = re.compile(r'<!-- beyin-compact-v1: \{[^\n]*"kind": "move"')


def handoff(newline):
    lines = ['# Handoff', '', '## 2026-10-01 09:00', 'OLD_PAYLOAD_UNIQUE',
             'Kaynak: [plan](../Projeler/Sentetik/Plan.md), [boşluklu](<../Projeler/Sentetik/Boş Not.md>), '
             '[yüzde](../Projeler/Sentetik%20Klasor/Not.md), [yerel](./Local.md)', '',
             '![yerel](<./Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', '',
             '[ref]: ../Projeler/Sentetik/Plan.md', '',
             'Dokunulmaz: [web](https://example.com/a.md) [[Wiki Not]] [bölüm](#baslik) `[kod](../kod.md)`', '',
             '```', '[çit](../cit.md)', '```', '',
             'Sentetik eski açıklama. ' * 180, '',
             '## 2026-10-26 09:00', 'NEW_PAYLOAD_UNIQUE']
    return newline.join(lines) + newline


class ArchiveLinkTest(ArchiveFixture):
    """The #1289 report: a real compaction, LF and CRLF."""

    def setUp(self):
        super().setUp()
        for rel in ('Projeler/Sentetik/Plan.md', 'Projeler/Sentetik/Boş Not.md', 'Projeler/Sentetik Klasor/Not.md',
                    '850-Companion/Local.md', '850-Companion/Boş Not.md'):
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.vault / rel).write_text('x', encoding='utf-8', newline='\n')

    def run_case(self, newline):
        live = self.target / 'Last-Session.md'
        live.write_bytes(handoff(newline).encode('utf-8'))
        source_targets = [t for t in LINK_RE.findall(handoff(newline)) if t.lstrip('<').startswith(('../Projeler', './'))]
        self.assertEqual(len(source_targets), 4)
        for target in source_targets:
            self.assertTrue((self.target / unquote(target.strip('<>'))).is_file(), target)
        self.assertEqual(compact_module.compact(self.vault, self.state, now=LINK_NOW)['status'], 'compacted')
        archive = self.target / 'Arşiv' / 'Last-Session-2026-10.md'
        raw = archive.read_bytes().decode('utf-8')
        self.assertIn('OLD_PAYLOAD_UNIQUE', raw)
        moved = [t for t in LINK_RE.findall(raw) if 'Projeler' in t or t.endswith('./Local.md')]
        self.assertEqual(len(moved), len(source_targets), moved)
        for target, original in zip(moved, source_targets):
            resolved = (archive.parent / unquote(target.strip('<>'))).resolve()
            self.assertEqual(resolved, (self.target / unquote(original.strip('<>'))).resolve())
            self.assertTrue(resolved.is_file(), target)
        self.assertIn('![yerel](<.././Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', raw)
        for kept in (newline + '[ref]: ../Projeler/Sentetik/Plan.md' + newline, '](https://example.com/a.md)',
                     '[[Wiki Not]]', '](#baslik)', '`[kod](../kod.md)`', newline + '[çit](../cit.md)' + newline):
            self.assertIn(kept, raw)
        if newline == '\r\n':
            self.assertNotIn('\n', raw.replace('\r\n', ''))
        moves, _ = compact_module._archive_history(self.target, 'Last-Session.md', self.vault)
        self.assertTrue(any('OLD_PAYLOAD_UNIQUE' in payload for payload, _ in moves.values()),
                        'move record did not verify')
        return live, archive

    def test_crlf(self):
        self.run_case('\r\n')

    def test_leading_bom_does_not_hide_a_code_fence_from_the_link_scan(self):
        code = '~~~md\n\n[example](../code.md)\n\n~~~\n\n'
        paragraph = '[plain](../plain.md)\n'
        source = '\ufeff' + code + paragraph
        self.assertEqual(compact_module.relink_for_archive(code + paragraph, source, '850-Companion'),
                         code + '[plain](../../plain.md)\n')

    def test_retry_after_crash_reuses_the_rewritten_record(self):
        live, archive = self.run_case('\n')
        live.write_bytes((handoff('\n') + '> ```\n').encode('utf-8'))
        self.assertEqual(compact_module.compact(self.vault, self.state, now=LINK_NOW)['status'], 'compacted')
        self.assertEqual(len(RECORD_RE.findall(archive.read_text(encoding='utf-8'))), 1)
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', live.read_text(encoding='utf-8'))

    def test_retry_reuses_record_from_before_dot_links_were_rewritten(self):
        live, archive = self.run_case('\n')
        source = compact_module._source(self.target, live.name, self.vault)
        moves, _ = compact_module._archive_history(self.target, live.name, self.vault)
        [(identity, (payload, _))] = moves.items()
        legacy = payload.replace('.././', './')
        raw = archive.read_bytes().decode('utf-8')
        old_archive = raw.replace(compact_module._record('move', source, identity, payload, '\n'),
                                  compact_module._record('move', source, identity, legacy, '\n'), 1)
        self.assertNotEqual(old_archive, raw)
        archive.write_bytes(old_archive.encode('utf-8'))
        live.write_bytes(handoff('\n').encode('utf-8'))
        self.assertEqual(compact_module.compact(self.vault, self.state, now=LINK_NOW)['status'], 'compacted')
        self.assertEqual(archive.read_bytes(), old_archive.encode('utf-8'))
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', live.read_text(encoding='utf-8'))


class RelinkClassTest(unittest.TestCase):
    def test_protected_examples_remain_verbatim_even_if_only_one_line_moves(self):
        samples = (
            '`@`', '`çok\n@\nsatır`', '<!-- @ -->', '<!--\n\n@\n\n-->', 'Not <!--\n@\n-->',
            '<div>\n@\n</div>', '<span title="\n@\n">', '<https://example.org/@>', 'www.example.org/@',
            '| a | @ |\n| - | - |', '[^1]: @', '^[dipnot @]', '[ref]: ../x.md\n"@"', '[foo]@',
            '[[Not|@]]', '$@$', '\\@', '[outer @](../x.md "title")', '[a](../x.md "başlık\n@ sürüyor")',
            '    @', '\t@', '-     @', '```\n@\n```', '~~~ md\n@\n```\n@\n~~~', '````\n```\n@\n```\n````',
            '```js\n\n@\n\n```', '```a`b\n@', '```\n@\n```\n\nAyraç.\n\n@', '> ```\n> @\n> ```',
            '- madde\n\n  ```\n  @\n  ```', '  ```\n@\n  ```', '$$\n\n@\n\n$$', '%%@%%', '%%\n\n@\n\n%%',
            '<div>\n```\n</div>\n@', '- madde\n  ```\n  @\nAyraç\n```\n\n@\n\n```',
            '<div>\n```\n</div>\n\n```\n\n@\n\n```', '<!--\n\n```\n\n-->\n\n```\n\n@\n\n```',
            '%%\n\n```\n\n%%\n\n```\n\n@\n\n```', 'Satır\r```\n\n@\n\n```',
            '---\nlink: "@"\n---', '```\n@\n\n@', '<!-- açık\n\n@', '%%\n\n@',
        )
        for sample in samples:
            for end, link in (('\n', '[x](../T/ö.md)'), ('\r\n', '[x](./T/ö.md)')):
                source = (sample + '\n').replace('@', link).replace('\n', end)
                for moved in (source, ''.join(line for line in source.splitlines(True) if link in line)):
                    with self.subTest(sample=sample, end=end, excerpt=moved != source):
                        self.assertEqual(compact_module.relink_for_archive(moved, source, '850-Companion'), moved)

    def test_only_explicit_links_inside_the_vault_move_up_one_level(self):
        samples = ('Metin @ ve !@ son.', '@ ve **@**.', '- [ ] @\n- [x] @', '1. @\n10.  @\n   - @\n  @',
                   '## Başlık @', '*@* ve _@_ ve ~~@~~')
        for folder, end in (('850-Companion', '\n'), ('İş/Companion', '\r\n')):
            for dest in ('./Ö/🙂.md', '../İş/ş.md#Başlık', '../a.png', '../T%20x.md', '../p.md?x=1', '../../a.md',
                         '../../../a.md', 'https://example.com/../a', 'T/../a.md', '/a.md', '#../a', 'mailto:../a@x.y',
                         'obsidian://open?x=../a', '../%2E%2E/%2E%2E/a', '..%2Fx', '../a&amp;.md', '..\\a'):
                for sample in samples:
                    link = f'[ç]({dest})'
                    source = (sample + '\n').replace('@', link).replace('\n', end)
                    inside = not posixpath.normpath(folder + '/' + unquote(dest)).startswith('..')
                    move = inside and dest.startswith(('./', '../')) and '&' not in dest
                    expected = source.replace('](', '](../') if move else source
                    with self.subTest(dest=dest, sample=sample, folder=folder):
                        self.assertEqual(compact_module.relink_for_archive(source, source, folder), expected)

    def test_false_opening_of_one_kind_does_not_hide_a_real_one(self):
        cases = (
            'Kod: `<!--`\n\n<pre>\n`-->`\n\n[plan](../Projeler/Plan.md)\n',
            'Fiyat `$$` kodu\n<!--\n`$$`\n\n[plan](../Projeler/Plan.md)\n\n-->\n',
            'Fiyat `$$` kodu\n\n<pre>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
            '`$$`\n\n<script>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
            'Yorum için `%%` yaz.\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
            '---\nt: "50%%"\n---\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
            'Metin.\n\n    %%\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
        )
        for source in cases:
            for text in (source, source.replace('\n', '\r\n')):
                self.assertEqual(compact_module.relink_for_archive(text, text, '850-Companion'), text, repr(text))

    def test_rewrites_only_the_outer_link_destination(self):
        source = '[bare](bare.md "örnek [x](./local.md)") [dot](./real.md "örnek [y](../parent.md)")\n'
        expected = source.replace('](./real.md ', '](.././real.md ')
        self.assertEqual(compact_module.relink_for_archive(source, source, '850-Companion'), expected)

    def test_a_lazy_quote_continuation_is_not_a_plain_paragraph(self):
        for newline in ('\n', '\r\n'):
            for start in ('> Quote', '- > Quote', '1. > Quote'):
                source = newline.join((start, '[quoted](./example.md)', '', '[plain](./here.md)', ''))
                expected = source.replace('](./here.md)', '](.././here.md)')
                self.assertEqual(compact_module.relink_for_archive(source, source, '850-Companion'), expected)

    def test_dot_targets_keep_the_existing_vault_boundary(self):
        source = '[x](./../../outside.md) [y](<./%2e%2e/%2e%2e/out.md>) [z](./a%5Cb.md) [ok](./here.md)\n'
        expected = source.replace('](./here.md)', '](.././here.md)')
        self.assertEqual(compact_module.relink_for_archive(source, source, '850-Companion'), expected)

    def test_large_adversarial_input_stays_fast(self):
        size = 1 << 17
        for unit in ('[', '[a](', '](../', '[a](../', '<!--', '`', '- ', '$$', '%%', '> ```\n', '```\n',
                     '[a](../b)\n', '[a](./b)\n', '[a](./', '\n', ' ', '1. 1. ', '![', '[a](' + ' ' * (size - 6) + 'x\n'):
            text = (unit * (size // len(unit) + 1))[:size]
            text += '\n[a](../b)\n'
            started = time.process_time()
            compact_module.relink_for_archive(text, text, '850-Companion')
            self.assertLess(time.process_time() - started, 5.0, repr(unit[:20]))


OCTOBER = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
NOVEMBER = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
REUSE_BODY = '# Threads\n\n## Active Threads\n### Synthetic topic\n' + 'Unresolved synthetic detail.\n' * 320


class ArchiveReuseTest(ArchiveFixture):
    def setUp(self):
        super().setUp()
        self.live = self.target / 'Threads.md'
        self.live.write_bytes(REUSE_BODY.encode('utf-8'))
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
                raw = (bom + REUSE_BODY.replace('\n', newline)).encode('utf-8')
                self.live.write_bytes(raw)
                first = self.compact()
                self.assertEqual(first['backup'], 'written')
                stored = self.october.read_bytes()
                for _ in range(2):
                    repeated = self.compact(NOVEMBER)
                    self.assertEqual(repeated['backup'], 'exists')
                    self.assertEqual(repeated['archive'], '850-Companion/Arşiv/Threads-2026-10.md')
                self.assertEqual(self.october.read_bytes(), stored)
                self.assertEqual(self.live.read_bytes(), raw)
                self.assertFalse(self.november.exists())

    def test_archive_month_follows_the_local_day_across_new_year(self):
        class Istanbul(datetime):
            def astimezone(self, tz=None):
                return super().astimezone(tz or timezone(timedelta(hours=3)))

        report = self.compact(now=Istanbul(2026, 12, 31, 22, tzinfo=timezone.utc))
        self.assertEqual(report['archive'], '850-Companion/Arşiv/Threads-2027-01.md')
        archived = (self.vault / report['archive']).read_text(encoding='utf-8')
        self.assertIn('# Threads.md arşivi: 2027-01', archived)
        self.assertIn('## 2026-12-31 22:00 UTC, Threads.md, ', archived)
        locations = {}
        compact_module._archive_history(self.target, 'Threads.md', self.vault, backup=REUSE_BODY, locations=locations,
                                        now=datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc))
        self.assertEqual(list(locations.values()), ['850-Companion/Arşiv/Threads-2027-01.md'])

    def test_renamed_archive_folder_is_used_instead_of_a_second_one(self):
        for name in ('Arsiv', 'Archive'):
            with self.subTest(name=name):
                self.live.write_bytes(REUSE_BODY.encode('utf-8'))
                self.assertEqual(self.compact()['backup'], 'written')
                renamed = self.target / name
                self.archives.rename(renamed)
                stored = (renamed / self.october.name).read_bytes()
                expected = f'850-Companion/{name}/Threads-2026-10.md'
                self.assertEqual(self.compact(NOVEMBER, dry_run=True)['archive'],
                                 f'850-Companion/{name}/Threads-2026-11.md')
                repeated = self.compact(NOVEMBER)
                self.assertEqual((repeated['backup'], repeated['archive']), ('exists', expected))
                self.assertEqual((renamed / self.october.name).read_bytes(), stored)
                self.live.write_bytes((REUSE_BODY + 'One more line.\n').encode('utf-8'))
                changed = self.compact(NOVEMBER)
                self.assertEqual(changed['backup_archive'], f'850-Companion/{name}/Threads-2026-11.md')
                self.assertIn('"visibility": "private"', (renamed / self.november.name).read_text(encoding='utf-8'))
                self.assertIn(REUSE_BODY + 'One more line.\n',
                              compact_module._archive_history(self.target, 'Threads.md', self.vault)[1].values())
                self.assertFalse(self.archives.exists())
                for path in renamed.iterdir():
                    path.unlink()
                renamed.rmdir()

    def test_archive_folder_choice_never_guesses(self):
        for names, expected in (([], 'Arşiv'), (['Arsiv', 'Archive'], 'Arşiv'), (['Arşiv', 'Arsiv'], 'Arşiv'),
                                (['archive'], 'archive'), (['ARSIV'], 'ARSIV'), (['Arsiv'], 'Arsiv')):
            with self.subTest(names=names):
                for name in names:
                    (self.target / name).mkdir()
                self.assertEqual(compact_module.archive_directory(self.target), expected)
                for name in names:
                    (self.target / name).rmdir()
        (self.target / 'Arsiv').touch()
        self.assertEqual(compact_module.archive_directory(self.target), 'Arşiv')

    def test_the_turkish_name_wins_in_any_case_and_unicode_form(self):
        (self.target / 'Archive').mkdir()
        for name in (unicodedata.normalize('NFD', 'Arşiv'), 'arşiv', 'ARŞİV'):
            with self.subTest(ascii(name)):
                (self.target / name).mkdir()
                chosen = self.target / compact_module.archive_directory(self.target)
                self.assertTrue(chosen.exists() and chosen.samefile(self.target / name), ascii(chosen.name))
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
        changed = REUSE_BODY.replace('Unresolved', 'New detail', 1)
        self.assertEqual(len(changed), len(REUSE_BODY))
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
        original = compact_module._archive_history

        def scan_then_edit(*args, **options):
            found = original(*args, **options)
            with self.live.open('ab') as handle:
                handle.write(b'CONCURRENT_EDIT\n')
            return found

        with mock.patch.object(compact_module, '_archive_history', scan_then_edit):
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
                self.assertIn(REUSE_BODY.encode('utf-8'), self.november.read_bytes())

    def test_symlinked_prior_archive_is_not_reused(self):
        self.compact()
        external = self.vault.parent / 'external.md'
        saved = self.october.read_bytes()
        external.write_bytes(saved)
        self.october.unlink()
        try:
            self.october.symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        self.assertEqual(self.compact(NOVEMBER)['backup'], 'written')
        self.assertEqual(external.read_bytes(), saved)
        self.assertIn(REUSE_BODY.encode('utf-8'), self.november.read_bytes())

    def test_lookback_and_byte_budget_fall_back_to_a_complete_new_backup(self):
        self.compact()
        previous = self.october.read_bytes()
        with mock.patch.object(compact_module, 'BACKUP_LOOKBACK_BYTES', len(previous) - 1):
            self.assertEqual(self.compact(NOVEMBER)['backup'], 'written')
        self.november.unlink()
        outside_window = datetime(2027, 11, 20, tzinfo=timezone.utc)
        self.assertEqual(self.compact(outside_window)['backup'], 'written')
        self.assertIn(REUSE_BODY.encode('utf-8'), (self.archives / 'Threads-2027-11.md').read_bytes())

    def test_dry_run_across_months_does_not_change_live_or_archive_files(self):
        self.compact()
        before = snapshot(self.vault)
        self.assertEqual(self.compact(NOVEMBER, dry_run=True)['backup'], 'planned')
        self.assertEqual(snapshot(self.vault), before)

    def test_recovery_after_line_ending_conversion_and_tampering(self):
        for old, new in (('\r\n', '\n'), ('\n', '\r\n')):
            with self.subTest(original=old):
                source = '850-Companion/Threads.md'
                text = '## Moved' + old + 'Original text' + old
                base = REUSE_BODY.replace('\n', old)
                edited = base + 'Added detail.' + old
                move = compact_module._record('move', source, 'one', text, old)
                full = compact_module._record('full', source, compact_module._hash(base), base, old)
                kind, delta = compact_module._backup_record(edited, source, full, old)
                self.assertEqual(kind, 'delta')
                converted = old.join((move, full, delta)).replace(old, new)
                moves, versions, _, _ = compact_module._records(converted, source)
                self.assertEqual(moves, {'one': text})
                for version in (base, edited):
                    self.assertEqual(versions[compact_module._hash(version)], version)
                for missing in ('Original text', compact_module.RECORD_END):
                    damaged = move.replace(old, new).replace(missing, '')
                    self.assertFalse(compact_module._records(damaged, source)[0])


if __name__ == '__main__':
    unittest.main()
