"""Foreground and scaling budgets: count real operations, never elapsed time."""
from contextlib import contextmanager, ExitStack, redirect_stdout
import importlib
import io
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from v3_package_helpers import ScratchDirectory, clean_environ, inherited_env, install, isolated_env

N = 30
CONSTANT_SLACK = 10  # Fixed companion sources and hook bookkeeping, not per-note work.
SCALING_SLACK = 4
ANCHOR = 'What are quartzanchor rollbackanchor calibration sources?'
CONCRETE = 'How should quartzanchor rollbackanchor calibration sources be verified?'
FIRST_NOTE = 'notes/note-0000.md'
CONTINUATION = 'bunu biraz daha detaylandır'


@contextmanager
def installed_runtime(vault):
    """Use the installed checkout bytes; restore other tests' imported runtimes."""
    saved = {k: v for k, v in sys.modules.items()
             if k == 'beyin_v3' or k.startswith('beyin_v3_')}
    for name in saved:
        del sys.modules[name]
    directory = str(vault / '.claude/scripts')
    sys.path.insert(0, directory)
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        modules = tuple(importlib.import_module(name) for name in (
            'beyin_v3', 'beyin_v3_sync', 'beyin_v3_hook',
            'beyin_v3_continuity', 'beyin_v3_passage'))
        modules[2].HOOK_BUDGET = 60  # read counts must not depend on the runner; budget tests patch it
        yield modules
    finally:
        sys.dont_write_bytecode = old_bytecode
        sys.path.remove(directory)
        for name in list(sys.modules):
            if name == 'beyin_v3' or name.startswith('beyin_v3_'):
                del sys.modules[name]
        sys.modules.update(saved)


@contextmanager
def operations(vault, modules):
    """Wrap, never stub, retrieval and I/O; attribute reads to the actual caller."""
    runtime, _, _, continuity, passage = modules
    reads = dict(total=0, strict=0, continuity=0)
    phase = ['other']

    def tagged(function, name):
        def call(*args, **kwargs):
            previous = phase[0]
            # A regressed _current may call _retrieve internally. Those reads
            # still belong to continuity, not the hook's strict retrieval.
            phase[0] = 'continuity' if previous == 'continuity' else name
            try:
                return function(*args, **kwargs)
            finally:
                phase[0] = previous
        return Mock(wraps=call)

    original_read = Path.read_bytes

    def read(path):
        if path.is_relative_to(vault):
            reads['total'] += 1
            if phase[0] in reads:
                reads[phase[0]] += 1
        return original_read(path)

    byte_reads = Mock(wraps=read)
    walk = Mock(wraps=os.walk)
    rglob = Mock(wraps=Path.rglob)
    glob = Mock(wraps=Path.glob)
    loads = Mock(wraps=json.loads)
    current = tagged(continuity._current, 'continuity')
    strict = tagged(passage.context_for, 'strict')
    retrieve = tagged(runtime.MemoryStore._retrieve, 'strict')
    with ExitStack() as stack:
        stack.enter_context(patch.object(Path, 'read_bytes', lambda path: byte_reads(path)))
        stack.enter_context(patch.object(os, 'walk', walk))
        stack.enter_context(patch.object(Path, 'rglob', lambda path, *a, **kw: rglob(path, *a, **kw)))
        stack.enter_context(patch.object(Path, 'glob', lambda path, *a, **kw: glob(path, *a, **kw)))
        stack.enter_context(patch.object(json, 'loads', loads))
        stack.enter_context(patch.object(continuity, '_current', current))
        stack.enter_context(patch.object(passage, 'context_for', strict))
        stack.enter_context(patch.object(runtime.MemoryStore, '_retrieve',
                                        lambda store, *a, **kw: retrieve(store, *a, **kw)))
        counts = dict(reads=reads, current=current, passage=strict, retrieve=retrieve)
        yield counts
    counts.update(json=loads.call_count,
                  walk=sum(Path(c.args[0]).is_relative_to(vault) for c in walk.call_args_list),
                  rglob=sum(c.args[0].is_relative_to(vault) for c in rglob.call_args_list),
                  glob=sum(c.args[0].is_relative_to(vault) and '**' in str(c.args[1])
                           for c in glob.call_args_list))


@contextmanager
def opened(fixture):
    with clean_environ(**fixture.env), installed_runtime(fixture.vault) as modules:
        yield modules


class PerfBudgetTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = ScratchDirectory(prefix='v3-perf-budget-')
        cls.addClassCleanup(temporary.cleanup)
        cls.fixtures = [cls.build(Path(temporary.name).resolve() / str(count), count) for count in (N, 2 * N)]
        cls.small = cls.fixtures[0]

    @staticmethod
    def build(root, count):
        """An installed and synced vault with this many notes and a complete passage cache."""
        vault, state = root / 'Synthetic vault', root / 'external state'
        env = isolated_env(root / 'home')
        env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
        notes = vault / 'notes'
        notes.mkdir(parents=True)
        result = install(vault, state, inherited_env(**env))
        if result.returncode:
            raise AssertionError(f'fixture install: notes={count}, stderr={result.stderr!r}')
        (vault / '.beyin-preferences.json').write_text(json.dumps(dict(
            auto_sync=True, interval_minutes=0, context_mode='turn', context_chars=5000)), encoding='utf-8')
        for index in range(count):
            body = ('Quartzanchor rollbackanchor calibration sources. Synthetic owner. 🧠\n'
                    if index == 0 else f'Unrelated filler{index} experiment.\n')
            metadata = dict(id=f'perf-note-{index}', kind='note', project='nebula',
                            revision=1, visibility='internal', updated_at='2026-01-15T00:00:00Z')
            (notes / f'note-{index:04d}.md').write_text(
                '---\n' + json.dumps(metadata) + '\n---\n' + body, encoding='utf-8')
        # A fixed, realistically clipped opening avoids an ambient snapshot. Its
        # astral characters also exercise the client's UTF-16 delivery budget.
        companion = vault / '🔮 850-Companion'
        companion.mkdir(exist_ok=True)
        (companion / 'Last-Session.md').write_text('SYNTHETIC_HANDOFF 🧠\n' * 200, encoding='utf-8')
        (companion / 'Threads.md').write_text('SYNTHETIC_THREADS 🧠\n' * 400, encoding='utf-8')
        fixture = SimpleNamespace(count=count, vault=vault, state=state, env=env)
        with opened(fixture) as (_, sync, _, _, passage):
            engine = sync.SyncEngine(vault, state)
            result = engine.sync()
            # Prepare a complete real passage cache without a deadline so a
            # scheduler pause in cold setup cannot trigger retrieval fallback.
            eligible, _ = engine.store._eligible('internal', 'nebula')
            candidates = passage.pool(engine.store, eligible, exclude=passage.settings(state)['exclude'])
            passage.build(state, candidates, seconds=None)
        if result['status'] != 'succeeded':
            raise AssertionError(f'fixture sync: notes={count}, result={result}')
        return fixture

    def invoke(self, fixture, hook, event, session, prompt='', expected_error=None):
        payload = json.dumps(dict(hook_event_name=event, session_id=session,
                                  event_id=f'{session}-{event}-{prompt}', prompt=prompt,
                                  cwd=str(fixture.vault), project='nebula'))
        output = io.StringIO()
        argv = [hook.__file__, '--vault', str(fixture.vault), '--state', str(fixture.state), '--harness', 'claude']
        # main() sets a process-wide umask; keep it from leaking to other tests.
        old_umask = os.umask(0o077)
        try:
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(payload)), \
                    redirect_stdout(output):
                hook.main()
        finally:
            os.umask(old_umask)
        response = json.loads(output.getvalue())
        diagnostic = fixture.state / 'hook-error.json'
        if expected_error:
            self.addCleanup(diagnostic.unlink, missing_ok=True)
            error = json.loads(diagnostic.read_text(encoding='utf-8'))
            self.assertEqual(error, {'at': error['at'], 'error': expected_error})
        else:
            self.assertFalse(diagnostic.exists(), response)
        return response.get('hookSpecificOutput', {}).get('additionalContext', '')

    def prompt(self, fixture, modules, session, prompt):
        """The context of one prompt and what the hook did for it."""
        with operations(fixture.vault, modules) as stats:
            text = self.invoke(fixture, modules[2], 'UserPromptSubmit', session, prompt)
        return text, stats

    def assert_no_scan(self, stats):
        self.assertEqual({key: stats[key] for key in ('walk', 'rglob', 'glob')}, dict(walk=0, rglob=0, glob=0))

    def assert_delivery(self, text, marker):
        self.assertIn(marker, text)
        self.assertLessEqual(len(text.encode('utf-16-le')) // 2, 10000)

    def anchor(self, fixture, modules, session):
        text = self.invoke(fixture, modules[2], 'UserPromptSubmit', session, ANCHOR)
        self.assert_delivery(text, FIRST_NOTE)
        store = modules[1].SyncEngine(fixture.vault, fixture.state).store
        saved = modules[3]._read(modules[3]._path(store, 'claude', session), modules[3].time.time())
        self.assertIsNotNone(saved)
        self.assertGreater(len(saved['refs']), 0)

    def test_session_start_constant_json_and_no_vault_traversal(self):
        decodes = []
        for fixture in self.fixtures:
            with self.subTest(notes=fixture.count), opened(fixture) as modules:
                with operations(fixture.vault, modules) as stats:
                    text = self.invoke(fixture, modules[2], 'SessionStart', 'opening')
                self.assert_no_scan(stats)
                self.assert_delivery(text, 'SYNTHETIC_HANDOFF')
                decodes.append(stats['json'])
        self.assertLessEqual(decodes[1] - decodes[0], SCALING_SLACK, decodes)

    def test_pending_index_does_not_read_every_source_twice(self):
        with opened(self.small) as modules:
            passage = modules[4]
            store = modules[0].MemoryStore(self.small.state, self.small.vault, read_only=True)
            with patch.object(passage.index_store, 'read', return_value=(None, 'missing')), \
                    patch.object(passage.index_store, 'save'), patch.object(passage, 'BUILD_SECONDS', -1), \
                    operations(self.small.vault, modules) as stats:
                result = store.context_for('claude', CONCRETE, strict=True, project='nebula')
            self.assertTrue(result['records'])
            self.assertLessEqual(stats['reads']['total'], self.small.count + CONSTANT_SLACK)

    def test_hook_spent_budget_records_timeout_before_lookup(self):
        with opened(self.small) as (_, _, hook, _, passage):
            with patch.object(hook, 'HOOK_BUDGET', 0), \
                    patch.object(passage, 'build', wraps=passage.build) as build:
                first, again = [self.invoke(self.small, hook, 'UserPromptSubmit', 'expired', CONCRETE,
                                            expected_error='ContextDeadlineExceeded') for _ in range(2)]
            self.assertNotIn(FIRST_NOTE, first)
            self.assertIn('süre sınırı', first)
            self.assertNotIn('süre sınırı', again)
            build.assert_not_called()

    def test_deadline_stops_eligibility_and_note_fallback(self):
        with opened(self.small) as (runtime, _, _, _, passage):
            store = runtime.MemoryStore(self.small.state, self.small.vault, read_only=True)
            for phase, target, name in [('sources', store, '_source'), ('ranking', runtime._CountCache, 'counts')]:
                clock = [0]
                original = getattr(target, name)
                calls = []

                def expire(*args):
                    calls.append(1)
                    clock[0] = 2
                    return original(*args)

                with self.subTest(phase=phase), patch('time.monotonic', side_effect=lambda: clock[0]), \
                        patch.object(target, name, expire), patch.object(passage, 'build', side_effect=RuntimeError):
                    with self.assertRaises(runtime.ContextDeadlineExceeded):
                        store.context_for('claude', CONCRETE, strict=True, deadline=1)
                    self.assertEqual(len(calls), 1)
            self.assertTrue(store.context_for('claude', CONCRETE, strict=True)['records'])

    def test_concrete_followup_reads_each_source_once_without_continuity(self):
        totals = []
        for fixture in self.fixtures:
            with self.subTest(notes=fixture.count), opened(fixture) as modules:
                self.anchor(fixture, modules, 'concrete')
                text, stats = self.prompt(fixture, modules, 'concrete', CONCRETE)
                self.assert_no_scan(stats)
                self.assert_delivery(text, FIRST_NOTE)
                self.assertLessEqual(stats['reads']['total'], fixture.count + CONSTANT_SLACK)
                self.assertEqual((stats['current'].call_count, stats['reads']['continuity']), (0, 0))
                self.assertEqual(stats['passage'].call_count, 1)
                totals.append(stats['reads']['total'])
        self.assertLessEqual(totals[1] - totals[0], N + SCALING_SLACK, totals)

    def test_vague_continuation_reads_only_verified_anchors(self):
        totals = []
        for fixture in self.fixtures:
            with self.subTest(notes=fixture.count), opened(fixture) as modules:
                self.anchor(fixture, modules, 'vague')
                text, stats = self.prompt(fixture, modules, 'vague', CONTINUATION)
                self.assert_no_scan(stats)
                self.assert_delivery(text, FIRST_NOTE)
                reads, limit = stats['reads'], modules[3].MAX_REFS
                self.assertEqual(stats['current'].call_count, 1)
                self.assertGreater(reads['continuity'], 0)
                self.assertLessEqual(reads['continuity'], limit)
                # The inherited topic is not searched again.
                self.assertEqual((stats['passage'].call_count, stats['retrieve'].call_count), (0, 0))
                self.assertEqual(reads['strict'], 0)
                self.assertLessEqual(reads['total'], limit + CONSTANT_SLACK)
                totals.append(reads['total'])
        self.assertLessEqual(totals[1] - totals[0], SCALING_SLACK, totals)

    def test_topicless_turn_does_not_read_or_build_passages(self):
        with opened(self.small) as modules:
            cache = self.small.state / modules[4].index_store.NAME
            self.addCleanup(cache.write_bytes, cache.read_bytes())
            cache.unlink()
            for i, prompt in enumerate(('tamam, evet', 'Yes, done', 'teşekkürler', '!', 'ok', 'nebula')):
                with self.subTest(prompt=prompt):
                    text, stats = self.prompt(self.small, modules, f'ack-{i}', prompt)
                    self.assertNotIn('notes/note-', text)
                    self.assertEqual(stats['reads']['strict'], 0)
                    self.assertFalse(cache.exists())
            # An acknowledgement can still be a continuation once the topic is established.
            self.anchor(self.small, modules, 'attached')
            self.assert_delivery(self.prompt(self.small, modules, 'attached', 'devam')[0], FIRST_NOTE)

    def test_an_advisor_configuration_needs_the_strict_index_but_not_for_a_pronoun_alone(self):
        config = self.small.state / 'jev.json'
        self.assertFalse(config.exists())
        self.addCleanup(config.unlink, missing_ok=True)
        with opened(self.small) as modules:
            # No provider is enabled. The presence of the file keeps the full retrieval path.
            config.write_text('{}', encoding='utf-8')
            self.assertEqual(self.prompt(self.small, modules, 'advisor', 'tamam')[1]['passage'].call_count, 1)
            advisor = importlib.import_module('beyin_v3_jev')
            for i, data in enumerate(('{}', 'invalid', '{"mode":"off"}', '{"mode":"on"}')):
                config.write_text(data, encoding='utf-8')
                session = f'no-object-{i}'
                with self.subTest(config=data), \
                        patch.object(advisor, 'auto_context', return_value={'records': []}) as suggest, \
                        patch.object(modules[0].MemoryStore, 'context_for', return_value={'records': []}) as search:
                    text = self.invoke(self.small, modules[2], 'UserPromptSubmit', session,
                                       'Bunu biraz daha açar mısın?')
                    suggest.assert_not_called()
                    search.assert_not_called()
                    self.assertNotIn('notes/note-', text)
                    store = SimpleNamespace(state_dir=self.small.state)
                    self.assertFalse(modules[3]._path(store, 'claude', session).exists())

    def test_failed_anchor_and_new_topic_fall_back_to_strict_search(self):
        with opened(self.small) as modules:
            for session in ('different', 'changed', 'changed-topic'):
                self.anchor(self.small, modules, session)
            text, _ = self.prompt(self.small, modules, 'different', 'tamam filler1 experiment anlat')
            self.assert_delivery(text, 'notes/note-0001.md')
            path = self.small.vault / FIRST_NOTE
            original = path.read_bytes()
            self.addCleanup(path.write_bytes, original)
            path.write_bytes(original + b'\nEdited outside the index.\n')
            text, stats = self.prompt(self.small, modules, 'changed', CONTINUATION)
            self.assertNotIn(FIRST_NOTE, text)
            self.assertEqual((stats['current'].call_count, stats['passage'].call_count), (1, 0))
            self.assertEqual(stats['reads']['strict'], 0)
            # An actual topic still requires a full search when its anchor no longer validates.
            text, stats = self.prompt(self.small, modules, 'changed-topic', 'quartzanchor rollbackanchor anlat')
            self.assertNotIn(FIRST_NOTE, text)
            self.assertEqual((stats['current'].call_count, stats['passage'].call_count), (1, 1))

    def test_supersession_index_is_only_built_when_needed(self):
        with opened(self.small) as (runtime, _, _, _, _):
            store = runtime.MemoryStore(self.small.state, self.small.vault, read_only=True)
            indexed = store._records()
            with patch.object(runtime, 'resolve_supersedes', wraps=runtime.resolve_supersedes) as full:
                self.assertEqual(store._superseded_ids(indexed), set())
                full.assert_not_called()
                replacement = dict(id='replacement', source='other.md', visibility='private',
                                   supersedes=['perf-note-0'])
                self.assertEqual(store._superseded_ids(indexed + [replacement]), {'perf-note-0'})
                full.assert_called_once()
                self.assertEqual(store._superseded_ids(iter(indexed + [replacement])), {'perf-note-0'})

    def test_unchanged_warm_sync_has_constant_sql(self):
        totals = []
        for fixture in self.fixtures:
            with self.subTest(notes=fixture.count), opened(fixture) as modules:
                engine = modules[1].SyncEngine(fixture.vault, fixture.state)
                engine.sync()  # Uncounted warm-up also rebases receipt-directory signatures.
                statements = []
                connect = engine.store._connect

                @contextmanager
                def traced():
                    with connect() as db:
                        db.set_trace_callback(statements.append)
                        yield db

                with patch.object(engine.store, '_connect', wraps=traced):
                    self.assertEqual(engine.sync()['status'], 'succeeded')
                sql = [' '.join(s.upper().split()) for s in statements]
                for per_note in ('SELECT PAYLOAD FROM RECORDS WHERE ID=', 'INSERT OR REPLACE INTO MARKDOWN_SOURCES'):
                    self.assertEqual([s for s in sql if s.startswith(per_note)], [])
                totals.append(len(sql))
        self.assertLessEqual(totals[1] - totals[0], SCALING_SLACK, totals)

    def test_metadata_events_never_retrieve(self):
        for fixture in self.fixtures:
            with opened(fixture) as modules:
                for event in ('PostToolUse', 'Stop', 'SessionEnd'):
                    with self.subTest(notes=fixture.count, event=event):
                        with operations(fixture.vault, modules) as stats:
                            self.invoke(fixture, modules[2], event, 'metadata', CONCRETE)
                        self.assertEqual((stats['retrieve'].call_count, stats['passage'].call_count), (0, 0))
                        self.assert_no_scan(stats)


if __name__ == '__main__':
    unittest.main()
