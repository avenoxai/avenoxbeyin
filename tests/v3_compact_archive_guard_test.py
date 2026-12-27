"""Compaction destinations keep their promises: the archive is private, its record scan is linear,
a save that lands while the move is being written is never overwritten, and an open item carried
out of a local-only Last-Session honours the vault's .beyin-remote.json path policy too.

Synthetic vaults and independent state only.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest import mock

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
THREADS = '# Threads\n\n## Active Threads\n### Örnek konu\n**Durum:** sürüyor.\n\n## Closed Threads\n### Eski konu\nbitti\n'
PRIVATE = '---\n{"visibility": "private"}\n---\n'
# The pre-fix header pattern, kept here only as the reference the linear scan must agree with.
REFERENCE_HEADER = re.compile(r'<!-- beyin-compact-v1: (\{[^\n]+\}) -->\r?\n')
# Work on archive text that is not a verified record, beyond a few times the archive's own length.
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


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='compact-archive-guard-')
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name).resolve() / 'vault'
        self.directory = self.vault / COMPANION
        self.directory.mkdir(parents=True)
        self.state = Path(tmp.name).resolve() / 'state'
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


class ArchivePrivacyTest(Base):
    """An existing archive receives moved text only while it is `visibility: private`."""

    def test_existing_archive_without_private_visibility_receives_nothing(self):
        text = cards(PRIVATE)
        self.write(self.last, text)
        planted = '---\n{"kind": "note", "title": "Arşiv"}\n---\n# Arşiv\n\nönceki metin\n'
        self.write(self.archive, planted)
        result = self.compact()
        report = result['files']['Last-Session.md']
        self.assertEqual(result['status'], 'needs_attention')
        self.assertEqual(report['status'], 'needs_attention')
        self.assertIn('private', report['reason'])
        self.assertEqual(self.archive.read_text(encoding='utf-8'), planted, 'nothing appended')
        self.assertEqual(self.last.read_text(encoding='utf-8'), text, 'the cards stay live')
        self.assertFalse(self.ledger.exists())
        self.assertFalse(self.threads.exists())

    def test_archive_without_front_matter_or_public_is_refused(self):
        for planted in ('# Arşiv\n\neski\n', '---\n{"visibility": "public"}\n---\n# Arşiv\n',
                        '---\n{"visibility": "internal"}\n---\n# Arşiv\n'):
            with self.subTest(planted=planted):
                self.write(self.last, cards())
                self.write(self.archive, planted)
                report = self.compact()['files']['Last-Session.md']
                self.assertEqual(report['status'], 'needs_attention')
                self.assertEqual(self.archive.read_text(encoding='utf-8'), planted)

    def test_private_existing_archive_still_receives_moves(self):
        self.write(self.last, cards(PRIVATE))
        head = '---\n{"kind": "note", "visibility": "private", "title": "eski"}\n---\n# eski\n'
        self.write(self.archive, head)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        archive = self.archive.read_text(encoding='utf-8')
        self.assertTrue(archive.startswith(head))
        self.assertIn('PRIVATE_MOVED_D', archive)

    def test_private_by_alias_or_quoted_conflict_in_the_body_still_counts(self):
        quoted = '<<<<<<< HEAD\nbir\n=======\niki\n>>>>>>> diğer\n'
        for head in ('---\n{"private": true}\n---\n# eski\n',
                     '---\n{"visibility": "private"}\n---\n# eski\n' + quoted):
            with self.subTest(head=head):
                self.write(self.last, cards(PRIVATE))
                self.write(self.archive, head)
                report = self.compact()['files']['Last-Session.md']
                self.assertEqual(report['status'], 'compacted')
                self.assertTrue(self.archive.read_text(encoding='utf-8').startswith(head))

    def test_new_archive_is_created_private(self):
        self.write(self.last, cards(PRIVATE))
        self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')
        self.assertTrue(compact_module._archive_private(self.archive.read_text(encoding='utf-8')))

    def test_a_retry_does_not_reuse_an_archive_that_is_no_longer_private(self):
        text = cards(PRIVATE)
        self.write(self.last, text)
        # The live write fails after the archive commit: the cards stay live, the move is committed.
        real = compact_module._write

        def crash_on_live(path, text):
            if path.name == 'Last-Session.md':
                raise OSError('live write crash')
            return real(path, text)

        with mock.patch.object(compact_module, '_write', crash_on_live), self.assertRaises(OSError):
            self.compact()
        self.assertEqual(self.last.read_text(encoding='utf-8'), text)
        committed = self.archive.read_text(encoding='utf-8')
        self.assertIn('PRIVATE_MOVED_D', committed)
        widened = committed.replace('"visibility": "private"', '"visibility": "internal"', 1)
        self.write(self.archive, widened)
        report = self.compact(now=NEXT_MONTH)['files']['Last-Session.md']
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
        real = compact_module._write

        def held(path, text):
            if path == self.last:
                raise PermissionError(13, 'Access is denied', '.beyin-note-x.tmp')
            return real(path, text)

        before = self.last.read_bytes()
        with mock.patch.object(compact_module, '_write', held):
            result = self.compact()
        report = result['files']['Last-Session.md']
        self.assertEqual((result['status'], report['status']), ('needs_attention', 'needs_attention'))
        self.assertIn('Access is denied', report['reason'])
        self.assertNotIn('.tmp', report['reason'])
        self.assertEqual(self.last.read_bytes(), before, 'the cards stay live')
        self.assertEqual(result['files']['Threads.md']['status'], 'compacted')
        self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')
        archived = self.archive.read_text(encoding='utf-8')
        self.assertEqual(archived.count('<!-- beyin-compact-v1: {"kind": "move"'), 1, 'the retry reuses the copy')

    def test_an_unreadable_file_or_archive_keeps_the_report_of_the_other_file(self):
        self.write(self.archive, PRIVATE + '# Arşiv\n')
        real = Path.read_bytes
        for held in (self.last, self.archive):
            with self.subTest(held=held.name):
                self.write(self.threads, PRIVATE + self.THREADS_LONG)
                before = self.last.read_bytes()

                def read_bytes(path):
                    if path == held:
                        raise PermissionError(13, 'Permission denied', str(path))
                    return real(path)

                with mock.patch.object(Path, 'read_bytes', read_bytes):
                    result = self.compact()
                self.assertEqual(result['files']['Last-Session.md']['status'], 'needs_attention')
                self.assertIn('Permission denied', result['files']['Last-Session.md']['reason'])
                self.assertEqual(self.last.read_bytes(), before)
                self.assertEqual(result['files']['Threads.md']['status'], 'compacted')


    def test_a_file_held_after_planning_keeps_the_report_of_the_other_file(self):
        real = Path.read_bytes
        for refused in (2, 3, 4):  # before the archive write, right after it, before the live write
            with self.subTest(refused=refused):
                self.archive.unlink(missing_ok=True)
                self.write(self.last, cards(PRIVATE))
                self.write(self.threads, PRIVATE + self.THREADS_LONG)
                before, reads = self.last.read_bytes(), []

                def read_bytes(path):
                    if path == self.last:
                        reads.append(path)
                        if len(reads) == refused:
                            raise PermissionError(13, 'Permission denied', str(path))
                    return real(path)

                with mock.patch.object(Path, 'read_bytes', read_bytes):
                    result = self.compact()
                self.assertGreaterEqual(len(reads), refused)
                self.assertEqual(result['files']['Last-Session.md']['status'], 'conflict')
                self.assertEqual(self.last.read_bytes(), before)
                self.assertFalse(self.archive.exists(), 'the undone move leaves no archive behind')
                self.assertEqual(result['files']['Threads.md']['status'], 'compacted')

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
        self.assertEqual(result['files']['Last-Session.md']['status'], 'conflict')
        self.assertEqual(self.archive.read_bytes(), other.encode('utf-8'))
        self.assertEqual(self.last.read_bytes(), before)

    def test_a_refused_backup_is_not_reported_as_written(self):
        self.write(self.last, PRIVATE + '# Son oturum\n\nTek uzun metin.\n' + FILLER * 40 + '\n')
        real = compact_module._write

        def held(path, text):
            if path == self.archive:
                raise PermissionError(13, 'Access is denied')
            return real(path, text)

        with mock.patch.object(compact_module, '_write', held):
            report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'needs_attention')
        self.assertFalse({'backup', 'backup_format', 'backup_archive'} & set(report), report)


class ArchiveScanTest(Base):
    """One archive line full of record prefixes is scanned once, not once per prefix.

    Time limits are processor time: on Windows, opening a file that was just written can
    wait for seconds (a virus scanner, a busy disk), and that says nothing about the scan.
    """

    PREFIX = '<!-- beyin-compact-v1: {'

    def test_crafted_archive_line_does_not_stall_compaction(self):
        self.write(self.last, cards())
        line = self.PREFIX * (1024 * 1024 // len(self.PREFIX))
        self.write(self.archive, '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\n' + line + '\n')
        started = time.process_time()
        report = self.compact()['files']['Last-Session.md']
        elapsed = time.process_time() - started
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(elapsed, 8.0, 'a 1 MiB line must cost a linear scan')

    def archive_of(self, body):
        text = '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\n' + body
        self.write(self.archive, text)
        return len(text)

    def compact_counting_hashes(self):
        """Report of a compaction plus the characters it hashed, total and in its largest text."""
        real, hashed = compact_module._hash, []

        def counting(text):
            hashed.append(len(text))
            return real(text)

        with mock.patch.object(compact_module, '_hash', counting):
            started = time.process_time()
            report = self.compact()['files']['Last-Session.md']
            elapsed = time.process_time() - started
        return report, elapsed, sum(hashed), max(hashed)

    def test_headers_that_never_verify_do_not_stall_compaction(self):
        # Well-formed header lines with an unreachable length: each one alone used to scan
        # the rest of the archive for a newline-converted closing.
        self.write(self.last, cards())
        header = '<!-- beyin-compact-v1: {"chars": 999999999, "sha256": "%s"} -->\n' % ('0' * 64)
        length = self.archive_of(header * (512 * 1024 // len(header)))
        # Count the span each newline-converted lookup may scan, not the wall clock.
        real, scanned = compact_module._newline_equivalent_record, []

        def counting(content, start, size, digest):
            end = min(len(content), start + 2 * size + 2 + len(compact_module.RECORD_END))
            scanned.append(max(0, end - start))
            return real(content, start, size, digest)

        with mock.patch.object(compact_module, '_newline_equivalent_record', counting):
            started = time.process_time()
            report = self.compact()['files']['Last-Session.md']
            elapsed = time.process_time() - started
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(sum(scanned), WORK_FLOOR + 16 * length,
                        'unverified headers must share one linear budget per archive')
        self.assertLess(elapsed, 8.0)

    def test_headers_aimed_at_one_closing_do_not_hash_the_archive_once_each(self):
        # Every header's length ends exactly at the one closing line, with a wrong digest:
        # each one alone used to copy and hash the rest of the archive.
        self.write(self.last, cards())
        line = '<!-- beyin-compact-v1: {"chars": %-10d, "sha256": "' + '0' * 64 + '"} -->\n'
        width, count = len(line % 0), 256 * 1024 // len(line % 0)
        closing = count * width
        body = ''.join(line % (closing - (index + 1) * width) for index in range(count))
        length = self.archive_of(body + '\n' + compact_module.RECORD_END + '\n')
        report, elapsed, total, _ = self.compact_counting_hashes()
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(total, WORK_FLOOR + 16 * length,
                        'failed record checks must not hash the archive once per header')
        self.assertLess(elapsed, 8.0)

    def oversized_card(self):
        """A Last-Session with nothing to move: compaction backs the whole text up and first
        looks for an existing copy of exactly that text in the archive."""
        text = '# Son oturum\n\n' + card(24, 18, 'a0000001', 'ONLY_CARD') + FILLER * 20
        self.write(self.last, text)
        return text

    def delta(self, base, identity, parts):
        source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
        payload = '{"base": "%s", "parts": [%s]}' % (compact_module._hash(base), ', '.join(parts))
        return compact_module._record('delta', source, identity, payload, '\n')

    def full(self, base):
        source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
        return compact_module._record('full', source, compact_module._hash(base), base, '\n')

    def test_delta_records_cannot_multiply_their_base(self):
        # Delta records that claim the backup's identity may rebuild only a bounded amount of
        # text per archive: one delta repeating its base, then many deltas each rebuilding it.
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        whole = '[0, %d]' % len(base)
        length = self.archive_of(self.full(base) + self.delta(base, wanted, [whole] * 300)
                                 + ''.join(self.delta(base, wanted, [whole, '"%d"' % salt]) for salt in range(200)))
        report, _, total, largest = self.compact_counting_hashes()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(largest, WORK_FLOOR, 'one delta rebuilt many copies of its base')
        self.assertLess(total, WORK_FLOOR + 16 * length, 'deltas rebuilt without a bound')
        # The offline recovery tool rebuilds every delta, but none longer than its base and payload.
        real, hashed = compact_module._hash, []
        with mock.patch.object(compact_module, '_hash', lambda text: hashed.append(len(text)) or real(text)):
            source = compact_module._source(self.directory, 'Last-Session.md', self.vault)
            compact_module._records(self.full(base) + self.delta(base, wanted, [whole] * 300), source, restore=None)
        self.assertLess(max(hashed), 4 * len(base), 'the recovery path rebuilt many copies of a base')

    def compact_counting_copies(self):
        """Report of a compaction plus the characters copied out of delta bases, refused deltas included."""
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
            report = self.compact()['files']['Last-Session.md']
        return report, sum(copied)

    def test_deltas_refused_while_built_cost_nothing_or_are_charged(self):
        # Delta records that claim the backup's identity and go over their size bound only at a
        # later slice: each one used to copy most of its base first and was never charged for it.
        wanted = compact_module._hash(self.oversized_card())
        base = 'x' * (128 * 1024)
        almost = '[0, %d]' % (len(base) - 1)
        length = self.archive_of(self.full(base) + ''.join(
            self.delta(base, wanted, [almost, almost, '"%d"' % salt]) for salt in range(2000)))
        report, copied = self.compact_counting_copies()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'written'))
        self.assertLess(copied, WORK_FLOOR + 16 * length, 'refused deltas copied their base once each')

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
        report, _, total, _ = self.compact_counting_hashes()
        self.assertEqual((report['status'], report['backup']), ('needs_rewrite', 'exists'))
        self.assertLess(total, 40 * len(text), 'deltas of other versions were rebuilt too')

    def test_budget_never_drops_records_of_a_real_archive(self):
        # Damaged copies (edited payloads, a newline conversion) cost their own length only, so
        # every intact record after them is still found; a record before hostile lines stays too.
        source = 's.md'
        damaged = ''.join(compact_module._record('move', source, 'old%d' % i, 'kayıt ' * 400 + str(i), '\n')
                          .replace('kayıt', 'KAYIT', 1) for i in range(200))
        converted = compact_module._record('move', source, 'crlf', 'satır\nsatır\n', '\n').replace('\n', '\r\n')
        intact = compact_module._record('move', source, 'kept', 'sonuç', '\n')
        moves, _, _, _ = compact_module._records(damaged + converted + intact, source)
        self.assertEqual(sorted(moves), ['crlf', 'kept'])
        header = '<!-- beyin-compact-v1: {"chars": 999999999, "sha256": "%s"} -->\n' % ('0' * 64)
        moves, _, _, _ = compact_module._records(intact + header * 20000, source)
        self.assertEqual(moves, {'kept': 'sonuç'})
        # The offline recovery tool still rebuilds every delta of a month, however many.
        base = 'satır\n' * 2000
        full = compact_module._record('full', source, compact_module._hash(base), base, '\n')
        versions = [base + 'ek %d\n' % i for i in range(40)]
        deltas = ''.join(compact_module._record(
            'delta', source, compact_module._hash(text), json.dumps(
                {'base': compact_module._hash(base), 'parts': [[0, len(base)], 'ek %d\n' % i]}), '\n')
            for i, text in enumerate(versions))
        _, restored, _, _ = compact_module._records(full + deltas, source, restore=None)
        self.assertEqual(len(restored), 41)
        # A delta whose identity is not a string is skipped, never a crash.
        odd = compact_module._record('delta', source, 'x', '{}', '\n').replace('"id": "x"', '"id": ["x"]')
        for restore in (None, (), ('x',)):
            self.assertEqual(compact_module._records(full + odd, source, restore)[1].keys(), {compact_module._hash(base)})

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


class CrossMonthRetryTest(unittest.TestCase):
    """A retry in a later month still finds the delta backup the crashed run committed."""

    def test_a_cross_month_retry_reuses_its_delta_backup(self):
        october = datetime(2026, 10, 20, 12, tzinfo=timezone.utc)
        november = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        active = '# Threads\n\n## Active Threads\n### Örnek konu\n' + 'Çözülmemiş örnek ayrıntı burada duruyor.\n' * 320
        closed = '\n## Closed Threads\n### Eski konu\n' + 'kapanmış ayrıntı satırı.\n' * 40
        tmp = tempfile.TemporaryDirectory(prefix='compact-archive-retry-')
        self.addCleanup(tmp.cleanup)
        vault = Path(tmp.name).resolve() / 'vault'
        target = vault / COMPANION
        target.mkdir(parents=True)
        state = Path(tmp.name).resolve() / 'state'
        live = target / 'Threads.md'
        live.write_bytes(active.encode('utf-8'))
        first = compact_module.compact(vault, state, now=october)['files']['Threads.md']
        self.assertEqual((first['status'], first.get('backup'), first.get('backup_format')),
                         ('needs_rewrite', 'written', 'full'))
        live.write_bytes((active + closed).encode('utf-8'))
        real = compact_module._write

        def crash_on_live(path, text):
            if Path(path).name == 'Threads.md':
                raise OSError('live write crash')
            return real(path, text)

        with mock.patch.object(compact_module, '_write', crash_on_live), self.assertRaises(OSError):
            compact_module.compact(vault, state, now=october)
        archives = target / 'Arşiv'
        self.assertIn('"kind": "delta"', (archives / 'Threads-2026-10.md').read_text(encoding='utf-8'))
        retry = compact_module.compact(vault, state, now=november)['files']['Threads.md']
        self.assertEqual((retry['backup'], retry['backup_archive']),
                         ('exists', f'{COMPANION}/Arşiv/Threads-2026-10.md'))
        self.assertFalse((archives / 'Threads-2026-11.md').exists(), 'no redundant copy in a new month')


class LateSaveTest(Base):
    """A save that lands after the archive check, while the ledger or Threads.md is written, is kept."""

    def test_save_during_decision_ledger_write_is_not_overwritten(self):
        text = cards()
        self.write(self.last, text)
        edited = text + 'SAVED_DURING_COMPACTION\n'
        real = compact_module._record_decisions

        def ledger_then_save(*args, **kwargs):
            count = real(*args, **kwargs)
            self.write(self.last, edited)
            return count

        with mock.patch.object(compact_module, '_record_decisions', ledger_then_save):
            result = self.compact()
        self.assertEqual(result['status'], 'conflict')
        self.assertEqual(self.last.read_text(encoding='utf-8'), edited, 'the save survives')
        self.assertFalse(self.archive.exists(), 'this run\'s archive append is rolled back')
        self.assertFalse(self.ledger.exists(), 'this run\'s ledger append is rolled back')
        # The next run moves the saved text along with the cards; nothing is lost.
        self.assertEqual(self.compact()['status'], 'compacted')
        self.assertIn('SAVED_DURING_COMPACTION', self.archive.read_text(encoding='utf-8'), 'moved with its card')
        self.assertEqual(self.ledger.read_text(encoding='utf-8').count('DECISION_B'), 1)

    def test_rollback_keeps_an_existing_ledger_and_archive(self):
        text = cards()
        self.write(self.last, text)
        ledger = ('---\n{"kind": "note", "visibility": "internal", "remote_allowed": false, "title": "Kararlar"}\n'
                  '---\n# Kararlar\n\neski karar\n')
        archive = '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\neski\n'
        self.write(self.ledger, ledger)
        self.write(self.archive, archive)
        edited = text.replace('NEWEST_CARD', 'NEWEST_CARD_EDITED')
        real = compact_module._record_decisions

        def ledger_then_save(*args, **kwargs):
            count = real(*args, **kwargs)
            self.write(self.last, edited)
            return count

        with mock.patch.object(compact_module, '_record_decisions', ledger_then_save):
            self.assertEqual(self.compact()['status'], 'conflict')
        self.assertEqual(self.last.read_text(encoding='utf-8'), edited)
        self.assertEqual(self.ledger.read_text(encoding='utf-8'), ledger)
        self.assertEqual(self.archive.read_text(encoding='utf-8'), archive)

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
        text = cards()
        self.write(self.last, text)
        self.write(self.threads, THREADS)
        edited = text + 'SAVED_DURING_CARRY\n'
        real = compact_module._carry_open_items

        def carry_then_save(*args, **kwargs):
            count = real(*args, **kwargs)
            self.write(self.last, edited)
            return count

        with mock.patch.object(compact_module, '_carry_open_items', carry_then_save):
            self.assertEqual(self.compact()['status'], 'conflict')
        self.assertEqual(self.last.read_text(encoding='utf-8'), edited)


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
        self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')
        archive = self.archive.read_text(encoding='utf-8')
        start = archive.index('## ', archive.index('---', 4))
        conflicted = (archive[:start] + '<<<<<<< HEAD\n' + archive[start:] + '=======\n' +
                      archive[start:].replace('b0000002', 'e0000005') + '>>>>>>> b\n')
        self.write(self.archive, conflicted)
        live = cards().replace('PRIVATE_MOVED', 'LATER')
        self.write(self.last, live)
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'needs_attention', report)
        self.assertIn('conflict markers in the archive', report['reason'])
        self.assertEqual(self.last.read_bytes(), live.encode('utf-8'))
        self.assertEqual(self.archive.read_bytes(), conflicted.encode('utf-8'))
        self.write(self.archive, archive)  # resolved
        self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')

    def test_a_retry_does_not_count_on_a_copy_in_a_conflicted_archive(self):
        # The archive was written, the live file was not; before the retry a pull left that archive in conflict.
        self.write(self.last, cards())
        self.assertEqual(self.compact()['files']['Last-Session.md']['status'], 'compacted')
        archive = self.archive.read_text(encoding='utf-8')
        start = archive.index('## ', archive.index('---', 4))
        for quoted in ('', '<<<<<<< alıntı\n'):  # also when the last record quotes a marker of its own
            with self.subTest(quoted=quoted):
                body = archive[start:].rstrip('\n') + '\n' + quoted
                self.write(self.archive, archive[:start] + '<<<<<<< HEAD\nöbür bilgisayar\n=======\n' + body + '>>>>>>> b\n')
                self.write(self.last, cards())
                later = self.archive.with_name('Last-Session-2026-10.md')
                self.write(later, PRIVATE + '# Arşiv\n')
                self.assertEqual(self.compact(now=NEXT_MONTH)['files']['Last-Session.md']['status'], 'compacted')
                self.assertNotIn('PRIVATE_MOVED_D', self.last.read_text(encoding='utf-8'))
                self.assertIn('PRIVATE_MOVED_D', later.read_text(encoding='utf-8'))

    def test_a_lone_separator_line_does_not_stop_the_move(self):
        self.write(self.threads, THREADS + ('### 2026-09-01 eski\n' + FILLER * 20 + '\n') * 8 + 'Başlık\n=======\n')
        self.assertEqual(self.compact()['files']['Threads.md']['status'], 'compacted')


class CarryPathPolicyTest(Base):
    """`.beyin-remote.json` keeps a file local by path; the open-item carry must see that too."""

    def policy(self, data):
        self.write(self.vault / '.beyin-remote.json', data if isinstance(data, str) else json.dumps(data))

    def test_policy_local_last_session_does_not_feed_a_remote_allowed_threads(self):
        self.write(self.last, cards())
        self.write(self.threads, THREADS)
        self.policy({'local_only_files': [f'{COMPANION}/Last-Session.md']})
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn('open_items_carried', report)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)
        self.assertIn('OPEN_B', self.archive.read_text(encoding='utf-8'), 'the card itself still moves')

    def test_policy_match_is_case_and_turkish_i_insensitive(self):
        self.write(self.last, cards())
        self.write(self.threads, THREADS)
        self.policy({'local_only_files': [f'{COMPANION}/LAST-SESSİON.MD']})
        self.assertNotIn('open_items_carried', self.compact()['files']['Last-Session.md'])
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)

    def test_invalid_policy_carries_nothing(self):
        self.write(self.last, cards())
        self.write(self.threads, THREADS)
        self.policy('{"local_only_files": "not a list"}')
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['status'], 'compacted')
        self.assertNotIn('open_items_carried', report)
        self.assertEqual(self.threads.read_text(encoding='utf-8'), THREADS)

    def test_a_policy_local_threads_still_receives_the_item(self):
        self.write(self.last, cards())
        self.write(self.threads, THREADS)
        self.policy({'local_only_folders': [COMPANION]})
        report = self.compact()['files']['Last-Session.md']
        self.assertEqual(report['open_items_carried'], 1)
        self.assertIn('OPEN_B', self.threads.read_text(encoding='utf-8'))

    def test_front_matter_local_source_and_policy_local_threads(self):
        self.write(self.last, cards('---\n{"remote_allowed": false}\n---\n'))
        self.write(self.threads, THREADS)
        self.policy({'local_only_files': [f'{COMPANION}/Threads.md']})
        self.assertEqual(self.compact()['files']['Last-Session.md']['open_items_carried'], 1)

    def test_unrelated_policy_keeps_the_carry(self):
        self.write(self.last, cards())
        self.write(self.threads, THREADS)
        self.policy({'local_only_folders': ['Özel']})
        self.assertEqual(self.compact()['files']['Last-Session.md']['open_items_carried'], 1)


if __name__ == '__main__':
    unittest.main()
