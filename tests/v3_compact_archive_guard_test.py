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


class ArchiveScanTest(Base):
    """One archive line full of record prefixes is scanned once, not once per prefix."""

    PREFIX = '<!-- beyin-compact-v1: {'

    def test_crafted_archive_line_does_not_stall_compaction(self):
        self.write(self.last, cards())
        line = self.PREFIX * (1024 * 1024 // len(self.PREFIX))
        self.write(self.archive, '---\n{"kind": "note", "visibility": "private"}\n---\n# Arşiv\n\n' + line + '\n')
        started = time.monotonic()
        report = self.compact()['files']['Last-Session.md']
        elapsed = time.monotonic() - started
        self.assertEqual(report['status'], 'compacted')
        self.assertLess(elapsed, 8.0, 'a 1 MiB line must cost a linear scan')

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
