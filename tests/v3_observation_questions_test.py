"""One open question about the user per session, asked inside the work (Refs #94).

`observation ask TEXT` keeps a question the agent needs answered as an open row of the
machine-local ledger `state/observation-questions.jsonl` (same lock, append and torn-line rules
as `state/observations.jsonl`). The SessionStart opening shows at most one line
`Açık soru (1/N): <text>` inside the observations block: the open question never asked (oldest
first), else the one asked longest ago, and only 7 days after it was asked. The opening records
nothing; the agent runs `observation asked QID` when it puts the question to the user.
`observation answer QID --observation OID` links the observation that holds the user's words
and closes the question; `drop` closes it without an answer.
Synthetic vaults only.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ, inherited_env, install, isolated_env, run_python, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
import beyin_v3_observations as observations
from beyin_v3_sync import SyncEngine
import v3_companion_observations_test as opening_test  # its read counter (a module, so no test of it runs here)

COMPANION = '🔮 850-Companion'
QUESTIONS = 'observation-questions.jsonl'
SESSION = hashlib.sha256(b'synthetic-question-session').hexdigest()[:24]
OTHER_SESSION = hashlib.sha256(b'synthetic-other-session').hexdigest()[:24]
HOOK_ID = 'synthetic-question-hook'
HOOK_SESSION = hashlib.sha256(HOOK_ID.encode()).hexdigest()[:24]  # the hook's Receipt session value
COUNT = 'Onay bekleyen gözlem: {} (`beyin.py observation list`).\n'
LABEL = 'Açık soru ('
Q1 = 'Which day of the week do you plan the shipments?'
Q2 = 'Do you prefer a call or a written note for urgent news?'
Q3 = 'Which unit do you use for prices, per ton or per kilogram?'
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


def links_supported():
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.symlink(Path(tmp) / 'a', Path(tmp) / 'b')
            return True
        except (OSError, NotImplementedError):
            return False


LINKS = links_supported()


def rules(text):
    return re.findall(r'RULE_\d\d: keep this synthetic working rule whole', text)


@contextmanager
def counted_question_reads():
    """Every question row decoded (any module) and every byte read from the question ledger
    (Path reads and the builtin open), as the observations opening test counts its ledger."""
    reads = {'rows': [], 'bytes': []}
    loads, read_bytes, path_open, builtin_open = json.loads, Path.read_bytes, Path.open, open

    def counting_loads(value, *args, **kwargs):
        result = loads(value, *args, **kwargs)
        if isinstance(result, dict) and str(result.get('id', '')).startswith('q-'):
            reads['rows'].append(result['id'])
        return result

    inside = []

    def counting_read_bytes(path):
        inside.append(path)  # Path.read_bytes may open through Path.open: count the read once
        try:
            data = read_bytes(path)
        finally:
            inside.pop()
        if Path(path).name == QUESTIONS:
            reads['bytes'].append(len(data))
        return data

    class Counted:
        def __init__(self, handle):
            self.handle = handle

        def read(self, *args):
            data = self.handle.read(*args)
            reads['bytes'].append(len(data))
            return data

        def __iter__(self):
            for row in self.handle:
                reads['bytes'].append(len(row))
                yield row

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def __getattr__(self, name):
            return getattr(self.handle, name)

    def wrap(handle, path):
        return Counted(handle) if not inside and Path(path).name == QUESTIONS else handle

    with patch('json.loads', counting_loads), patch.object(Path, 'read_bytes', counting_read_bytes), \
            patch.object(Path, 'open', lambda path, *a, **k: wrap(path_open(path, *a, **k), path)), \
            patch('builtins.open', lambda path, *a, **k: wrap(builtin_open(path, *a, **k), path)):
        yield reads


def qid(text):
    return 'q-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]


def line(text, total):
    return f'Açık soru (1/{total}): {text} (`{qid(text)}`)\n'


class QuestionCase(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-observation-questions-')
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

    def ask(self, text):
        return observations.ask(self.state, text)

    def rows(self):
        path = self.state / QUESTIONS
        if not path.exists():
            return []
        rows = []
        for raw in path.read_bytes().split(b'\n'):
            try:
                row = json.loads(raw.decode('utf-8'))
            except ValueError:
                continue  # a torn line
            rows.append(row)
        return rows

    def opening(self, budget=10000, session=SESSION, report=None, ask=True):
        text = companion.context(self.store, budget, session, 'claude', report=report, ask=ask)
        self.assertLessEqual(len(text), budget)
        return text

    def observe(self, text='Plans shipments on Tuesdays', quote='We plan every shipment on Tuesday'):
        return observations.add(self.vault, self.state, SESSION, 'tendency', text, quote)['id']

    def hook_start(self, session_id=HOOK_ID, event='SessionStart'):
        payload = dict(hook_event_name=event, session_id=session_id)
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', 'claude']
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                patch.object(sys, 'stdout', output), \
                patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1'), clear=True):
            hook.main()
        return json.loads(output.getvalue())['hookSpecificOutput']['additionalContext']


class LedgerTest(QuestionCase):
    def test_ask_keeps_one_open_row_and_the_same_text_is_unchanged(self):
        first = self.ask(Q1)
        self.assertEqual(first, {'status': 'added', 'id': qid(Q1), 'question': 'open'})
        self.assertEqual(self.ask(Q1), {'status': 'unchanged', 'id': qid(Q1), 'question': 'open'})
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual({key: rows[0][key] for key in ('id', 'text', 'status', 'asked_at', 'answer')},
                         {'id': qid(Q1), 'text': Q1, 'status': 'open', 'asked_at': None, 'answer': None})
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1)])
        if os.name != 'nt':
            self.assertEqual(os.stat(self.state / QUESTIONS).st_mode & 0o777, 0o600)

    def test_invalid_or_secret_text_is_refused_and_nothing_is_written(self):
        secret = 'ghp_' + 'Q9w8E7r6' * 4
        for text in ('', '   ', 'x' * 201, 'Two\nlines', 'Two lines', 'Uses ' + secret, None):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as caught:
                    self.ask(text)
                self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(self.ask('x' * 200)['status'], 'added')
        self.assertEqual(len(self.rows()), 1)

    def test_the_21st_open_question_is_refused_until_one_is_closed(self):
        for i in range(20):
            self.ask(f'Synthetic question {i:02d}?')
        before = (self.state / QUESTIONS).read_bytes()
        with self.assertRaises(ValueError) as caught:
            self.ask('Synthetic question 20?')
        self.assertEqual(str(caught.exception), 'at most 20 questions can be open')
        self.assertEqual((self.state / QUESTIONS).read_bytes(), before)
        self.assertEqual(self.ask('Synthetic question 00?')['status'], 'unchanged')
        observations.drop(self.state, qid('Synthetic question 00?'))
        self.assertEqual(self.ask('Synthetic question 20?')['status'], 'added')

    def test_answer_links_the_observation_and_closes_the_question(self):
        self.ask(Q1)
        oid = self.observe()
        result = observations.answer(self.vault, self.state, qid(Q1), oid)
        self.assertEqual(result, {'status': 'recorded', 'id': qid(Q1), 'question': 'answered', 'answer': oid})
        self.assertEqual((self.rows()[-1]['status'], self.rows()[-1]['answer']), ('answered', oid))
        self.assertEqual(observations.questions(self.state), [])
        self.assertNotIn(LABEL, self.opening())
        # The observation still waits for the user's yes to its reading.
        self.assertEqual([item['id'] for item in observations.list_items(self.vault, self.state)], [oid])

    def test_unknown_ids_are_refused_and_nothing_is_written(self):
        self.ask(Q1)
        oid = self.observe()
        before = (self.state / QUESTIONS).read_bytes()
        for question, observation, message in ((qid(Q1), 'o-000000000000', 'unknown observation id'),
                                               (qid(Q1), 'not-an-id', 'unknown observation id'),
                                               ('q-00000000', oid, 'unknown question id'),
                                               ('other', oid, 'unknown question id')):
            with self.subTest(question=question, observation=observation):
                with self.assertRaises(ValueError) as caught:
                    observations.answer(self.vault, self.state, question, observation)
                self.assertEqual(str(caught.exception), message)
        with self.assertRaises(ValueError):
            observations.drop(self.state, 'q-00000000')
        self.assertEqual((self.state / QUESTIONS).read_bytes(), before)

    def test_a_rerun_after_a_crash_between_the_two_steps_converges(self):
        self.ask(Q1)
        # Step 1 (the answer as an observation) landed, step 2 (answer) did not: the rerun repeats both.
        oid = self.observe()
        self.assertEqual(observations.add(self.vault, self.state, SESSION, 'tendency', 'Plans shipments on Tuesdays',
                                          'We plan every shipment on Tuesday'),
                         {'status': 'unchanged', 'id': oid, 'decision': 'pending'})
        self.assertEqual(observations.answer(self.vault, self.state, qid(Q1), oid)['status'], 'recorded')
        rows = len(self.rows())
        self.assertEqual(observations.answer(self.vault, self.state, qid(Q1), oid),
                         {'status': 'unchanged', 'id': qid(Q1), 'question': 'answered', 'answer': oid})
        self.assertEqual(len(self.rows()), rows)
        other = self.observe('Plans on Mondays', 'Monday is planning day')
        with self.assertRaisesRegex(ValueError, 'question already answered'):
            observations.answer(self.vault, self.state, qid(Q1), other)
        with self.assertRaisesRegex(ValueError, 'question already answered'):
            observations.drop(self.state, qid(Q1))

    def test_drop_closes_the_question_without_an_answer(self):
        self.ask(Q1)
        self.assertEqual(observations.drop(self.state, qid(Q1)),
                         {'status': 'recorded', 'id': qid(Q1), 'question': 'dropped'})
        self.assertEqual(observations.drop(self.state, qid(Q1)),
                         {'status': 'unchanged', 'id': qid(Q1), 'question': 'dropped'})
        self.assertEqual(len(self.rows()), 2)
        self.assertEqual(observations.questions(self.state), [])
        self.assertNotIn(LABEL, self.opening())
        with self.assertRaisesRegex(ValueError, 'question already dropped'):
            observations.answer(self.vault, self.state, qid(Q1), self.observe())
        self.assertEqual(self.ask(Q1), {'status': 'unchanged', 'id': qid(Q1), 'question': 'dropped'})

    def test_a_torn_last_line_still_reads_and_the_next_row_starts_on_its_own_line(self):
        self.ask(Q1)
        ledger = self.state / QUESTIONS
        with ledger.open('ab') as handle:
            handle.write('{"id": "q-0123abcd", "text": "ş'.encode('utf-8')[:-1])
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1)])
        self.assertIn(line(Q1, 1), self.opening())
        self.ask(Q2)
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1), qid(Q2)])
        lines = ledger.read_bytes().split(b'\n')
        self.assertEqual(lines[-1], b'')
        self.assertEqual(json.loads(lines[-2])['id'], qid(Q2))
        # A foreign row, or a later row with other words, never changes the question.
        with ledger.open('ab') as handle:
            handle.write(json.dumps({'id': qid(Q1)}).encode() + b'\n')
            handle.write(json.dumps(dict(self.rows()[0], text='Other words?')).encode() + b'\n')
        self.assertEqual([item['text'] for item in observations.questions(self.state)], [Q1, Q2])

    def write_rows(self, rows):
        ledger = self.state / QUESTIONS
        before = ledger.read_bytes() if ledger.exists() else b''
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_bytes(before + b''.join(json.dumps(row).encode('utf-8') + b'\n' for row in rows))

    def question_row(self, text, created_at=BASE.isoformat(), **fields):
        return dict({'id': qid(text), 'text': text, 'status': 'open', 'created_at': created_at,
                     'asked_at': None, 'answer': None}, **fields)

    def test_the_listing_and_the_opening_window_agree_on_a_question_state(self):
        """Astra #3: a later row of the same text decides in both readers; an id that is not its
        text's id counts in neither."""
        self.ask(Q1)
        observations.drop(self.state, qid(Q1))
        filler = []
        for i in range(32):
            row = self.question_row(f'Closed synthetic question {i:02d}?')
            filler += [row, dict(row, status='dropped')]
        later = self.question_row(Q1, created_at=(BASE + timedelta(days=1)).isoformat())
        foreign = dict(self.question_row(Q2), id=qid(Q3))
        self.write_rows(filler + [later, foreign])
        listed = [item['id'] for item in observations.questions(self.state)]
        chosen = observations.opening_question(self.state)
        self.assertEqual(listed, [qid(Q1)])
        self.assertEqual(chosen[:3], (qid(Q1), Q1, 1))

    def test_a_row_without_its_keys_is_skipped_and_never_hides_the_others(self):
        """Astra #5: a hand-edited row without asked_at or answer is no question."""
        self.ask(Q1)
        bare = self.question_row(Q2)
        del bare['asked_at']
        no_answer = self.question_row(Q3)
        del no_answer['answer']
        self.write_rows([bare, no_answer])
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1)])
        self.assertIn(line(Q1, 1), self.opening())

    def test_oldest_first_compares_instants_not_spellings(self):
        """Astra #9: 09:00+02:00 is 07:00 UTC, older than 08:00Z."""
        self.write_rows([self.question_row(Q1, created_at='2026-11-20T08:00:00+00:00'),
                         self.question_row(Q2, created_at='2026-11-20T09:00:00+02:00')])
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q2), qid(Q1)])
        self.assertEqual(observations.opening_question(self.state)[0], qid(Q2))

    def test_the_observation_ledger_is_untouched(self):
        oid = self.observe()
        before = (self.state / 'observations.jsonl').read_bytes()
        self.ask(Q1)
        observations.answer(self.vault, self.state, qid(Q1), oid)
        self.assertEqual((self.state / 'observations.jsonl').read_bytes(), before)


class OpeningTest(QuestionCase):
    def test_one_question_per_session_the_oldest_first(self):
        for text in (Q1, Q2, Q3):
            self.ask(text)
        text = self.opening()
        self.assertEqual(text.count(LABEL), 1)
        self.assertIn('\n' + line(Q1, 3), text)  # the block alone: no observation yet
        self.assertNotIn(Q2, text)
        # Every render and every session gets the same question; rendering records nothing.
        before = (self.state / QUESTIONS).read_bytes()
        self.assertIn(line(Q1, 3), self.opening(4000))
        self.assertIn(line(Q1, 3), self.opening(session=OTHER_SESSION))
        self.assertEqual((self.state / QUESTIONS).read_bytes(), before)
        # Without ask (doctor, a later turn, the context command) there is no question.
        self.assertNotIn(LABEL, self.opening(ask=False))
        _, report = companion.opening_report(self.store, 8000)
        self.assertNotIn('question', report)

    def test_the_question_sits_in_the_observations_block_before_the_count(self):
        self.ask(Q1)
        self.observe()
        text = self.opening()
        self.assertIn('\n' + line(Q1, 1) + COUNT.format(1), text)

    def test_asked_rests_the_question_and_the_next_one_shows(self):
        for text in (Q1, Q2):
            self.ask(text)
        result = observations.asked(self.state, qid(Q1))
        self.assertEqual((result['status'], result['id']), ('recorded', qid(Q1)))
        self.assertIn(line(Q2, 2), self.opening())
        self.assertNotIn(Q1, self.opening())
        observations.drop(self.state, qid(Q2))
        self.assertNotIn(LABEL, self.opening())  # Q1 rests 7 days
        with self.assertRaisesRegex(ValueError, 'question already dropped'):
            observations.asked(self.state, qid(Q2))
        with self.assertRaisesRegex(ValueError, 'unknown question id'):
            observations.asked(self.state, 'q-00000000')

    def test_a_question_asked_in_the_last_7_days_waits(self):
        for text in (Q1, Q2, Q3):
            self.ask(text)
        now = datetime.now(timezone.utc)
        observations.asked(self.state, qid(Q1), now=now - timedelta(days=8))
        observations.asked(self.state, qid(Q2), now=now - timedelta(days=3))
        # Q3 was never asked: it comes first.
        self.assertIn(line(Q3, 3), self.opening())
        observations.asked(self.state, qid(Q3), now=now - timedelta(days=9))
        # Q3 (9 days) before Q1 (8 days); Q2 (3 days) waits.
        self.assertIn(line(Q3, 3), self.opening())
        observations.asked(self.state, qid(Q3), now=now - timedelta(days=6, hours=23))
        self.assertIn(line(Q1, 3), self.opening())
        observations.asked(self.state, qid(Q1), now=now - timedelta(days=1))
        self.assertNotIn(LABEL, self.opening())
        # The read-only selection takes the same clock: two hours later Q3 was asked 7 days ago.
        self.assertIsNone(observations.opening_question(self.state, now=now))
        self.assertEqual(observations.opening_question(self.state, now=now + timedelta(hours=2)), (qid(Q3), Q3, 3, False))

    def test_the_listing_and_the_opening_withhold_a_question_a_new_secret_rule_refuses(self):
        self.ask('Is the codeword violet harbor still in use?')
        (self.state / 'secret-patterns.txt').write_text('violet harbor\n', encoding='utf-8')
        listed = observations.questions(self.state)
        self.assertEqual([(item['id'], item.get('withheld'), 'text' in item) for item in listed],
                         [(qid('Is the codeword violet harbor still in use?'), True, False)])
        self.assertNotIn('violet', self.opening())
        # Astra #6: a withheld question still counts: the count never says fewer than are open.
        self.ask(Q1)
        self.assertIn(line(Q1, 2), self.opening())

    def test_a_question_never_costs_the_approved_readings_their_place(self):
        """Astra #2: under a tight opening the question yields before an approved reading."""
        self.ask(Q1)
        oid = self.observe()
        row = observations._rows(self.state)[oid]
        observations.decide(self.engine, oid, 'approve', confirm=observations.confirmation(row))
        reading = '- Plans shipments on Tuesdays\n'
        seen = set()
        for budget in range(600, 1600, 2):
            with self.subTest(budget=budget):
                without = self.opening(budget, ask=False)
                if reading in without:
                    seen.add(budget)
                    self.assertIn(reading, self.opening(budget))
        self.assertTrue(seen)

    def test_a_malformed_row_never_costs_the_opening_or_the_rest(self):
        self.ask(Q1)
        ledger = self.state / QUESTIONS
        row = self.rows()[0]
        with ledger.open('ab') as handle:
            # A later row of Q1 with a bad time, and a row whose text is a lone surrogate.
            handle.write(json.dumps(dict(row, asked_at='not a time')).encode() + b'\n')
            handle.write(json.dumps(dict(row, id='q-0badc0de', text='\ud800 broken?')).encode() + b'\n')
        text = self.opening()
        self.assertIn(line(Q1, 1), text)
        self.assertIn('Kurallar', text)
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1)])

    def test_an_over_nested_row_does_not_hide_valid_questions(self):
        self.ask(Q1)
        depth = sys.getrecursionlimit() + 1
        with (self.state / QUESTIONS).open('ab') as handle:
            handle.write(b'[' * depth + b'0' + b']' * depth + b'\n')
        self.assertIn(line(Q1, 1), self.hook_start())
        self.assertEqual([item['id'] for item in observations.questions(self.state)], [qid(Q1)])

    @unittest.skipUnless(LINKS, 'symlinks need extra rights on this system')
    def test_a_linked_ledger_is_never_followed(self):
        target = self.state.parent / 'elsewhere.jsonl'
        target.write_bytes(b'')
        self.state.mkdir(parents=True, exist_ok=True)
        os.symlink(target, self.state / QUESTIONS)
        with self.assertRaises(OSError):
            self.ask(Q1)
        self.assertEqual(target.read_bytes(), b'')
        self.assertEqual(observations.questions(self.state), [])

    def test_a_hardlinked_ledger_is_not_read(self):
        self.ask(Q1)
        ledger = self.state / QUESTIONS
        other = self.state.parent / 'other-ledger.jsonl'
        try:
            os.link(ledger, other)
        except OSError as error:
            self.skipTest(f'Hard links unavailable in temporary directory: {error}')
        self.assertNotIn(line(Q1, 1), self.hook_start())
        self.assertEqual(observations.questions(self.state), [])

    def test_budget_pressure_drops_the_question_before_the_count_never_the_rules_first(self):
        self.build(HEAVY)
        self.ask(Q1)
        self.observe()
        self.observe('Writes short mails', 'Keep mails short')
        whole = '\n' + line(Q1, 1) + COUNT.format(2)
        seen = set()
        for budget in range(1000, 24001, 1000):
            with self.subTest(budget=budget):
                report = {}
                text = self.opening(budget, report=report)
                if whole in text:
                    state = 'whole'
                elif LABEL in text or 'Onay bekleyen' in text and '\n' + COUNT.format(2) not in text:
                    state = 'partial'
                elif '\n' + COUNT.format(2) in text:
                    state = 'count'
                else:
                    state = 'none'
                self.assertNotEqual(state, 'partial', text)
                self.assertEqual(rules(text), rules(self.opening(budget, ask=False)))
                seen.add(state)
        self.assertIn('whole', seen)

    def test_a_question_alone_yields_before_the_rules(self):
        self.build(HEAVY)
        self.ask(Q1)
        seen = set()
        for budget in range(1000, 24001, 1000):
            with self.subTest(budget=budget):
                report = {}
                text = self.opening(budget, report=report)
                state = 'whole' if '\n' + line(Q1, 1) in text else ('partial' if LABEL in text else 'none')
                self.assertNotEqual(state, 'partial', text)
                self.assertEqual(rules(text), rules(self.opening(budget, ask=False)))
                seen.add(state)
        self.assertIn('whole', seen)


class HookTest(QuestionCase):
    def test_session_start_shows_the_same_question_and_writes_nothing(self):
        for text in (Q1, Q2):
            self.ask(text)
        before = (self.state / QUESTIONS).read_bytes()
        first = self.hook_start()
        self.assertEqual(first.count(LABEL), 1)
        self.assertIn(line(Q1, 2), first)
        # Resume, compaction or another session: the same question until the agent records `asked`.
        self.assertIn(line(Q1, 2), self.hook_start())
        self.assertIn(line(Q1, 2), self.hook_start('synthetic-question-hook-2'))
        self.assertEqual((self.state / QUESTIONS).read_bytes(), before)
        # A held ledger lock does not delay the opening: the opening takes no lock.
        from beyin_v3_learning import _ledger_lock
        with _ledger_lock(self.state, lock_name='observations.lock'):
            started = time.monotonic()
            text = self.hook_start()
            self.assertLess(time.monotonic() - started, 3.0)
        self.assertIn(line(Q1, 2), text)

    def test_a_long_question_history_opens_from_the_newest_window_with_bounded_reads(self):
        """SessionStart reads at most the question ledger's last 512 KiB (+1 byte) and decodes at most
        its newest 64 rows, whatever its size. The one question comes from that window; when older rows
        are outside it, the open count is a lower bound, never a claim that nothing older is open."""
        max_rows, max_bytes = 64, 512 * 1024  # pinned apart from the constants
        old = 'Which old synthetic question was never asked?'

        def closed(count, pad):
            # Closed questions only grow the ledger: an open row, then its dropped row.
            rows = []
            for i in range(count):
                text = f'Closed synthetic question {i:04d} ' + 'x' * pad
                row = {'id': qid(text), 'text': text, 'status': 'open', 'created_at': BASE.isoformat(),
                       'asked_at': None, 'answer': None}
                rows += [json.dumps(row), json.dumps(dict(row, status='dropped'))]
            ledger = self.state / QUESTIONS
            before = ledger.read_bytes() if ledger.exists() else b''
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_bytes(before + ('\n'.join(rows) + '\n').encode('utf-8'))

        cases = {
            # case: (closed questions, pad, ledger over 512 KiB, the line shown)
            'ledger bytes': (1500, 150, True, line(Q1, 'en az 2')),
            'ledger rows': (50, 0, False, line(Q1, 'en az 2')),
            'window edge': (30, 0, False, line(Q1, 2)),  # 60 + 2 rows, then Q2 asked twice: exactly 64
        }
        for case, (count, pad, big, expected) in cases.items():
            with self.subTest(case=case):
                self.build(NOTES)
                if case != 'window edge':
                    self.ask(old)  # open and never asked: the full ledger would show it first
                closed(count, pad)
                for text in (Q1, Q2):
                    self.ask(text)
                if case == 'window edge':
                    for days in (9, 8):
                        observations.asked(self.state, qid(Q2), now=datetime.now(timezone.utc) - timedelta(days=days))
                    self.assertEqual(len(self.rows()), max_rows)
                size = (self.state / QUESTIONS).stat().st_size
                self.assertEqual(size > max_bytes, big)
                with counted_question_reads() as reads:
                    text = self.hook_start()
                self.assertLessEqual(sum(reads['bytes']), max_bytes + 1)
                self.assertLessEqual(len(reads['rows']), max_rows)
                self.assertEqual(text.count(LABEL), 1, text)
                self.assertIn(expected, text)
                self.assertNotIn(old, text)
                if case == 'window edge':
                    continue
                # Inside the window the rule is unchanged: once asked, Q1 rests and Q2 shows;
                # with both resting nothing shows, and the old question is never called absent.
                observations.asked(self.state, qid(Q1))
                self.assertIn(line(Q2, 'en az 2'), self.hook_start())
                observations.asked(self.state, qid(Q2))
                self.assertNotIn(LABEL, self.hook_start())
                # The full read is unchanged for the listing: the old question is still open.
                self.assertIn(qid(old), [item['id'] for item in observations.questions(self.state)])

    def test_a_re_rendered_opening_reads_the_question_window_once(self):
        """Astra #1: a client re-budget renders the opening again; the question ledger is read once
        per SessionStart, so the bound holds for the whole hook, not for one render."""
        self.ask(Q1)
        rows = []
        for i in range(1500):
            row = {'id': qid(f'Closed synthetic question {i:04d} ' + 'x' * 150),
                   'text': f'Closed synthetic question {i:04d} ' + 'x' * 150, 'status': 'open',
                   'created_at': BASE.isoformat(), 'asked_at': None, 'answer': None}
            rows += [json.dumps(row), json.dumps(dict(row, status='dropped'))]
        ledger = self.state / QUESTIONS
        ledger.write_bytes(ledger.read_bytes() + ('\n'.join(rows) + '\n').encode('utf-8'))
        self.ask(Q2)
        calls = []
        rebudget = companion.client_rebudget

        def once_smaller(harness, budget, text):
            calls.append(budget)
            return budget - 1 if len(calls) == 1 else rebudget(harness, budget, text)

        with patch.object(companion, 'client_rebudget', once_smaller), counted_question_reads() as reads:
            text = self.hook_start()
        self.assertGreaterEqual(len(calls), 2)  # the opening was rendered twice
        self.assertLessEqual(sum(reads['bytes']), 512 * 1024 + 1)
        self.assertLessEqual(len(reads['rows']), 64)
        self.assertIn(line(Q2, 'en az 1'), text)

    def bisected_reads(self, smaller, session_id):
        """A whole SessionStart, the first `smaller` client re-budgets forced one character smaller
        (2 = the bisect path): (text, renders, reads of the observation block and its question).
        Main's general-search decode of the whole index (_records) is left out. read: per call of the
        hook's one read of the block (opening_observations) or of the question (opening_question),
        (main's _records calls inside it, the reads made by its end)."""
        calls, general, read = [], [], []
        rebudget, records = companion.client_rebudget, runtime.MemoryStore._records
        read_block, read_question = companion.opening_observations, observations.opening_question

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
                    'note files': sorted(reads['notes']),
                    'question reads': len(asked['bytes']), 'question rows': len(asked['rows'])}

        def once(reader):
            def counted(*args, **kwargs):
                before = len(general)
                try:
                    return reader(*args, **kwargs)
                finally:
                    read.append((len(general) - before, counts()))
            return counted

        # A generous hook budget: the bisect runs all its renders on a slow machine too.
        with patch.object(hook, 'HOOK_BUDGET', 600), patch.object(companion, 'client_rebudget', forced), \
                patch.object(runtime.MemoryStore, '_records', all_records), \
                patch.object(companion, 'opening_observations', once(read_block)), \
                patch.object(observations, 'opening_question', once(read_question)), \
                counted_question_reads() as asked, opening_test.ObservationOpeningTest.counted_reads(self) as reads:
            text = self.hook_start(session_id)
        return text, len(calls), counts(), read

    def test_a_bisected_opening_with_the_question_reads_each_source_once(self):
        """#1103 round 4 with the question line: on the client re-budget's bisect path a whole
        SessionStart reads the question ledger, the observation ledger, the index payloads and the
        note files once per hook run, as one render does, and shows the same lines."""
        self.ask(Q1)
        ident = self.observe()
        confirm = {item['id']: item['confirm'] for item in observations.list_items(self.vault, self.state)}[ident]
        observations.decide(self.engine, ident, 'approve', confirm=confirm)
        self.observe('Prefers calls for urgent news', 'Call me when it is urgent')
        names = [path.name for path in (self.vault / 'notes/gozlemler').iterdir()]
        single, renders, once, read = self.bisected_reads(0, 'synthetic-question-single')
        self.assertEqual(renders, 1)
        self.assertEqual(once, {'index payloads': 1, 'ledger reads': 1, 'ledger rows': 3, 'note files': names,
                                'question reads': 1, 'question rows': 1})
        # One question read, then one block read; all made by its end, none by main's _records there.
        self.assertEqual([calls for calls, _ in read], [0, 0])
        self.assertEqual(read[-1][1], once)
        text, renders, reads, read = self.bisected_reads(2, 'synthetic-question-bisect')
        self.assertGreaterEqual(renders, 10)  # re-budget, then the bisect
        self.assertEqual(reads, once)  # each read once per hook run, as with one render
        self.assertEqual([calls for calls, _ in read], [0, 0])
        self.assertEqual(read[-1][1], once)  # before the first render: no render reads any of them
        lines = '- Plans shipments on Tuesdays\n' + line(Q1, 1) + COUNT.format(1)
        self.assertIn(lines, single)
        self.assertIn(lines, text)  # the same lines
        self.assertEqual(text.count(LABEL), 1)

    def test_a_folder_question_in_the_opening_means_no_second_question(self):
        self.ask(Q1)
        (self.vault / 'Beden').mkdir()
        then = time.time() - 60 * 86400
        os.utime(self.vault / 'Beden', (then, then))
        (self.state / 'hygiene.json').write_text(json.dumps({'schema': 1, 'folder_questions': True}), encoding='utf-8')
        text = self.hook_start()
        self.assertIn('Soru sirasi', text)
        self.assertNotIn(LABEL, text)


class CliTest(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-observation-questions-cli-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'Synthetic Vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8'))
        self.vault = self.vault.resolve()

    def cli(self, *args, cwd=None):
        return run_python(self.vault / 'beyin.py', list(args), cwd or self.vault, self.env)

    def json(self, *args):
        done = self.cli(*args, '--json')
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8') + done.stdout.decode('utf-8'))
        return json.loads(done.stdout.decode('utf-8'))

    def test_ask_questions_answer_drop_through_the_entry_point(self):
        self.assertEqual(self.json('observation', 'ask', Q1)['id'], qid(Q1))
        self.assertEqual(self.json('observation', 'ask', Q2)['id'], qid(Q2))
        listed = self.json('observation', 'questions')['questions']
        self.assertEqual([(item['id'], item['text']) for item in listed], [(qid(Q1), Q1), (qid(Q2), Q2)])
        oid = self.json('observation', 'add', '--session', SESSION, '--type', 'tendency', '--text',
                        'Plans shipments on Tuesdays', '--quote', 'We plan every shipment on Tuesday')['id']
        self.assertEqual(self.json('observation', 'asked', qid(Q2))['status'], 'recorded')
        answered = self.json('observation', 'answer', qid(Q1), '--observation', oid)
        self.assertEqual((answered['question'], answered['answer']), ('answered', oid))
        self.assertEqual(self.json('observation', 'drop', qid(Q2))['question'], 'dropped')
        self.assertEqual(self.json('observation', 'questions')['questions'], [])
        before = snapshot(self.vault)
        for args in (('observation', 'answer', qid(Q2), '--observation', 'o-000000000000'),
                     ('observation', 'drop', 'q-00000000')):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args).returncode, 1)
        for args in (('observation', 'ask'), ('observation', 'answer', qid(Q1)),
                     ('observation', 'drop', qid(Q1), '--observation', oid), ('observation', 'questions', qid(Q1)),
                     ('observation', 'approve', oid, '--observation', oid), ('observation', 'ask', Q1, '--text', Q1)):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args).returncode, 2)
        self.assertEqual(snapshot(self.vault), before)

    def test_questions_does_not_initialize_an_empty_state_directory(self):
        unused = self.root / 'unused-state'
        self.assertEqual(self.json('--state', unused, 'observation', 'questions'), {'questions': []})
        self.assertFalse(unused.exists())

    def test_usage_errors_and_secrets_never_echo_the_question(self):
        marker = 'MARKERQUESTION5137'
        for args in (('observation', 'ask', marker, '--quote', marker), ('observation', 'ask', marker, marker),
                     ('observation', 'answer', marker), ('observation', 'drop', marker, '--observation', marker)):
            for extra in ((), ('--json',)):
                with self.subTest(args=args, extra=extra):
                    done = self.cli(*args, *extra)
                    self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                    self.assertNotIn(marker.encode(), done.stdout + done.stderr)
                    self.assertIn(b'observation usage:', done.stdout + done.stderr)
        secret = 'ghp_' + 'Q9w8E7r6' * 4
        outside = self.root / 'project'
        outside.mkdir()
        for cwd in (None, outside):
            with self.subTest(cwd=cwd):
                done = self.cli('observation', 'ask', 'Is this your key ' + secret + '?', cwd=cwd)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn(secret.encode(), done.stdout + done.stderr)
                self.assertFalse((self.state / QUESTIONS).exists())


if __name__ == '__main__':
    unittest.main()
