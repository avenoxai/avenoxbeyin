"""The monthly archive keeps its promises: it is private, its record scan is linear, a save or a held file
never costs text, nothing moves out of or into a conflicted file, and moved links still work.

Synthetic vaults and independent state only.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import posixpath
import random
import re
import sys
import tempfile
import time
import unittest
from unittest import mock
from urllib.parse import unquote

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) in sys.path:
    sys.path.remove(str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_compact as compact_module  # noqa: E402
import beyin_v3_companion as companion_module  # noqa: E402

COMPANION = '🔮 850-Companion'
NOW = datetime(2026, 9, 25, 4, 30, tzinfo=timezone.utc)
NEXT_MONTH = datetime(2026, 10, 2, 4, 30, tzinfo=timezone.utc)
FILLER = 'Yapılan işin ayrıntısı, gerekçesi ve kaynak bağlantısı burada anlatılıyor. '
THREADS = ('# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n'
           '## Closed Threads\n### Eski konu\nbitti\n')
THREADS_LONG = THREADS + ''.join(f'### Kapalı {n}\n' + FILLER * 4 + '\n\n' for n in range(20))
PRIVATE = '---\n{"visibility": "private"}\n---\n'
# The pre-fix header pattern, kept here only as the reference the linear scan must agree with.
REFERENCE_HEADER = re.compile(r'<!-- beyin-compact-v1: (\{[^\n]+\}) -->\r?\n')
# Work on archive text that is not a verified record, beyond a few times the archive's own length.
WORK_FLOOR = 16 * 1024 * 1024
LINK = re.compile(r'\]\((<[^>]+>|[^\s)]+)\)')


def card(day, hour, key, *lines):
    return (f'## 2026-09-{day:02d} {hour:02d}:00 · iş {key} · {key}\n' + ''.join(line + '\n' for line in lines)
            + FILLER * 6 + '\n\n')


CARDS = ('# Son oturum\n\n'
         + card(24, 18, 'a0000001', 'NEWEST_CARD stays live.')
         + card(23, 10, 'b0000002', 'PRIVATE_MOVED_B', '**Karar:** DECISION_B yalnız yerelde kalsın.',
                '**Açık:** OPEN_B render the second shot again.')
         + card(22, 9, 'c0000003', 'PRIVATE_MOVED_C')
         + card(21, 8, 'd0000004', 'PRIVATE_MOVED_D'))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-archive-guard-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / 'vault'
        self.directory = self.vault / COMPANION
        self.directory.mkdir(parents=True)
        self.state = Path(tmp.name).resolve() / 'state'
        companion_module.save_limits(self.state, {'Last-Session.md': 1000, 'Threads.md': 1000})
        self.last = self.directory / 'Last-Session.md'
        self.threads = self.directory / 'Threads.md'
        self.ledger = self.directory / 'Kararlar.md'
        self.archive = self.directory / 'Arşiv' / 'Last-Session-2026-09.md'

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode('utf-8'))

    def read(self, path):
        return path.read_bytes().decode('utf-8')

    def compact(self, now=NOW):
        return compact_module.compact(self.vault, self.state, now=now)

    def report(self, now=NOW):
        return self.compact(now)['files']['Last-Session.md']

    def refuse_write(self, refused, error):
        """While this lasts, writing `refused` fails."""
        real = compact_module._write

        def write(path, text):
            if path == refused:
                raise error
            return real(path, text)

        return mock.patch.object(compact_module, '_write', write)


class ArchivePrivacyTest(Base):
    """An existing archive receives moved text only while it is `visibility: private`."""

    def test_an_archive_that_is_not_private_receives_nothing(self):
        for front in ('', PRIVATE):
            for planted in ('# Arşiv\n\neski\n', '---\n{"kind": "note", "title": "Arşiv"}\n---\n# Arşiv\n',
                            '---\n{"visibility": "public"}\n---\n# Arşiv\n',
                            '---\n{"visibility": "internal"}\n---\n# Arşiv\n'):
                with self.subTest(front=front, planted=planted):
                    self.write(self.last, front + CARDS)
                    self.write(self.archive, planted)
                    result = self.compact()
                    report = result['files']['Last-Session.md']
                    self.assertEqual((result['status'], report['status']), ('needs_attention', 'needs_attention'))
                    self.assertIn('private', report['reason'])
                    self.assertEqual(self.read(self.archive), planted, 'nothing appended')
                    self.assertEqual(self.read(self.last), front + CARDS, 'the cards stay live')
                    self.assertFalse(self.ledger.exists())
                    self.assertFalse(self.threads.exists())

    def test_a_private_archive_receives_moves_and_a_new_one_is_private(self):
        quoted = '<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> diğer\n'
        for head in ('---\n{"kind": "note", "visibility": "private", "title": "eski"}\n---\n# eski\n',
                     '---\n{"private": true}\n---\n# eski\n', PRIVATE + '# eski\n' + quoted, None):
            with self.subTest(head=head):
                self.write(self.last, PRIVATE + CARDS)
                self.archive.unlink(missing_ok=True)
                if head:
                    self.write(self.archive, head)
                self.assertEqual(self.report()['status'], 'compacted')
                archive = self.read(self.archive)
                self.assertTrue(archive.startswith(head or '---\n'))
                self.assertTrue(compact_module._archive_private(archive))
                self.assertIn('PRIVATE_MOVED_D', archive)

    def test_a_retry_does_not_reuse_an_archive_that_is_no_longer_private(self):
        self.write(self.last, PRIVATE + CARDS)
        # The live write fails after the archive commit: the cards stay live, the move is committed.
        with self.refuse_write(self.last, OSError('live write crash')), self.assertRaises(OSError):
            self.compact()
        self.assertEqual(self.read(self.last), PRIVATE + CARDS)
        committed = self.read(self.archive)
        self.assertIn('PRIVATE_MOVED_D', committed)
        self.write(self.archive, committed.replace('"visibility": "private"', '"visibility": "internal"', 1))
        self.assertEqual(self.report(NEXT_MONTH)['status'], 'needs_attention')
        self.assertEqual(self.read(self.last), PRIVATE + CARDS, 'the private cards stay live')
        self.assertFalse((self.directory / 'Arşiv' / 'Last-Session-2026-10.md').exists())


class HeldFileTest(Base):
    """A file another program holds (Windows editor, scanner, sync client) is one line of the report."""

    def setUp(self):
        super().setUp()
        self.write(self.last, PRIVATE + CARDS)
        self.write(self.threads, PRIVATE + THREADS_LONG)

    def refuse_read(self, held, times=None):
        """While this lasts, reading `held` fails: always, or on the reads with these numbers."""
        real, reads = Path.read_bytes, []

        def read_bytes(path):
            if path == held and path.exists():
                reads.append(path)
                if times is None or len(reads) in times:
                    raise PermissionError(13, 'Permission denied', str(path))
            return real(path)

        return mock.patch.object(Path, 'read_bytes', read_bytes), reads

    def test_a_refused_live_write_keeps_the_report_of_the_other_file(self):
        with self.refuse_write(self.last, PermissionError(13, 'Access is denied', '.beyin-note-x.tmp')):
            result = self.compact()
        report = result['files']['Last-Session.md']
        self.assertEqual((result['status'], report['status']), ('needs_attention', 'needs_attention'))
        self.assertIn('Access is denied', report['reason'])
        self.assertNotIn('.tmp', report['reason'])
        self.assertEqual(self.read(self.last), PRIVATE + CARDS, 'the cards stay live')
        self.assertEqual(result['files']['Threads.md']['status'], 'compacted')
        self.assertEqual(self.report()['status'], 'compacted')
        self.assertEqual(self.read(self.archive).count('<!-- beyin-compact-v1: {"kind": "move"'), 1,
                         'the retry reuses the copy')

    def test_an_unreadable_file_or_archive_keeps_the_report_of_the_other_file(self):
        self.write(self.archive, PRIVATE + '# Arşiv\n')
        for held in (self.last, self.archive):
            with self.subTest(held=held.name):
                self.write(self.threads, PRIVATE + THREADS_LONG)
                patched, _ = self.refuse_read(held)
                with patched:
                    result = self.compact()
                self.assertEqual(result['files']['Last-Session.md']['status'], 'needs_attention')
                self.assertIn('Permission denied', result['files']['Last-Session.md']['reason'])
                self.assertEqual(self.read(self.last), PRIVATE + CARDS)
                self.assertEqual(result['files']['Threads.md']['status'], 'compacted')

    def test_a_file_held_after_planning_keeps_the_report_of_the_other_file(self):
        for refused in (2, 3, 4):  # before the archive write, right after it, before the live write
            with self.subTest(refused=refused):
                self.archive.unlink(missing_ok=True)
                self.write(self.last, PRIVATE + CARDS)
                self.write(self.threads, PRIVATE + THREADS_LONG)
                patched, reads = self.refuse_read(self.last, times=[refused])
                with patched:
                    result = self.compact()
                self.assertGreaterEqual(len(reads), refused)
                self.assertEqual(result['files']['Last-Session.md']['status'], 'conflict')
                self.assertEqual(self.read(self.last), PRIVATE + CARDS)
                self.assertFalse(self.archive.exists(), 'the undone move leaves no archive behind')
                self.assertEqual(result['files']['Threads.md']['status'], 'compacted')

    def test_an_archive_that_appears_and_is_held_is_never_replaced(self):
        # A sync client brings the other computer's archive while this one is planning, and still holds it.
        other, history = PRIVATE + 'BASKA_BILGISAYAR\n', compact_module._archive_history

        def arrives(*args, **kwargs):
            result = history(*args, **kwargs)
            self.write(self.archive, other)
            return result

        patched, reads = self.refuse_read(self.archive, times=[1])
        with mock.patch.object(compact_module, '_archive_history', arrives), patched:
            report = self.report()
        self.assertGreaterEqual(len(reads), 1)
        self.assertEqual(report['status'], 'conflict')
        self.assertEqual(self.read(self.archive), other)
        self.assertEqual(self.read(self.last), PRIVATE + CARDS)

    def test_a_refused_backup_is_not_reported_as_written(self):
        self.write(self.last, PRIVATE + '# Son oturum\n\nTek uzun metin.\n' + FILLER * 40 + '\n')
        with self.refuse_write(self.archive, PermissionError(13, 'Access is denied')):
            report = self.report()
        self.assertEqual(report['status'], 'needs_attention')
        self.assertFalse({'backup', 'backup_format', 'backup_archive'} & set(report), report)


class ArchiveScanTest(Base):
    """One archive line full of record prefixes is scanned once, not once per prefix.

    Time limits are processor time: on Windows, opening a file that was just written can
    wait for seconds (a virus scanner, a busy disk), and that says nothing about the scan.
    """

    PREFIX = '<!-- beyin-compact-v1: {'
    NEVER_ENDS = '<!-- beyin-compact-v1: {"chars": 999999999, "sha256": "%s"} -->\n' % ('0' * 64)

    def archive_of(self, body):
        text = '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\n' + body
        self.write(self.archive, text)
        return len(text)

    def timed_report(self):
        started = time.process_time()
        report = self.report()
        self.assertLess(time.process_time() - started, 8.0, 'the archive must cost a linear scan')
        return report

    def compact_counting_hashes(self):
        """Report of a compaction plus the characters it hashed, total and in its largest text."""
        real, hashed = compact_module._hash, []
        with mock.patch.object(compact_module, '_hash', lambda text: hashed.append(len(text)) or real(text)):
            report = self.timed_report()
        return report, sum(hashed), max(hashed)

    def test_crafted_archive_line_does_not_stall_compaction(self):
        self.write(self.last, CARDS)
        self.archive_of(self.PREFIX * (1024 * 1024 // len(self.PREFIX)) + '\n')
        self.assertEqual(self.timed_report()['status'], 'compacted')

    def test_headers_that_never_verify_do_not_stall_compaction(self):
        # Well-formed header lines with an unreachable length: each one alone used to scan
        # the rest of the archive for a newline-converted closing.
        self.write(self.last, CARDS)
        length = self.archive_of(self.NEVER_ENDS * (512 * 1024 // len(self.NEVER_ENDS)))
        # Count the span each newline-converted lookup may scan, not the wall clock.
        real, scanned = compact_module._newline_equivalent_record, []

        def counting(content, start, size, digest):
            end = min(len(content), start + 2 * size + 2 + len(compact_module.RECORD_END))
            scanned.append(max(0, end - start))
            return real(content, start, size, digest)

        with mock.patch.object(compact_module, '_newline_equivalent_record', counting):
            self.assertEqual(self.timed_report()['status'], 'compacted')
        self.assertLess(sum(scanned), WORK_FLOOR + 16 * length,
                        'unverified headers must share one linear budget per archive')

    def test_headers_aimed_at_one_closing_do_not_hash_the_archive_once_each(self):
        # Every header's length ends exactly at the one closing line, with a wrong digest:
        # each one alone used to copy and hash the rest of the archive.
        self.write(self.last, CARDS)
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
        """A Last-Session with nothing to move: compaction backs the whole text up and first
        looks for an existing copy of exactly that text in the archive."""
        text = '# Son oturum\n\n' + card(24, 18, 'a0000001', 'ONLY_CARD') + FILLER * 20
        self.write(self.last, text)
        return text

    def record(self, kind, identity, payload):
        source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
        return compact_module._record(kind, source, identity, payload, '\n')

    def delta(self, base, identity, parts):
        return self.record('delta', identity,
                           '{"base": "%s", "parts": [%s]}' % (compact_module._hash(base), ', '.join(parts)))

    def full(self, base):
        return self.record('full', compact_module._hash(base), base)

    def test_delta_records_cannot_multiply_their_base(self):
        # Delta records that claim the backup's identity may rebuild only a bounded amount of
        # text per archive: one delta repeating its base, then many deltas each rebuilding it.
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        whole = '[0, %d]' % len(base)
        repeating = self.full(base) + self.delta(base, wanted, [whole] * 300)
        length = self.archive_of(repeating + ''.join(
            self.delta(base, wanted, [whole, '"%d"' % salt]) for salt in range(200)))
        report, total, largest = self.compact_counting_hashes()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(largest, WORK_FLOOR, 'one delta rebuilt many copies of its base')
        self.assertLess(total, WORK_FLOOR + 16 * length, 'deltas rebuilt without a bound')
        # The offline recovery tool rebuilds every delta, but none longer than its base and payload.
        real, hashed = compact_module._hash, []
        with mock.patch.object(compact_module, '_hash', lambda text: hashed.append(len(text)) or real(text)):
            source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
            compact_module._records(repeating, source, restore=None)
        self.assertLess(max(hashed), 4 * len(base), 'the recovery path rebuilt many copies of a base')

    def test_deltas_refused_while_built_cost_nothing_or_are_charged(self):
        # Delta records that claim the backup's identity and go over their size bound only at a
        # later slice: each one used to copy most of its base first and was never charged for it.
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        almost = '[0, %d]' % (len(base) - 1)
        length = self.archive_of(self.full(base) + ''.join(
            self.delta(base, wanted, [almost, almost, '"%d"' % salt]) for salt in range(1000)))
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
            report = self.report()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(sum(copied), WORK_FLOOR + 16 * length, 'refused deltas copied their base once each')

    def test_a_real_delta_backup_is_still_found(self):
        # Only the backup about to be written is rebuilt: deltas of other versions are skipped,
        # and the matching one still saves a second copy.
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
        # Damaged copies (edited payloads, a newline conversion) cost their own length only, so
        # every intact record after them is still found; a record before hostile lines stays too.
        source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
        damaged = ''.join(self.record('move', 'old%d' % i, 'kayıt ' * 400 + str(i)).replace('kayıt', 'KAYIT', 1)
                          for i in range(200))
        converted = self.record('move', 'crlf', 'satır\nsatır\n').replace('\n', '\r\n')
        intact = self.record('move', 'kept', 'sonuç')
        self.assertEqual(sorted(compact_module._records(damaged + converted + intact, source)[0]), ['crlf', 'kept'])
        self.assertEqual(compact_module._records(intact + self.NEVER_ENDS * 20000, source)[0], {'kept': 'sonuç'})
        # The offline recovery tool still rebuilds every delta of a month, however many.
        base = 'satır\n' * 2000
        full = self.full(base)
        deltas = ''.join(self.delta(base, compact_module._hash(base + 'ek %d\n' % i),
                                    ['[0, %d]' % len(base), json.dumps('ek %d\n' % i)]) for i in range(40))
        self.assertEqual(len(compact_module._records(full + deltas, source, restore=None)[1]), 41)
        # A delta whose identity is not a string is skipped, never a crash.
        odd = self.record('delta', 'x', '{}').replace('"id": "x"', '"id": ["x"]')
        for restore in (None, (), ('x',)):
            self.assertEqual(compact_module._records(full + odd, source, restore)[1].keys(),
                             {compact_module._hash(base)})

    def test_header_scan_agrees_with_the_record_grammar(self):
        record = compact_module._record('move', 's.md', 'id1', 'payload', '\n')
        crlf = compact_module._record('full', 's.md', compact_module._hash('a\r\nb'), 'a\r\nb', '\r\n')
        samples = [
            record, crlf, record + record, 'x' + record,
            '<!-- beyin-compact-v1: x <!-- beyin-compact-v1: {"a": 1} -->\n',
            '<!-- beyin-compact-v1: {"a": 1} --> tail\n<!-- beyin-compact-v1: {"b": 2} -->\n',
            '<!-- beyin-compact-v1: {} -->\n', '<!-- beyin-compact-v1: {x} -->\n',
            '<!-- beyin-compact-v1: {"a": 1} -->', '<!-- beyin-compact-v1: {"a": 1} -->\r\r\n',
            '<!-- beyin-compact-v1: {"a"} --> {"b"} -->\r\n',
            '<!-- beyin-compact-v1: {<!-- beyin-compact-v1: {"a": 1} -->\n',
            self.PREFIX * 50 + '\n' + record, '\n\n<!-- beyin-compact-v1: {\n} -->\n',
        ]
        for sample in samples:
            with self.subTest(sample=sample[:60]):
                expected = [(m.start(), m[1], m.end()) for m in REFERENCE_HEADER.finditer(sample)]
                self.assertEqual(list(compact_module._archive_headers(sample)), expected)
        moves, versions, latest, _ = compact_module._records(record + crlf, 's.md')
        self.assertEqual(moves, {'id1': 'payload'})
        self.assertEqual(latest, compact_module._hash('a\r\nb'))


class LateSaveTest(Base):
    """A save that lands after the archive check, while the ledger or Threads.md is written, is kept."""

    def save_after(self, name, text):
        """While this lasts, a program saves `text` as Last-Session.md right after this step."""
        real = getattr(compact_module, name)

        def step_then_save(*args, **kwargs):
            count = real(*args, **kwargs)
            self.write(self.last, text)
            return count

        return mock.patch.object(compact_module, name, step_then_save)

    def test_a_late_save_is_kept_and_the_run_is_rolled_back(self):
        ledger = ('---\n{"kind": "note", "visibility": "internal", "remote_allowed": false, "title": "Kararlar"}\n'
                  '---\n# Kararlar\n\neski karar\n')
        archive = PRIVATE + '# Arşiv\n\neski\n'
        for step, before in (('_record_decisions', {}),
                             ('_record_decisions', {self.ledger: ledger, self.archive: archive}),
                             ('_carry_open_items', {self.threads: THREADS})):
            with self.subTest(step=step, before=list(before)):
                for path in (self.ledger, self.archive, self.threads):
                    path.unlink(missing_ok=True)
                for path, text in before.items():
                    self.write(path, text)
                self.write(self.last, CARDS)
                edited = CARDS.replace('NEWEST_CARD', 'NEWEST_CARD_EDITED') + 'SAVED_DURING_COMPACTION\n'
                with self.save_after(step, edited):
                    self.assertEqual(self.compact()['status'], 'conflict')
                self.assertEqual(self.read(self.last), edited, 'the save survives')
                if step == '_record_decisions':
                    for path in (self.ledger, self.archive):
                        self.assertEqual(self.read(path) if path.exists() else None, before.get(path))
                # The next run moves the saved text along with the cards; nothing is lost.
                self.assertEqual(self.compact()['status'], 'compacted')
                self.assertIn('SAVED_DURING_COMPACTION', self.read(self.archive), 'moved with its card')
                self.assertEqual(self.read(self.ledger).count('DECISION_B'), 1)


class ConflictedSourceTest(Base):
    HUNK = ('<<<<<<< HEAD\n### 2026-09-24 A kapattı\nfatura onaylandı\n=======\n'
            '### 2026-09-24 B kapattı\nfatura reddedildi\n>>>>>>> b\n')

    def conflicted(self, archive, mine, theirs):
        start = archive.index('## ', archive.index('---', 4))
        return archive[:start] + '<<<<<<< HEAD\n' + mine(archive[start:]) + '=======\n' + theirs(
            archive[start:]) + '>>>>>>> b\n'

    def test_a_conflicted_file_is_not_moved_into_the_archive(self):
        long = THREADS + ('### 2026-09-01 eski\n' + FILLER * 20 + '\n') * 8
        self.write(self.threads, long + self.HUNK)
        result = self.compact()
        self.assertEqual(result['status'], 'needs_attention', result)
        self.assertIn('conflict markers', result['files']['Threads.md']['reason'])
        self.assertEqual(self.read(self.threads), long + self.HUNK)
        self.assertFalse((self.directory / 'Arşiv' / 'Threads-2026-09.md').exists())
        # A lone separator line is no conflict.
        self.write(self.threads, long + 'Başlık\n=======\n')
        self.assertEqual(self.compact()['files']['Threads.md']['status'], 'compacted')

    def test_nothing_moves_into_an_archive_that_is_in_conflict(self):
        self.write(self.last, CARDS)
        self.assertEqual(self.report()['status'], 'compacted')
        archive = self.read(self.archive)
        conflicted = self.conflicted(archive, str, lambda text: text.replace('b0000002', 'e0000005'))
        self.write(self.archive, conflicted)
        live = CARDS.replace('PRIVATE_MOVED', 'LATER')
        self.write(self.last, live)
        report = self.report()
        self.assertEqual(report['status'], 'needs_attention', report)
        self.assertIn('conflict markers in the archive', report['reason'])
        self.assertEqual((self.read(self.last), self.read(self.archive)), (live, conflicted))
        self.write(self.archive, archive)  # resolved
        self.assertEqual(self.report()['status'], 'compacted')

    def test_a_retry_does_not_count_on_a_copy_in_a_conflicted_archive(self):
        # The archive was written, the live file was not; before the retry a pull left that archive in conflict.
        self.write(self.last, CARDS)
        self.assertEqual(self.report()['status'], 'compacted')
        archive = self.read(self.archive)
        later = self.archive.with_name('Last-Session-2026-10.md')
        for quoted in ('', '<<<<<<< alıntı\n'):  # also when the last record quotes a marker of its own
            with self.subTest(quoted=quoted):
                self.write(self.archive, self.conflicted(archive, lambda text: 'öbür bilgisayar\n',
                                                         lambda text: text.rstrip('\n') + '\n' + quoted))
                self.write(self.last, CARDS)
                self.write(later, PRIVATE + '# Arşiv\n')
                self.assertEqual(self.report(NEXT_MONTH)['status'], 'compacted')
                self.assertNotIn('PRIVATE_MOVED_D', self.read(self.last))
                self.assertIn('PRIVATE_MOVED_D', self.read(later))


def handoff(newline):
    lines = ['# Handoff', '', '## 2026-09-01 09:00', 'OLD_PAYLOAD_UNIQUE',
             'Kaynak: [plan](../Projeler/Sentetik/Plan.md), [boşluklu](<../Projeler/Sentetik/Boş Not.md>), '
             '[yüzde](../Projeler/Sentetik%20Klasor/Not.md), [yerel](./Local.md)', '',
             '![yerel](<./Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', '',
             '[ref]: ../Projeler/Sentetik/Plan.md', '',
             'Dokunulmaz: [web](https://example.com/a.md) [[Wiki Not]] [bölüm](#baslik) `[kod](../kod.md)`', '',
             '```', '[çit](../cit.md)', '```', '',
             'Sentetik eski açıklama. ' * 180, '',
             '## 2026-09-25 09:00', 'NEW_PAYLOAD_UNIQUE']
    return newline.join(lines) + newline


class ArchiveLinkTest(Base):
    """A real compaction: the moved text keeps working relative links in the Arşiv/ subfolder."""

    def compact_handoff(self, newline='\n'):
        self.write(self.last, handoff(newline))
        self.assertEqual(self.compact()['status'], 'compacted')
        raw = self.read(self.archive)
        self.assertIn('OLD_PAYLOAD_UNIQUE', raw)
        return raw

    def test_moved_links_reach_the_same_files(self):
        for rel in ('Projeler/Sentetik/Plan.md', 'Projeler/Sentetik/Boş Not.md', 'Projeler/Sentetik Klasor/Not.md',
                    f'{COMPANION}/Local.md', f'{COMPANION}/Boş Not.md'):
            self.write(self.vault / rel, 'x')
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=newline):
                self.archive.unlink(missing_ok=True)
                raw = self.compact_handoff(newline)
                originals = [link for link in LINK.findall(handoff(newline))
                             if link.lstrip('<').startswith(('../Projeler', './'))]
                moved = [link for link in LINK.findall(raw) if 'Projeler' in link or link.endswith('./Local.md')]
                self.assertEqual((len(originals), len(moved)), (4, 4), moved)
                for target, original in zip(moved, originals):
                    resolved = (self.archive.parent / unquote(target.strip('<>'))).resolve()
                    self.assertEqual(resolved, (self.directory / unquote(original.strip('<>'))).resolve())
                    self.assertTrue(resolved.is_file(), target)
                self.assertIn('![yerel](<.././Boş Not.md?x=1#Başlık> "Bir başlık") ve [çıplak](Local.md)', raw)
                # Out of scope or not a link: byte for byte as main wrote it.
                for kept in (newline + '[ref]: ../Projeler/Sentetik/Plan.md' + newline, '](https://example.com/a.md)',
                             '[[Wiki Not]]', '](#baslik)', '`[kod](../kod.md)`',
                             newline + '[çit](../cit.md)' + newline):
                    self.assertIn(kept, raw)
                self.assertEqual(raw.count('\n'), raw.count(newline))
                # The move record still verifies: its sha256 covers the rewritten payload.
                moves, _ = compact_module._archive_history(self.directory, 'Last-Session.md', self.vault)
                self.assertTrue(any('OLD_PAYLOAD_UNIQUE' in payload for payload, _ in moves.values()))

    def test_retry_after_crash_reuses_the_rewritten_record(self):
        # The live note was not rewritten (crash after the archive write); an unrelated edit to the
        # card that stays live now makes the whole note unsure, so the payload would come out raw.
        self.compact_handoff()
        self.write(self.last, handoff('\n') + '> ```\n')
        self.assertEqual(self.compact()['status'], 'compacted')
        self.assertEqual(self.read(self.archive).count('"kind": "move"'), 1)
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', self.read(self.last))

    def test_retry_reuses_record_from_before_dot_links_were_rewritten(self):
        raw = self.compact_handoff()
        source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
        moves, _ = compact_module._archive_history(self.directory, 'Last-Session.md', self.vault)
        [(identity, (payload, _))] = moves.items()
        # In 3.24.0 the same line's '../' target was rebased, and './' targets stayed as written.
        legacy = payload.replace('.././', './')
        old_archive = raw.replace(compact_module._record('move', source, identity, payload, '\n'),
                                  compact_module._record('move', source, identity, legacy, '\n'), 1)
        self.assertNotEqual(old_archive, raw)
        self.write(self.archive, old_archive)
        self.assertEqual(self.compact_handoff(), old_archive)
        self.assertNotIn('OLD_PAYLOAD_UNIQUE', self.read(self.last))


class Doc:
    """One generated document: lines plus the known meaning of every explicitly relative target."""

    def __init__(self, rng, depth):
        self.rng, self.depth, self.kinds, self.clean, self.count = rng, depth, {}, True, 0

    def dest(self, kind, ups=1, tail='.md'):
        # kind r: a plain-paragraph link that must be rewritten in a clean document; m: a real link
        # that may stay as written; n: not a link, or out of scope, and must stay byte for byte.
        self.count += 1
        token = f'Z{self.count:05d}'
        prefix = '../' * ups if ups else './'
        dest = prefix + self.rng.choice(['T/', 'Projeler/çğış-', 'Ö/🙂-']) + token + tail
        self.kinds[token] = ('n' if ups > self.depth else kind), dest
        return f'<{dest}>' if ' ' in dest else dest

    def r(self):
        rng = self.rng
        ups = rng.choice([0, 1, 1, self.depth, self.depth + 1])
        tail = rng.choice(['.md', '.md', '.md#Başlık', '.png', '%20x.md', ' boş.md', '.md?x=1'])
        return self.dest('r', ups, tail)

    def block(self):
        rng, r, d = self.rng, self.r, self.dest
        n = lambda: d('n', rng.choice([0, 1]))
        m = lambda: d('m')
        plain = [
            lambda: [f'Metin [a]({r()}) ve ![g]({r()}) son.'],
            lambda: [f'[başlıklı]({r()} "Başlık") ile [boşluk]( {r()} ) ve **[kalın]({r()})**.'],
            lambda: [f'Dış [w](https://example.com/{n()}) [s](T/{n()}.md) [d]({d("r", 0)}) [k](/{n()}.md) '
                     f'[ç](#{n()}) [o](obsidian://open?x={n()}) [p](mailto:{n()}@x.y) [e](<T/{n()} b.md>)'],
            lambda: [f'Kasa dışı [x]({d("n", self.depth + 1)}) [y](../%2E%2E/%2E%2E/{n()}.md) '
                     f'[z](..%2F{n()}.md) [a](../{n()}&amp;.md) [b](..\\{n()}.md)'],
            lambda: [f'- [ ] [görev]({r()})', f'- [x] {n()} değil, [bağlantı]({r()})'],
            lambda: [f'1. [bir]({r()})', f'10.  [on]({r()})', f'   - [iç]({r()})', f'  [devam]({r()})'],
            lambda: [f'## Başlık [h]({r()})'],
            lambda: [f'*[e]({r()})* ve _[f]({r()})_ ve ~~[g]({r()})~~ ve []({m()})'],
        ]
        risky = [
            lambda: [f'Kod `[c]({n()})` ve [yan]({m()})'],
            lambda: ['Çok satırlı `kod', f'[c]({n()})', 'biter` burada'],
            lambda: [f'<!-- [c]({n()}) --> sonra [x]({m()})'],
            lambda: ['<!--', '', f'[c]({n()})', '', '-->'],
            lambda: [f'Satır içi <!-- yorum', f'[c]({n()})', '--> son'],
            lambda: ['<div>', f'[c]({n()})', '</div>'],
            lambda: [f'<a href="{n()}">a</a> [x]({m()})'],
            lambda: ['<span title="', f'[c]({n()})', '">x</span>'],
            lambda: [f'<https://example.com/[a]({n()})>'],
            lambda: [f'https://example.com/[a]({n()}) ve www.example.com/[b]({n()})'],
            lambda: [f'| a | [b]({n()}) |', '| - | - |', f'| c | [d]({n()}) |'],
            lambda: [f'[^1]: dipnot [a]({n()})'],
            lambda: [f'Metin[^1] ve [a]({m()})'],
            lambda: [f'Satır içi ^[dipnot [a]({n()})]'],
            lambda: [f'[ref]: {n()}'],
            lambda: [f'[ref]: ../{n()}.md', f'"[a]({n()})"'],
            lambda: [f'[foo][bar]({n()})'],
            lambda: [f'[[{n()}]] ve [[Not|[a]({n()})]]'],
            lambda: [f'${"[a]"}({n()})$ fiyat'],
            lambda: [f'\\[a]({n()})', f'\\\\[b]({m()})'],
            lambda: [f'[![i]({m()})]({m()})'],
            lambda: [f'[x [a]({m()}) y]({n()})'],
            lambda: [f'[x]({m()} "başlık', f'[a]({n()}) sürüyor")'],
            lambda: ['[çok', f'satırlı]({m()})'],
            lambda: [f'> [alıntı]({m()})', f'> [!note] [b]({m()})'],
            lambda: [f'    [kod]({n()})'],
            lambda: [f'\t[kod]({n()})'],
            lambda: [f'-     [kod]({n()})'],
            lambda: [f'- madde', '', f'    [devam]({m()})'],
            lambda: [f'a | b [x]({m()})'],
            lambda: [f'a < b [x]({m()})'],
            lambda: ['```', f'[f]({n()})', '```'],
            lambda: ['~~~ md', f'[f]({n()})', '```', f'[g]({n()})', '~~~'],
            lambda: ['````', '```', f'[f]({n()})', '```', f'[g]({n()})', '````'],
            lambda: ['```js', '', f'[f]({n()})', '', '```'],
            lambda: [f'Önce [x]({m()})', '```', f'[f]({n()})', '```', f'sonra [y]({m()})'],
            lambda: ['```a`b', f'[f]({n()})'],
            # The same line inside a fence and outside: it is rewritten nowhere.
            lambda: (lambda same: ['```', same, '```', '', 'Ayraç.', '', same])(f'[d]({n()})'),
        ]
        unsure = [  # constructs this change gives up on for the whole document
            lambda: ['> ```', f'> [f]({n()})', '> ```'],
            lambda: ['- madde', '', '  ```', f'  [f]({n()})', '  ```'],
            lambda: ['  ```', f'[f]({n()})', '  ```'],
            # `%%` and `$$` toggle: from the first one to the end of the file nothing is rewritten.
            lambda: ['$$', f'[a]({n()})', '$$'],
            lambda: ['$$', '', f'[a]({n()})', '', '$$'],
            lambda: [f'%%[a]({n()})%%'],
            lambda: ['%%', '', f'[a]({n()})', '', '%%'],
            lambda: ['<div>', '```', '</div>', f'[f]({n()})'],
            lambda: [f'Satır\rdevam [a]({m()})'],
            # The list item ends at the unindented line and closes its fence; the next ``` opens one.
            lambda: ['- madde', '  ```', f'  [f]({n()})', f'Ayraç [x]({m()})', '```', '', f'[g]({n()})', '', '```'],
            # Inside an HTML block ``` is not a fence, so the later ``` opens one.
            lambda: ['<div>', '```', '</div>', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            # Inside a comment ``` is not a fence either.
            lambda: ['<!--', '', '```', '', '-->', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            lambda: ['%%', '', '```', '', '%%', '', f'Ayraç [x]({m()})', '', '```', '', f'[g]({n()})', '', '```'],
            # A bare CR ends a line: the ``` after it opens a fence.
            lambda: ['Satır\r```', '', f'[g]({n()})', '', '```'],
        ]
        kind = rng.random()
        if kind < 0.45:
            return rng.choice(plain)()
        if kind < 0.93:
            return rng.choice(risky)()
        self.clean = False
        return rng.choice(unsure)()

    def build(self, newline):
        rng = self.rng
        blocks = []
        if rng.random() < 0.2:
            blocks.append(['---', f'link: "[a]({self.dest("n")})"', '---'])
        blocks.extend(self.block() for _ in range(rng.randint(1, 8)))
        tail = rng.random()
        if tail < 0.08:
            blocks.append(['```', f'[f]({self.dest("n")})', '', f'[g]({self.dest("n")})'])
        elif tail < 0.16:
            blocks.append(['<!-- açık', '', f'[f]({self.dest("n")})'])
        elif tail < 0.20:
            self.clean = False
            blocks.append(['%%', '', f'[f]({self.dest("n")})'])
        lines = []
        for block in blocks:
            lines.extend(block + ['', 'Ayraç.', ''])
        return newline.join(lines) + newline


class RelinkTest(unittest.TestCase):
    """Documents built from blocks whose Markdown meaning is known (see Doc).

    Only an inserted '../' before a real '../' or './' link target may differ from the moved lines, every
    rewritten link reaches the same path inside the vault, and a plain paragraph link is rewritten whenever
    the document has no construct that makes it unsure.
    """

    def check(self, seed, newline, folder):
        rng = random.Random(seed)
        depth = len(folder.split('/'))
        doc = Doc(rng, depth)
        source = doc.build(newline)
        lines = compact_module.LINE.findall(source)
        moved = ''.join(line for line in lines if rng.random() < 0.6) if rng.random() < 0.7 else source
        out = compact_module.relink_for_archive(moved, source, folder)
        normalized, rewritten = out, 0
        for token, (kind, inner) in doc.kinds.items():
            if token not in moved:
                continue
            added = '../' + inner
            if added in out and added not in moved:
                self.assertNotEqual(kind, 'n', (seed, inner, moved))
                path = unquote(re.split('[#?]', inner, maxsplit=1)[0])
                live = posixpath.normpath(folder + '/' + path)
                self.assertEqual(posixpath.normpath(folder + '/Arşiv/' + '../' + path), live)
                self.assertFalse(live.startswith('..'), (seed, inner))
                normalized = normalized.replace(added, inner)
                rewritten += 1
            elif kind == 'r' and doc.clean:
                self.fail(('plain link not rewritten', seed, inner, moved))
        self.assertEqual(normalized, moved, seed)
        self.assertTrue(compact_module._relink_variant(out, moved, folder))
        return rewritten

    def test_generated_documents_keep_d1_and_d2(self):
        rewritten = cases = 0
        for seed in range(320):
            for newline, folder in (('\n', '850-Companion'), ('\r\n', 'İş/Companion')):
                with self.subTest(seed=seed, newline=repr(newline)):
                    rewritten += self.check(seed, newline, folder)
                    cases += 1
        self.assertGreaterEqual(cases, 600)
        self.assertGreater(rewritten, 500)

    def assertRelinks(self, source, expected):
        self.assertEqual(compact_module.relink_for_archive(source, source, '850-Companion'), expected, repr(source))

    def test_leading_bom_does_not_hide_a_code_fence_from_the_link_scan(self):
        code = '~~~md\n\n[example](../code.md)\n\n~~~\n\n'
        paragraph = '[plain](../plain.md)\n'
        self.assertEqual(
            compact_module.relink_for_archive(code + paragraph, '\ufeff' + code + paragraph, '850-Companion'),
            code + '[plain](../../plain.md)\n')

    def test_false_opening_of_one_kind_does_not_hide_a_real_one(self):
        for source in (
                'Kod: `<!--`\n\n<pre>\n`-->`\n\n[plan](../Projeler/Plan.md)\n',
                'Fiyat `$$` kodu\n<!--\n`$$`\n\n[plan](../Projeler/Plan.md)\n\n-->\n',
                'Fiyat `$$` kodu\n\n<pre>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
                '`$$`\n\n<script>\n`$$`\n\n[plan](../Projeler/Plan.md)\n',
                'Yorum için `%%` yaz.\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
                '---\nt: "50%%"\n---\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n',
                'Metin.\n\n    %%\n\n%%\n\n[plan](../Projeler/Plan.md)\n\n%%\n'):
            for text in (source, source.replace('\n', '\r\n')):
                self.assertRelinks(text, text)

    def test_only_a_plain_link_destination_inside_the_vault_is_rewritten(self):
        self.assertRelinks('[bare](bare.md "örnek [x](./local.md)") [dot](./real.md "örnek [y](../parent.md)")\n',
                           '[bare](bare.md "örnek [x](./local.md)") [dot](.././real.md "örnek [y](../parent.md)")\n')
        outside = '[x](./../../outside.md) [y](<./%2e%2e/%2e%2e/out.md>) [z](./a%5Cb.md) [ok](./here.md)\n'
        self.assertRelinks(outside, outside.replace('](./here.md)', '](.././here.md)'))
        # A lazy quote continuation is not a plain paragraph.
        for newline in ('\n', '\r\n'):
            for start in ('> Quote', '- > Quote', '1. > Quote'):
                source = newline.join((start, '[quoted](./example.md)', '', '[plain](./here.md)', ''))
                self.assertRelinks(source, source.replace('](./here.md)', '](.././here.md)'))

    def test_large_adversarial_input_stays_fast(self):
        size = 1 << 19
        for unit in ('[', '[a](', '](../', '[a](../', '<!--', '`', '- ', '$$', '%%', '> ```\n', '```\n',
                     '[a](../b)\n', '[a](./b)\n', '[a](./', '\n', ' ', '1. 1. ', '![',
                     '[a](' + ' ' * (size - 6) + 'x\n'):
            text = (unit * (size // len(unit) + 1))[:size]
            text += '\n[a](../b)\n'  # a payload without '](' would skip the scan
            # Linear scans take well under a second; a quadratic one goes far beyond 5 s.
            for last_try in (False, True):
                started = time.perf_counter()
                compact_module.relink_for_archive(text, text, '850-Companion')
                took = time.perf_counter() - started
                if took < 5.0:
                    break
                self.assertFalse(last_try, (unit[:20], took))


if __name__ == '__main__':
    unittest.main()
