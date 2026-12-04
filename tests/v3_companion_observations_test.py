"""Approved observations in the session opening, pending ones only as a count (Refs #94).

The user's approved decision notes under notes/gozlemler/ (kind: inference, validity: current,
approved_at, observation_of) open every session as one-line readings, newest approval first, at
most 8 lines and 800 characters. A pending observation of state/observations.jsonl shows only
as a number, a rejected one never. The opening and doctor read the ledger and the notes and
write nothing. Synthetic vaults only; the notes go through the real note writer and sync.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ, inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
import beyin_v3_observations as observations
from beyin_v3_sync import SyncEngine

_spec = importlib.util.spec_from_file_location('beyin_entry_observations', ROOT / 'scripts/beyin_entry.py')
entry = importlib.util.module_from_spec(_spec)
sys.modules['beyin_entry_observations'] = entry
_spec.loader.exec_module(entry)

COMPANION = '🔮 850-Companion'
SESSION = hashlib.sha256(b'synthetic-observation-session').hexdigest()[:24]
HEADER = 'Kullanıcı hakkında onaylı gözlemler'
COUNT = 'Onay bekleyen gözlem: {} (`beyin.py observation list`).\n'
PENDING_TEXT = 'PENDING_TEXT_CANARY likes long reports'
PENDING_QUOTE = 'PENDING_QUOTE_CANARY give me every detail'
REJECTED_TEXT = 'REJECTED_TEXT_CANARY wants emoji'
REJECTED_QUOTE = 'REJECTED_QUOTE_CANARY add more emoji'
NOTES = {
    'Core.md': '# Core\nKimlik notu.\n',
    'Kurallar.md': '# Kurallar\n- Genel kural bir.\n',
    'Last-Session.md': '## 2026-11-01 10:00 · etiket · abcd1234\nDevir kartı.\n',
    'Threads.md': '## Active Threads\n### Thread: T1\n**Status:** active\n',
    'Journal.md': '# Journal\n## 2026-11-01\nNot.\n',
}
RULES = [f'- RULE_{i:02d}: keep this synthetic working rule whole in the opening.' for i in range(60)]
HEAVY = {
    'Core.md': '# Core\n' + 'Identity detail line. ' * 80,
    'Kurallar.md': '# Kurallar\n' + '\n'.join(RULES) + '\n',
    'Last-Session.md': '## 2026-11-01 10:00 · etiket · abcd1234\n' + 'Handoff detail. ' * 90,
    'Threads.md': '## Active Threads\n### Thread: T1\n**Status:** active\n' + 'Thread history. ' * 90,
    'Journal.md': '# Journal\n## 2026-11-01\n' + 'Journal detail. ' * 90,
}
BASE = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)


def block(texts, pending, total=None, at_least=()):
    """The opening's card; at_least names each number the opening's window may have cut."""
    total = len(texts) if total is None else total
    shown = f'en az {total}' if 'approved' in at_least else total
    head = f'{HEADER} ({shown}):\n' + ''.join(f'- {text}\n' for text in texts) if total else ''
    more = total - len(texts)
    more = f'en az {more}' if more and 'approved' in at_least else more
    return head + (f'(+{more})\n' if more else '') + COUNT.format(
        f'en az {pending}' if 'pending' in at_least else pending)


class ObservationOpeningTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-companion-observations-')
        self.addCleanup(self.tmp.cleanup)
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        self.build(NOTES)

    def build(self, notes):
        root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / COMPANION).mkdir(parents=True)
        for name, body in notes.items():
            (self.vault / COMPANION / name).write_text(body, encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        self.store = runtime.MemoryStore(self.state, self.vault)
        self.addCleanup(self.store.close)
        self.made = 0

    def note(self, text, approved_at=None, rejected=False, **extra):
        """One approval note in the shape `observation approve` writes (or one later withdrawn), at a chosen time."""
        self.made += 1
        # The id observation add gives this reading and quote.
        ident = observations._identity(SESSION, 'tendency', text, f'QUOTE_{self.made} said in session')
        metadata = {'kind': 'inference'}
        if rejected:
            metadata.update(validity='rejected', rejected_reason='The user said no.',
                            rejected_at=BASE.isoformat())
        else:
            metadata.update(validity='current', approved_at=(approved_at or BASE).isoformat())
        metadata.update(observation_type='tendency', observation_of=ident,
                        evidence=[{'session': SESSION, 'quote': f'QUOTE_{self.made} said in session'}],
                        visibility='internal')
        metadata.update(extra)
        source = f'notes/gozlemler/{ident}.md'  # the approval note is named by its id
        self.engine.note_create(source, f'# {text}\n\n{text}\n\nKanıt: "QUOTE_{self.made}"', metadata)
        return source

    def pending(self, count=1):
        for i in range(count):
            observations.add(self.vault, self.state, SESSION, 'reaction',
                             f'{PENDING_TEXT} {i}', f'{PENDING_QUOTE} {i}')

    def opening(self, budget=10000, report=None):
        text = companion.context(self.store, budget, SESSION, 'claude', report=report)
        self.assertLessEqual(len(text), budget)
        return text

    def confirm(self, ident):
        """The code observation list shows beside a row; an approval names it."""
        return {item['id']: item['confirm'] for item in observations.list_items(self.vault, self.state)}[ident]

    def ledger_state(self):
        return {path.name: path.read_bytes() for path in sorted(self.state.glob('observations*'))}

    def state_of(self, text, whole):
        if whole in text:
            return 'whole'
        if HEADER in text or 'Approved reading' in text:
            return 'partial'
        if '\n' + COUNT.format(2) in text:
            return 'count'
        return 'partial' if 'Onay bekleyen' in text else 'none'

    def test_approved_lines_newest_first_with_the_pending_count(self):
        self.note('Prefers short answers', BASE)
        self.note('Works late on Fridays', BASE + timedelta(days=2))
        self.note('Wants plain words', BASE + timedelta(hours=5))
        self.note(REJECTED_TEXT, rejected=True)
        self.pending(2)
        text = self.opening()
        self.assertIn(block(['Works late on Fridays', 'Wants plain words', 'Prefers short answers'], 2), text)
        for canary in (PENDING_TEXT, PENDING_QUOTE, REJECTED_TEXT, REJECTED_QUOTE, 'QUOTE_'):
            self.assertNotIn(canary.split()[0], text)

    def test_eight_lines_and_800_characters_at_most_the_rest_as_a_count(self):
        texts = [f'Short reading number {i:02d}' for i in range(12)]
        for i, text in enumerate(texts):
            self.note(text, BASE + timedelta(minutes=i))
        self.assertIn(block(texts[::-1][:8], 0, total=12), self.opening())
        self.build(NOTES)
        long = [f'LONG_{i} ' + 'w' * 290 for i in range(5)]
        for i, text in enumerate(long):
            self.note(text, BASE + timedelta(minutes=i))
        # Each line is 299 characters: two fit in 800, the third would not.
        self.assertIn(block(long[::-1][:2], 0, total=5), self.opening())

    def test_no_block_without_an_approved_or_pending_observation(self):
        for case in ('empty', 'rejected only'):
            with self.subTest(case=case):
                self.build(NOTES)
                if case == 'rejected only':
                    self.note(REJECTED_TEXT, rejected=True)
                report = {}
                text = self.opening(report=report)
                self.assertNotIn(HEADER, text)
                self.assertNotIn('Onay bekleyen gözlem', text)
                self.assertNotIn('REJECTED_TEXT_CANARY', text)

    def test_pending_alone_is_one_count_line(self):
        self.pending(3)
        text = self.opening()
        self.assertIn('\n' + COUNT.format(3), text)
        self.assertNotIn(HEADER, text)
        self.assertNotIn('PENDING_', text)

    def test_hidden_or_changed_notes_are_not_shown(self):
        shown = self.note('Shown reading', BASE)
        self.note('PRIVATE_CANARY reading', BASE + timedelta(hours=1), visibility='private')
        self.note('UNTRUSTED_CANARY reading', BASE + timedelta(hours=2), trust='untrusted')
        edited = self.note('EDITED_CANARY reading', BASE + timedelta(hours=3))
        (self.vault / 'notes/gozlemler/hand.md').write_text(
            '---\n{"kind": "inference", "validity": "current", "approved_at": "2026-11-25T00:00:00+00:00"}\n---\n'
            '# NO_ID_CANARY reading\n', encoding='utf-8')  # no observation_of: not a decision note
        self.engine.sync()
        (self.vault / edited).write_text((self.vault / edited).read_text(encoding='utf-8') + '\nlater\n',
                                         encoding='utf-8')  # changed after the last sync: not the indexed note
        text = self.opening()
        self.assertIn(block(['Shown reading'], 0), text)
        for canary in ('PRIVATE_CANARY', 'UNTRUSTED_CANARY', 'EDITED_CANARY', 'NO_ID_CANARY'):
            self.assertNotIn(canary, text)
        self.assertTrue(shown)

    def test_a_note_the_trust_gate_hides_takes_no_room_in_any_spelling(self):
        """The window's trust gate is main's (_untrusted): a hidden note whose file grew after the
        last sync costs the shown approval no exact count, whatever the spelling of its marker."""
        for marker in ({'trust': 'untrusted'}, {'trust': 'UNTRUSTED'}, {'status': 'Untrusted'}, {'durum': 'untrusted'}):
            with self.subTest(marker=marker):
                self.build(NOTES)
                self.note('Shown reading', BASE)
                hidden = self.vault / self.note('HIDDEN_CANARY reading', BASE + timedelta(hours=1), **marker)
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
                hidden.write_bytes(hidden.read_bytes() + b'x' * (600 * 1024))
                report = {}
                text = self.opening(report=report)
                self.assertEqual(report['observations'], {'approved': 1, 'pending': 0})
                self.assertIn(block(['Shown reading'], 0), text)
                self.assertNotIn('HIDDEN_CANARY', text)

    def test_budget_pressure_keeps_the_count_line_then_drops_the_block_never_the_rules_first(self):
        self.build(HEAVY)
        for i in range(4):
            self.note(f'Approved reading {i}', BASE + timedelta(hours=i))
        self.note(REJECTED_TEXT, rejected=True)
        self.pending(2)
        whole = block([f'Approved reading {i}' for i in (3, 2, 1, 0)], 2)
        seen = set()
        for budget in range(1000, 24001, 1000):
            with self.subTest(budget=budget):
                report = {}
                text = self.opening(budget, report)
                for canary in ('PENDING_TEXT_CANARY', 'PENDING_QUOTE_CANARY', 'REJECTED_TEXT_CANARY',
                               'REJECTED_QUOTE_CANARY'):
                    self.assertNotIn(canary, text)
                state = self.state_of(text, whole)
                self.assertNotEqual(state, 'partial', text)
                if report['Kurallar.md']['clipped']:
                    # The block yields before the rules: never an approved line beside clipped rules.
                    self.assertNotEqual(state, 'whole')
                seen.add(state)
                # Same session, same budget: a second render gives the same block.
                self.assertEqual(self.state_of(self.opening(budget), whole), state)
        # The block only takes what the companion sources leave, so which smaller states occur
        # depends on that rest; the whole block must occur, a cut one never.
        self.assertIn('whole', seen)
        self.assertLessEqual(seen, {'whole', 'count', 'none'})
        self.assertEqual(companion.observation_view(whole, len(COUNT.format(2)) + 1), '\n' + COUNT.format(2))
        self.assertEqual(companion.observation_view(whole, len(COUNT.format(2))), '')

    def test_the_block_never_costs_the_rules_a_line(self):
        self.build(HEAVY)
        rules = lambda opening: re.findall(r'RULE_\d\d: keep this synthetic working rule whole', opening)
        before = {budget: rules(self.opening(budget)) for budget in range(1000, 24001, 1000)}
        self.pending(1)
        count_only = {budget: rules(self.opening(budget)) for budget in before}
        self.note('Approved reading', BASE)
        with_block = {budget: rules(self.opening(budget)) for budget in before}
        self.assertEqual(count_only, before)
        self.assertEqual(with_block, before)

    def write_note(self, number, text, approved_at, body_extra='', **extra):
        """One approval note file in the shape `observation approve` writes, without a sync."""
        from beyin_v3_sync import render
        folder = self.vault / 'notes/gozlemler'
        folder.mkdir(parents=True, exist_ok=True)
        ident = observations._identity(SESSION, 'tendency', text, f'MANY_QUOTE_{number}')
        metadata = {'kind': 'inference', 'validity': 'current', 'approved_at': approved_at.isoformat(),
                    'observation_type': 'tendency', 'observation_of': ident,
                    'evidence': [{'session': SESSION, 'quote': f'MANY_QUOTE_{number}'}], 'visibility': 'internal'}
        metadata.update(extra)
        path = folder / f'{ident}.md'
        path.write_bytes(render(metadata, f'# {text}\n\n{text}\n\nKanıt: "MANY_QUOTE_{number}"\n{body_extra}')
                         .encode('utf-8'))
        return path

    def test_a_vault_within_the_budget_is_counted_from_the_index_and_reads_each_note_once(self):
        """56 notes (under the 64-note budget): the gates apply before the count, each note is read once."""
        write = self.write_note
        eligible = 40
        for i in range(eligible):
            write(i, f'Reading {i:03d}', BASE + timedelta(minutes=i))
        for i in range(5):
            write(1000 + i, f'Withdrawn {i}', BASE - timedelta(days=1), validity='rejected',
                  rejected_reason='No.', rejected_at=BASE.isoformat())
            write(2000 + i, f'PRIVATE_MANY {i}', BASE - timedelta(days=1), visibility='private')
            write(3000 + i, f'UNTRUSTED_MANY {i}', BASE - timedelta(days=1), trust='untrusted')
        # The newest approval changes on disk after the last sync: neither shown nor counted.
        newest = write(9999, 'EDITED_MANY reading', BASE + timedelta(days=30))
        self.pending(5)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        newest.write_bytes(newest.read_bytes() + b'\nlater\n')
        # Every read of an observation note during one whole opening, with and without a first prompt.
        for query in ('', 'Reading MANY_QUOTE weekly'):
            with self.subTest(query=query):
                report = {}
                with self.counted_reads() as counted:
                    text = companion.context(self.store, 10000, SESSION, 'claude', query=query, report=report)
                reads = counted['notes']
                self.assertEqual(report['observations'], {'approved': eligible, 'pending': 5})
                self.assertIn(block([f'Reading {i:03d}' for i in range(eligible - 1, eligible - 9, -1)], 5,
                                    total=eligible), text)
                for canary in ('EDITED_MANY', 'PRIVATE_MANY', 'UNTRUSTED_MANY', 'Withdrawn', 'MANY_QUOTE_'):
                    self.assertNotIn(canary, text)
                self.assertNotIn('[Related source: notes/gozlemler/', text)  # no reading or quote beside the block
                self.assertLessEqual(len(reads), 64, sorted(reads)[:10])  # the batch, pinned apart from the constant
                self.assertEqual(len(reads), len(set(reads)))  # each note at most once
                self.assertIn(newest.name, reads)  # the freshness check still reads the shown batch

    @contextmanager
    def counted_reads(self, ledger='observations.jsonl'):
        """Every JSON decode (any module) of an observation payload or ledger row, and every byte read
        from the ledger and from observation note files (Path reads and the builtin open)."""
        reads = {name: [] for name in ('payloads', 'payload_bytes', 'ledger_rows', 'ledger_bytes', 'notes', 'note_bytes')}
        loads, read_bytes, path_open, builtin_open = json.loads, Path.read_bytes, Path.open, open

        def counting_loads(value, *args, **kwargs):
            result = loads(value, *args, **kwargs)
            if isinstance(result, dict) and str(result.get('source', '')).startswith('notes/gozlemler/'):
                reads['payloads'].append(result['source'])
                reads['payload_bytes'].append(len(value.encode('utf-8') if isinstance(value, str) else value))
            elif isinstance(result, dict) and {'created_at', 'status', 'quote'} <= set(result):
                reads['ledger_rows'].append(1)
            return result

        def kind(path):
            path = Path(path)
            return 'ledger' if path.name == ledger else 'note' if 'gozlemler' in path.parts else None

        inside = []

        def counting_read_bytes(path):
            inside.append(path)  # Path.read_bytes may open through Path.open: count the read once
            try:
                data = read_bytes(path)
            finally:
                inside.pop()
            if kind(path) == 'ledger':
                reads['ledger_bytes'].append(len(data))
            elif kind(path) == 'note':
                reads['notes'].append(Path(path).name)
                reads['note_bytes'].append(len(data))
            return data

        class Counted:
            def __init__(self, handle, key):
                self.handle, self.key = handle, key

            def read(self, *args):
                data = self.handle.read(*args)
                reads[self.key].append(len(data))
                return data

            def __iter__(self):
                for line in self.handle:
                    reads[self.key].append(len(line))
                    yield line

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.handle.close()

            def __getattr__(self, name):
                return getattr(self.handle, name)

        def wrap(handle, path):
            if inside:
                return handle
            if kind(path) == 'ledger':
                return Counted(handle, 'ledger_bytes')
            if kind(path) == 'note':
                reads['notes'].append(Path(path).name)
                return Counted(handle, 'note_bytes')
            return handle

        with patch('json.loads', counting_loads), patch.object(Path, 'read_bytes', counting_read_bytes), \
                patch.object(Path, 'open', lambda path, *a, **k: wrap(path_open(path, *a, **k), path)), \
                patch.object(runtime, 'open', lambda path, *a, **k: wrap(builtin_open(path, *a, **k), path),
                             create=True):
            yield reads

    def test_a_large_vault_and_ledger_open_the_card_from_the_newest_window_with_bounded_reads(self):
        """The opening reads only the newest 64 records of the index and of the ledger, and at most
        512 KiB of index payload, of note files and of the ledger, whatever their total size. The card
        stays, from that window; a number the window may have cut says "en az", never more than was read."""
        max_notes, max_bytes = 64, 512 * 1024  # pinned apart from the constants
        ledger = 'observations.jsonl'

        def rows(count, quote):
            # Decided rows only grow the ledger; a pending row is added by observation add.
            return [json.dumps({'id': 'o-' + hashlib.sha256(f'old-{i}'.encode()).hexdigest()[:12],
                                'session': SESSION, 'type': 'tendency', 'text': f'Old reading {i}',
                                'quote': quote, 'created_at': BASE.isoformat(),
                                'status': 'rejected', 'note': None, 'reason': 'No.'}) for i in range(count)]

        def append(lines):
            path = self.state / ledger
            old = path.read_bytes() if path.exists() else b''
            path.write_bytes(old + ('\n'.join(lines) + '\n').encode('utf-8'))

        def notes(count, body_extra='', one_by_one=False, first=0):
            for i in range(first, first + count):
                self.write_note(i, f'Reading {i:03d}', BASE + timedelta(minutes=i), body_extra)
                if one_by_one:  # each approval synced on its own, as observation approve does
                    self.assertEqual(self.engine.sync()['status'], 'succeeded')

        def many_notes():
            notes(300)  # older approvals, indexed in one sync
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
            for i in range(10):  # the newest approvals, each synced after them
                self.write_note(5000 + i, f'Newest {i}', BASE + timedelta(days=1, minutes=i))
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
            self.pending(2)

        def big_ledger():
            notes(3)
            append(rows(1000, 'LEDGER_QUOTE ' + 'q' * 480))
            self.assertGreater((self.state / ledger).stat().st_size, max_bytes)
            self.pending(2)

        def long_ledger():
            notes(3)
            # An old pending observation, then 100 small decisions (far under 512 KiB), then a new one:
            # the old one is outside the newest 64 rows, so the count is a lower bound, not its absence.
            observations.add(self.vault, self.state, SESSION, 'reaction', 'OLD_PENDING_TEXT', 'OLD_PENDING_QUOTE')
            append(rows(100, 'LEDGER_QUOTE short'))
            self.assertLess((self.state / ledger).stat().st_size, max_bytes)
            self.pending(1)

        def grown_file():
            notes(2, one_by_one=True)
            self.pending(2)

            def grow():
                # The newest approval's file grows past the budget after the last sync: never read.
                newest = next(path for path in (self.vault / 'notes/gozlemler').iterdir()
                              if b'Reading 001' in path.read_bytes())
                newest.write_bytes(newest.read_bytes() + b'x' * (600 * 1024))
            return grow

        def one_large_note():
            notes(2, one_by_one=True)
            # The newest record alone is larger than the budget: it is left out, the older ones stay.
            self.write_note(2, 'LARGE_CANARY reading', BASE + timedelta(days=1), 'x' * (600 * 1024))
            self.pending(2)

        cases = {
            # case: (setup, newest lines shown, approved, pending, at_least)
            'notes': (many_notes, [f'Newest {i}' for i in range(9, 1, -1)], 64, 2, ['approved']),
            'index bytes': (lambda: (notes(3, 'x' * (200 * 1024), one_by_one=True), self.pending(2)),
                            ['Reading 002', 'Reading 001'], 2, 2, ['approved']),
            'one large note': (one_large_note, ['Reading 001', 'Reading 000'], 2, 2, ['approved']),
            'ledger bytes': (big_ledger, ['Reading 002', 'Reading 001', 'Reading 000'], 3, 2, ['pending']),
            'ledger rows': (long_ledger, ['Reading 002', 'Reading 001', 'Reading 000'], 3, 1, ['pending']),
            'file bytes': (grown_file, ['Reading 000'], 1, 2, ['approved']),
        }
        for case, (setup, lines, approved, pending, at_least) in cases.items():
            with self.subTest(case=case):
                self.build(NOTES)
                later = setup()
                self.assertEqual(self.engine.sync()['status'], 'succeeded')
                if callable(later):
                    later()
                with self.counted_reads(ledger) as reads:
                    companion.observations_block(self.store)  # the observation path of the opening
                # Every decoder and every byte of that path: the newest 64 records of each store and
                # 512 KiB of index payload, of note files and of the ledger, whatever the totals.
                self.assertLessEqual(len(reads['payloads']), max_notes)
                self.assertEqual(len(reads['payloads']), len(set(reads['payloads'])))  # each decoded once
                self.assertLessEqual(sum(reads['payload_bytes']), max_bytes)
                self.assertLessEqual(len(reads['ledger_rows']), max_notes)
                self.assertLessEqual(sum(reads['ledger_bytes']), max_bytes + 1)
                self.assertLessEqual(len(reads['notes']), max_notes)
                self.assertEqual(len(reads['notes']), len(set(reads['notes'])))
                self.assertLessEqual(sum(reads['note_bytes']), max_bytes + 1)
                report = {}
                text = self.opening(report=report)
                # The card, from the window, with honest numbers.
                expected = {'approved': approved, 'pending': pending, 'at_least': at_least}
                self.assertEqual(report['observations'], expected)
                self.assertIn(block(lines, pending, total=approved, at_least=at_least), text)
                for canary in ('MANY_QUOTE_', 'LEDGER_QUOTE', 'OLD_PENDING', 'PENDING_TEXT', 'Old reading', 'LARGE_CANARY'):
                    self.assertNotIn(canary, text)
                if case == 'file bytes':
                    self.assertEqual(len(reads['notes']), 1)  # the grown file is never read
                _, opening = companion.opening_report(self.store, 8000)
                self.assertEqual(opening['observations'], expected)
                human = entry.human_result({'status': 'ok', 'companion_opening': opening}, 'doctor', '3.21.0')
                words = lambda name, value: f'en az {value}' if name in at_least else f'{value}'
                self.assertIn(f'Gözlemler (bilgi): onaylı {words("approved", approved)}, onay bekleyen '
                              f'{words("pending", pending)} (açılış yalnız en yeni 64 kaydı ve 512 KiB okur).',
                              human.splitlines())
        # Within both windows the numbers are exact, with no "en az".
        self.build(NOTES)
        notes(max_notes)
        self.pending(2)
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        report = {}
        self.opening(report=report)
        self.assertEqual(report['observations'], {'approved': max_notes, 'pending': 2})

    def test_a_pending_row_whose_note_is_outside_the_window_is_not_counted_as_pending(self):
        """A pending row whose approval note is indexed but older than the newest 64 records: the
        window cannot tell whether that note carries the row (observation list would call it decided),
        so the row is not counted as pending and the pending number is a lower bound."""
        ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Crash reading', 'Crash quote')['id']
        # The approval note landed, its ledger row did not (a crash between the two writes).
        self.engine.note_create(f'notes/gozlemler/{ident}.md', '# Crash reading\n\nCrash reading\n\nKanıt: "Crash quote"', {
            'kind': 'inference', 'validity': 'current', 'approved_at': (BASE - timedelta(days=1)).isoformat(),
            'observation_type': 'tendency', 'observation_of': ident,
            'evidence': [{'session': SESSION, 'quote': 'Crash quote'}], 'visibility': 'internal'})
        for i in range(64):  # 64 newer approvals, synced after it
            self.write_note(i, f'Reading {i:03d}', BASE + timedelta(minutes=i))
        self.assertEqual(self.engine.sync()['status'], 'succeeded')
        report = {}
        text = self.opening(report=report)
        self.assertEqual(report['observations'], {'approved': 64, 'pending': 0, 'at_least': ['approved', 'pending']})
        self.assertIn(block([f'Reading {i:03d}' for i in range(63, 55, -1)], 0, total=64,
                            at_least=('approved', 'pending')), text)
        self.assertNotIn('Crash', text)
        self.assertEqual(observations.list_items(self.vault, self.state), [])  # list: decided, not pending

    def test_a_note_changed_and_synced_after_the_count_supplies_no_line(self):
        """Astra round 2, finding 5: the line comes from the revision that was checked. A sync that
        changes the note's evidence between the count and the freshness read keeps id and heading,
        but it is not the approval the count checked: no line."""
        source = self.note('Checked reading', BASE)
        counts = observations.opening_counts

        def then_changed(store, *args, **kwargs):
            result = counts(store, *args, **kwargs)
            path = self.vault / source
            path.write_bytes(path.read_bytes().replace(b'QUOTE_1 said in session', b'Other words entirely'))
            self.assertEqual(self.engine.sync()['status'], 'succeeded')
            return result

        with patch.object(observations, 'opening_counts', then_changed):
            text = self.opening()
        self.assertNotIn('Checked reading', text)

    def test_a_ledger_row_with_another_identity_than_its_id_is_not_counted(self):
        """Astra round 2, finding 6: a row whose id is not the one add gives its words (the whole-file
        fold would keep the first row of that id) is no pending observation in the window either."""
        ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Real reading', 'Real quote')['id']
        observations.decide(self.engine, ident, 'reject', reason='No.')
        path = self.state / 'observations.jsonl'
        filler = [json.dumps({'id': observations._identity(SESSION, 'tendency', f'Filler {i}', 'q'),
                              'session': SESSION, 'type': 'tendency', 'text': f'Filler {i}', 'quote': 'q',
                              'created_at': BASE.isoformat(), 'status': 'rejected', 'note': None}) for i in range(70)]
        forged = json.dumps({'id': ident, 'session': SESSION, 'type': 'tendency', 'text': 'Other words',
                             'quote': 'Other quote', 'created_at': BASE.isoformat(), 'status': 'pending', 'note': None})
        path.write_bytes(path.read_bytes() + ('\n'.join(filler + [forged]) + '\n').encode('utf-8'))
        self.assertEqual(observations.list_items(self.vault, self.state), [])  # the whole ledger: nothing pending
        report = {}
        self.opening(report=report)
        self.assertEqual(report['observations'], {'approved': 0, 'pending': 0, 'at_least': ['pending']})

    def test_an_index_without_its_events_table_is_no_count_of_zero(self):
        """Astra round 2, finding 7: only a store that never synced Markdown may count as empty."""
        import sqlite3
        from contextlib import closing
        self.note('Approved reading', BASE)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('DROP TABLE events')
            db.commit()
        with self.assertRaises(sqlite3.OperationalError):
            companion.observations_block(self.store)

    def test_a_ledger_one_byte_over_the_window_is_cut(self):
        """Astra round 2, finding 8: at 512 KiB + 1 bytes the oldest line is outside the window."""
        max_bytes = 512 * 1024
        path = self.state / 'observations.jsonl'
        observations.add(self.vault, self.state, SESSION, 'reaction', 'First pending', 'First quote')
        rows = [json.dumps({'id': observations._identity(SESSION, 'tendency', f'Filler {i}', 'q'),
                            'session': SESSION, 'type': 'tendency', 'text': f'Filler {i}', 'quote': 'q',
                            'created_at': BASE.isoformat(), 'status': 'rejected', 'note': None,
                            'reason': 'r' * 9000}) for i in range(55)]
        data = path.read_bytes() + ('\n'.join(rows) + '\n').encode('utf-8')
        pad = max_bytes + 1 - len(data)
        self.assertGreater(pad, 0)
        rows[-1] = rows[-1].replace('"reason": "', '"reason": "' + 'r' * pad, 1)
        path.write_bytes(path.read_bytes() + ('\n'.join(rows) + '\n').encode('utf-8'))
        self.assertEqual(path.stat().st_size, max_bytes + 1)
        report = {}
        self.opening(report=report)
        self.assertEqual(report['observations'], {'approved': 0, 'pending': 0, 'at_least': ['pending']})

    def test_a_synced_approval_note_with_the_approved_reading_opens_the_card(self):
        """The note of the row's own reading and quote, synced before its ledger row landed (or from
        another device): the card is shown and the row is no longer pending, as observation list says.
        Another heading over the same quote is no approval of this reading (#1237: _approved_note)."""
        from beyin_v3_sync import render
        for case in ('same reading', 'other device', 'decided here', 'crlf', 'other heading', 'other type',
                     'edited elsewhere'):
            with self.subTest(case=case):
                self.build(NOTES)
                ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Reads mail at 7',
                                         'I read mail at 7')['id']
                if case == 'decided here':
                    observations.decide(self.engine, ident, 'approve', confirm=self.confirm(ident))
                elif case == 'crlf':
                    # The same note after a checkout or editor that writes CRLF line ends.
                    path = self.vault / f'notes/gozlemler/{ident}.md'
                    path.parent.mkdir(parents=True)
                    path.write_bytes(render(
                        {'kind': 'inference', 'validity': 'current', 'approved_at': BASE.isoformat(),
                         'observation_type': 'tendency', 'observation_of': ident,
                         'evidence': [{'session': SESSION, 'quote': 'I read mail at 7'}], 'visibility': 'internal'},
                        '# Reads mail at 7\n\nReads mail at 7\n\nKanıt: "I read mail at 7"\n')
                        .replace('\n', '\r\n').encode('utf-8'))
                    self.assertIn(b'\r\n', path.read_bytes())
                    self.assertEqual(self.engine.sync()['status'], 'succeeded')
                else:
                    heading = 'Another reading' if case in ('other heading', 'edited elsewhere') else 'Reads mail at 7'
                    # The bytes observation approve writes, synced in by the note writer.
                    self.engine.note_create(
                        f'notes/gozlemler/{ident}.md',
                        f'# {heading}\n\n{heading}\n\nKanıt: "I read mail at 7"',
                        {'kind': 'inference', 'validity': 'current', 'approved_at': BASE.isoformat(),
                         'observation_type': 'reaction' if case == 'other type' else 'tendency',
                         'observation_of': ident,
                         'evidence': [{'session': SESSION, 'quote': 'I read mail at 7'}], 'visibility': 'internal'})
                if case in ('other device', 'edited elsewhere'):
                    (self.state / 'observations.jsonl').unlink()  # this device never saw the row
                report = {}
                text = self.opening(report=report)
                if case == 'edited elsewhere':
                    # The id binds the approved reading: another heading under it was never approved.
                    self.assertEqual(report['observations'], {'approved': 0, 'pending': 0})
                    self.assertNotIn('Another reading', text)
                elif case in ('other heading', 'other type'):
                    self.assertEqual(report['observations'], {'approved': 0, 'pending': 1})
                    self.assertNotIn(HEADER, text)
                    self.assertIn('\n' + COUNT.format(1), text)
                    self.assertEqual([item['id'] for item in observations.list_items(self.vault, self.state)], [ident])
                else:
                    self.assertEqual(report['observations'], {'approved': 1, 'pending': 0})
                    self.assertIn(block(['Reads mail at 7'], 0), text)
                    self.assertNotIn('I read mail at 7', text)
                    self.assertEqual(observations.list_items(self.vault, self.state), [])

    def test_a_note_with_other_evidence_leaves_the_row_pending_in_the_count(self):
        ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Own reading', 'Own quote')['id']
        self.engine.note_create(f'notes/gozlemler/{ident}.md', '# Other reading', {
            'kind': 'inference', 'validity': 'current', 'approved_at': BASE.isoformat(), 'observation_type': 'tendency',
            'observation_of': ident, 'evidence': [{'session': SESSION, 'quote': 'Words nobody confirmed'}],
            'visibility': 'internal'})
        report = {}
        text = self.opening(report=report)
        # As observation list sees it: the row is still pending (#1102 recovery needs its own evidence),
        # and a note that disagrees with this device's ledger is no approval either.
        self.assertEqual(report['observations'], {'approved': 0, 'pending': 1})
        self.assertNotIn('Other reading', text)
        self.assertEqual([item['id'] for item in observations.list_items(self.vault, self.state)], [ident])

    def test_a_note_of_a_rejected_row_is_no_approval(self):
        ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Said no', 'No quote')['id']
        observations.decide(self.engine, ident, 'reject', reason='Not true.')
        self.engine.note_create(f'notes/gozlemler/{ident}.md', '# Said no', {
            'kind': 'inference', 'validity': 'current', 'approved_at': BASE.isoformat(), 'observation_type': 'tendency',
            'observation_of': ident, 'evidence': [{'session': SESSION, 'quote': 'No quote'}], 'visibility': 'internal'})
        report = {}
        text = self.opening(report=report)
        self.assertEqual(report['observations'], {'approved': 0, 'pending': 0})
        self.assertNotIn('Said no', text)

    def test_a_foreign_record_of_the_same_source_never_supplies_a_line(self):
        import sqlite3
        from contextlib import closing
        source = self.note('Owned reading', BASE)
        raw = (self.vault / source).read_bytes()
        foreign = {'id': '!foreign', 'kind': 'note', 'source': source, 'text': '# FOREIGN_CANARY reading',
                   'title': 'FOREIGN_CANARY', 'source_sha256': hashlib.sha256(raw).hexdigest(),
                   'updated_at': BASE.isoformat(), 'visibility': 'internal'}
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            db.execute('INSERT INTO records (id, payload) VALUES (?, ?)', ('!foreign', json.dumps(foreign)))
            db.commit()
        text = self.opening()
        self.assertNotIn('FOREIGN_CANARY', text)  # never a line of a record that does not own the path
        self.assertIn(block(['Owned reading'], 0), text)  # the owned note's own checked record

    def test_an_index_that_cannot_be_read_is_reported_unavailable_not_zero(self):
        import sqlite3
        self.note('Approved reading', BASE)
        report = {}

        def locked(*args, **kwargs):
            raise sqlite3.OperationalError('database is locked')

        with patch.object(self.store, '_connect', locked):
            try:
                companion.observations_block(self.store)
            except sqlite3.OperationalError:
                pass
            else:
                self.fail('a locked index must not count as zero observations')

    def test_doctor_reports_zero_counts_too(self):
        ro_store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(ro_store.close)
        _, opening = companion.opening_report(ro_store, 8000)
        self.assertEqual(opening['observations'], {'approved': 0, 'pending': 0})
        human = entry.human_result({'status': 'ok', 'companion_opening': opening}, 'doctor', '3.20.0')
        self.assertIn('Gözlemler (bilgi): onaylı 0, onay bekleyen 0.', human.splitlines())

    def test_doctor_reports_both_counts_and_nothing_is_written(self):
        self.note('Prefers short answers', BASE)
        self.note(REJECTED_TEXT, rejected=True)
        self.pending(2)
        # A decision note whose ledger row never landed (a crash between the two writes):
        # list counts it as decided, and so does the opening, without correcting the ledger.
        ident = observations.add(self.vault, self.state, SESSION, 'tendency', 'Crash reading', 'Crash quote')['id']
        observations.decide(self.engine, ident, 'approve', confirm=self.confirm(ident))
        rows = (self.state / 'observations.jsonl').read_text(encoding='utf-8').splitlines()
        (self.state / 'observations.jsonl').write_text('\n'.join(rows[:-1]) + '\n', encoding='utf-8')
        (self.state / 'observations.lock').unlink(missing_ok=True)
        before = self.ledger_state()
        notes_before = {p: p.read_bytes() for p in (self.vault / 'notes/gozlemler').iterdir()}
        ro_store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        self.addCleanup(ro_store.close)
        _, opening = companion.opening_report(ro_store, 8000)
        self.assertEqual(opening['observations'], {'approved': 2, 'pending': 2})
        human = entry.human_result({'status': 'ok', 'companion_opening': opening}, 'doctor', '3.20.0')
        self.assertIn('Gözlemler (bilgi): onaylı 2, onay bekleyen 2.', human.splitlines())
        self.assertIn(COUNT.format(2), self.opening())
        self.assertEqual(self.ledger_state(), before)
        self.assertEqual({p: p.read_bytes() for p in (self.vault / 'notes/gozlemler').iterdir()}, notes_before)
        self.assertEqual(len(observations.list_items(self.vault, self.state)), 2)  # list agrees

    def test_session_start_hook_delivers_the_block_and_writes_no_ledger_row(self):
        # The real path: observation add, approve and reject, then SessionStart through the hook.
        approved = observations.add(self.vault, self.state, SESSION, 'tendency', 'Reads mail at 7', 'I read mail at 7')
        rejected = observations.add(self.vault, self.state, SESSION, 'tendency', REJECTED_TEXT, REJECTED_QUOTE)
        observations.decide(self.engine, approved['id'], 'approve', confirm=self.confirm(approved['id']))
        observations.decide(self.engine, rejected['id'], 'reject', reason='Not true.')
        self.pending(1)
        before = self.ledger_state()
        texts = []
        for attempt in range(2):
            payload = dict(hook_event_name='SessionStart', session_id='synthetic-observation-hook')
            output = io.StringIO()
            argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude']
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    patch.object(sys, 'stdout', output), \
                    patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1'), clear=True):
                hook.main()
            texts.append(json.loads(output.getvalue())['hookSpecificOutput']['additionalContext'])
        self.assertIn(block(['Reads mail at 7'], 1), texts[0])
        for canary in ('PENDING_TEXT_CANARY', 'PENDING_QUOTE_CANARY', 'REJECTED_TEXT_CANARY',
                       'REJECTED_QUOTE_CANARY', 'I read mail at 7'):
            self.assertNotIn(canary, texts[0])
        self.assertEqual(texts[0].count(HEADER), 1)
        self.assertIn(block(['Reads mail at 7'], 1), texts[1])
        self.assertEqual(self.ledger_state(), before)

    def test_a_re_rendered_opening_reads_the_window_once(self):
        """A client re-budget renders the opening again; the index and ledger window of the counts is
        read once per SessionStart, so the bound holds for the whole hook, not for one render."""
        approved = observations.add(self.vault, self.state, SESSION, 'tendency', 'Reads mail at 7', 'I read mail at 7')
        observations.decide(self.engine, approved['id'], 'approve', confirm=self.confirm(approved['id']))
        self.pending(2)
        calls = []
        rebudget = companion.client_rebudget

        def once_smaller(harness, budget, text):
            calls.append(budget)
            return budget - 1 if len(calls) == 1 else rebudget(harness, budget, text)

        window, index = [], []
        counts = observations.opening_counts

        def counted_window(*args, **kwargs):
            # The index payloads this read decodes (retrieval decodes the index on its own path).
            window.append(1)
            before = len(reads['payloads'])
            try:
                return counts(*args, **kwargs)
            finally:
                index.extend(reads['payloads'][before:])

        payload = dict(hook_event_name='SessionStart', session_id='synthetic-observation-hook')
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude']
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1'), clear=True), \
                patch.object(companion, 'client_rebudget', once_smaller), \
                patch.object(observations, 'opening_counts', counted_window), self.counted_reads() as reads:
            hook.main()
        text = json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']
        self.assertGreaterEqual(len(calls), 2)  # the opening was rendered twice
        # The index and ledger window once per SessionStart: one ledger read, each row and each
        # index payload of the window decoded once.
        self.assertEqual({'window': len(window), 'ledger reads': len(reads['ledger_bytes']),
                          'ledger rows': len(reads['ledger_rows']), 'index payloads': len(index)},
                         {'window': 1, 'ledger reads': 1, 'ledger rows': 4, 'index payloads': 1})
        self.assertIn(block(['Reads mail at 7'], 2), text)  # the card is unchanged
        self.assertEqual(text.count(HEADER), 1)

    def session_start_reads(self, smaller, session_id):
        """One whole SessionStart through hook.main, the first `smaller` client re-budgets forced
        one character smaller (2 = the bisect path). (text, renders, reads of the observation block):
        index payloads decoded (main's general-search decode of the whole index, _records, left out),
        ledger reads and rows, note files read. read: (main's _records calls inside the hook's one
        read of the block, the reads made by its end), one item per opening_observations call."""
        calls, general, read = [], [], []
        rebudget, records, read_block = companion.client_rebudget, runtime.MemoryStore._records, companion.opening_observations

        def forced(harness, budget, text):
            calls.append(budget)
            return budget - 1 if len(calls) <= smaller else rebudget(harness, budget, text)

        def all_records(store):
            before = len(reads['payloads'])
            try:
                return records(store)
            finally:
                general.append(len(reads['payloads']) - before)

        def counts():
            return {'index payloads': len(reads['payloads']) - sum(general),
                    'ledger reads': len(reads['ledger_bytes']), 'ledger rows': len(reads['ledger_rows']),
                    'note files': sorted(reads['notes'])}

        def one_read(store):
            before = len(general)
            try:
                return read_block(store)
            finally:
                read.append((len(general) - before, counts()))

        payload = dict(hook_event_name='SessionStart', session_id=session_id)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude']
        # A generous hook budget: the bisect runs all its renders on a slow machine too.
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1'), clear=True), \
                patch.object(hook, 'HOOK_BUDGET', 600), patch.object(companion, 'client_rebudget', forced), \
                patch.object(runtime.MemoryStore, '_records', all_records), \
                patch.object(companion, 'opening_observations', one_read), self.counted_reads() as reads:
            hook.main()
        text = json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']
        return text, len(calls), counts(), read

    def test_a_bisected_opening_reads_each_observation_source_once(self):
        """Round 4: on a client re-budget the hook renders the opening again and then bisects the
        budget (up to limit.bit_length() renders). Every read of the observation block (index payloads,
        ledger, note files) happens once per hook run, before the first render, and the card is the
        one a single render shows."""
        for reading in ('Reads mail at 7', 'Plans on Mondays'):
            ident = observations.add(self.vault, self.state, SESSION, 'tendency', reading, f'I said: {reading}')['id']
            observations.decide(self.engine, ident, 'approve', confirm=self.confirm(ident))
        self.pending(2)
        names = sorted(path.name for path in (self.vault / 'notes/gozlemler').iterdir())
        single, renders, once, read = self.session_start_reads(0, 'synthetic-observation-single')
        self.assertEqual(renders, 1)
        self.assertEqual(once, {'index payloads': 2, 'ledger reads': 1, 'ledger rows': 6, 'note files': names})
        self.assertEqual(read, [(0, once)])  # all made in the one read, none by main's _records there
        text, renders, reads, read = self.session_start_reads(2, 'synthetic-observation-bisect')
        self.assertGreaterEqual(renders, 10)  # re-budget, then the bisect
        self.assertEqual(reads, once)  # each read once per hook run, as with one render
        self.assertEqual(read, [(0, once)])  # before the first render: no render reads any of them
        card = block(['Plans on Mondays', 'Reads mail at 7'], 2)
        self.assertIn(card, single)
        self.assertIn(card, text)  # the same card
        self.assertEqual(text.count(HEADER), 1)


if __name__ == '__main__':
    unittest.main()
