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
        self.values, self.default, self.calls = dict(values or {}), default, []

    def __call__(self, endpoint, body, key, timeout):
        self.calls.append(dict(endpoint=endpoint, body=body, timeout=timeout))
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
        plain = self.auto(jev=plain_jev)
        self.embedding_on('shadow')
        self.clear_jev_cache()
        shadow_jev = FakeJev(dict(rollback=0.9))
        shadow = self.auto(jev=shadow_jev)
        self.assertEqual(shadow, plain)
        self.assertEqual(shadow_jev.calls[0]['body'], plain_jev.calls[0]['body'])
        self.assertEqual(len(self.fake.calls), 1)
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
        self.auto(jev=jev, deadline=time.monotonic() + 1.8)
        self.assertLessEqual(jev.calls[0]['timeout'], 1.8)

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

class CommandTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
