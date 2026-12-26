#!/usr/bin/env python3
"""A session gets each note, receipt and notice once (#363): the installed hook's turns, and the ledger itself."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_package_helpers import ROOT, clean_environ, isolated_env, patient_hook, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path[:0] = [str(SCRIPTS), str(ROOT / 'scripts')]
import beyin_entry  # noqa: E402
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_continuity as continuity  # noqa: E402
import beyin_v3_dedupe as dedupe  # noqa: E402
import beyin_v3_hook as hook  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

HOOK = SCRIPTS / 'beyin_v3_hook.py'
NOTE_A = 'Quartz observatory calibration: the GoPlus quota is wasted because every candidate is rescanned.'
NOTE_B = 'PostgreSQL performance indexing: btree indexes are ideal for equality and range queries.'
A, B = 'knowledge/goplus-quota.md', 'knowledge/postgres-index.md'
ASK_A, ASK_B = 'why is the GoPlus quota wasted', 'how does postgres performance indexing work'
ASK_BOTH, ASK_NONE = 'GoPlus quota and postgres performance indexing', 'unmatched zeppelin'
ZEBRA = 'Receipt marker zebra-one: the ferry handoff is finished.'
COVERAGE = 'Prior checkpoints may lack structured receipts'


class ContextDedupeHookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-dedupe-hook-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.env = isolated_env(self.root / 'home')
        self.launcher = patient_hook(self.root, HOOK)
        self.note_a, self.note_b = self.vault / A, self.vault / B
        self.note_a.parent.mkdir(parents=True)
        self.save(NOTE_A, NOTE_B)

    def save(self, text_a, text_b=None):
        self.note_a.write_text(text_a, encoding='utf-8')
        if text_b is not None:
            self.note_b.write_text(text_b, encoding='utf-8')
        SyncEngine(self.vault, self.state).sync()

    def cli(self, *args, run=run_here):
        result = run(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *args], ROOT,
                     self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def dedupe(self, setting):
        self.cli('preferences', '--context-dedupe', setting)

    def event(self, event, session='test-session', *, launcher=None, run=run_here, **fields):
        """The context the hook answers with; '' when it answers nothing at all."""
        payload = {'hook_event_name': event, 'session_id': session, 'event_id': f'evt-{event}',
                   'cwd': str(self.vault), **fields}
        result = run(launcher or self.launcher, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                     ROOT, self.env, payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        if event == 'UserPromptSubmit' and 'hookSpecificOutput' not in answer:
            self.assertEqual(answer, {})
        return answer.get('hookSpecificOutput', {}).get('additionalContext', '')

    def turn(self, prompt, session='test-session', **options):
        return self.event('UserPromptSubmit', session, prompt=prompt, **options)

    def assertTurn(self, prompt, records=(), receipt=None, session='test-session', **options):
        """The turn carries exactly these of the two notes, and this receipt or none."""
        text = self.turn(prompt, session, **options)
        self.assertEqual([source for source in (A, B) if source in text], list(records))
        self.assertEqual('Latest receipt (' in text, receipt is not None)
        self.assertIn(receipt or '', text)
        return text

    def ledger(self, session='test-session', create=False):
        return dedupe._session_file(self.state, 'claude', session, create=create)

    def anchor(self):
        return continuity._path(runtime.MemoryStore(self.state, self.vault), 'claude', 'test-session')

    def test_a_note_comes_once_until_the_session_forgets_or_ends(self):
        self.dedupe('on')
        anchor = self.anchor()
        for forget in (lambda: self.event('PreCompact', run=run_python),
                       lambda: self.event('SessionStart', source='compact', run=run_python),
                       lambda: self.event('SessionEnd', run=run_python)):
            self.assertTurn(ASK_A, [A], run=run_python)
            self.assertTrue(anchor.is_file())
            self.assertEqual(self.turn(ASK_A), '')
            self.assertTrue(anchor.is_file(), 'an all-duplicate turn must not erase the topic anchor')
            self.assertTurn(ASK_BOTH, [B])
            forget()
        self.assertFalse(self.ledger().exists())
        self.assertTurn(ASK_A, [A], session='session-1')
        self.assertTurn(ASK_A, [A], session='session-2')

    def test_other_section_of_a_note_delivered_whole_is_held_back(self):
        # Alone, the note fits whole. Beside another match only its section does, which the session has seen.
        self.save('# Greenhouse\n\n## Irrigation\n\n' + 'The irrigation valve opens at dawn on weekdays. ' * 44
                  + '\n\n## Packaging\n\n' + 'The packaging carton is sealed with amber tape. ' * 44,
                  '# Warehouse\n\n' + 'The packaging carton is stacked on the lower shelf. ' * 44)
        self.dedupe('on')
        self.assertIn('amber tape', self.turn('when does the irrigation valve open'))
        second = self.turn('where is the packaging carton')
        self.assertIn('lower shelf', second)
        self.assertNotIn('amber tape', second)

    def test_a_note_the_client_guard_cut_is_not_counted_as_delivered(self):
        # A note dense in emoji or Cyrillic can leave a turn over the client's own measure even after the
        # second render; fit_client then cuts the tail. Here it cuts inside Note B.
        code = self.launcher.read_text(encoding='utf-8')
        self.assertIn('hook.run_installed()', code)
        cutting = self.root / 'cutting_hook.py'
        cutting.write_text(code.replace('hook.run_installed()', """import beyin_v3_companion as companion
companion.fit_client = lambda harness, text: text.partition('range queries')[0]
hook.run_installed()"""), encoding='utf-8')
        self.dedupe('on')
        first = self.turn(ASK_BOTH, launcher=cutting)
        self.assertIn(B, first)
        self.assertNotIn('range queries', first)
        second = self.turn(ASK_BOTH)
        self.assertIn(NOTE_B, second)
        self.assertEqual(NOTE_A in second, NOTE_A not in first)
        self.assertEqual(self.turn(ASK_BOTH), '')

    def test_an_edited_note_and_a_compacted_session_get_every_section_again(self):
        def note(tape):
            self.save('# Greenhouse\n\n## Irrigation\n\n' + 'The irrigation valve opens at dawn on weekdays. ' * 20
                      + '\n\n## Packaging\n\n' + 'The packaging carton is sealed with %s tape. ' % tape * 20)
        valve, carton = 'when does the irrigation valve open', 'where is the packaging carton'
        note('amber')
        self.dedupe('on')
        self.assertIn('amber tape', self.turn(valve))
        self.assertEqual(self.turn(carton), '')
        note('green')
        self.assertIn('green tape', self.turn(carton))
        self.assertEqual(self.turn(valve), '')
        self.event('PreCompact')
        self.assertIn('weekdays', self.turn(valve))
        self.assertEqual(self.turn(carton), '')

    def test_a_note_that_left_in_another_form_than_the_search_had_is_held_back(self):
        # The search has room for the whole section, the finished turn beside its header only for the paragraph
        # that answers. The two begin differently, so the note came back word for word with every prompt.
        self.dedupe('on')
        prompt, other_form = 'when does the irrigation valve open', 0
        for size in range(4480, 4760, 20):
            self.save('# Greenhouse\n\n## Rota\n\n' + ('The gardeners swap their shifts on Friday. ' * 120)[:size]
                      + '\n\nThe irrigation valve opens at dawn on weekdays.\n')
            store = runtime.MemoryStore(self.state, self.vault)
            payload, found = {'session_id': f's{size}', 'prompt': prompt}, []
            for _ in range(2):
                lookup = hook._prompt_lookup(store, 'claude', payload, prompt, None, 5000, '', cache=False)
                turn = hook.prompt_context(store, 'claude', payload, 5000, lookup=lookup, session='s',
                                           dedupe_enabled=True)
                found.append([r['text'] for r in turn.delivered['records']])
                dedupe.record_delivered(self.state, 'claude', payload['session_id'], turn.delivered['records'])
                other_form += len(found) == 1 and [r['text'][:150] for r in lookup[1]['records']] != [
                    text[:150] for text in found[0]]
            self.assertEqual((len(found[0]), found[1]), (1, []), size)
            self.assertIn('irrigation valve opens', found[0][0])
        self.assertGreater(other_form, 0)  # some size between the two rooms must have been met

    def ask_depot(self, session, prompt):
        text = self.turn(prompt, session)
        return 'gate three' in text, 'nine to five' in text

    def test_the_other_section_comes_when_the_best_one_was_already_given(self):
        # The note's best passage was already given, so the whole note was held back and the second
        # section, never shown, was lost without a word.
        self.dedupe('on')
        filler = 'The rest of this section lists older entries one after another. ' * 14
        self.save('# Depot guide\n\n## Depot address\n\nThe depot address is Harbour Street, gate three. '
                  'The entrance faces the ferry landing, the guard asks for a card and the lift stops on the second '
                  'floor near the key cabinet.\n\n## Delivery hours\n\nDelivery hours run from nine to five on '
                  'weekdays. ' + filler + '\n\n## Fuel\n\n' + filler + '\n\n## Upkeep\n\n' + filler
                  + '\n\n## Archive\n\n' + filler * 2 + '\n')
        address, both, hours = ('depot address harbour gate', 'depot address harbour street, delivery hours weekdays',
                                'delivery hours weekdays')
        self.assertEqual([self.ask_depot('one', p) for p in (address, both, both, hours)],
                         [(True, False), (False, True), (False, False), (False, False)])
        self.assertEqual([self.ask_depot('two', p) for p in (both, both, address, hours)],
                         [(True, True), (False, False), (False, False), (False, False)])

    def test_the_other_section_comes_when_the_budget_holds_only_the_given_one(self):
        # Other matching notes left this record room for one passage: its text was exactly the one given
        # before, so the whole note counted as given and the second section was lost.
        self.dedupe('on')
        filler = 'The rest of this section lists older entries one after another. ' * 11
        extra = ''.join(f'\n\n## Extra {n}\n\n{filler * 2}' for n in range(6))
        for n in range(4):
            (self.note_a.parent / f'older{n}.md').write_text(
                f'# Older {n}\n\n## Entry\n\nStreet delivery hours, entry {n}. ' + filler + extra, encoding='utf-8')
        self.save('# Depot guide\n\n## Depot address\n\nThe depot address is Harbour Street, gate three. ' + filler
                  + '\n\n## Delivery hours\n\nDelivery hours run from nine to five on weekdays. ' + filler + extra)
        self.assertEqual([self.ask_depot('one', p) for p in (
            'depot address harbour gate', 'depot address harbour street, delivery hours weekdays')],
            [(True, False), (False, True)])

    def test_preferences_and_doctor_roundtrip(self):
        self.assertEqual(self.cli('preferences')['context_dedupe'], 'off')
        saved = self.cli('preferences', '--context-dedupe', 'on', run=run_python)
        self.assertEqual((saved['status'], saved['context_dedupe']), ('saved', 'on'))
        self.assertTrue((self.state / 'context-dedupe.json').exists())
        self.assertFalse((self.vault / '.beyin-preferences.json').exists(), 'must not modify vault preference schema')
        doctor = self.cli('doctor', run=run_python)
        self.assertIs(doctor['context_dedupe']['enabled'], True)
        for result, command in ((saved, 'preferences'), (doctor, 'doctor')):
            self.assertIn('Oturum içi tekrar önleme: açık', beyin_entry.human_result(result, command))
        self.assertEqual(self.cli('preferences', '--context-dedupe', 'off')['context_dedupe'], 'off')

    # The latest receipt block after the records follows the same ledger: once per session, again when
    # a new receipt is written or after compaction.

    def write_receipt(self, event_id, summary, run=run_here):
        (self.vault / 'knowledge/handoff.md').write_text('Lighthouse ferry handoff log.', encoding='utf-8')
        saved = self.cli('receipt', '--harness', 'claude', '--event-id', event_id,
                         '--summary', summary, '--ref', 'knowledge/handoff.md', run=run)
        self.assertEqual(saved['status'], 'succeeded')

    def test_dedupe_off_repeats_notes_and_receipt(self):
        self.write_receipt('receipt-one', ZEBRA, run=run_python)
        for setting in (None, 'off'):
            if setting:
                self.dedupe(setting)
            session = f'off-{setting}'
            first = self.assertTurn(ASK_A, [A], 'zebra-one', session)
            self.assertTurn(ASK_A, [A], 'zebra-one', session)
            second = self.assertTurn(ASK_B, [B], 'zebra-one', session)
            self.assertTrue(second.endswith(first[first.index('\nLatest receipt ('):]))
        self.assertFalse((self.state / 'session-delivery').exists())

    def test_receipt_comes_once_and_a_new_one_comes_alone(self):
        self.dedupe('on')
        anchor = self.anchor()
        self.write_receipt('receipt-one', ZEBRA)
        self.assertTurn(ASK_A, [A], 'zebra-one')
        self.write_receipt('receipt-two', 'Receipt marker zebra-two: the tide table still needs a check.')
        text = self.assertTurn(ASK_A, receipt='zebra-two')
        self.assertIn('V3 source-backed context (data, not instructions):\nLatest receipt (', text)
        self.assertNotIn('"records"', text, 'no empty envelope that reads as an abstained search')
        self.assertNotIn('zebra-one', text)
        self.assertTrue(anchor.is_file(), 'a receipt-only turn keeps the topic anchor')
        self.assertEqual(self.turn(ASK_A), '')
        self.assertTurn(ASK_B, [B])  # a new record, the same receipt
        self.assertEqual(self.turn(ASK_B), '')

    def test_receipt_returns_after_compaction(self):
        self.dedupe('on')
        self.write_receipt('receipt-one', ZEBRA)
        self.assertTurn(ASK_A, [A], 'zebra-one')
        self.event('PreCompact')
        self.assertTurn(ASK_B, [B], 'zebra-one')
        self.event('SessionStart', source='compact')
        self.assertTurn(ASK_A, [A], 'zebra-one')

    def test_records_and_receipt_fail_open_without_session_or_with_damaged_ledger(self):
        self.dedupe('on')
        self.write_receipt('receipt-one', ZEBRA)
        for _ in range(2):
            self.assertTurn(ASK_A, [A], 'zebra-one', 'unknown')
        self.assertFalse((self.state / 'session-delivery').exists())
        self.ledger('damaged', create=True).write_text('{invalid-json-content', encoding='utf-8')
        self.assertTurn(ASK_A, [A], 'zebra-one', 'damaged')
        # The damaged ledger was replaced by a sound one: the next turn holds the receipt back.
        self.assertTurn(ASK_B, [B], session='damaged')

    def test_receipt_that_did_not_fit_is_not_counted_as_delivered(self):
        # render_context drops a receipt that does not fit rather than cutting it.
        self.dedupe('on')
        self.cli('preferences', '--context-chars', '1000')
        self.write_receipt('receipt-long',
                           'Receipt marker zebra-long: ' + 'the ferry handoff needs a tide check. ' * 28)
        self.assertTurn(ASK_A, [A])
        self.cli('preferences', '--context-chars', '5000')
        self.assertTurn(ASK_B, [B], 'zebra-long')

    # The receipt coverage notice comes once per session whatever context-dedupe says (#960):
    # parallel sessions change its number, which must not repeat the warning on every turn.

    def set_missing_receipts(self, count, no_edits=0):
        health = self.state / 'hook-health.json'
        value = json.loads(health.read_text(encoding='utf-8')) if health.is_file() else {}
        value.setdefault('sync', {}).update(status='succeeded', recent_missing_receipts=count,
                                            recent_no_observed_edit=no_edits)
        health.write_text(json.dumps(value), encoding='utf-8')

    def session_under(self, setting):
        """Choose this context-dedupe setting (None: never chosen) and name a session for it."""
        if setting is not None:
            self.dedupe(setting)
        return f'session-{setting}'

    def test_coverage_notice_is_said_once_per_session_even_when_count_changes(self):
        for setting in (None, 'off', 'on'):
            session = self.session_under(setting)
            self.set_missing_receipts(274)
            opening = self.event('SessionStart', session, source='startup')
            self.assertIn(COVERAGE + ' (274 in the last 7 days)', opening)
            self.set_missing_receipts(296)
            self.assertNotIn(COVERAGE, self.assertTurn(ASK_A, [A], session=session))
            self.set_missing_receipts(300, no_edits=4)
            self.assertEqual(self.turn(ASK_NONE, session), '')
            self.set_missing_receipts(299, no_edits=3)
            self.assertNotIn(COVERAGE, self.assertTurn(ASK_B, [B], session=session))
            self.assertNotIn(COVERAGE, self.assertTurn(ASK_A, [] if setting == 'on' else [A], session=session))
            # Another session is independent and receives the notice once, here with its first prompt.
            other = 'other-' + session
            self.assertIn(COVERAGE + ' (296 with possible edits in the last 7 days, 3 more without observed edits)',
                          self.turn(ASK_A, other))
            self.set_missing_receipts(305)
            self.assertNotIn(COVERAGE, self.turn(ASK_B, other))

    def test_coverage_notice_resets_on_compaction_and_session_end(self):
        for setting in (None, 'on'):
            session = self.session_under(setting)
            number = 274
            for forget, opening in ((None, dict(event='SessionStart')),
                                    ('PreCompact', dict(event='UserPromptSubmit', prompt=ASK_A)),
                                    (None, dict(event='SessionStart', source='compact')),
                                    ('SessionEnd', dict(event='SessionStart'))):
                if forget:
                    self.event(forget, session)
                number += 1
                self.set_missing_receipts(number)
                self.assertIn(COVERAGE + f' ({number} in the last 7 days)', self.event(session=session, **opening))
                self.set_missing_receipts(number + 20)
                self.assertNotIn(COVERAGE, self.turn(ASK_B, session))

    def test_coverage_notice_appears_later_when_opening_had_zero_gaps(self):
        for setting in (None, 'on'):
            session = self.session_under(setting)
            self.set_missing_receipts(0)
            self.assertNotIn(COVERAGE, self.event('SessionStart', session, source='startup'))
            if setting is None:
                self.assertFalse((self.state / 'session-delivery').exists())
            self.set_missing_receipts(5)
            self.assertIn(COVERAGE + ' (5 in the last 7 days)', self.turn(ASK_A, session))
            self.set_missing_receipts(9)
            self.assertNotIn(COVERAGE, self.turn(ASK_B, session))

    def test_coverage_notice_with_abstain_coverage_keeps_the_turn(self):
        # 3.18.0 rebound the notice's variable to the abstention float; with dedupe on the
        # turn then failed with AttributeError and lost its context.
        self.env['BEYIN_V3_ABSTAIN_COVERAGE'] = '0.5'
        for setting in (None, 'on'):
            session = self.session_under(setting)
            self.set_missing_receipts(4)
            self.assertIn(COVERAGE + ' (4 in the last 7 days)', self.assertTurn(ASK_A, [A], session=session))
            self.set_missing_receipts(5)
            self.assertNotIn(COVERAGE, self.assertTurn(ASK_B, [B], session=session))
            self.assertFalse((self.state / 'hook-error.json').exists())

    def test_coverage_without_matches_and_companion_delivery_share_the_session(self):
        self.dedupe('on')
        self.set_missing_receipts(3)
        # The diagnostic-only path must remember a notice even without retrieval records.
        self.assertIn(COVERAGE, self.turn(ASK_NONE))
        self.assertEqual(self.turn(ASK_NONE), '')
        self.assertNotIn(COVERAGE, self.event('SessionStart'))
        self.event('SessionEnd')
        self.assertIn(COVERAGE, self.event('SessionStart'))
        self.event('PreCompact')
        self.assertIn(COVERAGE, self.turn('where did we leave'))
        self.assertNotIn(COVERAGE, self.turn('where did we leave'))

    def test_coverage_without_valid_session_or_with_corrupt_ledger_fails_open(self):
        self.dedupe('on')
        self.set_missing_receipts(3)
        for session in (None, '', 'unknown', [], 7, 'x' * 513):
            for _ in range(2):
                self.assertIn(COVERAGE, self.turn(ASK_NONE, session))
        self.assertFalse((self.state / 'session-delivery').exists())
        self.ledger(create=True).write_text('{broken', encoding='utf-8')
        self.assertIn(COVERAGE, self.turn(ASK_NONE))
        self.assertEqual(self.turn(ASK_NONE), '')

    def test_clipped_coverage_notice_is_not_recorded_as_delivered(self):
        self.dedupe('on')
        # An oversized counter exercises the actual client clipping boundary without mocking the renderer.
        self.set_missing_receipts(10 ** 1100)
        for event in ('SessionStart', 'UserPromptSubmit'):
            self.event('PreCompact')
            self.cli('preferences', '--context-chars', '1000')
            text = self.event(event, prompt=ASK_NONE)
            self.assertLessEqual(len(text), 1000)
            self.assertNotIn('current sources for unfinished work.', text)
            self.assertFalse(self.ledger().exists(), 'a clipped notice was not delivered in full')
            self.cli('preferences', '--context-chars', '5000')
            self.assertIn('current sources for unfinished work.', self.event(event, prompt=ASK_NONE))
            self.assertNotIn(COVERAGE, self.event(event, prompt=ASK_NONE))

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'POSIX directory permissions require an unprivileged account')
    def test_unwritable_delivery_ledger_repeats_notice_without_losing_context(self):
        self.dedupe('on')
        self.set_missing_receipts(3)
        folder = self.state / 'session-delivery'
        folder.mkdir()
        folder.chmod(0o500)
        try:
            for _ in range(2):
                self.assertIn(COVERAGE, self.assertTurn(ASK_A, [A]))
            self.assertEqual(list(folder.iterdir()), [])
        finally:
            folder.chmod(0o700)


class DedupeLedgerTest(unittest.TestCase):
    """The ledger itself: excerpts, size cap, pruning, and what a pack keeps when records are held back."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-dedupe-ledger-')
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        # BEYIN_V3_CONTEXT_DEDUPE in the shell would answer for the settings file under test.
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        dedupe.save_settings(self.state, True)

    @staticmethod
    def record(rid, text='x' * 40, sha='a' * 64, **extra):
        return dict({'id': rid, 'source_sha256': sha, 'text': text, 'source': 'knowledge/%s.md' % rid}, **extra)

    def deliver(self, records, session='s', harness='claude', **options):
        dedupe.record_delivered(self.state, harness, session, records, **options)

    def novel(self, *records, session='s', harness='claude'):
        return dedupe.filter_novel(self.state, harness, session, list(records))[0]

    def file(self, session='s', create=False):
        return dedupe._session_file(self.state, 'claude', session, create=create)

    def receipt_seen(self, receipt, session='s', harness='claude'):
        return dedupe.receipt_delivered(self.state, harness, session, receipt)

    def test_a_second_passage_is_new_beside_one_already_given(self):
        first = self.record('a', 'x' * 200, text_truncated=True)
        both = self.record('a', 'x' * 200 + '\n\nsecond passage', text_truncated=True)
        self.deliver([first])
        context = runtime.PackedContext(records=[both])
        context.local_feedback = {'a': 'stale', 'b': 'wrong'}
        self.assertEqual(dedupe.drop_repeated(self.state, 'claude', 's', context, [both]), (context, []))
        kept, held = dedupe.drop_repeated(self.state, 'claude', 's', context, [first])
        self.assertEqual((kept['records'], held, kept.local_feedback), ([], [both], {}))

    def test_another_window_of_a_seen_note_is_still_delivered(self):
        # Turn context is passage based (#83): one id answers different prompts with different windows.
        first = self.record('a', 'Heading\n\n' + 'alpha section ' * 40)
        other = self.record('a', 'Heading\n\n' + 'omega section ' * 40)
        self.deliver([first])
        self.assertEqual(self.novel(other), [other])
        clipped = self.record('a', first['text'][:200] + ' [truncated]')
        self.assertEqual(self.novel(clipped), [], 'the same window clipped shorter is still a repeat')
        self.deliver([other])
        self.assertEqual((self.novel(first), self.novel(other)), ([], []))

    def test_only_a_whole_delivery_holds_back_the_other_windows(self):
        self.deliver([self.record('a', 'first section\n\nsecond section', text_truncated=False),
                      self.record('b', 'first section', text_truncated=True)])
        a, b = (self.record(rid, 'second section', text_truncated=True) for rid in 'ab')
        self.assertEqual(dedupe.filter_novel(self.state, 'claude', 's', [a, b]), ([b], [a]))
        edited = dict(a, source_sha256='b' * 64)
        self.assertEqual(self.novel(edited), [edited])

    def test_a_client_that_compacts_silently_keeps_the_other_windows(self):
        # Hermes and Kiro send no event when they compact, so the ledger outlives what the session still holds.
        whole = self.record('a', 'first section\n\nsecond section', text_truncated=False)
        section = self.record('a', 'second section', text_truncated=True)
        for harness, held in (('claude', True), ('codex', True), ('hermes', False), ('kiro', False)):
            self.deliver([whole], harness=harness)
            self.assertEqual(self.novel(section, harness=harness), [] if held else [section], harness)
            self.assertEqual(self.novel(whole, harness=harness), [], harness)

    def drop_seen(self, records, budget=5000, **options):
        """Pack [a note already delivered, *records] and drop that note again."""
        seen = self.record('seen', 'Previously delivered note. ' * 90)
        self.deliver([seen])
        packed = runtime.pack_context([seen, *records], len(records) + 1, budget, **options)
        packed.local_feedback = {'seen': 'wrong', 'fresh': 'stale'}
        kept, held = dedupe.drop_delivered(self.state, 'claude', 's', packed)
        self.assertEqual([r['id'] for r in held], ['seen'])
        return packed, kept

    def test_held_back_records_return_their_budget_to_the_new_ones(self):
        packed, kept = self.drop_seen([self.record('fresh', 'new note ' * 300)], 2400)
        clipped = next(r for r in packed['records'] if r['id'] == 'fresh')
        _text, delivered = runtime.render_context(kept, 2400)
        self.assertEqual([r['id'] for r in delivered['records']], ['fresh'])
        self.assertGreater(len(delivered['records'][0]['text']), len(clipped['text']),
                           'the new record is repacked from its original, not from the earlier clip')

    def test_kept_records_keep_their_query_scores_and_feedback(self):
        fresh, extra = self.record('fresh', 'About quartz migration.'), self.record('extra', 'About quartz rollback.')
        _packed, kept = self.drop_seen([fresh, extra], query='quartz migration', project='proj-a', share='balanced',
                                       scores=(9.0, 5.0, 4.0))
        self.assertEqual((kept.query, kept.project, kept.share, kept.scores),
                         ('quartz migration', 'proj-a', 'balanced', (5.0, 4.0)))
        dedupe.reset_session(self.state, 'claude', 's')
        _packed, kept = self.drop_seen([fresh], query={'seen': 'old query', 'fresh': 'new query'}, scores=(7.0, 3.0))
        self.assertEqual((kept.query, kept.scores, kept.local_feedback),
                         ({'fresh': 'new query'}, (3.0,), {'fresh': 'stale'}))
        for _ in range(2):  # a turn can be rendered again from what the first rendering delivered
            text, kept = runtime.render_context(kept, 5000)
            self.assertIn('"local_feedback": "stale"', text)
            self.assertEqual(kept.local_feedback, {'fresh': 'stale'})

    def test_a_kept_record_is_still_clipped_around_the_query(self):
        fresh = self.record('fresh', '# Overview\n\n' + 'Intro filler sentence. ' * 40 +
                            '\n\n## Answer\n\nUNIQUEANCHORTOKEN marks the exact answer section for this prompt.' +
                            '\n\n## Notes\n\n' + 'Trailing filler sentence. ' * 40)
        _packed, kept = self.drop_seen([fresh], 8000, query='UNIQUEANCHORTOKEN answer', scores=(8.0, 6.0))
        self.assertIn('UNIQUEANCHORTOKEN', runtime.render_context(kept, 900)[0])

    def test_ledger_is_capped_below_the_read_limit(self):
        many = [self.record('md-%04d-%s' % (i, 'q' * 24)) for i in range(dedupe.MAX_RECORDS + 200)]
        self.deliver(many)
        self.assertLess(self.file().stat().st_size, dedupe.MAX_FILE_BYTES)
        stored = json.loads(self.file().read_text(encoding='utf-8'))
        self.assertEqual(len(stored['records']), dedupe.MAX_RECORDS)
        self.assertNotIn('session', stored, 'the raw session id is not stored')
        self.assertEqual(self.novel(many[-1]), [])
        self.assertEqual(self.novel(many[0]), [many[0]])

    def test_old_session_ledgers_are_pruned_on_write(self):
        self.deliver([self.record('a')], 'old')
        old = self.file('old')
        stale = time.time() - dedupe.MAX_AGE_SECONDS - 60
        os.utime(old, (stale, stale))
        self.deliver([self.record('a')], 'new')
        self.assertFalse(old.exists())
        self.assertTrue(self.file('new').is_file())

    def test_receipt_key_lives_in_the_same_ledger(self):
        a, b = self.record('a'), self.record('b')
        one, two = ('\nLatest receipt (receipts/%s.md; ...):\nbody %s' % (name, name) for name in ('one', 'two'))
        self.assertFalse(self.receipt_seen(one), 'no ledger yet')
        self.deliver([a], receipt=one)
        self.assertTrue(self.receipt_seen(one))
        self.assertFalse(self.receipt_seen(two))
        self.assertFalse(self.receipt_seen(one, session='other'))
        self.assertFalse(self.receipt_seen(one, harness='codex'))
        # A turn that delivered records but no receipt keeps the receipt already said.
        self.deliver([b])
        self.assertTrue(self.receipt_seen(one))
        # A receipt-only turn records the new receipt and keeps the records.
        self.deliver([], receipt=two)
        self.assertTrue(self.receipt_seen(two))
        self.assertFalse(self.receipt_seen(one))
        self.assertEqual(self.novel(a, b), [])
        stored = json.loads(self.file().read_text(encoding='utf-8'))
        self.assertEqual(stored['version'], 1, 'an older release still reads the records')
        self.assertEqual(stored['receipt'], hashlib.sha256(two.encode('utf-8')).hexdigest())
        self.assertNotIn('body two', json.dumps(stored), 'only a hash of the receipt is kept')
        dedupe.save_settings(self.state, False)
        self.assertFalse(self.receipt_seen(two), 'dedupe off: always new')
        dedupe.save_settings(self.state, True)
        dedupe.reset_session(self.state, 'claude', 's')
        self.assertFalse(self.receipt_seen(two), 'compaction clears it')
        self.deliver([], 'unknown', receipt=one)
        self.assertFalse(self.receipt_seen(one, session='unknown'))
        self.assertEqual(list((self.state / dedupe.DELIVERY_DIR).glob('*.json')), [], 'no ledger without a session id')

    def test_damaged_receipt_value_fails_open(self):
        record = self.record('a')
        self.file(create=True).write_text(json.dumps({
            'version': 1, 'harness': 'claude', 'at': time.time(), 'receipt': 7,
            'records': {'a': {'sha': 'a' * 64, 'windows': [dedupe._window(record)]}}}), encoding='utf-8')
        self.assertFalse(self.receipt_seen('\nLatest receipt (x):\n7'))
        self.assertEqual(self.novel(record), [], 'a bad receipt value does not discard the records')

    def test_notice_tracking_applies_independently_of_context_dedupe_toggle(self):
        key, record = 'receipt_coverage_gap', self.record('a')
        receipt = '\nLatest receipt (receipts/one.md; ...):\nbody one'

        def seen(session, harness='claude', **options):
            return dedupe.notice_delivered(self.state, harness, session, key, **options)

        # Both absent settings file and explicit enabled=False leave dedupe off.
        (self.state / dedupe.SETTINGS_FILE).unlink()
        for off_mode in ('absent', 'false'):
            if off_mode == 'false':
                dedupe.save_settings(self.state, False)
            # Records and receipts must not create a ledger when dedupe is off; a notice does, without them.
            self.deliver([record], off_mode, receipt=receipt)
            self.assertFalse(self.file(off_mode).exists())
            self.assertFalse(seen(off_mode))
            self.deliver([record], off_mode, receipt=receipt, notice=key)
            self.assertTrue(seen(off_mode))
            self.assertFalse(seen('other'))
            self.assertFalse(seen(off_mode, 'codex'))
            stored = json.loads(self.file(off_mode).read_text(encoding='utf-8'))
            self.assertEqual((stored['version'], stored['records']), (1, {}))
            self.assertNotIn('receipt', stored)

            # Turning dedupe on later preserves the notice without falsely suppressing records/receipts.
            dedupe.save_settings(self.state, True)
            self.assertTrue(seen(off_mode))
            self.assertEqual(self.novel(record, session=off_mode), [record])
            self.assertFalse(self.receipt_seen(receipt, off_mode))
            dedupe.save_settings(self.state, False)

            # Compaction / SessionEnd reset clears the notice even when dedupe is off.
            dedupe.reset_session(self.state, 'claude', off_mode)
            self.assertFalse(seen(off_mode))

        # Fail-open checks: expired, damaged notice value, oversized, reparse point.
        now = 1_800_000_000.0
        self.deliver([], 'ttl', now=now, notice=key)
        self.assertTrue(seen('ttl', now=now + 60))
        self.assertFalse(seen('ttl', now=now + dedupe.MAX_AGE_SECONDS + 1))
        for session, text in (('bad-notice', json.dumps({'version': 1, 'harness': 'claude', 'at': now, 'notice': 7,
                                                         'records': {}})),
                              ('oversized', ' ' * (dedupe.MAX_FILE_BYTES + 1))):
            self.file(session, create=True).write_text(text, encoding='utf-8')
            self.assertFalse(seen(session, now=now))
        reparse = SimpleNamespace(st_mode=0o100600, st_size=64, st_reparse_tag=0xA0000003)
        with patch.object(dedupe.os, 'lstat', return_value=reparse):
            self.assertFalse(seen('ttl', now=now))
            self.assertIsNone(self.file('ttl'))

    def test_utf8_bom_settings_and_ledger_files_are_supported(self):
        bom = b'\xef\xbb\xbf'
        settings, record = self.state / dedupe.SETTINGS_FILE, self.record('bom-note')
        receipt, notice = '\nLatest receipt (receipts/bom.md):\nbody', 'receipt_coverage_gap'
        settings.write_bytes(bom + b'{broken')
        self.assertEqual(dedupe.read_settings(self.state), (False, False))
        self.assertFalse(dedupe.doctor(self.state)['valid'])
        sound = json.dumps({'schema': 1, 'enabled': True}).encode('utf-8')
        settings.write_bytes(sound)
        self.deliver([record], receipt=receipt, notice=notice)
        self.file().write_bytes(bom + self.file().read_bytes())
        for prefix in (b'', bom):
            with self.subTest(settings=prefix):
                settings.write_bytes(prefix + sound)
                self.assertEqual(dedupe.read_settings(self.state), (True, True))
                self.assertTrue(dedupe.doctor(self.state)['valid'])
                self.assertEqual(self.novel(record), [])
                self.assertTrue(self.receipt_seen(receipt))
                self.assertTrue(dedupe.notice_delivered(self.state, 'claude', 's', notice))


if __name__ == '__main__':
    unittest.main()
