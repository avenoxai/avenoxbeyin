#!/usr/bin/env python3
"""A "where were we" question brings the handoff in time even when the vault is too slow to search (#1534)."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_companion as companion
import beyin_v3_hook as hook
import beyin_v3_sync as sync

NOTES = 80
HANDOFF = 'Devir: mercek ölçüldü, sıradaki adım ayna.'
CLIENTS = ('claude', 'codex', 'antigravity', 'hermes')
QUESTIONS = ('nerede kalmıştık nebula kalibrasyonunda', 'son oturumda nebula kalibrasyonu için ne yaptık',
             'where did we leave the nebula kalibrasyon work')


class RecallDeadlineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sandbox = tempfile.TemporaryDirectory(prefix='v3-recall-deadline-')
        cls.addClassCleanup(sandbox.cleanup)
        root = Path(sandbox.name).resolve()
        cls.vault, cls.state = root / 'vault', root / 'state'
        files = {f'notes/n{number}.md': f'Bahçe sulama notu {number}.\n' for number in range(NOTES)}
        files['notes/nebula.md'] = 'Nebula kalibrasyon planı: önce mercek, sonra ayna ölçülür.\n'
        files['Companion/Last-Session.md'] = f'# Son oturum\n\n## 2026-12-20 10:00 · nebula · abcdef12\n{HANDOFF}\n'
        files['Companion/Threads.md'] = '# Threads\n\n## Active Threads\n### Nebula\nNext: aynayı ölç.\n'
        files['Companion/Core.md'] = '# Kimlik\nKısa ve açık konuşur.\n'
        for name, text in files.items():
            path = cls.vault / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        result = sync.SyncEngine(cls.vault, cls.state).sync()
        if result['status'] != 'succeeded':
            raise AssertionError(result)

    def ask(self, prompt, harness='claude', budget=hook.HOOK_BUDGET, delay=0.0):
        """(context the client gets, notes read from disk) of the real prompt hook; each note takes `delay` to read."""
        read, original, output = [], Path.read_bytes, io.StringIO()

        def slow(path):
            if path.parent.name == 'notes':
                read.append(path.name)
                time.sleep(delay)
            return original(path)
        payload = dict(hook_event_name='UserPromptSubmit', session_id='recall', event_id=f'{time.time_ns()}',
                       prompt=prompt, cwd=str(self.vault))
        argv = ['hook', '--vault', str(self.vault), '--state', str(self.state), '--harness', harness]
        umask = os.umask(0o077)
        try:
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
                    patch.object(sys, 'stdout', output), patch.object(Path, 'read_bytes', slow), \
                    patch.object(hook, 'HOOK_BUDGET', budget), \
                    patch.dict(os.environ, inherited_env(BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1'), clear=True):
                hook.main()
        finally:
            os.umask(umask)
        answer = json.loads(output.getvalue())
        if harness == 'antigravity':
            return '\n'.join(step['ephemeralMessage'] for step in answer['injectSteps']), read
        return answer['hookSpecificOutput']['additionalContext'], read

    def test_a_slow_vault_still_gets_the_handoff(self):
        # Reading every note would take four seconds; the hook has one. A large vault has no saved passages yet.
        for harness, question in [*((client, QUESTIONS[0]) for client in CLIENTS), *(('claude', q) for q in QUESTIONS[1:])]:
            with self.subTest(harness=harness, question=question):
                text, read = self.ask(question, harness, budget=1.0, delay=0.05)
                self.assertLess(len(set(read)), NOTES)
                self.assertIn(HANDOFF, text)
                self.assertIn('Next: aynayı ölç.', text)
                self.assertIn('[Related notes: the search ran out of time]', text)
                self.assertNotIn('[Related source:', text)
        self.assertFalse((self.state / 'hook-error.json').exists())

    def test_a_budget_spent_before_the_search_still_gets_the_handoff(self):
        text, read = self.ask(QUESTIONS[0], budget=0)
        self.assertEqual(read, [])
        self.assertIn(HANDOFF, text)

    def test_a_vault_that_is_fast_enough_gets_what_it_got_before(self):
        real = companion.context
        for question in QUESTIONS:
            with self.subTest(question):
                limited, _ = self.ask(question, budget=60)
                with patch.object(companion, 'context', lambda *args, **kwargs: real(*args, **dict(kwargs, deadline=None))):
                    unlimited, _ = self.ask(question, budget=60)
                clock = companion.re.compile(r'now=[^;]*; ')
                self.assertEqual(clock.sub('', limited), clock.sub('', unlimited))
                self.assertIn('[Related source: notes/nebula.md]', limited)
                self.assertNotIn('ran out of time', limited)

    def searches(self, budget, **patches):
        """(text, arguments of every related-note search) of one opening for a recall question."""
        store, calls = runtime.MemoryStore(self.state, self.vault, read_only=True), []
        real = store.context_for

        def context_for(*args, **kwargs):
            calls.append(kwargs)
            return real(*args, **kwargs)
        with patch.object(store, 'context_for', context_for), patch.multiple(
                companion, **(patches or {"RELATED_ROOM": companion.RELATED_ROOM})):
            return companion.context(store, budget, '0' * 24, 'claude', QUESTIONS[0]), calls

    def test_a_large_vault_is_not_searched_where_hardly_any_note_fits(self):
        rooms = {True: [], False: []}
        for budget in range(400, 2000, 25):
            with self.subTest(budget):
                _, [small] = self.searches(budget)  # a small vault is always searched, as before
                _, calls = self.searches(budget, RELATED_WHOLE_NOTES=-1)
                rooms[bool(calls)].append(small['budget_chars'])
        self.assertLess(max(rooms[False]), companion.RELATED_ROOM)
        self.assertGreaterEqual(min(rooms[True]), companion.RELATED_ROOM)

    def test_a_large_vault_uses_the_search_of_every_prompt(self):
        self.ask('nebula kalibrasyon planı hangi sırayla ölçülür', budget=60)  # an ordinary prompt saves the passages
        self.assertTrue((self.state / 'passages.json').is_file())
        text, calls = self.searches(8000)
        self.assertEqual([call['strict'] for call in calls], [False])
        self.assertIn('[Related source: notes/nebula.md]', text)
        with patch.object(runtime, '_CountCache', side_effect=AssertionError('whole notes ranked')):
            text, calls = self.searches(8000, RELATED_WHOLE_NOTES=-1)
        self.assertEqual([call['strict'] for call in calls], [True])
        self.assertIn('[Related source: notes/nebula.md]', text)

    def test_only_the_time_limit_is_forgiven(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        with patch.object(store, 'context_for', side_effect=OSError('disk')), self.assertRaises(OSError):
            companion.context(store, 5000, '0' * 24, 'claude', QUESTIONS[0], deadline=time.monotonic() + 60)

    def test_the_note_about_the_search_never_breaks_the_budget(self):
        store = runtime.MemoryStore(self.state, self.vault, read_only=True)
        shown = 0
        for budget in range(200, 1500, 25):
            text = companion.context(store, budget, '0' * 24, 'claude', QUESTIONS[0], deadline=time.monotonic() - 1)
            with self.subTest(budget):
                self.assertLessEqual(len(text), budget)
                shown += companion.RELATED_LATE in text
                self.assertEqual('ran out of time' in text, companion.RELATED_LATE in text)
        self.assertTrue(shown)


if __name__ == '__main__':
    unittest.main()
