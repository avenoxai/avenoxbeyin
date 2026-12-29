"""Compaction must respect privacy, concurrent edits and the work budget for archive recovery."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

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


if __name__ == '__main__':
    unittest.main()
