"""#233 foreground/scaling budgets: count real operations, never elapsed time."""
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

from v3_package_helpers import ScratchDirectory, allow_repeats, clean_environ, inherited_env, install, isolated_env

N = 60
CONSTANT_SLACK = 10  # Fixed companion sources and hook bookkeeping, not per-note work.
SCALING_SLACK = 4
ANCHOR = 'What are quartzanchor rollbackanchor calibration sources?'
CONCRETE = 'How should quartzanchor rollbackanchor calibration sources be verified?'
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
def operations(vault, runtime, continuity, passage):
    """Wrap, never stub, retrieval and I/O; attribute reads to the actual caller."""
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


class PerfBudgetTest(unittest.TestCase):
    sizes = (N, 2 * N)

    @classmethod
    def setUpClass(cls):
        temporary = ScratchDirectory(prefix='v3-perf-budget-')
        cls.addClassCleanup(temporary.cleanup)
        cls.fixtures = []
        for count in cls.sizes:
            root = Path(temporary.name).resolve() / str(count)
            vault, state = root / 'Synthetic vault', root / 'external state'
            vault.mkdir(parents=True)
            env = isolated_env(root / 'home')
            env.update(BEYIN_UPDATES_OFF='1', BEYIN_JEV_DISABLE='1')
            result = install(vault, state, inherited_env(**env))
            if result.returncode:
                raise AssertionError(f'fixture install budget setup: notes={count}, '
                                     f'rc={result.returncode}, stderr={result.stderr!r}')
            allow_repeats(state)
            (vault / '.beyin-preferences.json').write_text(json.dumps(dict(
                auto_sync=True, interval_minutes=0, context_mode='turn', context_chars=5000)),
                encoding='utf-8')
            for index in range(count):
                path = vault / 'notes' / f'note-{index:04d}.md'
                path.parent.mkdir(exist_ok=True)
                body = ('Quartzanchor rollbackanchor calibration sources. Synthetic owner. 🧠\n'
                        if index == 0 else f'Unrelated filler{index} experiment.\n')
                metadata = dict(id=f'perf-note-{index}', kind='note', project='nebula',
                                revision=1, visibility='internal', updated_at='2026-01-15T00:00:00Z')
                path.write_text('---\n' + json.dumps(metadata) + '\n---\n' + body, encoding='utf-8')
            # A fixed, realistically clipped opening avoids an ambient snapshot. Its
            # astral characters also exercise the client's UTF-16 delivery budget.
            companion = vault / '🔮 850-Companion'
            companion.mkdir(exist_ok=True)
            (companion / 'Last-Session.md').write_text('SYNTHETIC_HANDOFF 🧠\n' * 200, encoding='utf-8')
            (companion / 'Threads.md').write_text('SYNTHETIC_THREADS 🧠\n' * 400, encoding='utf-8')
            with clean_environ(**env), installed_runtime(vault) as modules:
                engine = modules[1].SyncEngine(vault, state)
                result = engine.sync()
                # Prepare a complete real passage cache without a deadline so a
                # scheduler pause in cold setup cannot trigger retrieval fallback.
                eligible, _ = engine.store._eligible('internal', 'nebula')
                config = modules[4].settings(state)
                candidates = modules[4].pool(engine.store, eligible, exclude=config['exclude'])
                modules[4].build(state, candidates, seconds=None)
            if result['status'] != 'succeeded':
                raise AssertionError(f'fixture sync budget setup: notes={count}, result={result}')
            cls.fixtures.append((count, vault, state, env))

    def invoke(self, fixture, hook, event, session, prompt='', expected_error=None):
        count, vault, state, _ = fixture
        payload = json.dumps(dict(hook_event_name=event, session_id=session,
                                  event_id=f'{session}-{event}-{prompt}', prompt=prompt,
                                  cwd=str(vault), project='nebula'))
        output = io.StringIO()
        argv = [hook.__file__, '--vault', str(vault), '--state', str(state), '--harness', 'claude']
        # main() sets a process-wide umask; keep it from leaking to other tests.
        old_umask = os.umask(0o077)
        try:
            with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(payload)), \
                    redirect_stdout(output):
                hook.main()
        finally:
            os.umask(old_umask)
        response = json.loads(output.getvalue())
        diagnostic = state / 'hook-error.json'
        if expected_error:
            self.addCleanup(diagnostic.unlink, missing_ok=True)
            error = json.loads(diagnostic.read_text(encoding='utf-8'))
            self.assertEqual(error, {'at': error['at'], 'error': expected_error})
        else:
            self.assertFalse(diagnostic.exists(),
                             f'{event} foreground budget: notes={count}, response={response}')
        return response.get('hookSpecificOutput', {}).get('additionalContext', '')

    def assert_no_scan(self, label, count, stats):
        scans = {key: stats[key] for key in ('walk', 'rglob', 'glob')}
        self.assertEqual(scans, dict(walk=0, rglob=0, glob=0),
                         f'{label} vault traversal budget: notes={count}, counts={scans}')

    def assert_delivery(self, label, count, text, marker):
        units = len(text.encode('utf-16-le')) // 2
        self.assertIn(marker, text,
                      f'{label} delivery budget: notes={count}, units={units}, marker={marker!r}')
        self.assertLessEqual(units, 10000,
                             f'{label} UTF-16 budget: notes={count}, units={units}, max=10000')

    def anchor(self, fixture, modules, session):
        text = self.invoke(fixture, modules[2], 'UserPromptSubmit', session, ANCHOR)
        self.assert_delivery('anchor', fixture[0], text, 'notes/note-0000.md')
        store = modules[1].SyncEngine(fixture[1], fixture[2]).store
        saved = modules[3]._read(modules[3]._path(store, 'claude', session), modules[3].time.time())
        self.assertIsNotNone(saved, f'anchor setup budget: notes={fixture[0]}, saved={saved}')
        self.assertGreater(len(saved['refs']), 0,
                           f'anchor setup budget: notes={fixture[0]}, refs={saved["refs"]}')

    def test_session_start_constant_json_and_no_vault_traversal(self):
        decodes = []
        for fixture in self.fixtures:
            count, vault, _, env = fixture
            with clean_environ(**env), installed_runtime(vault) as modules:
                with operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = self.invoke(fixture, modules[2], 'SessionStart', 'opening')
                self.assert_no_scan('SessionStart', count, stats)
                self.assert_delivery('SessionStart', count, text, 'SYNTHETIC_HANDOFF')
                decodes.append(stats['json'])
        self.assertLessEqual(decodes[1] - decodes[0], SCALING_SLACK,
                             f'SessionStart JSON scaling budget: N={N}, loads(N,2N)={decodes}, '
                             f'slack={SCALING_SLACK}')

    def test_pending_index_does_not_read_every_source_twice(self):
        fixture = self.fixtures[0]
        count, vault, state, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            runtime, _, _, continuity, passage = modules
            store = runtime.MemoryStore(state, vault, read_only=True)
            with patch.object(passage.index_store, 'read', return_value=(None, 'missing')), \
                    patch.object(passage.index_store, 'save'), patch.object(passage, 'BUILD_SECONDS', -1), \
                    operations(vault, runtime, continuity, passage) as stats:
                result = store.context_for('claude', CONCRETE, strict=True, project='nebula')
            self.assertTrue(result['records'])
            self.assertLessEqual(stats['reads']['total'], count + CONSTANT_SLACK)

    def test_hook_spent_budget_records_timeout_before_lookup(self):
        fixture = self.fixtures[0]
        _, vault, state, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            runtime, _, hook, _, passage = modules
            with patch.object(hook, 'HOOK_BUDGET', 0), \
                    patch.object(passage, 'build', wraps=passage.build) as build:
                text = self.invoke(fixture, hook, 'UserPromptSubmit', 'expired', CONCRETE,
                                   expected_error='ContextDeadlineExceeded')
                self.assertNotIn('notes/note-0000.md', text)
                again = self.invoke(fixture, hook, 'UserPromptSubmit', 'expired', CONCRETE,
                                    expected_error='ContextDeadlineExceeded')
            self.assertIn('süre sınırı', text)
            self.assertNotIn('süre sınırı', again)
            build.assert_not_called()

    def test_deadline_stops_eligibility_and_note_fallback(self):
        _, vault, state, env = self.fixtures[0]
        with clean_environ(**env), installed_runtime(vault) as modules:
            runtime, _, _, _, passage = modules
            store = runtime.MemoryStore(state, vault, read_only=True)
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

    def test_mixed_unicode_keeps_exact_fold(self):
        import unicodedata
        _, vault, _, env = self.fixtures[0]
        with clean_environ(**env), installed_runtime(vault) as modules:
            ascii_controls = ''.join(map(chr, range(128)))
            samples = (
                '', ascii_controls, 'PLAN-2026	I' * 100, None,
                'İğne ı 🧭 列車 Café ᄒ ᅡ ᆫ' * 100,
                'Ａ K Straße İ é â ‐',
                ''.join(map(chr, range(768, 880))) * 100,
            )
            for text in samples:
                with self.subTest(text_type=type(text).__name__, length=len(str(text))):
                    normalized = unicodedata.normalize('NFKD', str(text)).casefold()
                    expected = ''.join(c for c in normalized if not unicodedata.combining(c)).replace('ı', 'i')
                    self.assertEqual(modules[0]._fold(text), expected)

    def test_concrete_followup_reads_each_source_once_without_continuity(self):
        reads = []
        for fixture in self.fixtures:
            count, vault, _, env = fixture
            with clean_environ(**env), installed_runtime(vault) as modules:
                self.anchor(fixture, modules, 'concrete')
                with operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'concrete', CONCRETE)
                self.assert_no_scan('concrete followup', count, stats)
                self.assert_delivery('concrete followup', count, text, 'notes/note-0000.md')
                measured = stats['reads']
                self.assertLessEqual(measured['total'], count + CONSTANT_SLACK,
                                     f'concrete source-read budget: notes={count}, reads={measured}, '
                                     f'max={count + CONSTANT_SLACK}')
                self.assertEqual((stats['current'].call_count, measured['continuity']), (0, 0),
                                 f'concrete continuity budget: notes={count}, '
                                 f'current={stats["current"].call_count}, reads={measured}')
                self.assertEqual(stats['passage'].call_count, 1,
                                 f'concrete strict retrieval budget: notes={count}, '
                                 f'passage={stats["passage"].call_count}, reads={measured}')
                reads.append(measured['total'])
        self.assertLessEqual(reads[1] - reads[0], N + SCALING_SLACK,
                             f'concrete source-read scaling budget: N={N}, reads(N,2N)={reads}')

    def test_vague_continuation_reads_only_verified_anchors(self):
        measurements = []
        for fixture in self.fixtures:
            count, vault, _, env = fixture
            with clean_environ(**env), installed_runtime(vault) as modules:
                self.anchor(fixture, modules, 'vague')
                with operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'vague', CONTINUATION)
                self.assert_no_scan('vague continuation', count, stats)
                self.assert_delivery('vague continuation', count, text, 'notes/note-0000.md')
                measured = stats['reads']
                self.assertEqual(stats['current'].call_count, 1,
                                 f'vague continuity execution budget: notes={count}, '
                                 f'current={stats["current"].call_count}, reads={measured}')
                self.assertGreater(measured['continuity'], 0,
                                   f'vague continuity verification budget: notes={count}, reads={measured}')
                self.assertLessEqual(measured['continuity'], modules[3].MAX_REFS,
                                     f'vague continuity source-read budget: notes={count}, '
                                     f'reads={measured}, MAX_REFS={modules[3].MAX_REFS}')
                self.assertEqual((stats['passage'].call_count, stats['retrieve'].call_count,
                                  measured['strict']), (0, 0, 0),
                                 f'inherited topic must not search again: notes={count}, reads={measured}')
                self.assertLessEqual(measured['total'],
                                     modules[3].MAX_REFS + CONSTANT_SLACK,
                                     f'vague non-strict source-read budget: notes={count}, reads={measured}')
                measurements.append(measured.copy())
        growth = measurements[1]['total'] - measurements[0]['total']
        self.assertLessEqual(growth, SCALING_SLACK,
                             f'vague source-read scaling budget: N={N}, reads(N,2N)={measurements}, '
                             f'growth={growth}, slack={SCALING_SLACK}')

    def test_topicless_turn_does_not_read_or_build_passages(self):
        fixture = self.fixtures[0]
        count, vault, state, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            cache = state / modules[4].index_store.NAME
            self.addCleanup(cache.write_bytes, cache.read_bytes())
            cache.unlink()
            for i, prompt in enumerate(('tamam, evet', 'Yes, done', 'teşekkürler', '!', 'ok', 'nebula')):
                with self.subTest(prompt=prompt):
                    with operations(vault, modules[0], modules[3], modules[4]) as stats:
                        text = self.invoke(fixture, modules[2], 'UserPromptSubmit', f'ack-{i}', prompt)
                    self.assertNotIn('notes/note-', text)
                    self.assertEqual(stats['reads']['strict'], 0)
                    self.assertFalse(cache.exists())
            # An acknowledgement can still be a continuation once the topic is established.
            self.anchor(fixture, modules, 'attached')
            text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'attached', 'devam')
            self.assert_delivery('attached', count, text, 'notes/note-0000.md')

    def test_advisor_configuration_keeps_strict_index_for_loose_pool(self):
        fixture = self.fixtures[0]
        _, vault, state, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            # No provider is enabled. The presence of the file keeps the full retrieval path.
            config = state / 'jev.json'
            self.assertFalse(config.exists())
            config.write_text('{}', encoding='utf-8')
            self.addCleanup(config.unlink)
            with operations(vault, modules[0], modules[3], modules[4]) as stats:
                self.invoke(fixture, modules[2], 'UserPromptSubmit', 'advisor', 'tamam')
            self.assertEqual(stats['passage'].call_count, 1)

    def test_unresolved_pronoun_skips_search_and_advisor_even_with_config(self):
        fixture = self.fixtures[0]
        _, vault, state, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            config = state / 'jev.json'
            self.assertFalse(config.exists())
            self.addCleanup(config.unlink, missing_ok=True)
            advisor = importlib.import_module('beyin_v3_jev')
            for i, data in enumerate(('{}', 'invalid', '{"mode":"off"}', '{"mode":"on"}')):
                config.write_text(data, encoding='utf-8')
                session = f'no-object-{i}'
                with patch.object(advisor, 'auto_context', return_value={'records': []}) as suggest, \
                        patch.object(modules[0].MemoryStore, 'context_for', return_value={'records': []}) as search:
                    text = self.invoke(fixture, modules[2], 'UserPromptSubmit', session,
                                       'Bunu biraz daha açar mısın?')
                suggest.assert_not_called()
                search.assert_not_called()
                self.assertNotIn('notes/note-', text)
                self.assertFalse(modules[3]._path(SimpleNamespace(state_dir=state), 'claude', session).exists())

    def test_failed_anchor_and_new_topic_fall_back_to_strict_search(self):
        fixture = self.fixtures[0]
        count, vault, _, env = fixture
        with clean_environ(**env), installed_runtime(vault) as modules:
            self.anchor(fixture, modules, 'different')
            text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'different',
                               'tamam filler1 experiment anlat')
            self.assert_delivery('different', count, text, 'notes/note-0001.md')
            self.anchor(fixture, modules, 'changed')
            self.anchor(fixture, modules, 'changed-topic')
            path = vault / 'notes/note-0000.md'
            original = path.read_bytes()
            try:
                path.write_bytes(original + b'\nEdited outside the index.\n')
                with operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'changed', CONTINUATION)
                self.assertNotIn('notes/note-0000.md', text)
                self.assertEqual(stats['current'].call_count, 1)
                self.assertEqual(stats['passage'].call_count, 0)
                self.assertEqual(stats['reads']['strict'], 0)
                # An actual topic still requires a full search when its anchor no longer validates.
                with operations(vault, modules[0], modules[3], modules[4]) as stats:
                    text = self.invoke(fixture, modules[2], 'UserPromptSubmit', 'changed-topic',
                                       'quartzanchor rollbackanchor anlat')
                self.assertNotIn('notes/note-0000.md', text)
                self.assertEqual(stats['current'].call_count, 1)
                self.assertEqual(stats['passage'].call_count, 1)
            finally:
                path.write_bytes(original)

    def test_supersession_index_is_only_built_when_needed(self):
        _, vault, state, env = self.fixtures[0]
        with clean_environ(**env), installed_runtime(vault) as modules:
            runtime = modules[0]
            store = runtime.MemoryStore(state, vault, read_only=True)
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
            count, vault, state, env = fixture
            with clean_environ(**env), installed_runtime(vault) as modules:
                engine = modules[1].SyncEngine(vault, state)
                engine.sync()  # Untimed warm-up also rebases receipt-directory signatures.
                statements = []
                connect = engine.store._connect

                @contextmanager
                def traced():
                    with connect() as db:
                        db.set_trace_callback(statements.append)
                        yield db

                with patch.object(engine.store, '_connect', wraps=traced):
                    result = engine.sync()
                self.assertEqual(result['status'], 'succeeded',
                                 f'warm sync correctness budget: notes={count}, result={result}')
                sql = [' '.join(s.upper().split()) for s in statements]
                selects = sum(s.startswith('SELECT PAYLOAD FROM RECORDS WHERE ID=') for s in sql)
                writes = sum(s.startswith('INSERT OR REPLACE INTO MARKDOWN_SOURCES') for s in sql)
                self.assertEqual((selects, writes), (0, 0),
                                 f'warm sync per-note SQL budget: notes={count}, '
                                 f'id_selects={selects}, ownership_writes={writes}, total={len(sql)}')
                totals.append(len(sql))
        self.assertLessEqual(totals[1] - totals[0], SCALING_SLACK,
                             f'warm sync SQL scaling budget: N={N}, statements(N,2N)={totals}, '
                             f'slack={SCALING_SLACK}')

    def test_metadata_events_never_retrieve(self):
        for fixture in self.fixtures:
            count, vault, _, env = fixture
            with clean_environ(**env), installed_runtime(vault) as modules:
                for event in ('PostToolUse', 'Stop', 'SessionEnd'):
                    with self.subTest(notes=count, event=event):
                        with operations(vault, modules[0], modules[3], modules[4]) as stats:
                            self.invoke(fixture, modules[2], event, 'metadata', CONCRETE)
                        calls = dict(retrieve=stats['retrieve'].call_count,
                                     passage=stats['passage'].call_count)
                        self.assertEqual(calls, dict(retrieve=0, passage=0),
                                         f'{event} no-retrieval budget: notes={count}, calls={calls}, '
                                         f'reads={stats["reads"]}')
                        self.assert_no_scan(event, count, stats)


if __name__ == '__main__':
    unittest.main()
