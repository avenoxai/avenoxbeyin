#!/usr/bin/env python3
"""Session-scoped context deduplication contracts (#363)."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ, isolated_path, patient_hook

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
HOOK = SCRIPTS / 'beyin_v3_hook.py'
spec = importlib.util.spec_from_file_location('v3_dedupe_evaluator', ROOT / 'scripts/evaluate_v3.py')
evaluator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluator)

NOTE_A = 'Quartz observatory calibration: the GoPlus quota is wasted because every candidate is rescanned.'
NOTE_B = 'PostgreSQL performance indexing: btree indexes are ideal for equality and range queries.'


class ContextDedupeHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-dedupe-hook-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        home = root / 'home'
        home.mkdir()
        self.env = {'HOME': str(home), 'USERPROFILE': str(home), 'APPDATA': str(home / 'appdata'),
                    'LOCALAPPDATA': str(home / 'localappdata'), 'TEMP': str(root), 'TMP': str(root),
                    'PATH': isolated_path(), 'PYTHONIOENCODING': 'utf-8', 'PYTHONDONTWRITEBYTECODE': '1',
                    'BEYIN_V3_NO_SPAWN': '1'}
        for key in ('SYSTEMROOT', 'WINDIR'):
            if key in os.environ:
                self.env[key] = os.environ[key]
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        from beyin_v3_sync import SyncEngine
        self.sync_engine = SyncEngine
        self.note_a_path = self.vault / 'knowledge/goplus-quota.md'
        self.note_a_path.parent.mkdir(parents=True)
        self.note_a_path.write_text(NOTE_A, encoding='utf-8')
        self.note_b_path = self.vault / 'knowledge/postgres-index.md'
        self.note_b_path.write_text(NOTE_B, encoding='utf-8')
        self.sync_engine(self.vault, self.state).sync()

    def cli(self, *args):
        result = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'),
                                 '--vault', str(self.vault), '--state', str(self.state), *args],
                                capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def invoke(self, event, session_id='test-session', prompt=None, source=None, extra_env=None, launcher=None):
        payload = {'hook_event_name': event, 'session_id': session_id,
                   'event_id': f'evt-{event}', 'cwd': str(self.vault)}
        if prompt is not None:
            payload['prompt'] = prompt
        if source is not None:
            payload['source'] = source
        env = dict(self.env, **(extra_env or {}))
        launcher = launcher or patient_hook(self.vault.parent, HOOK)
        result = subprocess.run([sys.executable, str(launcher), '--vault', str(self.vault), '--state', str(self.state),
                                 '--harness', 'claude'], input=json.dumps(payload), capture_output=True,
                                text=True, env=env, check=True)
        return json.loads(result.stdout)

    def test_a_new_vault_holds_back_what_the_session_already_has(self):
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'), ['knowledge/goplus-quota.md'])
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'), {})
        self.invoke('SessionStart', source='compact')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'), ['knowledge/goplus-quota.md'])

    def test_dedupe_off_repeats_the_delivery(self):
        self.cli('preferences', '--context-dedupe', 'off')
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))
        res2 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res2.get('hookSpecificOutput', {}).get('additionalContext', ''))

    def test_dedupe_on_suppresses_duplicate_injections_in_same_session(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Turn 1: delivers Note A
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))
        # Turn 2: identical match in same session -> suppressed completely!
        res2 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertEqual(res2, {})

    def test_dedupe_mixed_novel_and_duplicate_delivers_only_novel(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Turn 1: query matches Note A
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))
        self.assertNotIn('knowledge/postgres-index.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))

        # Turn 2: query matches both Note A and Note B
        res2 = self.invoke('UserPromptSubmit', prompt='GoPlus quota and postgres performance indexing')
        ctx2 = res2.get('hookSpecificOutput', {}).get('additionalContext', '')
        # Note A was already delivered, so only Note B is novel!
        self.assertNotIn('knowledge/goplus-quota.md', ctx2)
        self.assertIn('knowledge/postgres-index.md', ctx2)

    def test_other_section_of_a_note_delivered_whole_is_held_back(self):
        # Alone, the note fits whole. Beside another match only its section does, which the session has seen.
        self.note_a_path.write_text(
            '# Greenhouse\n\n## Irrigation\n\n' + 'The irrigation valve opens at dawn on weekdays. ' * 44
            + '\n\n## Packaging\n\n' + 'The packaging carton is sealed with amber tape. ' * 44, encoding='utf-8')
        self.note_b_path.write_text(
            '# Warehouse\n\n' + 'The packaging carton is stacked on the lower shelf. ' * 44, encoding='utf-8')
        self.sync_engine(self.vault, self.state).sync()
        self.cli('preferences', '--context-dedupe', 'on')
        first = self.invoke('UserPromptSubmit', prompt='when does the irrigation valve open')
        self.assertIn('amber tape', first['hookSpecificOutput']['additionalContext'])
        second = self.invoke('UserPromptSubmit', prompt='where is the packaging carton')
        second = second['hookSpecificOutput']['additionalContext']
        self.assertIn('lower shelf', second)
        self.assertNotIn('amber tape', second)

    def test_a_note_the_client_guard_cut_is_not_counted_as_delivered(self):
        # A note dense in emoji or Cyrillic can leave a turn over the client's own measure even after the
        # second render; fit_client then cuts the tail. Here it cuts inside Note B.
        folder = self.vault.parent / 'cut'
        folder.mkdir()
        launcher = patient_hook(folder, HOOK)
        code = launcher.read_text(encoding='utf-8')
        self.assertIn('hook.run_installed()', code)
        launcher.write_text(code.replace('hook.run_installed()', """import beyin_v3_companion as companion
companion.fit_client = lambda harness, text: text.partition('range queries')[0]
hook.run_installed()"""), encoding='utf-8')
        self.cli('preferences', '--context-dedupe', 'on')
        prompt = 'GoPlus quota and postgres performance indexing'
        first = self.invoke('UserPromptSubmit', prompt=prompt, launcher=launcher)
        first = first['hookSpecificOutput']['additionalContext']
        self.assertIn('knowledge/postgres-index.md', first)
        self.assertNotIn('range queries', first)
        second = self.invoke('UserPromptSubmit', prompt=prompt)['hookSpecificOutput']['additionalContext']
        self.assertIn(NOTE_B, second)
        self.assertEqual(NOTE_A in second, NOTE_A not in first)
        self.assertEqual(self.invoke('UserPromptSubmit', prompt=prompt), {})

    def test_an_edited_note_and_a_compacted_session_get_every_section_again(self):
        def note(tape):
            self.note_a_path.write_text(
                '# Greenhouse\n\n## Irrigation\n\n' + 'The irrigation valve opens at dawn on weekdays. ' * 20
                + '\n\n## Packaging\n\n' + 'The packaging carton is sealed with %s tape. ' % tape * 20, encoding='utf-8')
            self.sync_engine(self.vault, self.state).sync()

        def turn(prompt):
            return self.invoke('UserPromptSubmit', prompt=prompt).get('hookSpecificOutput', {}).get('additionalContext', '')
        note('amber')
        self.cli('preferences', '--context-dedupe', 'on')
        self.assertIn('amber tape', turn('when does the irrigation valve open'))
        self.assertEqual(turn('where is the packaging carton'), '')
        note('green')
        self.assertIn('green tape', turn('where is the packaging carton'))
        self.assertEqual(turn('when does the irrigation valve open'), '')
        self.invoke('PreCompact')
        self.assertIn('weekdays', turn('when does the irrigation valve open'))
        self.assertEqual(turn('where is the packaging carton'), '')

    def test_a_note_that_left_in_another_form_than_the_search_had_is_held_back(self):
        # The search has room for the whole section, the finished turn beside its header only for the paragraph
        # that answers. The two begin differently, so the note came back word for word with every prompt.
        import beyin_v3_dedupe as dedupe
        import beyin_v3_hook as hook
        from beyin_v3 import MemoryStore
        self.cli('preferences', '--context-dedupe', 'on')
        prompt, other_form = 'when does the irrigation valve open', 0
        for size in range(4480, 4760, 20):
            self.note_a_path.write_text(
                '# Greenhouse\n\n## Rota\n\n' + ('The gardeners swap their shifts on Friday. ' * 120)[:size]
                + '\n\nThe irrigation valve opens at dawn on weekdays.\n', encoding='utf-8')
            self.sync_engine(self.vault, self.state).sync()
            store, payload = MemoryStore(self.state, self.vault), {'session_id': f's{size}', 'prompt': prompt}
            found = []
            for _ in range(2):
                lookup = hook._prompt_lookup(store, 'claude', payload, prompt, None, 5000, '', cache=False)
                turn = hook.prompt_context(store, 'claude', payload, 5000, lookup=lookup, session='s', dedupe_enabled=True)
                found.append([r['text'] for r in turn.delivered['records']])
                dedupe.record_delivered(self.state, 'claude', payload['session_id'], turn.delivered['records'])
                other_form += len(found) == 1 and [r['text'][:150] for r in lookup[1]['records']] != [
                    text[:150] for text in found[0]]
            self.assertEqual((len(found[0]), found[1]), (1, []), size)
            self.assertIn('irrigation valve opens', found[0][0])
        self.assertGreater(other_form, 0)  # some size between the two rooms must have been met

    def test_a_second_passage_is_new_beside_one_already_given(self):
        import beyin_v3_dedupe as dedupe
        from beyin_v3 import PackedContext
        self.cli('preferences', '--context-dedupe', 'on')
        def record(text):
            return {'id': 'a', 'source_sha256': 'c' * 64, 'text': text, 'text_truncated': True}
        first, both = record('x' * 200), record('x' * 200 + '\n\nsecond passage')
        dedupe.record_delivered(self.state, 'claude', 's', [first])
        context = PackedContext(records=[both])
        context.local_feedback = {'a': 'stale', 'b': 'wrong'}
        self.assertEqual(dedupe.drop_repeated(self.state, 'claude', 's', context, [both]), (context, []))
        kept, held = dedupe.drop_repeated(self.state, 'claude', 's', context, [first])
        self.assertEqual((kept['records'], held, kept.local_feedback), ([], [both], {}))

    def test_the_other_section_comes_when_the_best_one_was_already_given(self):
        # The note's best passage was already given, so the whole note was held back and the second
        # section, never shown, was lost without a word.
        self.cli('preferences', '--context-dedupe', 'on')
        filler = 'The rest of this section lists older entries one after another. ' * 14
        self.note_a_path.write_text(
            '# Depot guide\n\n## Depot address\n\nThe depot address is Harbour Street, gate three. The entrance faces the '
            'ferry landing, the guard asks for a card and the lift stops on the second floor near the key cabinet.\n\n'
            '## Delivery hours\n\nDelivery hours run from nine to five on weekdays. ' + filler
            + '\n\n## Fuel\n\n' + filler + '\n\n## Upkeep\n\n' + filler + '\n\n## Archive\n\n' + filler * 2 + '\n', encoding='utf-8')
        self.sync_engine(self.vault, self.state).sync()
        def ask(session, prompt):
            context = self.invoke('UserPromptSubmit', session, prompt).get('hookSpecificOutput', {}).get('additionalContext', '')
            return 'gate three' in context, 'nine to five' in context
        address, both, hours = ('depot address harbour gate', 'depot address harbour street, delivery hours weekdays',
                                'delivery hours weekdays')
        self.assertEqual([ask('one', p) for p in (address, both, both, hours)],
                         [(True, False), (False, True), (False, False), (False, False)])
        self.assertEqual([ask('two', p) for p in (both, both, address, hours)],
                         [(True, True), (False, False), (False, False), (False, False)])

    def test_the_other_section_comes_when_the_budget_holds_only_the_given_one(self):
        # Other matching notes left this record room for one passage: its text was exactly the one given
        # before, so the whole note counted as given and the second section was lost.
        self.cli('preferences', '--context-dedupe', 'on')
        filler = 'The rest of this section lists older entries one after another. ' * 11
        extra = ''.join(f'\n\n## Extra {n}\n\n{filler * 2}' for n in range(6))
        self.note_a_path.write_text(
            '# Depot guide\n\n## Depot address\n\nThe depot address is Harbour Street, gate three. ' + filler
            + '\n\n## Delivery hours\n\nDelivery hours run from nine to five on weekdays. ' + filler + extra, encoding='utf-8')
        for n in range(4):
            (self.note_a_path.parent / f'older{n}.md').write_text(
                f'# Older {n}\n\n## Entry\n\nStreet delivery hours, entry {n}. ' + filler + extra, encoding='utf-8')
        self.sync_engine(self.vault, self.state).sync()
        seen = []
        for prompt in ('depot address harbour gate', 'depot address harbour street, delivery hours weekdays'):
            context = self.invoke('UserPromptSubmit', 'one', prompt).get('hookSpecificOutput', {}).get('additionalContext', '')
            seen.append(('gate three' in context, 'nine to five' in context))
        self.assertEqual(seen, [(True, False), (False, True)])

    def test_dedupe_reinjects_when_source_sha256_changes(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Turn 1: delivers Note A
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))

        # User edits Note A on disk and syncs
        self.note_a_path.write_text(NOTE_A + '\nUpdated with fresh benchmarks.', encoding='utf-8')
        self.sync_engine(self.vault, self.state).sync()

        # Turn 2: same prompt now delivers Note A because its source_sha256 changed!
        res2 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        ctx2 = res2.get('hookSpecificOutput', {}).get('additionalContext', '')
        self.assertIn('knowledge/goplus-quota.md', ctx2)
        self.assertIn('Updated with fresh benchmarks', ctx2)

    def test_dedupe_resets_on_pre_compact(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Turn 1: delivers Note A
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))

        # Turn 2: suppressed
        res2 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertEqual(res2, {})

        # Compaction occurs
        self.invoke('PreCompact')

        # Turn 3: Note A is delivered again into the compacted context!
        res3 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res3.get('hookSpecificOutput', {}).get('additionalContext', ''))

    def test_dedupe_resets_on_session_start_compact(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Turn 1: delivers Note A
        res1 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))

        # Claude Code emits SessionStart with source: compact
        self.invoke('SessionStart', source='compact')

        # Turn 2: Note A is delivered again
        res2 = self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res2.get('hookSpecificOutput', {}).get('additionalContext', ''))

    def test_dedupe_isolated_per_session(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Session 1: delivers Note A
        res1 = self.invoke('UserPromptSubmit', session_id='session-1', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res1.get('hookSpecificOutput', {}).get('additionalContext', ''))

        # Session 2: also delivers Note A (isolated per session)
        res2 = self.invoke('UserPromptSubmit', session_id='session-2', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res2.get('hookSpecificOutput', {}).get('additionalContext', ''))

    def test_dedupe_session_end_cleans_up(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.invoke('UserPromptSubmit', session_id='ephemeral-sess', prompt='why is the GoPlus quota wasted')
        import beyin_v3_dedupe as dedupe
        file_path = dedupe._session_file(self.state, 'claude', 'ephemeral-sess')
        self.assertTrue(file_path.is_file())

        self.invoke('SessionEnd', session_id='ephemeral-sess')
        self.assertFalse(file_path.exists())

    def test_dedupe_preferences_and_doctor_roundtrip(self):
        # 1. Default preferences: context_dedupe is on
        prefs_default = self.cli('preferences')
        self.assertEqual(prefs_default.get('context_dedupe'), 'on')
        self.assertFalse((self.state / 'context-dedupe.json').exists())
        self.assertFalse((self.vault / '.beyin-preferences.json').exists())

        # 2. Enable context_dedupe
        saved = self.cli('preferences', '--context-dedupe', 'on')
        self.assertEqual(saved['status'], 'saved')
        self.assertEqual(saved['context_dedupe'], 'on')
        self.assertTrue((self.state / 'context-dedupe.json').exists())
        self.assertFalse((self.vault / '.beyin-preferences.json').exists(), 'must not modify vault preference schema')

        # 3. Doctor reports context_dedupe enabled
        doc = self.cli('doctor')
        self.assertEqual(doc.get('context_dedupe', {}).get('enabled'), True)

        # 4. Human readable output
        sys.path.insert(0, str(ROOT / 'scripts'))
        import beyin_entry
        human_prefs = beyin_entry.human_result(saved, 'preferences')
        self.assertIn('Oturum içi tekrar önleme: açık', human_prefs)
        human_doc = beyin_entry.human_result(doc, 'doctor')
        self.assertIn('Oturum içi tekrar önleme: açık', human_doc)

        # 5. Disable context_dedupe
        disabled = self.cli('preferences', '--context-dedupe', 'off')
        self.assertEqual(disabled['context_dedupe'], 'off')

    def test_dedupe_fail_open_on_damaged_ledger(self):
        self.cli('preferences', '--context-dedupe', 'on')
        # Corrupt the session delivery ledger file
        import beyin_v3_dedupe as dedupe
        path = dedupe._session_file(self.state, 'claude', 'damaged-session', create=True)
        path.write_text('{invalid-json-content', encoding='utf-8')

        # Hook must fail open and deliver context normally without crashing
        res = self.invoke('UserPromptSubmit', session_id='damaged-session', prompt='why is the GoPlus quota wasted')
        self.assertIn('knowledge/goplus-quota.md', res.get('hookSpecificOutput', {}).get('additionalContext', ''))

    def test_all_duplicate_turn_keeps_the_continuity_anchor(self):
        # Maintainer change: a turn whose records were all held back still anchors the topic, so a
        # vague follow-up after compaction can inherit it instead of losing the thread.
        self.cli('preferences', '--context-dedupe', 'on')
        from beyin_v3 import MemoryStore
        from beyin_v3_continuity import _path
        anchor = _path(MemoryStore(self.state, self.vault), 'claude', 'test-session')
        self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted')
        self.assertTrue(anchor.is_file())
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'), {})
        self.assertTrue(anchor.is_file(), 'an all-duplicate turn must not erase the topic anchor')

    def test_missing_session_id_never_dedupes(self):
        self.cli('preferences', '--context-dedupe', 'on')
        for _ in range(2):
            res = self.invoke('UserPromptSubmit', session_id='unknown', prompt='why is the GoPlus quota wasted')
            self.assertIn('knowledge/goplus-quota.md', res.get('hookSpecificOutput', {}).get('additionalContext', ''))
        self.assertFalse((self.state / 'session-delivery').exists())

    # The latest receipt block appended after the records (#363, reported by grogureis) follows
    # the same ledger: once per session, again when a new receipt is written or after compaction.

    @staticmethod
    def context_of(result):
        return result.get('hookSpecificOutput', {}).get('additionalContext', '')

    def write_receipt(self, event_id, summary):
        handoff = self.vault / 'knowledge/handoff.md'
        if not handoff.exists():
            handoff.write_text('Lighthouse ferry handoff log.', encoding='utf-8')
        saved = self.cli('receipt', '--harness', 'claude', '--event-id', event_id,
                         '--summary', summary, '--ref', 'knowledge/handoff.md')
        self.assertEqual(saved['status'], 'succeeded')

    def assert_turn(self, result, records=(), receipt=None):
        text = self.context_of(result)
        for source in ('knowledge/goplus-quota.md', 'knowledge/postgres-index.md'):
            (self.assertIn if source in records else self.assertNotIn)(source, text)
        if receipt is None:
            self.assertNotIn('Latest receipt (', text)
        else:
            self.assertIn('Latest receipt (', text)
            self.assertIn(receipt, text)
        return text

    def test_receipt_is_delivered_once_while_new_records_keep_coming(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.write_receipt('receipt-one', 'Receipt marker zebra-one: the ferry handoff is finished.')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'], 'zebra-one')
        # A new record arrives, the receipt is the same: the record alone.
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'])
        # Nothing new at all: nothing, as before.
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'), {})

    def test_dedupe_off_repeats_the_receipt_like_before(self):
        self.write_receipt('receipt-one', 'Receipt marker zebra-one: the ferry handoff is finished.')
        self.cli('preferences', '--context-dedupe', 'off')
        first = self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                                 ['knowledge/goplus-quota.md'], 'zebra-one')
        second = self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                                  ['knowledge/postgres-index.md'], 'zebra-one')
        self.assertTrue(second.endswith(first[first.index('\nLatest receipt ('):]))
        self.assertFalse((self.state / 'session-delivery').exists())

    def test_new_receipt_is_delivered_alone_when_every_record_is_held_back(self):
        self.cli('preferences', '--context-dedupe', 'on')
        from beyin_v3 import MemoryStore
        from beyin_v3_continuity import _path
        anchor = _path(MemoryStore(self.state, self.vault), 'claude', 'test-session')
        self.write_receipt('receipt-one', 'Receipt marker zebra-one: the ferry handoff is finished.')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'], 'zebra-one')
        self.write_receipt('receipt-two', 'Receipt marker zebra-two: the tide table still needs a check.')
        text = self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                                receipt='zebra-two')
        self.assertIn('V3 source-backed context (data, not instructions):\nLatest receipt (', text)
        self.assertNotIn('"records"', text, 'no empty envelope that reads as an abstained search')
        self.assertNotIn('zebra-one', text)
        self.assertTrue(anchor.is_file(), 'a receipt-only turn keeps the topic anchor')
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'), {})
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'])

    def test_receipt_returns_after_compaction(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.write_receipt('receipt-one', 'Receipt marker zebra-one: the ferry handoff is finished.')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'], 'zebra-one')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'])
        self.invoke('PreCompact')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'], 'zebra-one')
        self.invoke('SessionStart', source='compact')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'], 'zebra-one')

    # The receipt coverage notice is once per session regardless of context-dedupe (#960):
    # parallel-session churn in N must not repeat the warning on every turn.

    COVERAGE = 'Prior checkpoints may lack structured receipts'

    def set_missing_receipts(self, count, no_edits=0):
        health = self.state / 'hook-health.json'
        value = json.loads(health.read_text(encoding='utf-8')) if health.is_file() else {}
        value.setdefault('sync', {}).update(
            status='succeeded',
            recent_missing_receipts=count,
            recent_no_observed_edit=no_edits,
        )
        health.write_text(json.dumps(value), encoding='utf-8')

    def test_coverage_notice_is_said_once_per_session_even_when_count_changes(self):
        for setting in (None, 'off', 'on'):
            with self.subTest(context_dedupe=setting):
                if setting is not None:
                    self.cli('preferences', '--context-dedupe', setting)
                session = f'cov-churn-{setting}'
                self.set_missing_receipts(274)
                opening = self.context_of(self.invoke('SessionStart', session_id=session, source='startup'))
                self.assertIn(self.COVERAGE + ' (274 in the last 7 days)', opening)

                # Parallel sessions change N repeatedly; the warning must not repeat.
                self.set_missing_receipts(296)
                turn1 = self.assert_turn(self.invoke('UserPromptSubmit', session_id=session,
                                                     prompt='why is the GoPlus quota wasted'),
                                         ['knowledge/goplus-quota.md'])
                self.assertNotIn(self.COVERAGE, turn1, 'the opening already delivered the notice')

                self.set_missing_receipts(300, no_edits=4)
                self.assertEqual(self.invoke('UserPromptSubmit', session_id=session,
                                             prompt='unmatched zeppelin'), {},
                                 'an unmatched turn stays silent instead of repeating the notice')

                self.set_missing_receipts(299, no_edits=3)
                turn3 = self.assert_turn(self.invoke('UserPromptSubmit', session_id=session,
                                                     prompt='how does postgres performance indexing work'),
                                         ['knowledge/postgres-index.md'])
                self.assertNotIn(self.COVERAGE, turn3, 'a fluctuating count must not repeat the notice')

                # Dedupe toggle semantics for regular records stay intact.
                repeat = self.invoke('UserPromptSubmit', session_id=session,
                                     prompt='why is the GoPlus quota wasted')
                if setting != 'off':
                    self.assertEqual(repeat, {})
                else:
                    self.assertIn('knowledge/goplus-quota.md', self.context_of(repeat))
                    self.assertNotIn(self.COVERAGE, self.context_of(repeat))

                # Another session is independent and receives the notice once.
                other = f'other-{setting}'
                self.assertIn(self.COVERAGE + ' (296 with possible edits in the last 7 days, 3 more without observed edits)',
                              self.context_of(self.invoke('UserPromptSubmit', session_id=other,
                                                          prompt='why is the GoPlus quota wasted')))
                self.set_missing_receipts(305)
                self.assertNotIn(self.COVERAGE, self.context_of(
                    self.invoke('UserPromptSubmit', session_id=other, prompt='how does postgres performance indexing work')))

    def test_coverage_notice_without_session_start_suppresses_later_turns(self):
        for setting in (None, 'on'):
            with self.subTest(context_dedupe=setting):
                if setting is not None:
                    self.cli('preferences', '--context-dedupe', setting)
                session = f'no-start-{setting}'
                self.set_missing_receipts(274)
                first = self.context_of(self.invoke('UserPromptSubmit', session_id=session,
                                                    prompt='why is the GoPlus quota wasted'))
                self.assertIn(self.COVERAGE + ' (274 in the last 7 days)', first)
                self.set_missing_receipts(296)
                second = self.context_of(self.invoke('UserPromptSubmit', session_id=session,
                                                     prompt='how does postgres performance indexing work'))
                self.assertNotIn(self.COVERAGE, second)
                self.set_missing_receipts(300, no_edits=2)
                self.assertEqual(self.invoke('UserPromptSubmit', session_id=session,
                                             prompt='unmatched zeppelin'), {})

    def test_coverage_notice_resets_on_compaction_and_session_end(self):
        for setting in (None, 'on'):
            with self.subTest(context_dedupe=setting):
                if setting is not None:
                    self.cli('preferences', '--context-dedupe', setting)
                session = f'reset-{setting}'
                self.set_missing_receipts(274)
                self.assertIn(self.COVERAGE, self.context_of(self.invoke('SessionStart', session_id=session)))
                self.set_missing_receipts(296)
                self.assertNotIn(self.COVERAGE, self.context_of(
                    self.invoke('UserPromptSubmit', session_id=session, prompt='why is the GoPlus quota wasted')))

                # PreCompact clears the session notice marker.
                self.invoke('PreCompact', session_id=session)
                self.set_missing_receipts(300)
                self.assertIn(self.COVERAGE + ' (300 in the last 7 days)', self.context_of(
                    self.invoke('UserPromptSubmit', session_id=session, prompt='why is the GoPlus quota wasted')))
                self.set_missing_receipts(301)
                self.assertNotIn(self.COVERAGE, self.context_of(
                    self.invoke('UserPromptSubmit', session_id=session, prompt='how does postgres performance indexing work')))

                # SessionStart(source="compact") resets and delivers once in the compacted opening.
                self.set_missing_receipts(302)
                self.assertIn(self.COVERAGE + ' (302 in the last 7 days)', self.context_of(
                    self.invoke('SessionStart', session_id=session, source='compact')))
                self.set_missing_receipts(303)
                self.assertNotIn(self.COVERAGE, self.context_of(
                    self.invoke('UserPromptSubmit', session_id=session, prompt='why is the GoPlus quota wasted')))

                # SessionEnd clears the session notice marker.
                self.invoke('SessionEnd', session_id=session)
                self.set_missing_receipts(304)
                self.assertIn(self.COVERAGE + ' (304 in the last 7 days)', self.context_of(
                    self.invoke('SessionStart', session_id=session)))
                self.set_missing_receipts(305)
                self.assertNotIn(self.COVERAGE, self.context_of(
                    self.invoke('UserPromptSubmit', session_id=session, prompt='why is the GoPlus quota wasted')))

    def test_coverage_notice_appears_later_when_opening_had_zero_gaps(self):
        for setting in (None, 'on'):
            with self.subTest(context_dedupe=setting):
                if setting is not None:
                    self.cli('preferences', '--context-dedupe', setting)
                session = f'delayed-{setting}'
                self.set_missing_receipts(0)
                opening = self.context_of(self.invoke('SessionStart', session_id=session, source='startup'))
                self.assertNotIn(self.COVERAGE, opening)
                if setting is None:
                    self.assertFalse((self.state / 'session-delivery').exists())
                # Gaps appear later in the session: deliver once, then suppress even if N changes.
                self.set_missing_receipts(5)
                first = self.context_of(self.invoke('UserPromptSubmit', session_id=session,
                                                    prompt='why is the GoPlus quota wasted'))
                self.assertIn(self.COVERAGE + ' (5 in the last 7 days)', first)
                self.set_missing_receipts(9)
                second = self.context_of(self.invoke('UserPromptSubmit', session_id=session,
                                                     prompt='how does postgres performance indexing work'))
                self.assertNotIn(self.COVERAGE, second)

    def test_coverage_notice_works_with_abstain_coverage_enabled(self):
        self.set_missing_receipts(4)
        extra = {'BEYIN_V3_ABSTAIN_COVERAGE': '0.5'}
        first = self.context_of(self.invoke('UserPromptSubmit', session_id='abstain-cov',
                                            prompt='why is the GoPlus quota wasted', extra_env=extra))
        self.assertIn(self.COVERAGE + ' (4 in the last 7 days)', first)
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.set_missing_receipts(5)
        second = self.context_of(self.invoke('UserPromptSubmit', session_id='abstain-cov',
                                             prompt='how does postgres performance indexing work', extra_env=extra))
        self.assertNotIn(self.COVERAGE, second)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_coverage_notice_with_abstain_coverage_and_dedupe_on_keeps_the_turn(self):
        # 3.18.0 rebound the notice's variable to the abstention float; with dedupe on the
        # turn then failed with AttributeError and lost its context.
        self.cli('preferences', '--context-dedupe', 'on')
        self.set_missing_receipts(4)
        extra = {'BEYIN_V3_ABSTAIN_COVERAGE': '0.5'}
        first = self.context_of(self.invoke('UserPromptSubmit', session_id='abstain-on',
                                            prompt='why is the GoPlus quota wasted', extra_env=extra))
        self.assertIn(self.COVERAGE + ' (4 in the last 7 days)', first)
        self.assertIn('knowledge/goplus-quota.md', first)
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.set_missing_receipts(5)
        second = self.context_of(self.invoke('UserPromptSubmit', session_id='abstain-on',
                                             prompt='how does postgres performance indexing work', extra_env=extra))
        self.assertNotIn(self.COVERAGE, second)
        self.assertIn('knowledge/postgres-index.md', second)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_coverage_without_matches_and_companion_delivery_share_the_session(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.set_missing_receipts(3)
        # The diagnostic-only path must remember a notice even without retrieval records.
        self.assertIn(self.COVERAGE, self.context_of(self.invoke('UserPromptSubmit', prompt='unmatched zeppelin')))
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='unmatched zeppelin'), {})
        self.assertNotIn(self.COVERAGE, self.context_of(self.invoke('SessionStart')))
        self.invoke('SessionEnd')
        self.assertIn(self.COVERAGE, self.context_of(self.invoke('SessionStart')))
        self.invoke('PreCompact')
        self.assertIn(self.COVERAGE, self.context_of(self.invoke('UserPromptSubmit', prompt='where did we leave')))
        self.assertNotIn(self.COVERAGE, self.context_of(self.invoke('UserPromptSubmit', prompt='where did we leave')))

    def test_coverage_without_valid_session_or_with_corrupt_ledger_fails_open(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.set_missing_receipts(3)
        for session in (None, '', 'unknown', [], 7, 'x' * 513):
            for _ in range(2):
                self.assertIn(self.COVERAGE, self.context_of(self.invoke(
                    'UserPromptSubmit', session_id=session, prompt='unmatched zeppelin')))
        self.assertFalse((self.state / 'session-delivery').exists())
        from beyin_v3_dedupe import _session_file
        ledger = _session_file(self.state, 'claude', 'test-session', create=True)
        ledger.write_text('{broken', encoding='utf-8')
        self.assertIn(self.COVERAGE, self.context_of(self.invoke('UserPromptSubmit', prompt='unmatched zeppelin')))
        self.assertEqual(self.invoke('UserPromptSubmit', prompt='unmatched zeppelin'), {})

    def test_clipped_coverage_notice_is_not_recorded_as_delivered(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.cli('preferences', '--context-chars', '1000')
        # An oversized counter exercises the actual client clipping boundary without mocking
        # the renderer or replacing the source-backed hook with a unit-test double.
        self.set_missing_receipts(10 ** 1100)
        from beyin_v3_dedupe import _session_file
        for event in ('SessionStart', 'UserPromptSubmit'):
            self.invoke('PreCompact')
            text = self.context_of(self.invoke(event, prompt='unmatched zeppelin'))
            self.assertLessEqual(len(text), 1000)
            self.assertNotIn('current sources for unfinished work.', text)
            ledger = _session_file(self.state, 'claude', 'test-session')
            self.assertFalse(ledger.exists(), 'a clipped notice was not delivered in full')
            self.cli('preferences', '--context-chars', '5000')
            text = self.context_of(self.invoke(event, prompt='unmatched zeppelin'))
            self.assertIn('current sources for unfinished work.', text)
            self.assertNotIn(self.COVERAGE, self.context_of(self.invoke(event, prompt='unmatched zeppelin')))
            self.cli('preferences', '--context-chars', '1000')

    @unittest.skipIf(os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
                     'POSIX directory permissions require an unprivileged account')
    def test_unwritable_delivery_ledger_repeats_notice_without_losing_context(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.set_missing_receipts(3)
        folder = self.state / 'session-delivery'
        folder.mkdir()
        folder.chmod(0o500)
        try:
            for _ in range(2):
                text = self.context_of(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'))
                self.assertIn(self.COVERAGE, text)
                self.assertIn('knowledge/goplus-quota.md', text)
            self.assertEqual(list(folder.iterdir()), [])
        finally:
            folder.chmod(0o700)

    def test_receipt_fails_open_without_session_or_with_damaged_ledger(self):
        self.cli('preferences', '--context-dedupe', 'on')
        self.write_receipt('receipt-one', 'Receipt marker zebra-one: the ferry handoff is finished.')
        for prompt, source in (('why is the GoPlus quota wasted', 'knowledge/goplus-quota.md'),
                               ('how does postgres performance indexing work', 'knowledge/postgres-index.md')):
            self.assert_turn(self.invoke('UserPromptSubmit', session_id='unknown', prompt=prompt), [source], 'zebra-one')
        import beyin_v3_dedupe as dedupe
        damaged = dedupe._session_file(self.state, 'claude', 'damaged-session', create=True)
        damaged.write_text('{invalid-json-content', encoding='utf-8')
        self.assert_turn(self.invoke('UserPromptSubmit', session_id='damaged-session', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'], 'zebra-one')
        # The damaged ledger was replaced by a sound one: the next turn holds the receipt back.
        self.assert_turn(self.invoke('UserPromptSubmit', session_id='damaged-session',
                                     prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'])

    def test_receipt_that_did_not_fit_is_not_counted_as_delivered(self):
        # render_context drops a receipt that does not fit rather than cutting it; a dropped
        # receipt was never shown, so a later turn with room still carries it.
        self.cli('preferences', '--context-dedupe', 'on')
        self.cli('preferences', '--context-chars', '1000')
        self.write_receipt('receipt-long', 'Receipt marker zebra-long: ' + 'the ferry handoff needs a tide check. ' * 28)
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='why is the GoPlus quota wasted'),
                         ['knowledge/goplus-quota.md'])
        self.cli('preferences', '--context-chars', '5000')
        self.assert_turn(self.invoke('UserPromptSubmit', prompt='how does postgres performance indexing work'),
                         ['knowledge/postgres-index.md'], 'zebra-long')


class DedupeLedgerTest(unittest.TestCase):
    """Maintainer contracts for the ledger itself: excerpts, size cap and pruning."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-dedupe-ledger-')
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        # BEYIN_V3_CONTEXT_DEDUPE in the shell would answer for the settings file under test.
        environment = clean_environ()
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        import beyin_v3_dedupe
        self.dedupe = beyin_v3_dedupe
        self.dedupe.save_settings(self.state, True)

    @staticmethod
    def record(rid, text='x' * 40, sha='a' * 64):
        return {'id': rid, 'source_sha256': sha, 'text': text, 'source': 'knowledge/%s.md' % rid}

    def test_other_clients_are_deduplicated_only_when_asked(self):
        # OpenCode and Antigravity may show the text for one turn; Hermes and Kiro compact without a word.
        d = self.dedupe
        self.assertTrue(all(d.is_enabled(self.state, harness) for harness in ('claude', 'opencode', 'hermes')))
        (self.state / d.SETTINGS_FILE).unlink()
        self.assertEqual([d.is_enabled(self.state, harness) for harness in ('claude', 'codex', 'antigravity', 'opencode', 'hermes')],
                         [True, True, False, False, False])
        d.record_delivered(self.state, 'hermes', 's', [self.record('a')])
        self.assertEqual(d.filter_novel(self.state, 'hermes', 's', [self.record('a')])[1], [])
        with patch.dict(os.environ, BEYIN_V3_CONTEXT_DEDUPE='1'):
            self.assertTrue(d.is_enabled(self.state, 'hermes'))

    def test_another_window_of_a_seen_note_is_still_delivered(self):
        # Turn context is passage based (#83): one id answers different prompts with different windows.
        d = self.dedupe
        first = 'Heading\n\n' + 'alpha section ' * 40
        other = 'Heading\n\n' + 'omega section ' * 40
        d.record_delivered(self.state, 'claude', 's', [self.record('a', first)])
        novel, dup = d.filter_novel(self.state, 'claude', 's', [self.record('a', other)])
        self.assertEqual([r['id'] for r in novel], ['a'])
        clipped = first[:200] + ' [truncated]'
        novel, dup = d.filter_novel(self.state, 'claude', 's', [self.record('a', clipped)])
        self.assertEqual(novel, [], 'the same window clipped shorter is still a repeat')
        d.record_delivered(self.state, 'claude', 's', [self.record('a', other)])
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [self.record('a', first)])[0], [])
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [self.record('a', other)])[0], [])

    def test_only_a_whole_delivery_holds_back_the_other_windows(self):
        d = self.dedupe
        whole = dict(self.record('a', 'first section\n\nsecond section'), text_truncated=False)
        part = dict(self.record('b', 'first section'), text_truncated=True)
        d.record_delivered(self.state, 'claude', 's', [whole, part])
        others = [dict(self.record(rid, 'second section'), text_truncated=True) for rid in 'ab']
        novel, dup = d.filter_novel(self.state, 'claude', 's', others)
        self.assertEqual(([r['id'] for r in novel], [r['id'] for r in dup]), (['b'], ['a']))
        edited = dict(others[0], source_sha256='b' * 64)
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [edited])[0], [edited])

    def test_a_client_that_compacts_silently_keeps_the_other_windows(self):
        # Hermes and Kiro send no event when they compact, so the ledger outlives what the session still holds.
        d = self.dedupe
        whole = dict(self.record('a', 'first section\n\nsecond section'), text_truncated=False)
        section = dict(self.record('a', 'second section'), text_truncated=True)
        for harness, held in (('claude', True), ('codex', True), ('hermes', False), ('kiro', False)):
            d.record_delivered(self.state, harness, 's', [whole])
            self.assertEqual(d.filter_novel(self.state, harness, 's', [section])[0], [] if held else [section], harness)
            self.assertEqual(d.filter_novel(self.state, harness, 's', [whole])[0], [], harness)

    def test_held_back_records_return_their_budget_to_the_new_ones(self):
        from beyin_v3 import pack_context, render_context
        d = self.dedupe
        old, new = self.record('a', 'old note ' * 300), self.record('b', 'new note ' * 300)
        d.record_delivered(self.state, 'claude', 's', [old])
        context = pack_context([old, new], 5, 2400)
        clipped = next(r for r in context['records'] if r['id'] == 'b')
        kept, dup = d.drop_delivered(self.state, 'claude', 's', context)
        self.assertEqual([r['id'] for r in dup], ['a'])
        _text, delivered = render_context(kept, 2400)
        self.assertEqual([r['id'] for r in delivered['records']], ['b'])
        self.assertGreater(len(delivered['records'][0]['text']), len(clipped['text']),
                           'the new record is repacked from its original, not from the earlier clip')

    def test_ledger_is_capped_below_the_read_limit(self):
        d = self.dedupe
        many = [self.record('md-%04d-%s' % (i, 'q' * 24)) for i in range(d.MAX_RECORDS + 200)]
        d.record_delivered(self.state, 'claude', 's', many)
        path = d._session_file(self.state, 'claude', 's')
        self.assertLess(path.stat().st_size, d.MAX_FILE_BYTES)
        stored = json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(len(stored['records']), d.MAX_RECORDS)
        self.assertNotIn('session', stored, 'the raw session id is not stored')
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [many[-1]])[0], [])
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [many[0]])[0], [many[0]])

    def test_old_session_ledgers_are_pruned_on_write(self):
        d = self.dedupe
        d.record_delivered(self.state, 'claude', 'old', [self.record('a')])
        old = d._session_file(self.state, 'claude', 'old')
        stale = time.time() - d.MAX_AGE_SECONDS - 60
        os.utime(old, (stale, stale))
        d.record_delivered(self.state, 'claude', 'new', [self.record('a')])
        self.assertFalse(old.exists())
        self.assertTrue(d._session_file(self.state, 'claude', 'new').is_file())

    def test_receipt_key_lives_in_the_same_ledger(self):
        import hashlib
        d = self.dedupe
        one, two = '\nLatest receipt (receipts/one.md; ...):\nbody one', '\nLatest receipt (receipts/two.md; ...):\nbody two'
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', one), 'no ledger yet')
        d.record_delivered(self.state, 'claude', 's', [self.record('a')], receipt=one)
        self.assertTrue(d.receipt_delivered(self.state, 'claude', 's', one))
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', two))
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 'other', one), 'per session')
        self.assertFalse(d.receipt_delivered(self.state, 'codex', 's', one), 'per harness')
        # A turn that delivered records but no receipt keeps the receipt already said.
        d.record_delivered(self.state, 'claude', 's', [self.record('b')])
        self.assertTrue(d.receipt_delivered(self.state, 'claude', 's', one))
        # A receipt-only turn records the new receipt and keeps the records.
        d.record_delivered(self.state, 'claude', 's', [], receipt=two)
        self.assertTrue(d.receipt_delivered(self.state, 'claude', 's', two))
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', one))
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [self.record('a'), self.record('b')])[0], [])
        stored = json.loads(d._session_file(self.state, 'claude', 's').read_text(encoding='utf-8'))
        self.assertEqual(stored['version'], 1, 'an older release still reads the records')
        self.assertEqual(stored['receipt'], hashlib.sha256(two.encode('utf-8')).hexdigest())
        self.assertNotIn('body two', json.dumps(stored), 'only a hash of the receipt is kept')
        d.save_settings(self.state, False)
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', two), 'dedupe off: always new')
        d.save_settings(self.state, True)
        d.reset_session(self.state, 'claude', 's')
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', two), 'compaction clears it')
        d.record_delivered(self.state, 'claude', 'unknown', [], receipt=one)
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 'unknown', one))
        self.assertEqual(list((self.state / d.DELIVERY_DIR).glob('*.json')), [], 'no ledger without a session id')

    def test_damaged_receipt_value_fails_open(self):
        d = self.dedupe
        path = d._session_file(self.state, 'claude', 's', create=True)
        path.write_text(json.dumps({'version': 1, 'harness': 'claude', 'at': time.time(), 'receipt': 7,
                                    'records': {'a': {'sha': 'a' * 64, 'windows': [d._window(self.record('a'))]}}}),
                        encoding='utf-8')
        self.assertFalse(d.receipt_delivered(self.state, 'claude', 's', '\nLatest receipt (x):\n7'))
        self.assertEqual(d.filter_novel(self.state, 'claude', 's', [self.record('a')])[0], [],
                         'a bad receipt value does not discard the records')

    def test_notice_tracking_applies_independently_of_context_dedupe_toggle(self):
        from types import SimpleNamespace
        d = self.dedupe
        key = 'receipt_coverage_gap'
        one = '\nLatest receipt (receipts/one.md; ...):\nbody one'

        for off_mode in ('false', 'damaged'):
            if off_mode == 'false':
                d.save_settings(self.state, False)
            else:
                (self.state / d.SETTINGS_FILE).write_text('{', encoding='utf-8')
            sess = f's-{off_mode}'
            # Records and receipts must NOT create a ledger when dedupe is off.
            d.record_delivered(self.state, 'claude', sess, [self.record('a')], receipt=one)
            self.assertFalse(d._session_file(self.state, 'claude', sess).exists())

            # A notice IS recorded when dedupe is off, without storing records or receipts.
            self.assertFalse(d.notice_delivered(self.state, 'claude', sess, key))
            d.record_delivered(self.state, 'claude', sess, [self.record('a')], receipt=one, notice=key)
            self.assertTrue(d.notice_delivered(self.state, 'claude', sess, key))
            self.assertFalse(d.notice_delivered(self.state, 'claude', 'other', key), 'per session')
            self.assertFalse(d.notice_delivered(self.state, 'codex', sess, key), 'per harness')
            stored = json.loads(d._session_file(self.state, 'claude', sess).read_text(encoding='utf-8'))
            self.assertEqual(stored['version'], 1)
            self.assertEqual(stored['records'], {}, 'dedupe off must not store delivered records')
            self.assertNotIn('receipt', stored, 'dedupe off must not store delivered receipts')

            # Turning dedupe on later preserves the notice without falsely suppressing records/receipts.
            d.save_settings(self.state, True)
            self.assertTrue(d.notice_delivered(self.state, 'claude', sess, key))
            self.assertEqual(d.filter_novel(self.state, 'claude', sess, [self.record('a')])[0], [self.record('a')])
            self.assertFalse(d.receipt_delivered(self.state, 'claude', sess, one))
            d.save_settings(self.state, False)

            # Compaction / SessionEnd reset clears the notice even when dedupe is off.
            d.reset_session(self.state, 'claude', sess)
            self.assertFalse(d.notice_delivered(self.state, 'claude', sess, key))

        # Fail-open checks: expired, damaged notice value, oversized, reparse point.
        now = 1_800_000_000.0
        d.record_delivered(self.state, 'claude', 'ttl', [], now=now, notice=key)
        self.assertTrue(d.notice_delivered(self.state, 'claude', 'ttl', key, now=now + 60))
        self.assertFalse(d.notice_delivered(self.state, 'claude', 'ttl', key, now=now + d.MAX_AGE_SECONDS + 1))

        path = d._session_file(self.state, 'claude', 'bad-notice', create=True)
        path.write_text(json.dumps({'version': 1, 'harness': 'claude', 'at': now, 'notice': 7, 'records': {}}),
                        encoding='utf-8')
        self.assertFalse(d.notice_delivered(self.state, 'claude', 'bad-notice', key, now=now))

        big = d._session_file(self.state, 'claude', 'oversized', create=True)
        big.write_text(' ' * (d.MAX_FILE_BYTES + 1), encoding='utf-8')
        self.assertFalse(d.notice_delivered(self.state, 'claude', 'oversized', key, now=now))

        reparse = SimpleNamespace(st_mode=0o100600, st_size=64, st_reparse_tag=0xA0000003)
        with patch.object(d.os, 'lstat', return_value=reparse):
            self.assertFalse(d.notice_delivered(self.state, 'claude', 'ttl', key, now=now))
            self.assertIsNone(d._session_file(self.state, 'claude', 'ttl'))

    def test_utf8_bom_settings_and_ledger_files_are_supported(self):
        d = self.dedupe
        bom = b'\xef\xbb\xbf'
        settings_path = self.state / d.SETTINGS_FILE

        with self.subTest(case='settings_bom'):
            settings_path.write_bytes(bom + json.dumps({'schema': 1, 'enabled': True}).encode('utf-8'))
            self.assertEqual(d.read_settings(self.state), (True, True))
            self.assertTrue(d.doctor(self.state)['valid'])

        with self.subTest(case='settings_bom_broken'):
            settings_path.write_bytes(bom + b'{broken')
            self.assertEqual(d.read_settings(self.state), (False, False))
            self.assertFalse(d.doctor(self.state)['valid'])

        d.save_settings(self.state, True)
        rec = self.record('bom-note')
        receipt = '\nLatest receipt (receipts/bom.md):\nbody'
        notice = 'receipt_coverage_gap'
        d.record_delivered(self.state, 'claude', 'bom-sess', [rec], receipt=receipt, notice=notice)
        ledger_path = d._session_file(self.state, 'claude', 'bom-sess')
        ledger_path.write_bytes(bom + ledger_path.read_bytes())

        with self.subTest(case='ledger_bom'):
            self.assertEqual(d.filter_novel(self.state, 'claude', 'bom-sess', [rec]), ([], [rec]))
            self.assertTrue(d.receipt_delivered(self.state, 'claude', 'bom-sess', receipt))
            self.assertTrue(d.notice_delivered(self.state, 'claude', 'bom-sess', notice))

        settings_path.write_bytes(bom + json.dumps({'schema': 1, 'enabled': True}).encode('utf-8'))
        with self.subTest(case='both_bom'):
            self.assertEqual(d.filter_novel(self.state, 'claude', 'bom-sess', [rec]), ([], [rec]))
            self.assertTrue(d.receipt_delivered(self.state, 'claude', 'bom-sess', receipt))
            self.assertTrue(d.notice_delivered(self.state, 'claude', 'bom-sess', notice))


if __name__ == '__main__':
    unittest.main()
