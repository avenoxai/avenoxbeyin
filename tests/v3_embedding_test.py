"""Optional embedding candidate source: settings, index, privacy, hook and manual merge, fallbacks.

Offline: the embedding API and Jev are fakes. The fake embedding maps words to a few "concept"
dimensions, so a paraphrase that shares no word with a note can still be close to it. These
tests say nothing about model quality; docs/v3/EMBEDDING.md has the live measurements.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python, windows_runtime_env

SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
ENTRY = ROOT / 'scripts/beyin_entry.py'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_embedding as embedding
import beyin_v3_embedding_index as index
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client

KEY = 'MARKEREMBEDKEYNEVERREAL'
SECRET = 'sk-' + 'b' * 40
UPSTREAM = 'typesafe/jev-1.14-20261014'
# Words that mean the same thing share a dimension; everything else hashes into the rest.
CONCEPTS = [('revert', 'undo', 'rollback', 'geri', 'previous', 'eski', 'surume', 'donerim'),
            ('deploy', 'release', 'yayin', 'yayina', 'redeploy'),
            ('price', 'pricing', 'plan', 'ucret', 'fiyat', 'dollars'),
            ('cat', 'kedi', 'dental', 'dis')]
DIM = 48


def fake_vector(text):
    vector = [0.0] * DIM
    for word in text.lower().replace(':', ' ').replace('.', ' ').replace(',', ' ').split():
        for number, group in enumerate(CONCEPTS):
            if word in group:
                vector[number] += 3.0
                break
        else:
            vector[len(CONCEPTS) + int(hashlib.md5(word.encode()).hexdigest(), 16) % (DIM - len(CONCEPTS))] += 0.3
    vector[-1] += 0.05
    return vector


class FakeEmbeddings:
    """OpenRouter /v1/embeddings in the shape seen live on 2026-12-02 (model, data, usage.cost)."""

    def __init__(self):
        self.calls = []
        self.fail = None

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, key=key, timeout=timeout))
        if self.fail is not None:
            raise self.fail
        return dict(model='parasail-bge-m3', provider='Parasail', object='list',
                    data=[dict(object='embedding', index=i, embedding=fake_vector(t)) for i, t in enumerate(body['input'])],
                    usage=dict(prompt_tokens=11 * len(body['input']), total_tokens=11, cost=1.1e-07))

    def texts(self):
        return [t for call in self.calls for t in call['body']['input']]


def noul(value):
    return dict(type='noul', noul=value)


class FakeJev:
    """Decisions API answers; `values` maps a note title to its noul score (default low)."""

    def __init__(self, values=None, default=0.05):
        self.values, self.default, self.calls, self.called_at = dict(values or {}), default, [], []

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, timeout=timeout))
        self.called_at.append(time.monotonic())
        state = body['state']
        answers = {}
        for name, question in body['questions'].items():
            if question['type'] == 'noul':
                title = state.get('notes', {}).get(name, {}).get('title')
                answers[name] = noul(0.95 if name == 'topical' else self.values.get(title, self.default))
            else:
                answers[name] = dict(type='score', score=1.5, confidence=0.7, probabilities={'0': 0.1, '1': 0.3, '2': 0.6})
        return dict(model=UPSTREAM, answers=answers, usage=dict(input_tokens=300, cost=2e-05))

    def titles(self, call=-1):
        return sorted(n['title'] for n in self.calls[call]['body']['state'].get('notes', {}).values())


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.environ(OPENROUTER_API_KEY=KEY)
        self.store = runtime.MemoryStore(self.root / 'state', self.vault)
        self.state = self.store.state_dir
        self.fake = FakeEmbeddings()

    def environ(self, **values):
        patcher = patch.dict(os.environ, {**windows_runtime_env(), **values}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, ident, text, **extra):
        path = self.vault / extra.pop('source', ident + '.md')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        extra.setdefault('title', ident)
        return self.store.ingest(dict(id=ident, text=text, source=path.relative_to(self.vault).as_posix(), **extra))

    def note(self, name, text, **meta):
        """A real Markdown source (JSON frontmatter), indexed by the sync engine."""
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        head = '---\n' + json.dumps(dict(meta, title=meta.get('title', Path(name).stem))) + '\n---\n'
        path.write_text(head + text + '\n', encoding='utf-8')

    def sync(self):
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        self.store = engine.store
        return self.store

    def ids(self):
        return {r['source']: r['id'] for r in self.store._records()}

    def clear_jev_cache(self):
        import shutil
        shutil.rmtree(self.state / '.cache' / 'jev', ignore_errors=True)

    def log(self):
        path = self.state / embedding.LOG_NAME
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def rows(self):
        with closing(sqlite3.connect(self.state / index.INDEX_NAME)) as db:
            return dict(db.execute('SELECT record_id, content_hash FROM notes'))


class EngineCase(Case):
    """Three notes on one topic; 'rollback' shares no word with the paraphrased prompt."""

    QUERY = 'deploy sonrasi eski surume nasil donerim acaba'
    PROJECT = None

    def setUp(self):
        super().setUp()
        extra = dict(project=self.PROJECT) if self.PROJECT else {}
        self.record('deploy', 'Deploy steps: push to main, the site server pulls. Deploy notes sonrasi kontrol.', **extra)
        self.record('pricing', 'Quartz pricing: yearly plan at ninety dollars.', **extra)
        self.record('rollback', 'Undo a release: revert the previous commit then redeploy.', **extra)

    def jev_on(self, mode='on', **extra):
        client.set_mode(self.state, mode, provider='openrouter', enable=['auto_context'], **extra)

    def embedding_on(self, mode='on'):
        embedding.set_mode(self.state, mode)
        stats = index.update_index(self.store, transport=self.fake)
        self.assertIn(stats['status'], ('ok', 'off'))
        self.fake.calls.clear()

    def auto(self, query=None, jev=None, **kw):
        query = query or self.QUERY
        local = self.store.context_for('claude', query, strict=True)
        return advisor.auto_context(self.store, 'claude', query, local, budget_chars=6000, transport=jev or FakeJev(),
                                    embedding_transport=self.fake, **kw)


# ---------------------------------------------------------------------------------- settings

class ConfigTest(Case):
    def test_defaults_modes_provider_written_explicitly_and_0600(self):
        self.assertEqual(embedding.status(self.state)['mode'], 'off')
        self.assertFalse(embedding.status(self.state)['configured'])
        for mode in ('shadow', 'on', 'off'):
            embedding.set_mode(self.state, mode)
            saved = json.loads((self.state / embedding.CONFIG_NAME).read_text(encoding='utf-8'))
            self.assertEqual(saved, dict(mode=mode, provider='openrouter'))
            if os.name == 'posix':
                self.assertEqual((self.state / embedding.CONFIG_NAME).stat().st_mode & 0o777, 0o600)
        embedding.set_mode(self.state, 'on', model='baai/bge-m3')
        self.assertEqual(embedding.load_config(self.state)['model'], 'baai/bge-m3')

    def test_invalid_values_are_refused_and_the_file_is_untouched(self):
        embedding.set_mode(self.state, 'shadow')
        path = self.state / embedding.CONFIG_NAME
        before = path.read_bytes()
        for args in (dict(mode='loud'), dict(mode='on', provider='local'), dict(mode='on', model='no slash'),
                     dict(mode='on', model='a/' + 'x' * 200)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                embedding.set_mode(self.state, **args)
            self.assertEqual(path.read_bytes(), before)

    def test_corrupted_or_unknown_files_mean_off_and_are_never_rewritten(self):
        path = self.state / embedding.CONFIG_NAME
        self.state.mkdir(parents=True, exist_ok=True)
        cases = {'{not json': 'config_invalid', '[]': 'config_invalid', '{"mode":"on","extra":1}': 'config_invalid',
                 '{"mode":"on","query_timeout":30}': 'config_invalid', '{"mode":"on","max_calls_per_day":0}': 'config_invalid',
                 '{"mode":"on","provider":"local"}': 'provider_unknown', '{"mode":"on","provider":"ollama"}': 'provider_unknown'}
        for raw, code in cases.items():
            with self.subTest(raw=raw):
                path.write_text(raw, encoding='utf-8')
                status = embedding.status(self.state)
                self.assertEqual((status['mode'], status['config_valid'], status['diagnostics']), ('off', False, [code]))
                with self.assertRaises(ValueError):
                    embedding.set_mode(self.state, 'off')
                self.assertEqual(path.read_text(encoding='utf-8'), raw)
                # Nothing reaches the network or the index.
                self.assertEqual(index.update_index(self.store, transport=self.fake)['status'], 'config_invalid')
                self.assertIsNone(index.start_hook_lookup(self.store, 'a long enough deploy question', strict_slots=0,
                                                          timeout_cap=2.0, transport=self.fake))
        self.assertEqual(self.fake.calls, [])

    def test_kill_switch_env_and_file(self):
        embedding.set_mode(self.state, 'on')
        for how in ('env', 'file'):
            with self.subTest(how=how):
                if how == 'env':
                    os.environ[embedding.DISABLE_ENV] = '1'
                else:
                    (self.state / embedding.DISABLE_FILE).write_text('', encoding='utf-8')
                status = embedding.status(self.state)
                self.assertEqual((status['mode'], status['saved_mode'], status['kill_switch']), ('off', 'on', True))
                self.assertEqual(index.update_index(self.store, transport=self.fake)['status'], 'off')
                os.environ.pop(embedding.DISABLE_ENV, None)
                (self.state / embedding.DISABLE_FILE).unlink(missing_ok=True)
        self.assertEqual(self.fake.calls, [])

    def test_env_file_key_and_status_never_prints_it(self):
        os.environ.pop('OPENROUTER_API_KEY')
        env_file = self.root / 'keys.env'
        env_file.write_text('export OPENROUTER_API_KEY="%s"\n' % KEY, encoding='utf-8')
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / embedding.CONFIG_NAME).write_text(json.dumps(dict(mode='on', provider='openrouter',
                                                                        env_file=str(env_file))), encoding='utf-8')
        status = embedding.status(self.state)
        self.assertTrue(status['key_present'])
        self.assertNotIn(KEY, json.dumps(status))
        self.assertEqual(embedding.key_of(embedding.load_config(self.state)), KEY)


# ---------------------------------------------------------------------------------- index

class IndexTest(Case):
    def test_incremental_build_change_purge_and_model_change(self):
        self.note('a.md', 'Undo a release: revert the previous commit.')
        self.note('b.md', 'Quartz pricing plan.')
        long_text = '## Bir\n\n' + 'alpha beta gamma. ' * 70 + '\n\n## Iki\n\n' + 'revert previous commit. ' * 50
        self.note('c.md', long_text)
        self.sync()
        ids = self.ids()
        embedding.set_mode(self.state, 'on')
        first = index.update_index(self.store, transport=self.fake)
        self.assertEqual((first['status'], first['embedded'], first['pending'], first['http_requests']), ('ok', 3, 0, 1))
        long_record = next(r for r in self.store._records() if r['id'] == ids['c.md'])
        # a and b are single-block notes: one whole-note vector each; c has a note vector plus passages.
        self.assertGreater(len(index.texts_for(long_record)), 2)
        self.assertEqual(len(self.fake.texts()), 2 + len(index.texts_for(long_record)))
        hashes = self.rows()
        again = index.update_index(self.store, transport=self.fake)
        self.assertEqual((again['unchanged'], again['embedded'], again['http_requests']), (3, 0, 0))
        self.assertEqual(len(self.fake.calls), 1)
        # One note changes: only it is embedded again.
        self.note('b.md', 'Quartz pricing plan, now monthly.')
        self.sync()
        changed = index.update_index(self.store, transport=self.fake)
        self.assertEqual((changed['embedded'], changed['unchanged']), (1, 2))
        self.assertEqual(len(self.fake.calls[-1]['body']['input']), 1)
        self.assertIn('now monthly', self.fake.calls[-1]['body']['input'][0])
        self.assertNotEqual(self.rows()[ids['b.md']], hashes[ids['b.md']])
        # A deleted note and one made private are purged, vectors included.
        (self.vault / 'a.md').unlink()
        self.note('b.md', 'Quartz pricing plan, now monthly.', visibility='private')
        self.sync()
        purged = index.update_index(self.store, transport=self.fake)
        self.assertEqual(purged['purged'], 2)
        with closing(sqlite3.connect(self.state / index.INDEX_NAME)) as db:
            self.assertEqual(db.execute('SELECT DISTINCT record_id FROM vectors').fetchall(), [(ids['c.md'],)])
        # Another model rebuilds everything.
        calls = len(self.fake.calls)
        embedding.set_mode(self.state, 'on', model='baai/bge-m3-other')
        rebuilt = index.update_index(self.store, transport=self.fake)
        self.assertTrue(rebuilt['rebuilt'])
        self.assertEqual(rebuilt['embedded'], 1)
        self.assertGreater(len(self.fake.calls), calls)
        self.assertTrue(all(c['body']['model'] == 'baai/bge-m3-other' for c in self.fake.calls[calls:]))

    def test_vectors_of_an_edit_the_index_has_not_seen_are_never_offered(self):
        self.note('notes/geri.md', '# Geri alma\n\n## Adimlar\n\nUndo a release: revert the previous commit then redeploy.\n\n'
                  '## Notlar\n\n' + 'Ek bilgi satiri. ' * 80)
        self.note('notes/fiyat.md', 'Quartz pricing plan at ninety dollars.')
        self.sync()
        embedding.set_mode(self.state, 'on')
        index.update_index(self.store, transport=self.fake)
        ident = self.ids()['notes/geri.md']
        # The records the Jev paths read (packed snapshot) hash like the raw records that were indexed.
        eligible = advisor._eligible(self.store, None)
        raw = {r['id']: r for r in self.store._records()}
        self.assertEqual(index.content_hash(eligible[ident]), index.content_hash(raw[ident]))
        lookup = index.Lookup(self.state, embedding.load_config(self.state), 'eski surume nasil donerim acaba', 2.0, self.fake)
        self.assertEqual(lookup.ranked()[0][0], ident)
        self.assertTrue(lookup.current(eligible[ident]))
        self.note('notes/geri.md', '# Geri alma\n\nBu not artik baska bir sey anlatiyor.')
        self.sync()
        fresh = advisor._eligible(self.store, None)
        lookup = index.Lookup(self.state, embedding.load_config(self.state), 'eski surume nasil donerim acaba', 2.0, self.fake)
        lookup.ranked()
        self.assertFalse(lookup.current(fresh[ident]))
        result = index.explicit_search(self.store, 'eski surume nasil donerim acaba', transport=self.fake)
        self.assertEqual(result['index']['embedded'], 1)  # explicit search updates the index first
        self.assertEqual(result['results'][0]['id'], ident)

    def test_the_database_holds_no_text_titles_or_paths(self):
        self.record('a', 'MARKERBODYTEXT revert the previous commit.', title='MARKERTITLE', source='MARKERFOLDER/a.md')
        embedding.set_mode(self.state, 'on')
        index.update_index(self.store, transport=self.fake)
        self.assertEqual(len(self.fake.calls), 1)
        raw = (self.state / index.INDEX_NAME).read_bytes()
        for marker in (b'MARKERBODYTEXT', b'MARKERTITLE', b'MARKERFOLDER', KEY.encode()):
            self.assertNotIn(marker, raw)
        if os.name == 'posix':
            self.assertEqual((self.state / index.INDEX_NAME).stat().st_mode & 0o777, 0o600)

    def test_failure_mid_build_keeps_finished_notes_and_never_raises(self):
        for number in range(40):
            self.record('n%02d' % number, 'note %d about pricing plan' % number)
        embedding.set_mode(self.state, 'on')
        original = self.fake.__call__
        seen = []

        def flaky(endpoint, body, key, timeout):
            seen.append(1)
            if any('note 35 ' in text for text in body['input']):  # the second batch, sent in parallel
                raise urllib.error.HTTPError(endpoint, 503, 'MARKERSERVERTEXT', {}, None)
            return original(endpoint, body, key, timeout)
        stats = index.update_index(self.store, transport=flaky)
        self.assertEqual((stats['status'], stats['code'], stats['embedded'], stats['pending']),
                         ('degraded', 'http_server_error', 32, 8))
        rest = index.update_index(self.store, transport=self.fake)
        self.assertEqual((rest['embedded'], rest['unchanged'], rest['pending']), (8, 32, 0))
        self.assertNotIn('MARKERSERVERTEXT', json.dumps(self.log()))

    def test_per_sync_and_daily_budgets(self):
        for number in range(70):
            self.record('n%02d' % number, 'note %d about pricing plan' % number)
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / embedding.CONFIG_NAME).write_text(json.dumps(dict(mode='on', provider='openrouter', max_calls_per_sync=1,
                                                                        max_calls_per_day=2)), encoding='utf-8')
        one = index.update_index(self.store, transport=self.fake)
        self.assertEqual((one['http_requests'], one['embedded'], one['code']), (1, 32, 'sync_budget_reached'))
        two = index.update_index(self.store, transport=self.fake)
        self.assertEqual(two['embedded'], 32)
        three = index.update_index(self.store, transport=self.fake)
        self.assertEqual((three['status'], three['code'], three['http_requests']), ('degraded', 'daily_budget_exhausted', 0))
        self.assertEqual(len(self.fake.calls), 2)
        self.assertTrue(embedding.status(self.state)['last_24h']['budget_exhausted'])

    def test_off_and_missing_key_touch_nothing(self):
        self.record('a', 'Undo a release.')
        embedding.set_mode(self.state, 'off')
        self.assertEqual(index.update_index(self.store, transport=self.fake)['status'], 'off')
        embedding.set_mode(self.state, 'on')
        os.environ.pop('OPENROUTER_API_KEY')
        self.assertEqual(index.update_index(self.store, transport=self.fake)['code'], 'credentials_missing')
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.state / index.INDEX_NAME).exists())

    def test_ranking_is_half_note_half_best_passage(self):
        note, passages = [1.0, 0.0], [(0, 5, [0.0, 1.0]), (5, 9, [0.6, 0.8])]
        ranked = index.rank({'x': (note, passages)}, [0.6, 0.8])
        self.assertAlmostEqual(ranked[0][1], 0.5 * 0.6 + 0.5 * 1.0)
        self.assertEqual(ranked[0][4], (5, 9))
        single = index.rank({'y': ([0.6, 0.8], [])}, [0.6, 0.8])
        self.assertAlmostEqual(single[0][1], 1.0)
        self.assertEqual(index.NOTE_WEIGHT, 0.5)


# ---------------------------------------------------------------------------------- privacy

class PrivacyTest(Case):
    def test_index_never_sends_private_local_only_sensitive_daily_receipts_superseded_or_secrets(self):
        self.record('ok', 'Undo a release MARKEROK.')
        self.record('private', 'MARKERPRIVATE revert', visibility='private')
        self.record('local', 'MARKERLOCALONLY revert', remote_allowed=False)
        self.record('sensitive', 'MARKERSENSITIVE revert', sensitivity='sensitive')
        self.record('daily', 'MARKERDAILY revert', source='daily/2026-01-01.md')
        self.record('secret', 'MARKERSECRET revert ' + SECRET)
        self.record('old', 'MARKERSUPERSEDED revert')
        self.record('new', 'Newer revert note.', supersedes=['old'])
        self.record('folder', 'MARKERSENSITIVEPATH revert', source='sifre/notlar.md')
        embedding.set_mode(self.state, 'on')
        index.update_index(self.store, transport=self.fake)
        sent = json.dumps(self.fake.texts(), ensure_ascii=False)
        self.assertIn('MARKEROK', sent)
        for marker in ('MARKERPRIVATE', 'MARKERLOCALONLY', 'MARKERSENSITIVE', 'MARKERDAILY', 'MARKERSECRET',
                       'MARKERSUPERSEDED', 'MARKERSENSITIVEPATH', SECRET):
            self.assertNotIn(marker, sent)
        self.assertTrue(all(c['endpoint'] == embedding.OPENROUTER_ENDPOINT and c['key'] == KEY for c in self.fake.calls))

    def test_remote_rule_is_jevs(self):
        for visibility in ('public', 'internal', 'private', None):
            for remote in (True, False, 'false', None):
                for sensitivity in ('public', 'internal', 'normal', 'sensitive', None):
                    record = {k: v for k, v in dict(visibility=visibility, remote_allowed=remote, sensitivity=sensitivity).items()
                              if v is not None}
                    self.assertEqual(bool(index.remote_allowed(record)), bool(advisor.remote_allowed(record)), record)

    def test_prompt_gate(self):
        self.assertEqual(embedding.query_gate(self.state, 'kisa'), 'query_too_short')
        self.assertEqual(embedding.query_gate(self.state, 'tamam devam et evet'), 'query_acknowledgement')
        self.assertEqual(embedding.query_gate(self.state, 'deploy notes key ' + SECRET), 'query_sensitive')
        self.assertIsNone(embedding.query_gate(self.state, 'deploy sonrasi eski surume nasil donerim'))


# ---------------------------------------------------------------------------------- hook path

class HookTest(EngineCase):
    def test_a_note_only_meaning_finds_is_offered_to_jev_and_added_only_above_rescue(self):
        self.jev_on()
        self.embedding_on()
        jev = FakeJev(dict(rollback=0.9))
        applied = self.auto(jev=jev)
        self.assertIn('rollback', jev.titles())
        self.assertIn('rollback', [r['id'] for r in applied['records']])
        self.assertEqual(len([c for c in self.fake.calls]), 1)
        self.assertEqual(self.fake.calls[0]['body']['input'], [self.QUERY])
        row = [r for r in self.log() if r.get('event') == 'auto_context'][-1]
        self.assertEqual((row['rescued'], row['outcome']), (1, 'applied'))
        self.assertGreaterEqual(row['sent'], 1)
        # Below the rescue threshold the note is not delivered.
        low = self.auto(query=self.QUERY + ' lutfen', jev=FakeJev(dict(rollback=0.55)))
        self.assertNotIn('rollback', [r['id'] for r in low['records']])

    def test_the_card_carries_the_passage_the_embedding_ranked_best(self):
        text = ('# Yayin\n\n## Kurulum\n\n' + 'Kurulum icin paketleri hazirla ve kontrol et. ' * 25 +
                '\n\n## Geri alma\n\n' + 'Undo: revert the previous commit then redeploy. ' * 12)
        self.record('runbook', text)
        self.jev_on()
        self.embedding_on()
        jev = FakeJev()
        self.auto(jev=jev)
        card = next(n for n in jev.calls[0]['body']['state']['notes'].values() if n['title'] == 'runbook')
        self.assertIn('revert the previous commit', card['excerpt'])
        self.assertLessEqual(len(card['excerpt']), advisor.AUTO_EXCERPT)

    def test_shadow_logs_and_changes_neither_the_request_nor_the_result(self):
        self.jev_on()
        plain_jev = FakeJev(dict(rollback=0.9))
        plain = self.auto(jev=plain_jev, deadline=time.monotonic() + 3.5)
        self.embedding_on('shadow')
        self.clear_jev_cache()
        shadow_jev = FakeJev(dict(rollback=0.9))
        # A slow embedding API: shadow must not make Jev wait for it or shorten Jev's timeout.
        slow = FakeEmbeddings()
        slow_call = slow.__call__
        with patch.object(self, 'fake', lambda endpoint, body, key, timeout: (time.sleep(0.6), slow_call(endpoint, body, key, timeout))[1]):
            started = time.monotonic()
            shadow = self.auto(jev=shadow_jev, deadline=time.monotonic() + 3.5)
        self.assertEqual(shadow, plain)
        self.assertEqual(shadow_jev.calls[0]['body'], plain_jev.calls[0]['body'])
        # Same timeout as without embedding (both are the 2.0 s cap minus the client's own few ms),
        # and Jev was called before the embedding answered.
        self.assertAlmostEqual(shadow_jev.calls[0]['timeout'], plain_jev.calls[0]['timeout'], delta=0.05)
        self.assertGreater(shadow_jev.calls[0]['timeout'], 1.9)
        self.assertLess(shadow_jev.called_at[0] - started, 0.5)
        self.assertEqual(len(slow.calls), 1)
        row = [r for r in self.log() if r.get('event') == 'auto_context_shadow'][-1]
        self.assertEqual(row['mode'], 'shadow')
        self.assertGreaterEqual(row['new_to_pool'], 1)

    def test_no_embedding_call_when_jev_cannot_use_the_result(self):
        self.embedding_on()
        cases = [('jev off', lambda: client.set_mode(self.state, 'off', provider='openrouter', enable=['auto_context'])),
                 ('jev shadow', lambda: self.jev_on('shadow')),
                 ('auto_context disabled', lambda: client.set_mode(self.state, 'on', provider='openrouter', disable=['auto_context'])),
                 ('jev kill switch', lambda: (self.jev_on(), (self.state / 'jev.disabled').write_text('', encoding='utf-8'))),
                 ('laya unverified', lambda: ((self.state / 'jev.disabled').unlink(),
                                              client.set_mode(self.state, 'shadow', provider='laya', enable=['auto_context'])))]
        for name, arrange in cases:
            with self.subTest(name):
                arrange()
                jev = FakeJev(dict(rollback=0.9))
                result = self.auto(jev=jev)
                self.assertEqual(self.fake.calls, [])
                self.assertNotIn('rollback', [r['id'] for r in result['records']])
                ready, reason = embedding.jev_ready(self.state)
                self.assertFalse(ready)
                self.assertEqual(embedding.status(self.state)['hook_effect']['reason'], reason)
        # Unverified thresholds and a missing Jev key also mean no call.
        self.jev_on()
        with patch.dict(client.THRESHOLDS, {('openrouter', '*'): dict(client.THRESHOLDS[('openrouter', '*')], verified=False)}):
            self.auto(jev=FakeJev())
            self.assertEqual(embedding.jev_ready(self.state), (False, 'jev_thresholds_unverified'))
        self.assertEqual(self.fake.calls, [])
        with patch.object(client, 'key_variable', lambda provider: 'MISSING_JEV_KEY_VARIABLE'):
            self.assertEqual(embedding.jev_ready(self.state), (False, 'jev_key_missing'))

    def test_no_embedding_call_for_short_acknowledgement_secret_or_full_strict_pool(self):
        self.jev_on()
        self.embedding_on()
        for query in ('tamam devam et evet', 'deploy notes ' + SECRET + ' sonrasi'):
            with self.subTest(query=query):
                self.auto(query=query)
        self.assertEqual(self.fake.calls, [])
        self.assertIsNone(index.start_hook_lookup(self.store, self.QUERY, strict_slots=advisor.AUTO_POOL,
                                                  timeout_cap=2.0, transport=self.fake))
        self.assertIsNone(index.start_hook_lookup(self.store, self.QUERY, strict_slots=0, timeout_cap=1.2,
                                                  transport=self.fake))
        self.assertEqual(self.fake.calls, [])

    def test_failures_and_timeouts_fall_back_to_todays_result(self):
        self.jev_on()
        jev = FakeJev(dict(rollback=0.9))
        plain = self.auto(jev=jev)
        self.embedding_on()
        slow = lambda endpoint, body, key, timeout: time.sleep(timeout + 0.5)
        failures = {'http_server_error': urllib.error.HTTPError('u', 500, 'MARKERBODY', {}, None),
                    'deadline_exceeded': TimeoutError(), 'request_failed': OSError('MARKERBODY')}
        for code, failure in failures.items():
            with self.subTest(code=code):
                self.fake.fail = failure
                result = self.auto(jev=FakeJev(dict(rollback=0.9)))
                self.assertEqual(result, plain)
                self.assertEqual([r['code'] for r in self.log() if r.get('purpose') == 'query'][-1], code)
        self.fake.fail = None
        started = time.monotonic()
        with patch.object(self, 'fake', slow):
            result = self.auto(jev=FakeJev(dict(rollback=0.9)), deadline=time.monotonic() + 3.0)
        self.assertEqual(result, plain)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual([r['code'] for r in self.log() if r.get('purpose') == 'query'][-1], 'deadline_exceeded')
        self.assertNotIn('MARKERBODY', json.dumps(self.log()))

    def test_jev_keeps_the_rest_of_the_turn(self):
        self.jev_on()
        self.embedding_on()
        jev = FakeJev(dict(rollback=0.9))
        slow = FakeEmbeddings()
        slow_call = slow.__call__
        deadline = time.monotonic() + 1.8
        # The embedding may take min(query_timeout 2.0, room - 1.0) = 0.8 s of a 1.8 s turn; it answers
        # after 0.3 s, so Jev gets everything left until the deadline: about 1.5 s, never the 2.0 s cap.
        with patch.object(self, 'fake', lambda endpoint, body, key, timeout: (time.sleep(0.3), slow_call(endpoint, body, key, timeout))[1]):
            self.auto(jev=jev, deadline=deadline)
        self.assertAlmostEqual(slow.calls[0]['timeout'], 0.8, delta=0.02)
        left_at_call = deadline - jev.called_at[0]
        self.assertAlmostEqual(jev.calls[0]['timeout'], left_at_call, delta=0.05)
        self.assertLess(jev.calls[0]['timeout'], 1.55)
        self.assertGreater(jev.calls[0]['timeout'], 1.2)

    def test_daily_budget_stops_queries(self):
        self.jev_on()
        self.embedding_on()
        config = json.loads((self.state / embedding.CONFIG_NAME).read_text(encoding='utf-8'))
        (self.state / embedding.CONFIG_NAME).write_text(json.dumps(dict(config, max_calls_per_day=1)), encoding='utf-8')
        self.auto(jev=FakeJev())  # the index build already used the one request
        self.assertEqual(self.fake.calls, [])


class DefaultOffTest(EngineCase):
    """Without embedding.json, or with it in mode off, nothing changes."""

    def test_auto_context_and_manual_pool_are_identical_off(self):
        self.jev_on()
        bodies, results = [], []
        for arrange in (lambda: None, lambda: embedding.set_mode(self.state, 'off')):
            arrange()
            self.clear_jev_cache()
            jev = FakeJev(dict(rollback=0.9))
            results.append((self.auto(jev=jev), advisor.advise_context(self.store, 'deploy steps please', project='p',
                                                                      transport=jev, embedding_transport=self.fake)['records']))
            bodies.append([c['body'] for c in jev.calls])
        self.assertEqual(results[0], results[1])
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(self.fake.calls, [])
        self.assertFalse((self.state / index.INDEX_NAME).exists())
        self.assertFalse((self.state / embedding.LOG_NAME).exists())

    def test_the_module_is_never_imported_without_the_file(self):
        code = r'''
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import beyin_v3 as runtime, beyin_v3_jev as advisor, beyin_v3_jev_client as client
root = Path(tempfile.mkdtemp()); vault = root / 'vault'; vault.mkdir()
store = runtime.MemoryStore(root / 'state', vault)
for i, text in (('deploy', 'Deploy steps push to main.'), ('rollback', 'Undo a release revert.')):
    (vault / (i + '.md')).write_text(text, encoding='utf-8')
    store.ingest(dict(id=i, title=i, text=text, source=i + '.md', project='p'))
client.set_mode(store.state_dir, 'on', provider='openrouter', enable=['auto_context'])
fake = lambda endpoint, body, key, timeout: dict(model='typesafe/jev-1.14', answers={k: dict(type='noul', noul=0.9) for k in body['questions']})
query = 'how do we deploy the site again'
advisor.auto_context(store, 'claude', query, store.context_for('claude', query, strict=True), budget_chars=4000, transport=fake)
try:
    advisor.advise_context(store, query, project='p', transport=fake)
except Exception:
    pass
print(json.dumps(sorted(m for m in sys.modules if 'embedding' in m)))
'''
        result = subprocess.run([sys.executable, '-c', code, str(SCRIPTS)], capture_output=True, text=True,
                                env=dict(os.environ, OPENROUTER_API_KEY=KEY), timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]), [])


# ---------------------------------------------------------------------------------- manual path

class ManualContextTest(EngineCase):
    PROJECT = 'quartz'

    def scored(self, seen):
        def reply(endpoint, body, key, timeout):
            seen.append([c['title'] for c in body['state']['candidates']])
            answers = {}
            for name in body['questions']:
                card = body['state']['candidates'][int(name.split('_c')[1])]
                answers[name] = dict(type='score', score=1.9 if card['title'] == 'rollback' else 0.1)
            return dict(model=UPSTREAM, answers=answers, usage=dict(input_tokens=100, cost=1e-05))
        return reply

    def test_embedding_candidates_join_both_pool_reads_and_the_advice_stands(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        self.embedding_on()
        seen = []
        advised = advisor.advise_context(self.store, 'eski surume nasil donerim deploy sonrasi', project='quartz',
                                         transport=self.scored(seen), embedding_transport=self.fake)
        self.assertIn('rollback', seen[0])
        self.assertFalse(advised['jev']['degraded'], advised['jev'])
        self.assertNotIn('source_or_index_changed', advised['jev']['diagnostics'])
        self.assertEqual(advised['records'][0]['id'], 'rollback')
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual([r['event'] for r in self.log() if r.get('path') == 'jev_context' and 'event' in r], ['jev_context'])

    def test_shadow_keeps_the_lexical_pool(self):
        client.set_mode(self.state, 'on', provider='openrouter')
        self.embedding_on('shadow')
        seen = []
        advisor.advise_context(self.store, 'eski surume nasil donerim deploy sonrasi', project='quartz',
                               transport=self.scored(seen), embedding_transport=self.fake)
        self.assertNotIn('rollback', seen[0])
        self.assertEqual([r['event'] for r in self.log() if r.get('path') == 'jev_context' and 'event' in r], ['jev_context_shadow'])


class ExplicitSearchTest(EngineCase):
    def test_results_are_marked_ungated_and_scoped(self):
        embedding.set_mode(self.state, 'on')
        result = index.explicit_search(self.store, self.QUERY, transport=self.fake)
        self.assertFalse(result['gated'])
        self.assertIn('Ungated', result['notice'])
        self.assertEqual(result['results'][0]['id'], 'rollback')
        self.assertEqual(set(result['results'][0]), {'id', 'title', 'source', 'source_sha256', 'project', 'score', 'note_cosine',
                                                     'passage_cosine', 'heading', 'excerpt', 'excerpt_truncated'})
        self.assertEqual(index.explicit_search(self.store, self.QUERY, project='elsewhere', transport=self.fake)['results'], [])
        embedding.set_mode(self.state, 'shadow')
        self.assertEqual(index.explicit_search(self.store, self.QUERY, transport=self.fake)['results'], [])
        embedding.set_mode(self.state, 'off')
        calls = len(self.fake.calls)
        self.assertEqual(index.explicit_search(self.store, self.QUERY, transport=self.fake)['diagnostics'], ['embedding_off'])
        self.assertEqual(len(self.fake.calls), calls)


# ---------------------------------------------------------------------------------- CLI

class CommandHelpers:
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/rollback.md').write_text('# Rollback\n\nUndo a release: revert the previous commit.\n', encoding='utf-8')
        self.state = self.root / 'state'
        self.env = isolated_env(self.root / 'home')

    def cli(self, *arguments, **keys):
        return run_python(CLI, ['--vault', self.vault, '--state', self.state, *arguments], ROOT, dict(self.env, **keys))

    def ok(self, *arguments, **keys):
        result = self.cli(*arguments, **keys)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(KEY.encode(), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def entry(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('v3_embedding_entry', ENTRY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class CommandTest(CommandHelpers, unittest.TestCase):
    def test_command_matrix_and_human_output(self):
        status = self.ok('embedding', 'status')
        self.assertEqual((status['mode'], status['configured'], status['config_valid']), ('off', False, True))
        self.assertFalse((self.state / 'embedding.json').exists())
        on = self.ok('embedding', 'on', OPENROUTER_API_KEY=KEY)
        self.assertEqual((on['mode'], on['changed'], on['key_present'], on['provider']), ('on', True, True, 'openrouter'))
        self.assertEqual(on['hook_effect']['reason'], 'jev_not_configured')
        self.assertIn('jev on --enable auto_context', on['hook_effect']['fix'])
        self.assertEqual(json.loads((self.state / 'embedding.json').read_text(encoding='utf-8')),
                         dict(mode='on', provider='openrouter'))
        human = self.entry().human_result(on, 'embedding')
        self.assertTrue(human.isascii())
        self.assertIn('Hook uzerinde etkisi yok', human)
        self.assertIn('Anahtar (OPENROUTER_API_KEY): var', human)
        missing = self.ok('embedding', 'status')
        self.assertIn('OPENROUTER_API_KEY is not set', missing['warning'])
        before = (self.state / 'embedding.json').read_bytes()
        for arguments in (('embedding', 'on', '--model', 'bad model'), ('embedding', 'status', '--model', 'baai/bge-m3'),
                          ('embedding', 'on', '--provider', 'local'), ('embedding', 'on', '--base-url', 'http://127.0.0.1:1')):
            with self.subTest(arguments=arguments):
                self.assertNotEqual(self.cli(*arguments).returncode, 0)
                self.assertEqual((self.state / 'embedding.json').read_bytes(), before)
        (self.state / 'embedding.json').write_text('{"mode":"on","provider":"local"}', encoding='utf-8')
        broken = self.ok('embedding', 'status')
        self.assertEqual((broken['mode'], broken['config_valid'], broken['diagnostics']), ('off', False, ['provider_unknown']))
        self.assertIn('tanimadigi', self.entry().human_result(broken, 'embedding'))
        refused = self.cli('embedding', 'off')
        self.assertEqual(refused.returncode, 1)
        self.assertIn('provider_unknown', json.loads(refused.stderr)['message'])
        doctor = self.ok('doctor')
        self.assertEqual(doctor['embedding']['diagnostics'], ['provider_unknown'])
        self.assertIn('Embedding ayarı (embedding.json) geçersiz', self.entry().human_result(doctor, 'doctor'))

    def test_without_the_file_cli_outputs_carry_no_embedding_keys(self):
        sync = self.ok('sync')
        self.assertNotIn('embedding_index', sync)
        doctor = self.ok('doctor')
        self.assertNotIn('embedding', doctor)
        context = self.ok('context', 'revert previous commit')
        self.assertNotIn('embedding', context)
        explicit = self.ok('context', 'revert previous commit', '--embedding')
        self.assertEqual(explicit['embedding']['diagnostics'], ['embedding_not_configured'])
        self.assertEqual(explicit['records'], context['records'])
        self.assertNotEqual(self.cli('context', 'revert previous commit', '--embedding', '--jev', '--project', 'p').returncode, 0)
        self.assertFalse(any(self.state.glob('embedding*')))

    def test_sync_reports_a_failing_index_without_failing(self):
        self.ok('embedding', 'on')
        # No key: the index step is skipped and sync succeeds as before.
        sync = self.ok('sync')
        self.assertEqual(sync['embedding_index']['code'], 'credentials_missing')
        self.assertIn(sync['status'], ('ok', 'succeeded', 'synced'))
        doctor = self.ok('doctor')
        self.assertEqual(doctor['embedding']['mode'], 'on')
        self.assertIn('Embedding aday kaynağı: açık', self.entry().human_result(doctor, 'doctor'))


class MirrorTest(unittest.TestCase):
    def test_cli_mirrors_the_provider_list_without_importing_the_module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('v3_embedding_cli_under_test', CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        self.assertEqual(cli.EMBEDDING_PROVIDERS, embedding.PROVIDERS)
        self.assertEqual(index.NOTE_WEIGHT, 0.5)
        self.assertEqual(index.HOOK_ORDER, 'meaning_block')

    def test_loose_pool_orders(self):
        rec = lambda *ids: [dict(id=i) for i in ids]
        words, passage, meaning = rec('w0', 'w1', 'm1'), rec('p0', 'w0'), rec('m0', 'm1')
        ids = lambda order: [r['id'] for r in index.merge_loose(words, passage, meaning, order)]
        self.assertEqual(ids('lexical_first'), ['w0', 'p0', 'm0', 'w1', 'm1'])
        self.assertEqual(ids('meaning_first'), ['m0', 'w0', 'p0', 'm1', 'w1'])
        self.assertEqual(ids('meaning_block'), ['m0', 'm1', 'w0', 'p0', 'w1'])
        self.assertEqual(ids(None), ids('meaning_block'))


class KeyLeakTest(EngineCase):
    def test_key_never_in_outputs_logs_index_or_cache(self):
        self.jev_on()
        self.embedding_on()
        self.auto(jev=FakeJev(dict(rollback=0.9)))
        index.explicit_search(self.store, self.QUERY, transport=self.fake)
        status = embedding.status(self.state)
        self.assertNotIn(KEY, json.dumps(status))
        for path in self.state.rglob('*'):
            if path.is_file():
                self.assertNotIn(KEY.encode(), path.read_bytes(), path.name)
        # Prompts and note text never reach the call log either.
        log = (self.state / embedding.LOG_NAME).read_text(encoding='utf-8')
        for text in (self.QUERY, 'revert', 'rollback'):
            self.assertNotIn(text, log)



# ---------------------------------------------------------------------------------- review fixes

def config_file(state, **values):
    state.mkdir(parents=True, exist_ok=True)
    (state / embedding.CONFIG_NAME).write_text(json.dumps(dict(dict(mode='on', provider='openrouter'), **values)),
                                               encoding='utf-8')


def glossary(terms):
    return ''.join('## Term %d\n\nDefinition of term %d with a few words.\n\n' % (i, i) for i in range(terms))


class ProgressTest(Case):
    """Review finding 1: one oversized note never blocks the others or burns the budget."""

    def test_an_oversized_note_is_capped_and_never_blocks_the_notes_after_it(self):
        # Sorted first by id, with 1,100 blocks: before the fix every update sent 1,024 of its
        # texts, wrote nothing and left every other note pending forever.
        self.record('a-glossary', glossary(1100))
        for number in range(5):
            self.record('b%d' % number, 'note %d about pricing plan' % number)
        config_file(self.state, max_calls_per_sync=1)
        first = index.update_index(self.store, transport=self.fake)
        self.assertEqual((first['embedded'], first['pending'], first['http_requests'], first['code']),
                         (5, 1, 1, 'sync_budget_reached'))  # the small notes first, in one request
        second = index.update_index(self.store, transport=self.fake)
        self.assertEqual((second['embedded'], second['pending'], second['http_requests'], second['capped']), (1, 0, 1, 1))
        self.assertEqual(len(self.fake.calls[-1]['body']['input']), embedding.BATCH)  # 1 note + MAX_PASSAGES passages
        third = index.update_index(self.store, transport=self.fake)
        self.assertEqual((third['http_requests'], third['pending']), (0, 0))
        self.assertEqual(len(self.fake.calls), 2)
        stats = embedding.status(self.state)['index']
        self.assertEqual(stats['capped_notes'], 1)
        self.assertIn('passage_cap', stats['capped_reason'])
        last = embedding.status(self.state)['last_24h']['last_index_update']
        self.assertEqual((last['pending'], last['capped']), (0, 1))
        # The capped note still ranks by its whole-note vector and first passages.
        record = next(r for r in self.store._records() if r['id'] == 'a-glossary')
        self.assertEqual(len(index.texts_for(record)), index.MAX_PASSAGES + 1)

    def test_every_note_fits_one_request_and_batches_never_split_a_note(self):
        self.assertLessEqual(index.MAX_PASSAGES + 1, embedding.BATCH)
        for number, size in enumerate((40, 3, 1, 25, 1, 60)):
            self.record('n%d' % number, glossary(size) if size > 1 else 'short note %d' % number)
        embedding.set_mode(self.state, 'on')
        stats = index.update_index(self.store, transport=self.fake)
        self.assertEqual((stats['embedded'], stats['pending']), (6, 0))
        sizes = [len(c['body']['input']) for c in self.fake.calls]
        self.assertTrue(all(size <= embedding.BATCH for size in sizes), sizes)
        # Whole notes per request: the text count of every request is a sum of whole plans.
        plans = sorted(len(index.texts_for(r)) for r in self.store._records())
        self.assertEqual(sum(sizes), sum(plans))


class BudgetTest(Case):
    """Review finding 2: the daily cap is a counter of its own, updated atomically."""

    def query(self):
        try:
            embedding.embed(self.state, embedding.load_config(self.state), ['a prompt to embed'], purpose='query',
                            timeout=2.0, transport=self.fake, path='hook')
            return None
        except embedding.EmbeddingError as exc:
            return exc.code

    def test_the_cap_holds_while_the_call_log_rotates(self):
        config_file(self.state, max_calls_per_day=30)
        with patch.object(embedding, 'LOG_LIMIT', 1500):  # rotates every few rows
            codes = [self.query() for _ in range(45)]
        self.assertEqual(len(self.fake.calls), 30)
        self.assertEqual(codes[30:], ['daily_budget_exhausted'] * 15)
        self.assertEqual(embedding.calls_today(self.state), 30)
        self.assertTrue((self.state / (embedding.LOG_NAME + '.1')).exists())
        self.assertLessEqual((self.state / embedding.LOG_NAME).stat().st_size, 1500 + 400)
        self.assertTrue(embedding.status(self.state)['budget_today']['exhausted'])

    def test_concurrent_requests_cannot_overshoot(self):
        from concurrent.futures import ThreadPoolExecutor
        config_file(self.state, max_calls_per_day=25)
        with ThreadPoolExecutor(max_workers=8) as pool:
            codes = list(pool.map(lambda _n: self.query(), range(60)))
        self.assertEqual(len(self.fake.calls), 25)
        self.assertEqual(codes.count(None), 25)
        self.assertEqual(embedding.calls_today(self.state), 25)

    def test_failed_requests_count_and_the_day_rolls_over(self):
        config_file(self.state, max_calls_per_day=3)
        self.fake.fail = urllib.error.HTTPError('u', 500, 'x', {}, None)
        self.assertEqual([self.query() for _ in range(4)], ['http_server_error'] * 3 + ['daily_budget_exhausted'])
        self.assertEqual(len(self.fake.calls), 3)
        (self.state / embedding.BUDGET_NAME).write_text(json.dumps(dict(day='2000-01-01', calls=3)), encoding='utf-8')
        self.assertEqual(embedding.calls_today(self.state), 0)
        self.fake.fail = None
        self.assertIsNone(self.query())
        if os.name == 'posix':
            self.assertEqual((self.state / embedding.BUDGET_NAME).stat().st_mode & 0o777, 0o600)

    def test_rotation_keeps_both_files_readable(self):
        self.state.mkdir(parents=True, exist_ok=True)
        with patch.object(embedding, 'LOG_LIMIT', 600):
            for _ in range(20):
                embedding.log_call(self.state, dict(purpose='query', mode='on', texts=1, http_requests=1, latency_ms=5.0))
        self.assertEqual(embedding.recent(self.state)['query_calls'], len(self.log()) + len(
            (self.state / (embedding.LOG_NAME + '.1')).read_text(encoding='utf-8').splitlines()))


class PurgeTest(Case):
    """Review finding 6: ineligible vectors go without network, whatever the mode or key."""

    def build(self):
        self.note('a.md', 'Undo a release: revert the previous commit.')
        self.note('b.md', 'Quartz pricing plan.')
        self.note('c.md', 'Deploy steps for the site.')
        self.sync()
        embedding.set_mode(self.state, 'on')
        self.assertEqual(index.update_index(self.store, transport=self.fake)['embedded'], 3)
        return self.ids()

    def test_off_or_missing_key_still_purges_deleted_and_ineligible_notes(self):
        ids = self.build()
        calls = len(self.fake.calls)
        (self.vault / 'a.md').unlink()
        self.note('b.md', 'Quartz pricing plan.', remote_allowed=False)
        self.sync()
        embedding.set_mode(self.state, 'off')
        off = index.update_index(self.store, transport=self.fake)
        self.assertEqual((off['status'], off['purged']), ('off', 2))
        self.assertEqual(set(self.rows()), {ids['c.md']})
        embedding.set_mode(self.state, 'on')
        os.environ.pop('OPENROUTER_API_KEY')
        self.note('c.md', 'Deploy steps for the site.', sensitivity='sensitive')
        self.sync()
        nokey = index.update_index(self.store, transport=self.fake)
        self.assertEqual((nokey['code'], nokey['purged']), ('credentials_missing', 1))
        self.assertEqual(self.rows(), {})
        self.assertEqual(len(self.fake.calls), calls)
        # Kill switch and a model change while off purge too, and never rebuild.
        self.assertEqual([r['event'] for r in self.log() if r.get('event') == 'index_update'][-2:], ['index_update'] * 2)

    def test_moved_under_an_excluded_path_or_superseded_is_purged_offline(self):
        ids = self.build()
        (self.vault / 'a.md').unlink()
        self.note('sifre/a.md', 'Undo a release: revert the previous commit.')
        self.note('d.md', 'Newer pricing.', supersedes=['b.md'])
        self.sync()
        stats = index.update_index(self.store, transport=self.fake, network=False)
        self.assertEqual((stats['status'], stats['code'], stats['purged']), ('skipped', 'network_not_requested', 2))
        self.assertEqual(set(self.rows()), {ids['c.md']})

    def test_without_an_index_file_nothing_is_created(self):
        self.record('a', 'Undo a release.')
        for mode in ('off', 'on'):
            embedding.set_mode(self.state, mode)
            index.update_index(self.store, transport=self.fake, network=False)
        self.assertFalse((self.state / index.INDEX_NAME).exists())
        self.assertEqual(self.fake.calls, [])

    def test_delete_index(self):
        self.build()
        self.assertTrue(index.delete_index(self.state))
        self.assertFalse((self.state / index.INDEX_NAME).exists())
        self.assertFalse(index.delete_index(self.state))


class LookupFailureTest(EngineCase):
    """Review finding 7: an embedding failure costs only the embedding candidates."""

    def plain(self):
        self.jev_on()
        jev = FakeJev(dict(rollback=0.9))
        plain = self.auto(jev=jev)
        self.clear_jev_cache()
        return plain, jev

    def test_an_unreadable_index_leaves_jev_judging_the_lexical_pool(self):
        plain, plain_jev = self.plain()
        self.embedding_on()
        for name, failure in (('connect', sqlite3.OperationalError('unable to open database file')),
                              ('blob', ValueError('bytes length not a multiple of item size')),
                              ('bug', RuntimeError('unexpected'))):
            with self.subTest(name):
                self.clear_jev_cache()
                jev = FakeJev(dict(rollback=0.9))
                with patch.object(index, 'load', side_effect=failure):
                    result = self.auto(jev=jev)
                self.assertEqual(len(jev.calls), 1)
                self.assertEqual(jev.calls[0]['body'], plain_jev.calls[0]['body'])
                self.assertEqual(result, plain)
                row = [r for r in self.log() if r.get('event') == 'auto_context_degraded'][-1]
                self.assertEqual(row['path'], 'hook')
        failing = FakeJev(dict(rollback=0.9))
        self.clear_jev_cache()
        with patch.object(advisor, '_semantic_candidates', side_effect=KeyError('bug')):
            self.assertEqual(self.auto(jev=failing), plain)
        self.assertEqual(len(failing.calls), 1)

    def set_vector(self, ident, ordinal, data, dim=None):
        with closing(sqlite3.connect(self.state / index.INDEX_NAME)) as db, db:
            db.execute('UPDATE vectors SET data=? WHERE record_id=? AND ordinal=?', (data, ident, ordinal))
            if dim is not None:
                db.execute('UPDATE notes SET dim=? WHERE record_id=?', (dim, ident))

    def test_damaged_or_mismatched_vectors_are_skipped_then_re_embedded(self):
        text = '## Kurulum\n\n' + 'Kurulum adimlari burada. ' * 60 + '\n\n## Geri alma\n\n' + 'Undo: revert the previous commit. ' * 40
        self.record('runbook', text)
        embedding.set_mode(self.state, 'on')
        index.update_index(self.store, transport=self.fake)
        config = embedding.load_config(self.state)
        ranked = lambda: [i[0] for i in index.Lookup(self.state, config, self.QUERY, 2.0, self.fake).ranked()]
        self.assertIn('runbook', ranked())
        # A passage vector of another dimension: never a truncated dot product, the note is left out.
        self.set_vector('runbook', 1, index.pack([1.0] + [0.0] * 15))
        self.assertNotIn('runbook', ranked())
        self.assertIn('rollback', ranked())
        repaired = index.update_index(self.store, transport=self.fake)
        self.assertEqual((repaired['embedded'], repaired.get('dimension_mismatch')), (1, 1))
        self.assertIn('runbook', ranked())
        # A blob that is not float32 at all, and a whole note of another dimension.
        self.set_vector('rollback', 0, b'\x00\x01\x02')
        self.assertNotIn('rollback', ranked())
        self.set_vector('rollback', 0, index.pack([0.5] * 16), dim=16)
        self.assertNotIn('rollback', ranked())
        self.assertEqual(index.update_index(self.store, transport=self.fake)['embedded'], 1)
        self.assertIn('rollback', ranked())


class IndexBoundsTest(Case):
    """Review finding 8: wall clock, stats, lock contention, env_file, doctor and parser drift."""

    def test_an_update_never_outlives_its_deadline(self):
        for number in range(70):
            self.record('n%02d' % number, 'note %d about pricing plan' % number)
        config_file(self.state, index_timeout=20.0)
        slow = lambda endpoint, body, key, timeout: time.sleep(3.0)
        started = time.monotonic()
        stats = index.update_index(self.store, transport=slow, deadline=time.monotonic() + 1.5)
        self.assertLess(time.monotonic() - started, 2.2)
        self.assertEqual((stats['status'], stats['code'], stats['embedded']), ('degraded', 'deadline_exceeded', 0))
        # Less than a request's minimum left: no round starts at all.
        stats = index.update_index(self.store, transport=self.fake, deadline=time.monotonic() + 0.5)
        self.assertEqual((stats['code'], stats['http_requests']), ('deadline_reached', 0))
        self.assertEqual(self.fake.calls, [])

    def test_failed_and_unsent_batches_are_not_successes(self):
        for number in range(40):
            self.record('n%02d' % number, 'note %d about pricing plan' % number)
        embedding.set_mode(self.state, 'on')
        self.fake.fail = urllib.error.HTTPError('u', 500, 'x', {}, None)
        stats = index.update_index(self.store, transport=self.fake)
        self.assertEqual((stats['http_requests'], stats['failed_requests'], stats['texts'], stats['embedded']), (2, 2, 0, 0))
        os.environ.pop('OPENROUTER_API_KEY')
        with patch.object(embedding, 'key_of', side_effect=[KEY, None, None]):
            unsent = index.update_index(self.store, transport=self.fake)
        self.assertEqual((unsent['http_requests'], unsent['failed_requests'], unsent['code']), (0, 0, 'credentials_missing'))

    def test_lock_contention_reads_as_index_busy_on_every_platform(self):
        self.record('a', 'Undo a release.')
        embedding.set_mode(self.state, 'on')
        # msvcrt.locking raises a plain OSError (EACCES), not BlockingIOError.
        if os.name == 'nt':
            import msvcrt
            target = patch.object(msvcrt, 'locking', side_effect=PermissionError(13, 'Permission denied'))
        else:
            import fcntl
            target = patch.object(fcntl, 'flock', side_effect=PermissionError(13, 'Permission denied'))
        with target:
            stats = index.update_index(self.store, transport=self.fake)
        self.assertEqual((stats['status'], stats['code']), ('skipped', 'index_busy'))
        self.assertEqual(self.fake.calls, [])

    def test_env_file_is_size_capped(self):
        os.environ.pop('OPENROUTER_API_KEY')
        env_file = self.root / 'keys.env'
        env_file.write_text('OPENROUTER_API_KEY=%s\n' % KEY + '# padding\n' * 8000, encoding='utf-8')
        config = dict(embedding.DEFAULTS, env_file=str(env_file))
        self.assertGreater(env_file.stat().st_size, embedding.ENV_FILE_LIMIT)
        self.assertIsNone(embedding.key_of(config))
        env_file.write_text('OPENROUTER_API_KEY=%s\n' % KEY, encoding='utf-8')
        self.assertEqual(embedding.key_of(config), KEY)

    def test_env_file_parsing_is_the_jev_clients(self):
        env_file = self.root / 'keys.env'
        os.environ.pop('OPENROUTER_API_KEY')
        lines = ['OPENROUTER_API_KEY=%s' % KEY, 'export OPENROUTER_API_KEY="%s"' % KEY, "  OPENROUTER_API_KEY = '%s'  " % KEY,
                 'OPENROUTER_API_KEY="%s' % KEY, 'OPENROUTER_API_KEY=', '#OPENROUTER_API_KEY=%s' % KEY,
                 'export  OPENROUTER_API_KEY=%s' % KEY, 'OPENROUTER_API_KEY=a=b', 'OPENROUTER_API_KEYX=%s' % KEY,
                 'TYPESAFE_API_KEY=x\nOPENROUTER_API_KEY=first\nOPENROUTER_API_KEY=second']
        for line in lines:
            with self.subTest(line=line):
                env_file.write_text(line + '\n', encoding='utf-8')
                config = dict(env_file=str(env_file))
                self.assertEqual(embedding._environment(config).get('OPENROUTER_API_KEY'),
                                 client._environment(config).get('OPENROUTER_API_KEY'))
        os.environ['OPENROUTER_API_KEY'] = 'from-environment'
        self.assertEqual(embedding._environment(dict(env_file=str(env_file)))['OPENROUTER_API_KEY'],
                         client._environment(dict(env_file=str(env_file)))['OPENROUTER_API_KEY'])

    def test_kill_switch_values_match_jevs(self):
        embedding.set_mode(self.state, 'on')
        for value in ('1', '0', '', 'true', 'yes', 'no'):
            with self.subTest(value=value), patch.dict(os.environ, {embedding.DISABLE_ENV: value, 'BEYIN_JEV_DISABLE': value}):
                self.assertEqual(embedding.killed(self.state), client.killed(self.state))
                self.assertEqual(embedding.killed(self.state), value == '1')


class ManualGateTest(EngineCase):
    """Review finding 5: `context --jev` embeds nothing when Jev itself cannot be called."""
    PROJECT = 'quartz'

    def test_no_prompt_embedding_without_a_callable_advisor(self):
        self.embedding_on()
        query = 'eski surume nasil donerim deploy sonrasi'
        cases = [('jev key missing', lambda: client.set_mode(self.state, 'on', provider='typesafe')),
                 ('kill switch', lambda: (client.set_mode(self.state, 'on', provider='openrouter'),
                                          (self.state / 'jev.disabled').write_text('', encoding='utf-8'))),
                 ('mode off', lambda: ((self.state / 'jev.disabled').unlink(),
                                       client.set_mode(self.state, 'off', provider='openrouter'))),
                 ('context feature disabled', lambda: client.set_mode(self.state, 'on', provider='openrouter',
                                                                      disable=['context']))]
        for name, arrange in cases:
            with self.subTest(name):
                arrange()
                jev = FakeJev()
                advisor.advise_context(self.store, query, project='quartz', transport=jev, embedding_transport=self.fake)
                self.assertEqual(self.fake.calls, [])
                self.assertFalse(advisor.context_can_call(self.state))
        client.set_mode(self.state, 'on', provider='openrouter', enable=['context'])
        self.assertTrue(advisor.context_can_call(self.state))
        advisor.advise_context(self.store, query, project='quartz', transport=FakeJev(), embedding_transport=self.fake)
        self.assertEqual(len(self.fake.calls), 1)


class ExplicitCommandTest(CommandHelpers, unittest.TestCase):
    """Findings 3, 5, 6, 8 at the command line. Any request that would leave the machine goes to a
    closed local proxy port, so a regression fails fast instead of reaching OpenRouter."""

    def setUp(self):
        super().setUp()
        import socket
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        proxy = 'http://127.0.0.1:%d' % port
        self.env = dict(self.env, HTTPS_PROXY=proxy, https_proxy=proxy, OPENROUTER_API_KEY=KEY, NO_PROXY='', no_proxy='')

    def build_index(self):
        """An index made in process with the fake API, as `sync` would have made it."""
        from beyin_v3_sync import SyncEngine
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': KEY}):
            engine = SyncEngine(self.vault, self.state)
            engine.sync()
            embedding.set_mode(self.state, 'on')
            self.assertEqual(index.update_index(engine.store, transport=FakeEmbeddings())['embedded'], 1)

    def test_context_jev_without_a_jev_key_neither_indexes_nor_embeds(self):
        self.build_index()
        self.ok('jev', 'on', '--provider', 'typesafe')
        (self.vault / 'notes/new.md').write_text('# New\n\nA new note about deploy steps.\n', encoding='utf-8')
        result = self.ok('context', 'eski surume nasil donerim deploy', '--project', 'p', '--jev')
        self.assertEqual((result['embedding_index']['status'], result['embedding_index']['code']),
                         ('skipped', 'network_not_requested'))
        rows = [json.loads(l) for l in (self.state / embedding.LOG_NAME).read_text(encoding='utf-8').splitlines()]
        self.assertFalse([r for r in rows if r.get('purpose') == 'query'])
        self.assertEqual(sum(r.get('http_requests', 0) for r in rows if r.get('purpose') == 'index'), 1)  # the build

    def test_recover_views_purges_but_never_indexes(self):
        self.build_index()
        (self.vault / 'notes/rollback.md').unlink()
        result = self.ok('recover-views')
        self.assertEqual((result['embedding_index']['code'], result['embedding_index']['purged']), ('network_not_requested', 1))

    def test_off_says_whether_the_index_is_kept_and_purge_deletes_it(self):
        self.build_index()
        off = self.ok('embedding', 'off')
        self.assertEqual(off['index_file'], dict(name=index.INDEX_NAME, kept=True, deleted=False,
                                                 next='beyin.py embedding off --purge'))
        human = self.entry().human_result(off, 'embedding')
        self.assertIn('Indeks dosyasi korundu', human)
        self.assertIn('embedding off --purge', human)
        self.assertNotEqual(self.cli('embedding', 'on', '--purge').returncode, 0)
        purged = self.ok('embedding', 'off', '--purge')
        self.assertEqual((purged['index_file']['kept'], purged['index_file']['deleted']), (False, True))
        self.assertFalse((self.state / index.INDEX_NAME).exists())
        self.assertIn('Indeks dosyasi silindi', self.entry().human_result(purged, 'embedding'))

    def test_doctor_ignores_a_false_kill_switch_value(self):
        for value in ('0', '', 'false'):
            with self.subTest(value=value):
                doctor = self.ok('doctor', BEYIN_EMBEDDING_DISABLE=value)
                self.assertNotIn('embedding', doctor)
                self.assertNotIn('Embedding', self.entry().human_result(doctor, 'doctor'))
        self.assertTrue(self.ok('doctor', BEYIN_EMBEDDING_DISABLE='1')['embedding']['kill_switch'])
        self.assertFalse(any(self.state.glob('embedding*')))

    def test_human_context_output_shows_the_semantic_results(self):
        entry = self.entry()
        result = dict(records=[], embedding=dict(mode='on', gated=False, notice='Ungated semantic results ...', results=[
            dict(id='x', title='Rollback', source='notes/rollback.md', score=0.81, heading='Geri alma',
                 excerpt='Undo a release:\nrevert the previous commit.', excerpt_truncated=True)]))
        human = entry.human_result(result, 'context')
        self.assertNotIn('Eslesen kaynak bulunamadi.', human)
        for expected in ('Anlamsal sonuclar (embedding, kapisiz): 1 sonuc', '1. Rollback [notes/rollback.md] > Geri alma (puan 0.81)',
                         '   revert the previous commit.', 'Jev veya sozcuk eslesmesi bu sonuclari degerlendirmedi'):
            self.assertIn(expected, human)
        empty = entry.human_result(dict(records=[], embedding=dict(mode='off', results=[], diagnostics=['embedding_not_configured'],
                                                                   hint='beyin.py embedding on (needs OPENROUTER_API_KEY)')), 'context')
        self.assertIn('Embedding: embedding ayarli degil', empty)
        self.assertIn('Ipucu: beyin.py embedding on', empty)
        # Without --embedding the output is unchanged.
        self.assertEqual(entry.human_result(dict(records=[]), 'context'), 'Eslesen kaynak bulunamadi.')
        # End to end without a configured source: the command's own result renders its diagnostic.
        raw = self.ok('context', 'revert previous commit', '--embedding')
        rendered = entry.human_result(raw, 'context')
        self.assertIn('notes/rollback.md', rendered)
        self.assertIn('Embedding: embedding ayarli degil', rendered)

    def test_passage_cap_mirror(self):
        self.assertEqual(self.entry().EMBEDDING_PASSAGE_CAP, index.MAX_PASSAGES)


# ---------------------------------------------------------------------------------- the real hook

HOOK_WRAPPER = r"""import contextlib, importlib.util, io, json, sys, time
scripts, tests, hook, vault, state, spec_json = sys.argv[1:7]
spec = json.loads(spec_json)
sys.path.insert(0, scripts)
sys.path.insert(0, tests)
import beyin_v3_embedding as embedding, beyin_v3_jev_client as client
from v3_embedding_test import FakeEmbeddings, FakeJev
fake, jev = FakeEmbeddings(), FakeJev(spec.get('jev', {}))
def embedding_transport(endpoint, body, key, timeout):
    time.sleep(spec.get('embedding_delay', 0))
    return fake(endpoint, body, key, timeout)
def jev_transport(endpoint, body, key, timeout):
    answer = jev(endpoint, body, key, timeout)
    time.sleep(spec.get('jev_delay', 0))
    return answer
# The same seams the in-process tests use: the modules' default transports.
embedding._transport, client._transport = embedding_transport, jev_transport
module_spec = importlib.util.spec_from_file_location('hook_under_test', hook)
module = importlib.util.module_from_spec(module_spec)
sys.modules[module_spec.name] = module
module_spec.loader.exec_module(module)
sys.argv = ['hook', '--vault', vault, '--state', state, '--harness', 'claude']
payload = dict(hook_event_name='UserPromptSubmit', prompt=spec['prompt'], session_id='sentetik')
if spec.get('project'):
    payload['project'] = spec['project']
sys.stdin = io.StringIO(json.dumps(payload))
buffer = io.StringIO()
started = time.monotonic()
with contextlib.redirect_stdout(buffer):
    module.main()
elapsed = time.monotonic() - started
sys.stdout.write('REPORT:' + json.dumps(dict(
    output=buffer.getvalue(), elapsed=elapsed, budget=module.HOOK_BUDGET,
    embedding_calls=[c['body']['input'] for c in fake.calls],
    jev=[dict(titles=sorted(n['title'] for n in c['body']['state'].get('notes', {}).values()), timeout=c['timeout'],
              at=at - started, body=c['body']) for c, at in zip(jev.calls, jev.called_at)])))
"""


class HookProcessTest(unittest.TestCase):
    """The installed per-turn hook entry point (beyin_v3_hook.py main) in its own process, with
    embedding.json and jev.json present and both APIs faked at their transports."""

    QUERY = 'deploy sonrasi eski surume nasil donerim acaba'
    ROLL = 'Undo a release: revert the previous commit then redeploy MARKERROLL.'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.wrapper = self.root / 'wrapper.py'
        self.wrapper.write_text(HOOK_WRAPPER, encoding='utf-8')
        patcher = patch.dict(os.environ, {**windows_runtime_env(), 'OPENROUTER_API_KEY': KEY}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        from v3_package_helpers import inherited_env
        self.env = inherited_env(**dict(isolated_env(self.root / 'home'), OPENROUTER_API_KEY=KEY, BEYIN_V3_NO_SPAWN='1'))
        self.vault, self.state = self.make('main')

    def make(self, name):
        vault, state = self.root / name / 'vault', self.root / name / 'state'
        vault.mkdir(parents=True)
        return vault, state

    def note(self, vault, name, text, **meta):
        path = vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('---\n' + json.dumps(dict(meta, title=meta.get('title', Path(name).stem))) + '\n---\n' + text + '\n',
                        encoding='utf-8')

    def sync(self, vault, state):
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(vault, state)
        engine.sync()
        return engine.store

    def notes(self, vault, **meta):
        self.note(vault, 'deploy.md', 'Deploy steps: push to main, the site server pulls. Deploy notes sonrasi kontrol.', **meta)
        self.note(vault, 'rollback.md', self.ROLL, **meta)

    def arrange(self, vault, state, *, jev='on', embedding_mode='on'):
        store = self.sync(vault, state)
        if jev is not None:
            client.set_mode(state, jev, provider='openrouter', enable=['auto_context'])
        if embedding_mode is not None:
            embedding.set_mode(state, embedding_mode)
            self.assertEqual(index.update_index(store, transport=FakeEmbeddings())['status'], 'ok')
        return store

    def hook(self, vault=None, state=None, **spec):
        import shutil
        vault, state = vault or self.vault, state or self.state
        shutil.rmtree(state / '.cache' / 'jev', ignore_errors=True)
        spec.setdefault('prompt', self.QUERY)
        spec.setdefault('jev', dict(rollback=0.9))
        result = subprocess.run([sys.executable, str(self.wrapper), str(SCRIPTS), str(ROOT / 'tests'),
                                 str(SCRIPTS / 'beyin_v3_hook.py'), str(vault), str(state), json.dumps(spec)],
                                capture_output=True, timeout=120, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', 'replace')[-3000:])
        report = json.loads(result.stdout.decode('utf-8').split('REPORT:', 1)[1])
        self.assertNotIn(KEY, json.dumps(report))
        return report

    @staticmethod
    def context(report):
        import re
        output = report['output'].strip()
        if output in ('', '{}'):
            return ''
        text = json.loads(output)['hookSpecificOutput']['additionalContext']
        return re.sub(r'now=[^;]*;', 'now=;', text)

    def test_a_note_found_by_meaning_reaches_jev_and_is_delivered(self):
        self.notes(self.vault)
        self.arrange(self.vault, self.state)
        report = self.hook()
        self.assertEqual(report['embedding_calls'], [[self.QUERY]])
        self.assertEqual(len(report['jev']), 1)
        self.assertIn('rollback', report['jev'][0]['titles'])
        self.assertIn('MARKERROLL', self.context(report))
        self.assertLess(report['elapsed'], report['budget'])

    def test_jev_off_or_absent_is_identical_to_no_embedding_and_sends_nothing(self):
        self.notes(self.vault)
        self.arrange(self.vault, self.state, jev='off', embedding_mode=None)
        baseline = self.hook()
        embedding.set_mode(self.state, 'on')
        self.assertEqual(index.update_index(self.sync(self.vault, self.state), transport=FakeEmbeddings())['embedded'], 2)
        with_embedding = self.hook()
        self.assertEqual(with_embedding['embedding_calls'], [])
        self.assertEqual(with_embedding['jev'], [])
        self.assertEqual(self.context(with_embedding), self.context(baseline))
        (self.state / 'jev.json').unlink()
        absent = self.hook()
        self.assertEqual((absent['embedding_calls'], absent['jev']), ([], []))
        self.assertEqual(self.context(absent), self.context(baseline))

    def test_an_embedding_timeout_leaves_jev_running_on_lexical_candidates(self):
        self.notes(self.vault)
        self.arrange(self.vault, self.state, embedding_mode=None)
        lexical = self.hook()
        self.assertEqual(lexical['embedding_calls'], [])
        embedding.set_mode(self.state, 'on')
        self.assertEqual(index.update_index(self.sync(self.vault, self.state), transport=FakeEmbeddings())['embedded'], 2)
        late = self.hook(embedding_delay=5.0)
        self.assertEqual(len(late['jev']), 1)
        self.assertEqual(late['jev'][0]['body'], lexical['jev'][0]['body'])
        self.assertEqual(self.context(late), self.context(lexical))
        self.assertNotIn('MARKERROLL', self.context(late))
        self.assertLess(late['elapsed'], late['budget'])

    def test_the_hook_deadline_bounds_embedding_plus_jev(self):
        self.notes(self.vault)
        self.arrange(self.vault, self.state)
        report = self.hook(embedding_delay=10.0, jev_delay=10.0)
        budget = report['budget']
        self.assertLess(report['elapsed'], budget)
        call = report['jev'][0]
        # auto_context gets deadline = started + HOOK_BUDGET - 0.3: Jev may run only until then.
        self.assertLessEqual(call['at'] + call['timeout'], budget - 0.3 + 0.05)
        # The embedding waited min(query_timeout, room - 1.0) and Jev kept the rest (>= ~1 s).
        self.assertGreater(call['timeout'], 0.9)

    def test_a_stale_index_never_offers_a_note_that_became_ineligible(self):
        for change in ('remote_allowed_false', 'private', 'sensitive', 'superseded', 'moved_to_sifre'):
            with self.subTest(change):
                vault, state = self.make(change)
                self.notes(vault)
                self.arrange(vault, state)
                if change == 'remote_allowed_false':
                    self.note(vault, 'rollback.md', self.ROLL, remote_allowed=False)
                elif change == 'private':
                    self.note(vault, 'rollback.md', self.ROLL, visibility='private')
                elif change == 'sensitive':
                    self.note(vault, 'rollback.md', self.ROLL, sensitivity='sensitive')
                elif change == 'superseded':
                    self.note(vault, 'newer.md', 'unrelated replacement', supersedes=['rollback.md'])
                else:
                    (vault / 'rollback.md').unlink()
                    self.note(vault, 'sifre/rollback.md', self.ROLL)
                self.sync(vault, state)  # the sources change; the embedding index is NOT updated
                report = self.hook(vault, state)
                self.assertEqual(len(report['embedding_calls']), 1)  # the stale index was consulted
                self.assertNotIn('MARKERROLL', json.dumps([c['body'] for c in report['jev']]))
                self.assertNotIn('MARKERROLL', report['output'])

    def test_a_note_of_another_project_is_never_offered(self):
        self.note(self.vault, 'deploy.md', 'Deploy steps: push to main, the site server pulls. Deploy notes sonrasi kontrol.',
                  project='alpha')
        self.note(self.vault, 'rollback.md', self.ROLL, project='beta')
        self.arrange(self.vault, self.state)
        alpha = self.hook(project='alpha')
        self.assertEqual(len(alpha['embedding_calls']), 1)
        self.assertNotIn('rollback', [t for call in alpha['jev'] for t in call['titles']])
        self.assertNotIn('MARKERROLL', alpha['output'])
        beta = self.hook(project='beta')
        self.assertIn('rollback', beta['jev'][0]['titles'])


class MaintenanceWorkerTest(Case):
    """The background maintenance worker (drain_queue maintenance=True) updates and purges the index;
    the worker a prompt hook waits for (maintenance=False) never does."""

    def test_worker_index_path(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('hook_for_worker_test', SCRIPTS / 'beyin_v3_hook.py')
        hook = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook)
        vault, state = self.vault.resolve(), self.state.resolve()
        self.note('a.md', 'Undo a release: revert the previous commit.')
        self.note('b.md', 'Quartz pricing plan.')
        embedding.set_mode(state, 'on')
        with patch.object(embedding, '_transport', self.fake):
            hook.drain_queue(vault, state, maintenance=False)
            self.assertEqual(self.fake.calls, [])
            self.assertFalse((state / index.INDEX_NAME).exists())
            hook.drain_queue(vault, state, maintenance=True)
            self.assertEqual(len(self.fake.calls), 1)
            self.assertEqual(len(self.rows()), 2)
            # Embedding switched off by deleting its settings: the index is still purged offline.
            (state / embedding.CONFIG_NAME).unlink()
            self.note('b.md', 'Quartz pricing plan.', visibility='private')
            hook.drain_queue(vault, state, maintenance=True)
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual([r['reason'] if 'reason' in r else r.get('event') for r in self.log()][-1], 'index_update')


if __name__ == '__main__':
    unittest.main()
