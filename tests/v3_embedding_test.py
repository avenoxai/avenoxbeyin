"""Optional embedding shadow (#1195): off/shadow only, manual index, two endpoints, ZDR pin, no delivery.

Offline: every embedding and Jev transport is a fake. The embedding fake answers in the shape
OpenRouter's embeddings endpoint used on 2026-12-03 (`data[].embedding`, `provider`,
`usage.cost`) with deterministic bag-of-words vectors; these tests say nothing about retrieval
quality or about the live service.
"""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing, redirect_stdout
from unittest.mock import patch

from v3_package_helpers import ROOT, inherited_env

SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as runtime
import beyin_v3_embedding as settings
import beyin_v3_embedding_index as embedding_index
import beyin_v3_jev as advisor
import beyin_v3_jev_client as client


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cli = _load('v3_embedding_cli', ROOT / 'scripts/beyin_v3.py')
entry = _load('v3_embedding_entry', ROOT / 'scripts/beyin_entry.py')

OR_KEY = 'MARKERORKEYNEVERREAL'
TS_KEY = 'MARKERTSKEYNEVERREAL'
QUERY = 'how do we deploy the quartz site'
PIN = {'zdr': True, 'only': ['parasail', 'deepinfra/fp32'], 'order': ['deepinfra/fp32', 'parasail'], 'allow_fallbacks': True}
SECRET = 'sk-' + 'a' * 40
DIM = 64


def vector(text):
    out = [0.0] * DIM
    for word in re.findall(r'[a-z]+', text.lower()):
        out[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIM] += 1.0
    out[0] += 0.01
    return out


class FakeEmbeddings:
    """Records every request; answers like OpenRouter (provider name, usage.cost)."""

    def __init__(self, provider='Parasail', delay=0.0, error=None):
        self.calls, self.provider, self.delay, self.error = [], provider, delay, error
        self.lock = threading.Lock()

    def __call__(self, url, body, key, timeout):
        with self.lock:
            self.calls.append(dict(url=url, body=json.loads(json.dumps(body)), key=key, timeout=timeout))
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        raw = dict(object='list', model=body['model'], usage=dict(prompt_tokens=7 * len(body['input']), cost=0.00001),
                   data=[dict(object='embedding', index=i, embedding=vector(text)) for i, text in enumerate(body['input'])])
        if self.provider is not None:
            raw['provider'] = self.provider
        return raw

    def texts(self):
        return [text for call in self.calls for text in call['body']['input']]


def jev_transport(scores=None, calls=None):
    def transport(url, body, key, timeout):
        if calls is not None:
            calls.append(dict(url=url, body=json.loads(json.dumps(body)), timeout=timeout))
        answers = {'topical': {'type': 'noul', 'noul': 0.9}}
        for name, note in body['state']['notes'].items():
            answers[name] = {'type': 'noul', 'noul': (scores or {}).get(note['title'], 0.9)}
        return {'answers': answers, 'usage': {'input_tokens': 100}}
    return transport


def note(vault, source, ident, text, **front):
    path = vault / source
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = ''.join(f'{k}: {json.dumps(v) if not isinstance(v, str) else v}\n' for k, v in dict(dict(id=ident, title=ident), **front).items())
    path.write_text(f'---\n{meta}---\n{text}\n', encoding='utf-8')
    return path


class Base(unittest.TestCase):
    """A synced vault with notes under notes/ (indexable) and elsewhere."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = patch.dict(os.environ, self.environment(), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        note(self.vault, 'notes/deploy.md', 'deploy', 'Quartz deploy steps: push to main, the site server pulls.')
        note(self.vault, 'notes/pricing.md', 'pricing', 'Quartz pricing: deploy the yearly plan at ninety dollars.')
        note(self.vault, 'notes/rollback.md', 'rollback', 'Undo a release: revert the previous commit, then deploy again.')
        note(self.vault, 'elsewhere/garden.md', 'garden', 'Quartz garden site notes about deploy.')
        self.sync()
        # What the hook handed to the measurement process (launch is replaced; drain() runs it).
        self.launched = []

    def environment(self, **extra):
        env = inherited_env(BEYIN_V3_NO_SPAWN='1', **extra)
        for name in ('OPENROUTER_API_KEY', 'TYPESAFE_API_KEY', 'BEYIN_EMBEDDING_DISABLE', 'BEYIN_JEV_DISABLE'):
            if name not in extra:
                env.pop(name, None)
        return env

    def sync(self):
        from beyin_v3_sync import SyncEngine
        engine = SyncEngine(self.vault, self.state)
        engine.sync()
        self.store = engine.store
        return engine

    def cli(self, *arguments, state=None):
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                return cli.main(['--vault', str(self.vault), '--state', str(state or self.state), *arguments], return_result=True)
            except SystemExit as exc:
                return None, exc.code

    def shadow(self, endpoint=None, **local):
        return settings.set_mode(self.state, 'shadow', endpoint=endpoint, **local)

    def build(self, folders=('notes',), fake=None, state=None):
        """Preview, then apply the preview's id, with a fake transport. Returns (preview, applied, fake)."""
        fake = fake or FakeEmbeddings()
        store = self.store if state is None else runtime.MemoryStore(state, self.vault)
        config = settings.load_config(store.state_dir)
        preview = embedding_index.plan(store, config, list(folders))
        preview.pop('_work')
        with patch.object(settings, '_transport', fake):
            applied = embedding_index.apply(store, config, list(folders), preview['plan_id'])
        return preview, applied, fake

    def run_hook(self, prompt, session='s', state=None):
        import beyin_v3_hook as hook
        payload = json.dumps(dict(hook_event_name='UserPromptSubmit', session_id=session, prompt=prompt))
        output = io.StringIO()
        argv = ['hook', '--vault', str(self.vault), '--state', str(state or self.state), '--harness', 'claude']
        with patch.object(sys, 'argv', argv), patch.object(sys, 'stdin', io.StringIO(payload)), redirect_stdout(output), \
                patch.object(embedding_index, 'launch', self.launched.append, create=True):
            hook.main()
        return output.getvalue()

    def drain(self, fake):
        """Run the measurement the hook handed off, as the detached process would, with `fake`."""
        rows = [embedding_index.measure_turn(payload, transport=fake) for payload in self.launched] if self.launched else []
        self.launched.clear()
        return rows

    def imported_by_hook(self):
        saved = {name: sys.modules.pop(name) for name in ('beyin_v3_embedding', 'beyin_v3_embedding_index') if name in sys.modules}
        try:
            with patch.object(client, '_transport', jev_transport()), patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY}):
                self.run_hook(QUERY, session='import-check')
            return [name for name in ('beyin_v3_embedding', 'beyin_v3_embedding_index') if name in sys.modules]
        finally:
            sys.modules.update(saved)

    def turn_payload(self, provider='typesafe', **changes):
        """A hand-off as HookShadow.payload builds it: Jev configured with `provider` and
        auto_context, the turn sent the prompt, bound to the current embedding settings."""
        client.set_mode(self.state, 'shadow', provider=provider, enable=['auto_context'])
        config = settings.load_config(self.state)
        data = dict(version=embedding_index.PAYLOAD_VERSION, vault=str(self.vault), state=str(self.state), query=QUERY,
                    project=None, pool=[], strict=[], delivered=[], jev=None,
                    advice=dict(cache_hit=False, http_requests=1, degraded=False, diagnostics=[], mode='shadow'),
                    jev_provider=provider, endpoint=config['endpoint'], model=config['model'], url=config['url'],
                    handed_at=time.time())
        data.update(changes)
        return data

    def log(self, state=None):
        path = (state or self.state) / settings.LOG_NAME
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []


# ---------------------------------------------------------------------- 1. modes

class ModesTest(Base):
    def test_only_off_and_shadow_exist(self):
        self.assertEqual(settings.MODES, ('off', 'shadow'))
        self.assertEqual(cli.EMBEDDING_ENDPOINTS, settings.ENDPOINTS)
        self.assertEqual(set(cli.EMBEDDING_ACTIONS) - {'status', 'index'}, set(settings.MODES))
        with self.assertRaises(ValueError) as caught:
            settings.set_mode(self.state, 'on')
        self.assertEqual(str(caught.exception), 'mode_unsupported')
        _result, code = self.cli('embedding', 'on')
        self.assertEqual(code, 2)
        self.assertFalse((self.state / settings.CONFIG_NAME).exists())

    def test_a_hand_written_on_is_invalid_and_sends_nothing(self):
        self.shadow()
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.build()
        path = self.state / settings.CONFIG_NAME
        data = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps(dict(data, mode='on')), encoding='utf-8')
        status = settings.status(self.state)
        self.assertEqual((status['mode'], status['config_valid'], status['diagnostics']), ('off', False, ['mode_unsupported']))
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake), patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            measured = embedding_index.context_measure(self.store, QUERY, dict(records=[]))
        self.assertEqual((fake.calls, measured['sent']), ([], False))

    def test_default_off_without_a_file_and_off_writes_nothing(self):
        status = settings.status(self.state)
        self.assertEqual((status['mode'], status['configured'], status['config_valid']), ('off', False, True))
        result, code = self.cli('embedding', 'off')
        self.assertEqual((code, result['changed']), (0, False))
        self.assertFalse((self.state / settings.CONFIG_NAME).exists())
        doctor, _code = self.cli('doctor')
        self.assertNotIn('embedding', doctor)


# ---------------------------------------------------------------------- 2. manual index

class ManualIndexTest(Base):
    def setUp(self):
        super().setUp()
        self.env_key = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        self.env_key.start()
        self.addCleanup(self.env_key.stop)
        self.shadow()

    def test_preview_sends_nothing_and_shows_counts_characters_and_where(self):
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            result, code = self.cli('embedding', 'index', '--folder', 'notes')
            dry, _ = self.cli('embedding', 'index', '--folder', 'notes', '--dry-run')
        self.assertEqual((code, fake.calls), (0, []))
        self.assertEqual(result, dry)
        self.assertFalse(embedding_index.index_path(self.state).exists())
        self.assertEqual((result['action'], result['sent'], result['eligible'], result['to_embed']), ('preview', False, 3, 3))
        records = {r['id']: r for r in self.store._records()}
        self.assertEqual(result['chars'], sum(len(embedding_index.sent_text(records[i])) for i in ('deploy', 'pricing', 'rollback')))
        self.assertEqual(result['endpoint'], dict(kind='openrouter', url=settings.OPENROUTER_URL, model='baai/bge-m3', provider_pin=PIN))
        self.assertEqual(result['next'], 'beyin.py embedding index --folder notes --apply ' + result['plan_id'])
        human = entry.human_result(result, 'embedding')
        self.assertIn('hicbir sey gonderilmedi', human)
        self.assertIn('openrouter.ai/api/v1/embeddings', human)

    def test_nothing_is_sent_without_the_index_command(self):
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            self.cli('sync')
            self.cli('context', QUERY)
            measured, _ = self.cli('context', QUERY, '--embedding')
            self.cli('doctor')
            self.cli('embedding', 'status')
        self.assertEqual(fake.calls, [])
        self.assertEqual((measured['embedding']['sent'], measured['embedding']['diagnostics']), (False, ['index_missing']))
        self.assertFalse(embedding_index.index_path(self.state).exists())

    def test_apply_needs_the_previewed_plan_id_and_sends_only_that(self):
        preview, _ = self.cli('embedding', 'index', '--folder', 'notes')
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            refused, code = self.cli('embedding', 'index', '--folder', 'notes', '--apply', '0' * 16)
            self.assertEqual((refused['message'], code, fake.calls), ('embedding_plan_changed', 1, []))
            # A note edited after the preview changes the plan: refused, nothing sent.
            note(self.vault, 'notes/deploy.md', 'deploy', 'Quartz deploy steps changed.')
            refused, code = self.cli('embedding', 'index', '--folder', 'notes', '--apply', preview['plan_id'])
            self.assertEqual((refused['message'], fake.calls), ('embedding_plan_changed', []))
            preview, _ = self.cli('embedding', 'index', '--folder', 'notes')
            applied, code = self.cli('embedding', 'index', '--folder', 'notes', '--apply', preview['plan_id'])
        self.assertEqual((code, applied['embedded'], applied['pending'], applied['http_requests']), (0, 3, 0, 1))
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]['url'], settings.OPENROUTER_URL)
        self.assertEqual(fake.calls[0]['key'], OR_KEY)
        sent = fake.texts()
        self.assertEqual(len(sent), 3)
        self.assertFalse(any('garden' in text for text in sent))  # outside the folder
        self.assertEqual(applied['chars_sent'], preview['chars'])
        self.assertNotIn(OR_KEY, json.dumps(applied))

    def test_rerun_updates_changed_notes_and_drops_gone_or_ineligible_ones(self):
        self.build()
        note(self.vault, 'notes/deploy.md', 'deploy', 'Quartz deploy steps: now with a canary.')
        (self.vault / 'notes/pricing.md').unlink()
        note(self.vault, 'notes/rollback.md', 'rollback', 'Undo a release.', visibility='private')
        note(self.vault, 'notes/new.md', 'new', 'A new quartz note about hosting.')
        self.sync()
        preview, applied, fake = self.build()
        self.assertEqual((preview['to_embed'], preview['to_drop'], preview['unchanged']), (2, 2, 0))
        self.assertEqual(sorted(t.splitlines()[0] for t in fake.texts()), ['deploy', 'new'])
        with closing(sqlite3.connect(embedding_index.index_path(self.state))) as db, db:
            self.assertEqual(sorted(r[0] for r in db.execute('SELECT record_id FROM notes')), ['deploy', 'new'])
        again, applied, fake = self.build()
        self.assertEqual((again['to_embed'], again['to_drop'], fake.calls), (0, 0, []))
        # A narrower folder choice drops what lies outside it.
        note(self.vault, 'notes/sub/inner.md', 'inner', 'Inner quartz note.')
        self.sync()
        preview, applied, fake = self.build(folders=('notes/sub',))
        self.assertEqual((preview['to_embed'], preview['to_drop']), (1, 2))

    def test_large_notes_are_cut_and_never_block_the_index(self):
        note(self.vault, 'notes/huge.md', 'huge', 'quartz ' * 20000)
        for i in range(40):
            note(self.vault, f'notes/n{i:02}.md', f'n{i:02}', f'Small quartz note number {i}.')
        self.sync()
        preview, applied, fake = self.build()
        self.assertEqual((preview['truncated_notes'], applied['embedded'], applied['pending']), (1, 44, 0))
        self.assertTrue(all(len(text) <= settings.NOTE_CHARS for text in fake.texts()))
        self.assertTrue(all(len(call['body']['input']) <= settings.BATCH for call in fake.calls))

    def test_daily_and_per_run_budgets(self):
        for i in range(40):
            note(self.vault, f'notes/n{i:02}.md', f'n{i:02}', f'Small quartz note number {i}.')
        self.sync()
        path = self.state / settings.CONFIG_NAME
        path.write_text(json.dumps(dict(json.loads(path.read_text()), max_calls_per_run=1)), encoding='utf-8')
        _preview, applied, fake = self.build()
        self.assertEqual((len(fake.calls), applied['code'], applied['embedded'], applied['pending']), (1, 'run_budget_reached', 32, 11))
        path.write_text(json.dumps(dict(json.loads(path.read_text()), max_calls_per_day=1)), encoding='utf-8')
        config = settings.load_config(self.state)
        preview = embedding_index.plan(self.store, config, ['notes'])
        self.assertEqual(preview['blocked'], ['daily_budget_exhausted'])
        with self.assertRaises(ValueError):
            embedding_index.apply(self.store, config, ['notes'], preview['plan_id'])
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['x' * 20], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, fake.calls), ('daily_budget_exhausted', []))

    def test_kill_switch_and_off_refuse_before_sending(self):
        config_path = self.state / settings.CONFIG_NAME
        for how in ('file', 'env', 'off'):
            with self.subTest(how=how):
                fake = FakeEmbeddings()
                extra = {}
                if how == 'file':
                    (self.state / settings.DISABLE_FILE).write_text('', encoding='utf-8')
                elif how == 'env':
                    extra[settings.DISABLE_ENV] = '1'
                else:
                    settings.set_mode(self.state, 'off')
                with patch.dict(os.environ, extra), patch.object(settings, '_transport', fake):
                    preview, _ = self.cli('embedding', 'index', '--folder', 'notes')
                    result, code = self.cli('embedding', 'index', '--folder', 'notes', '--apply', preview['plan_id'])
                self.assertEqual(code, 1)
                self.assertIn(result['message'], ('embedding_kill_switch', 'embedding_off'))
                self.assertEqual(fake.calls, [])
                (self.state / settings.DISABLE_FILE).unlink(missing_ok=True)
                self.shadow()
        self.assertTrue(config_path.exists())

    def test_sync_and_the_hook_worker_never_index(self):
        fake = FakeEmbeddings()
        import beyin_v3_hook as hook
        with patch.object(settings, '_transport', fake):
            self.cli('sync')
            hook.drain_queue(self.vault, self.state, maintenance=True)
        self.assertEqual(fake.calls, [])
        self.assertFalse(embedding_index.index_path(self.state).exists())
        sources = [(SCRIPTS / name).read_text(encoding='utf-8') for name in ('beyin_v3_sync.py', 'beyin_v3_hook.py')]
        self.assertFalse(any('apply(' in s and 'embedding_index' in s for s in sources))

    def test_purge_deletes_the_derived_index(self):
        self.build()
        result, code = self.cli('embedding', 'off', '--purge')
        self.assertEqual((code, result['index_file']['deleted'], result['changed']), (0, True, True))
        self.assertFalse(embedding_index.index_path(self.state).exists())


# ---------------------------------------------------------------------- 3. endpoints and explicit choice

class EndpointChoiceTest(Base):
    def test_the_default_endpoint_is_openrouter_written_explicitly(self):
        written = self.shadow()
        self.assertEqual(written, dict(version=1, mode='shadow', endpoint='openrouter'))
        if os.name != 'nt':  # Windows has no POSIX modes (as in v3_jev_client_test)
            self.assertEqual(oct((self.state / settings.CONFIG_NAME).stat().st_mode & 0o777), '0o600')

    def test_a_key_in_the_environment_alone_changes_nothing(self):
        """No embedding.json: OPENROUTER_API_KEY in the environment or an env file sends nothing and
        every output is the one without the key."""
        client.set_mode(self.state, 'on', enable=['auto_context'])
        outputs = {}
        for keys in ({}, {'OPENROUTER_API_KEY': OR_KEY}):
            with self.subTest(keys=keys):
                fake = FakeEmbeddings()
                with patch.dict(os.environ, dict(keys, TYPESAFE_API_KEY=TS_KEY)), patch.object(settings, '_transport', fake), \
                        patch.object(client, '_transport', jev_transport()), patch('beyin_v3_companion.receipt_header',
                                                                                   lambda session: 'Receipt session=S; '):
                    shutil.rmtree(self.state / '.cache', ignore_errors=True)
                    context, _ = self.cli('context', QUERY)
                    status, _ = self.cli('embedding', 'status')
                    doctor, _ = self.cli('doctor')
                    hook = self.run_hook(QUERY, session='same')
                self.assertEqual(fake.calls, [])
                outputs[bool(keys)] = (context['records'], status, 'embedding' in doctor, hook)
        self.assertEqual(outputs[True], outputs[False])
        self.assertFalse((self.state / settings.CONFIG_NAME).exists())
        self.assertNotIn('beyin_v3_embedding_index', self.imported_by_hook())

    def test_a_local_endpoint_never_reads_or_sends_the_openrouter_key(self):
        self.shadow('local', base_url='http://127.0.0.1:9/v1', model='bge-m3')
        fake = FakeEmbeddings(provider=None)
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}), patch.object(settings, '_transport', fake):
            self.build(fake=fake)
        self.assertEqual({(c['url'], c['key']) for c in fake.calls}, {('http://127.0.0.1:9/v1/embeddings', None)})
        self.assertNotIn('provider', fake.calls[0]['body'])
        self.assertEqual(settings._environment(settings.load_config(self.state)), {})

    def test_switching_endpoint_makes_the_index_stale_and_rebuilds_it(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            self.shadow('local', base_url='http://localhost:8080', model='bge-m3')
            status = settings.status(self.state)
            self.assertFalse(status['index']['matches_config'])
            measured = embedding_index.context_measure(self.store, QUERY, dict(records=[]))
            self.assertEqual(measured['diagnostics'], ['index_stale'])
            preview, applied, fake = self.build(fake=FakeEmbeddings(provider=None))
        self.assertEqual((preview['rebuild'], preview['to_embed'], applied['embedded']), (True, 3, 3))
        self.assertEqual(fake.calls[0]['url'], 'http://localhost:8080/v1/embeddings')

    def test_openrouter_without_a_key_sends_nothing(self):
        self.shadow()
        result, _ = self.cli('embedding', 'index', '--folder', 'notes')
        self.assertEqual(result['blocked'], ['credentials_missing'])
        refused, code = self.cli('embedding', 'index', '--folder', 'notes', '--apply', result['plan_id'])
        self.assertEqual((refused['message'], code), ('credentials_missing', 1))


class LoopbackTest(Base):
    def test_only_loopback_hosts_are_accepted(self):
        for base in ('http://localhost:8080/v1', 'http://127.0.0.1:11434', 'https://[::1]:8443/v1', 'http://LOCALHOST/v1/'):
            with self.subTest(base=base):
                self.assertTrue(settings.local_url(base).endswith('/v1/embeddings'))
        for base, code in (('http://10.0.0.1:8080/v1', 'local_endpoint_not_loopback'),
                           ('http://127.0.0.2:8080', 'local_endpoint_not_loopback'),
                           ('http://0.0.0.0:8080', 'local_endpoint_not_loopback'),
                           ('https://api.example.com/v1', 'local_endpoint_not_loopback'),
                           ('http://localhost.example.com/v1', 'local_endpoint_not_loopback'),
                           ('http://user:pw@127.0.0.1/v1', 'local_base_url_invalid'),
                           ('http://127.0.0.1/v1?x=1', 'local_base_url_invalid'),
                           ('ftp://127.0.0.1/v1', 'local_base_url_invalid'),
                           ('http://127.0.0.1:99999/v1', 'local_base_url_invalid')):
            with self.subTest(base=base):
                with self.assertRaises(ValueError) as caught:
                    self.shadow('local', base_url=base, model='m')
                self.assertEqual(str(caught.exception), code)
        self.assertFalse((self.state / settings.CONFIG_NAME).exists())

    def test_a_hand_written_remote_local_url_is_invalid_and_sends_nothing(self):
        self.shadow('local', base_url='http://127.0.0.1:8080/v1', model='bge-m3')
        self.build(fake=FakeEmbeddings(provider=None))
        path = self.state / settings.CONFIG_NAME
        data = json.loads(path.read_text())
        data['local']['base_url'] = 'http://192.168.1.5:8080/v1'
        path.write_text(json.dumps(data), encoding='utf-8')
        fake = FakeEmbeddings(provider=None)
        with patch.object(settings, '_transport', fake):
            measured = embedding_index.context_measure(self.store, QUERY, dict(records=[]))
        self.assertEqual((measured['diagnostics'], fake.calls), (['local_endpoint_not_loopback'], []))

    def test_localhost_that_resolves_elsewhere_is_refused_before_sending(self):
        self.shadow('local', base_url='http://localhost:8080/v1', model='bge-m3')
        config = settings.load_config(self.state)
        fake = FakeEmbeddings(provider=None)
        remote = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('203.0.113.5', 8080))]
        with patch.object(settings, '_transport', fake), patch.object(settings.socket, 'getaddrinfo', return_value=remote):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, caught.exception.sent, fake.calls), ('local_endpoint_not_loopback', False, []))

    def test_a_real_loopback_server_gets_the_texts_and_no_authorization(self):
        """The stdlib transport end to end against a server on 127.0.0.1 (no outside network)."""
        from http.server import BaseHTTPRequestHandler, HTTPServer
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append(dict(path=self.path, auth=self.headers.get('Authorization'), body=body))
                raw = json.dumps(dict(data=[dict(index=i, embedding=vector(t)) for i, t in enumerate(body['input'])],
                                      model=body['model'])).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.shadow('local', base_url=f'http://127.0.0.1:{server.server_port}/v1', model='bge-m3')
        config = settings.load_config(self.state)
        preview = embedding_index.plan(self.store, config, ['notes'])
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY, 'HTTP_PROXY': 'http://203.0.113.9:3128'}):
            applied = embedding_index.apply(self.store, config, ['notes'], preview['plan_id'])
            measured = embedding_index.context_measure(self.store, QUERY, dict(records=[]))
        self.assertEqual((applied['embedded'], measured['outcome']), (3, 'measured'))
        self.assertEqual({(r['path'], r['auth'], r['body']['model']) for r in seen}, {('/v1/embeddings', None, 'bge-m3')})
        self.assertEqual(seen[-1]['body']['input'], [QUERY])

    def serve(self, handler):
        from http.server import ThreadingHTTPServer
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_loopback_requests_ignore_proxies_and_refuse_redirects(self):
        from http.server import BaseHTTPRequestHandler

        class Redirect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(307)
                self.send_header('Location', 'http://203.0.113.7/v1/embeddings')
                self.send_header('Content-Length', '0')
                self.end_headers()

            def log_message(self, *args):
                pass
        server = self.serve(Redirect)
        connects = []
        real = socket.create_connection
        with patch.dict(os.environ, {'HTTP_PROXY': 'http://203.0.113.9:3128', 'ALL_PROXY': 'http://203.0.113.9:3128'}), \
                patch.object(socket, 'create_connection', lambda address, *a, **k: connects.append(address) or real(address, *a, **k)):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings._transport(f'http://127.0.0.1:{server.server_port}/v1/embeddings', dict(input=['x']), None, 2)
        self.assertEqual(caught.exception.code, 'redirect_rejected')
        self.assertEqual({a[0] for a in connects}, {'127.0.0.1'})
        remote = settings._opener(settings.OPENROUTER_URL).handlers
        self.assertTrue(any(isinstance(h, settings._NoRedirect) for h in remote))

    def test_the_connection_goes_to_the_address_that_was_checked(self):
        """Concern: resolve-then-connect let a resolver answer 127.0.0.1 to the check and another
        address to urllib. A request resolves the name once (round 2: it was resolved twice, the
        second answer pinned) and connects only to that checked address."""
        answers = iter(['127.0.0.1', '10.255.255.4', '10.255.255.4'])
        resolved, connects = [], []

        def resolver(host, *a, **k):
            address = next(answers)
            resolved.append(address)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, 9))]

        def connect(address, *a, **k):
            connects.append(address)
            raise ConnectionRefusedError
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url='http://localhost:9/v1', model='m')
        config = settings.load_config(self.state)
        with patch.object(socket, 'getaddrinfo', resolver), patch.object(socket, 'create_connection', connect):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, resolved, connects),
                         ('local_endpoint_unreachable', ['127.0.0.1'], [('127.0.0.1', 9)]))
        connects.clear()
        # A name that resolves elsewhere is refused before any connection.
        with patch.object(socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('10.255.255.4', 9))]), \
                patch.object(socket, 'create_connection', connect):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, connects), ('local_endpoint_not_loopback', []))
        # A stable answer: the connection is made to exactly the checked address.
        with patch.object(socket, 'getaddrinfo', lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 9))]), \
                patch.object(socket, 'create_connection', connect):
            with self.assertRaises(settings.EmbeddingError):
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual(connects, [('127.0.0.1', 9)])

    def test_an_oversized_answer_is_cut_while_reading(self):
        """Defect 1: a 15 MB answer was read and parsed whole. A prompt answer may be at most
        64 KiB + 256 KiB; the read stops there, nothing is parsed."""
        from http.server import BaseHTTPRequestHandler
        big = b'{"data": [{"index": 0, "embedding": [' + b'1,' * 7_500_000 + b'1]}]}'

        class Huge(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(200)
                self.send_header('Content-Length', str(len(big)))
                self.end_headers()
                try:
                    self.wfile.write(big)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = self.serve(Huge)
        self.assertEqual(settings.response_limit(1), 320 * 1024)
        self.assertLess(settings.response_limit(settings.BATCH), settings.RESPONSE_LIMIT)
        parsed = []
        real = json.loads
        with patch.object(settings.json, 'loads', lambda raw, *a, **k: parsed.append(len(raw)) or real(raw, *a, **k)):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings._transport(f'http://127.0.0.1:{server.server_port}/v1/embeddings', dict(input=['x']), None, 5)
        self.assertEqual((caught.exception.code, parsed), ('response_too_large', []))


# ---------------------------------------------------------------------- 4. provider pin

class ProviderPinTest(Base):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shadow()
        self.config = settings.load_config(self.state)

    def test_every_openrouter_request_carries_the_pin(self):
        _preview, _applied, fake = self.build()
        self.assertEqual(fake.calls[0]['body']['provider'], PIN)
        self.assertEqual(fake.calls[0]['body']['model'], 'baai/bge-m3')
        with patch.object(settings, '_transport', fake):
            settings.embed(self.state, self.config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual(fake.calls[-1]['body']['provider'], PIN)
        body = settings.request_body(self.config, ['x'])
        body['provider']['only'].append('other')
        self.assertEqual(settings.openrouter_routing(), PIN)  # a copy each time; not a setting
        self.assertNotIn('provider', settings.DEFAULTS)

    def test_the_reported_provider_is_checked_and_logged(self):
        for provider in ('Parasail', 'DeepInfra'):
            with patch.object(settings, '_transport', FakeEmbeddings(provider=provider)):
                _vectors, details = settings.embed(self.state, self.config, ['quartz deploy'], purpose='query', timeout=1)
            self.assertEqual(details['reported_provider'], provider)
        for provider in ('Together', None, 'parasail'):
            with self.subTest(provider=provider):
                with patch.object(settings, '_transport', FakeEmbeddings(provider=provider)):
                    with self.assertRaises(settings.EmbeddingError) as caught:
                        settings.embed(self.state, self.config, ['quartz deploy'], purpose='query', timeout=1)
                self.assertEqual((caught.exception.code, caught.exception.sent), ('provider_mismatch', True))
                row = self.log()[-1]
                self.assertEqual((row['code'], row['degraded'], row.get('reported_provider')), ('provider_mismatch', True, provider))

    def test_a_mismatched_provider_writes_no_vectors(self):
        _preview, applied, fake = self.build(fake=FakeEmbeddings(provider='Together'))
        self.assertEqual((applied['embedded'], applied['pending'], applied['code'], applied['status']), (0, 3, 'provider_mismatch', 'degraded'))
        self.assertEqual(settings.status(self.state)['index']['notes'], 0)

    def test_an_unmeetable_pin_is_one_404_and_nothing_else(self):
        error = urllib.error.HTTPError(settings.OPENROUTER_URL, 404, 'No allowed providers', {}, io.BytesIO(b'{}'))
        _preview, applied, fake = self.build(fake=FakeEmbeddings(error=error))
        self.assertEqual((len(fake.calls), applied['code'], applied['embedded']), (1, 'http_not_found', 0))

    def test_local_requests_carry_no_pin_and_need_no_provider(self):
        self.shadow('local', base_url='http://127.0.0.1:9/v1', model='bge-m3')
        _preview, applied, fake = self.build(fake=FakeEmbeddings(provider=None))
        self.assertEqual(applied['embedded'], 3)
        self.assertNotIn('provider', fake.calls[0]['body'])


# ---------------------------------------------------------------------- 6. privacy and scope

class PrivacyTest(Base):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shadow()

    def test_ineligible_notes_are_never_sent(self):
        note(self.vault, 'notes/private.md', 'private', 'Private quartz.', visibility='private')
        note(self.vault, 'notes/local.md', 'local', 'Local quartz.', remote_allowed=False)
        note(self.vault, 'notes/sensitive.md', 'sensitive', 'Sensitive quartz.', sensitivity='sensitive')
        note(self.vault, 'notes/secret.md', 'secret', 'Token quartz ' + SECRET)
        note(self.vault, 'notes/secret-title.md', 'stitle', 'Plain quartz.', title='key ' + SECRET)
        note(self.vault, 'notes/untrusted.md', 'untrusted', 'Untrusted quartz.', trust='untrusted')
        note(self.vault, 'notes/old.md', 'old', 'Old quartz plan.')
        note(self.vault, 'notes/newer.md', 'newer', 'New quartz plan.', supersedes='old')
        note(self.vault, 'notes/Gizli/hidden.md', 'hidden', 'Hidden quartz.')
        note(self.vault, 'notes/Yerel/kept.md', 'kept', 'Kept-local quartz.')
        note(self.vault, 'notes/daily/2026-01-01.md', 'nested-daily', 'Nested daily folder is a normal folder.')
        (self.vault / '.beyin-remote.json').write_text(json.dumps({'local_only_folders': ['notes/Yerel']}), encoding='utf-8')
        self.sync()
        preview, _applied, fake = self.build(folders=('notes',))
        sent = '\n'.join(fake.texts())
        for marker in ('Private', 'Local quartz', 'Sensitive', SECRET, 'Untrusted', 'Old quartz', 'Hidden', 'Kept-local'):
            self.assertNotIn(marker, sent)
        self.assertIn('New quartz plan', sent)
        for reason in ('private', 'local_only', 'secret', 'remote_policy', 'superseded', 'not_eligible'):
            self.assertIn(reason, preview['excluded'])

    def test_daily_and_receipts_are_never_sent_even_when_chosen(self):
        note(self.vault, 'daily/2026-01-01.md', 'day', 'Daily quartz log.')
        note(self.vault, 'receipts/r.md', 'receipt', 'Receipt quartz.')
        self.sync()
        preview, _applied, fake = self.build(folders=('daily', 'receipts'))
        self.assertEqual(fake.calls, [])
        self.assertEqual(preview['eligible'], 0)

    def test_an_invalid_remote_policy_sends_nothing(self):
        (self.vault / '.beyin-remote.json').write_text('{"local_only_folders": "notes"}', encoding='utf-8')
        config = settings.load_config(self.state)
        with self.assertRaises(ValueError):
            embedding_index.plan(self.store, config, ['notes'])
        (self.vault / '.beyin-remote.json').unlink()
        self.build()
        (self.vault / '.beyin-remote.json').write_text('[', encoding='utf-8')
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            measured = embedding_index.context_measure(self.store, QUERY, dict(records=[]))
        self.assertEqual((measured['diagnostics'], fake.calls), (['remote_policy_invalid'], []))

    def test_queries_are_gated_and_cut(self):
        self.build()
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            for query, code in (('short', 'query_too_short'), ('deploy with ' + SECRET, 'query_sensitive'),
                                ('evet tamam devam', 'query_acknowledgement')):
                measured = embedding_index.context_measure(self.store, query, dict(records=[]))
                self.assertEqual((measured['diagnostics'], measured['sent']), ([code], False))
            self.assertEqual(fake.calls, [])
            embedding_index.context_measure(self.store, 'quartz deploy ' * 400, dict(records=[]))
        self.assertEqual(len(fake.calls[0]['body']['input'][0]), settings.QUERY_CHARS)

    def test_a_local_endpoint_applies_the_same_rules(self):
        self.shadow('local', base_url='http://127.0.0.1:9/v1', model='bge-m3')
        note(self.vault, 'notes/local.md', 'local', 'Local quartz.', remote_allowed=False)
        note(self.vault, 'notes/private.md', 'private', 'Private quartz.', visibility='private')
        self.sync()
        _preview, _applied, fake = self.build(fake=FakeEmbeddings(provider=None))
        self.assertFalse(any('Local quartz' in t or 'Private' in t for t in fake.texts()))

    def test_candidates_pass_the_scope_filter(self):
        """Two projects under one indexed folder: a hook turn for alpha never counts beta's notes."""
        note(self.vault, 'notes/a1.md', 'a1', 'Quartz deploy for alpha project.', project='alpha')
        note(self.vault, 'notes/b1.md', 'b1', 'Quartz deploy for beta project.', project='beta')
        note(self.vault, 'notes/b2.md', 'b2', 'Quartz site deploy beta steps.', project='beta')
        self.sync()
        self.build()
        config = settings.load_config(self.state)
        query = settings._vectors({'data': [{'index': 0, 'embedding': vector(QUERY)}]}, 1)[0]
        found, compared = embedding_index.turn_candidates(self.store, config, query, 'alpha', time.monotonic() + 5)
        self.assertGreaterEqual(compared, 6)
        self.assertIn('a1', found)
        self.assertFalse({'b1', 'b2'} & set(found))
        unscoped = embedding_index.turn_candidates(self.store, config, query, None, time.monotonic() + 5)[0]
        self.assertTrue({'b1', 'b2'} & set(unscoped))
        # context --embedding with --project counts only in-scope candidates.
        with patch.object(settings, '_transport', FakeEmbeddings()):
            result, _ = self.cli('context', QUERY, '--project', 'alpha', '--embedding')
        self.assertLessEqual(result['embedding']['candidates'], 1)

    def test_a_note_made_private_after_indexing_is_not_a_candidate(self):
        self.build()
        note(self.vault, 'notes/deploy.md', 'deploy', 'Quartz deploy steps: push to main, the site server pulls.',
             visibility='private')
        self.sync()
        query = settings._vectors({'data': [{'index': 0, 'embedding': vector(QUERY)}]}, 1)[0]
        found = embedding_index.turn_candidates(self.store, settings.load_config(self.state), query, None, time.monotonic() + 5)[0]
        self.assertNotIn('deploy', found)


# ---------------------------------------------------------------------- 1, 5, 7. hook shadow

class HookTest(Base):
    def setUp(self):
        super().setUp()
        client.set_mode(self.state, 'on', enable=['auto_context'])

    def pair(self, prompt=QUERY, jev_mode='on', fake=None, prepare=None, keys=True, jev=None):
        """Run the same turn on two copies of the state: without embedding, and with a built
        shadow index; then run the handed-off measurement with `fake`.
        Returns (off output, shadow output, off Jev requests, shadow Jev requests, fake, off, on)."""
        client.set_mode(self.state, jev_mode, enable=['auto_context'])
        pair = Path(tempfile.mkdtemp(dir=self.root))
        off, on = pair / 'state-off', pair / 'state-on'
        shutil.copytree(self.state, off)
        shutil.copytree(self.state, on)
        env = {'TYPESAFE_API_KEY': TS_KEY}
        if keys:
            env['OPENROUTER_API_KEY'] = OR_KEY
        with patch.dict(os.environ, env):
            settings.set_mode(on, 'shadow')
            self.build(state=on)
            if prepare:
                prepare(on)
            fake = fake or FakeEmbeddings()
            outputs, requests = [], []
            for state in (off, on):
                calls = []
                with patch.object(client, '_transport', jev or jev_transport(dict(rollback=0.9, pricing=0.1), calls)), \
                        patch.object(settings, '_transport', fake), \
                        patch('beyin_v3_companion.receipt_header', lambda session: 'Receipt session=S; now=FIXED; '):
                    outputs.append(self.run_hook(prompt, state=state))
                    # Nothing of the embedding was sent while the hook ran.
                    self.assertEqual([c for c in fake.calls if c['body']['input'] == [prompt]], [])
                requests.append(calls)
            self.drain(fake)
        return outputs[0], outputs[1], requests[0], requests[1], fake, off, on

    def test_shadow_leaves_the_delivered_context_and_the_jev_request_identical(self):
        for jev_mode in ('on', 'shadow'):
            with self.subTest(jev_mode=jev_mode):
                off_out, on_out, off_jev, on_jev, fake, off, on = self.pair(jev_mode=jev_mode)
                self.assertEqual(on_out, off_out)
                self.assertTrue(off_jev)
                self.assertEqual([c['body'] for c in on_jev], [c['body'] for c in off_jev])
                self.assertEqual([c['url'] for c in on_jev], [c['url'] for c in off_jev])
                self.assertAlmostEqual(on_jev[0]['timeout'], off_jev[0]['timeout'], delta=0.1)
                # Jev's cache key holds jev.json's inode, so copies differ by name; the cached
                # answers and the call log rows must not.
                cached = lambda state: sorted(json.dumps({k: v for k, v in json.loads(p.read_text()).items()
                                                          if k not in ('request_hash', 'created_at', 'at')}, sort_keys=True)
                                              for p in (state / '.cache').rglob('*.json'))
                self.assertEqual(cached(on), cached(off))
                strip = lambda rows: [{k: v for k, v in r.items() if k not in ('at', 'latency_ms', 'request_hash')} for r in rows]
                jev_log = lambda state: [json.loads(line) for line in (state / 'jev-calls.jsonl').read_text().splitlines()]
                self.assertEqual(strip(jev_log(on)), strip(jev_log(off)))
                queries = [c for c in fake.calls if len(c['body']['input']) == 1 and c['body']['input'][0] == QUERY]
                self.assertEqual(len(queries), 1)
                self.assertEqual(queries[0]['body']['provider'], PIN)
                row = [r for r in self.log(on) if r.get('event') == 'hook_shadow'][-1]
                self.assertEqual(row['outcome'], 'measured')
                self.assertEqual(row['reported_provider'], 'Parasail')
                for name in ('candidates', 'in_strict', 'in_jev_pool', 'in_delivered', 'new', 'jev_judged', 'jev_accepted'):
                    self.assertIn(name, row)
                self.assertGreater(row['candidates'], 0)
                self.assertFalse((off / settings.LOG_NAME).exists())
                shutil.rmtree(off)
                shutil.rmtree(on)

    def test_failures_and_slow_answers_leave_the_output_identical(self):
        for name, fake in (('error', FakeEmbeddings(error=urllib.error.HTTPError('u', 500, 'x', {}, io.BytesIO()))),
                           ('mismatch', FakeEmbeddings(provider='Together')),
                           ('slow', FakeEmbeddings(delay=settings.DEFAULTS['query_timeout'] + 0.5))):
            with self.subTest(name=name):
                # The index is built with a well-behaved fake; the measurement then meets this one.
                off_out, on_out, off_jev, on_jev, _fake, off, on = self.pair(fake=fake)
                self.assertEqual(on_out, off_out)
                self.assertEqual([c['body'] for c in on_jev], [c['body'] for c in off_jev])
                row = [r for r in self.log(on) if r.get('event') == 'hook_shadow'][-1]
                self.assertIn(row['outcome'], ('degraded', 'late') if name != 'slow' else ('degraded',))
                shutil.rmtree(off)
                shutil.rmtree(on)

    def test_no_embedding_work_runs_while_jevs_request_is_in_flight(self):
        """Defect 1 (#1195 review): a huge embedding answer parsed in a thread starved Jev's
        request. Now nothing of the embedding starts before Jev's call has returned."""
        seen = []
        fake = FakeEmbeddings()

        def jev(url, body, key, timeout):
            seen.append(dict(embedding_calls=len(fake.calls), launched=len(self.launched),
                             threads=sorted(t.name for t in threading.enumerate())))
            return jev_transport()(url, body, key, timeout)
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}):
            settings.set_mode(self.state, 'shadow')
            self.build()
            fake.calls.clear()
            before = {t.name for t in threading.enumerate()}
            with patch.object(client, '_transport', jev), patch.object(settings, '_transport', fake):
                self.run_hook(QUERY)
        self.assertEqual(len(seen), 1)
        self.assertEqual((seen[0]['embedding_calls'], seen[0]['launched']), (0, 0))
        self.assertEqual(fake.calls, [])  # the hook process itself sends nothing
        self.assertEqual(len(self.launched), 1)  # handed off after Jev returned
        self.assertEqual(self.launched[0]['query'], QUERY)

    def test_the_hook_does_not_wait_for_the_embedding_endpoint(self):
        """Concern: a hanging endpoint added ~1.5 s to every turn. The hook now returns without
        any embedding request; the measurement process alone waits."""
        times = {}
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}):
            settings.set_mode(self.state, 'shadow')
            self.build()
            hang = FakeEmbeddings(delay=30.0)
            for label in ('shadow', 'off'):
                if label == 'off':
                    settings.set_mode(self.state, 'off')
                shutil.rmtree(self.state / '.cache', ignore_errors=True)
                with patch.object(client, '_transport', jev_transport()), patch.object(settings, '_transport', hang):
                    started = time.monotonic()
                    self.run_hook(QUERY, session=label)
                    times[label] = time.monotonic() - started
        self.assertEqual(hang.calls[1:], [])
        self.assertLess(times['shadow'], times['off'] + 0.3)

    def test_turns_on_which_jev_sent_nothing_embed_nothing(self):
        """Defect 4: budget refusals, cache hits and degraded-before-send turns hand nothing off."""
        embedded = FakeEmbeddings()
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}), \
                patch.object(settings, '_transport', embedded):
            settings.set_mode(self.state, 'shadow')
            self.build(fake=embedded)
            embedded.calls.clear()
            path = self.state / 'jev.json'
            saved = path.read_text()
            for label, change in (('max_input_chars', {'max_input_chars': 500}), ('max_candidates', {'max_candidates': 1})):
                with self.subTest(label=label):
                    path.write_text(json.dumps(dict(json.loads(saved), **change)))
                    shutil.rmtree(self.state / '.cache', ignore_errors=True)
                    calls = []
                    with patch.object(client, '_transport', jev_transport(calls=calls)):
                        self.run_hook(QUERY, session=label)
                    row = json.loads((self.state / 'jev-calls.jsonl').read_text().splitlines()[-1])
                    self.drain(embedded)
                    self.assertEqual((calls, row.get('http_requests'), embedded.calls), ([], 0, []), row)
            path.write_text(saved)
            shutil.rmtree(self.state / '.cache', ignore_errors=True)
            calls = []
            with patch.object(client, '_transport', jev_transport(calls=calls)):
                self.run_hook(QUERY, session='first')
                self.drain(embedded)
                self.assertEqual((len(calls), len(embedded.calls)), (1, 1))
                embedded.calls.clear()
                self.run_hook(QUERY, session='cached')  # Jev answers from its cache: nothing sent
                self.drain(embedded)
            self.assertEqual((len(calls), embedded.calls), (1, []))
            # Refused before sending (no connection): nothing went out, nothing is embedded.
            shutil.rmtree(self.state / '.cache', ignore_errors=True)

            def refused(url, body, key, timeout):
                raise ConnectionRefusedError
            with patch.object(client, '_transport', refused):
                self.run_hook(QUERY, session='refused')
            self.drain(embedded)
            self.assertEqual(embedded.calls, [])

    def test_the_dispatch_rule(self):
        left = settings.prompt_left_with_jev
        sent = dict(cache_hit=False, http_requests=1, degraded=False, diagnostics=[])
        self.assertTrue(left(sent, 'typesafe', 'openrouter'))
        self.assertTrue(left(sent, 'openrouter', 'openrouter'))
        self.assertFalse(left(sent, 'laya', 'openrouter'))  # Jev kept the prompt on this machine
        self.assertTrue(left(sent, 'laya', 'local'))
        self.assertFalse(left(dict(sent, cache_hit=True), 'typesafe', 'openrouter'))
        self.assertFalse(left(dict(sent, http_requests=0), 'typesafe', 'openrouter'))
        self.assertFalse(left(None, 'typesafe', 'openrouter'))
        for code, expected in (('http_server_error', True), ('answers_invalid', True), ('provider_unreachable', False),
                               ('source_or_dependency_changed', False), ('deadline_exceeded', False),
                               ('budget_exceeded', False), ('request_failed', False)):
            self.assertEqual(left(dict(sent, degraded=True, diagnostics=[code]), 'typesafe', 'openrouter'), expected, code)
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            settings.set_mode(self.state, 'shadow')
            client.set_mode(self.state, 'shadow', provider='laya', enable=['auto_context'])
            self.assertEqual(settings.jev_sends(self.state, 'openrouter'), (False, 'jev_provider_local'))
            self.assertEqual(settings.jev_sends(self.state, 'local'), (True, None))

    def test_never_runs_when_jev_is_off_or_cannot_call(self):
        cases = (('no_jev', lambda: (self.state / 'jev.json').unlink()),
                 ('jev_off', lambda: client.set_mode(self.state, 'off')),
                 ('no_auto_context', lambda: client.set_mode(self.state, 'on', disable=['auto_context'])),
                 ('jev_killed', lambda: (self.state / 'jev.disabled').write_text('')),
                 ('no_jev_key', None))
        for name, change in cases:
            with self.subTest(name=name):
                client.set_mode(self.state, 'on', enable=['auto_context'])
                (self.state / 'jev.disabled').unlink(missing_ok=True)
                env = {'OPENROUTER_API_KEY': OR_KEY}
                if name != 'no_jev_key':
                    env['TYPESAFE_API_KEY'] = TS_KEY
                with patch.dict(os.environ, env):
                    if not (self.state / settings.CONFIG_NAME).exists():
                        settings.set_mode(self.state, 'shadow')
                        self.build()
                    if change:
                        change()
                    fake = FakeEmbeddings()
                    shutil.rmtree(self.state / '.cache', ignore_errors=True)
                    with patch.object(client, '_transport', jev_transport()), patch.object(settings, '_transport', fake):
                        self.run_hook(QUERY, session=name)
                    self.assertEqual(self.launched, [], name)
                    self.drain(fake)
                self.assertEqual(fake.calls, [], name)
        (self.state / 'jev.disabled').unlink(missing_ok=True)

    def test_kill_switch_stops_the_measurement(self):
        for how in ('file', 'env'):
            with self.subTest(how=how):
                env = {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}
                with patch.dict(os.environ, env):
                    if not (self.state / settings.CONFIG_NAME).exists():
                        settings.set_mode(self.state, 'shadow')
                        self.build()
                    if how == 'file':
                        (self.state / settings.DISABLE_FILE).write_text('')
                    fake = FakeEmbeddings()
                    shutil.rmtree(self.state / '.cache', ignore_errors=True)
                    with patch.dict(os.environ, {settings.DISABLE_ENV: '1'} if how == 'env' else {}), \
                            patch.object(client, '_transport', jev_transport()), patch.object(settings, '_transport', fake):
                        self.run_hook(QUERY, session=how)
                        self.drain(fake)
                self.assertEqual(fake.calls, [])
                (self.state / settings.DISABLE_FILE).unlink(missing_ok=True)
        # A kill switch set after the hand-off, before the process sends: still nothing.
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}):
            shutil.rmtree(self.state / '.cache', ignore_errors=True)
            with patch.object(client, '_transport', jev_transport()):
                self.run_hook(QUERY, session='late-kill')
            self.assertEqual(len(self.launched), 1)
            (self.state / settings.DISABLE_FILE).write_text('')
            fake = FakeEmbeddings()
            self.drain(fake)
        self.assertEqual(fake.calls, [])

    def test_ranking_after_the_deadline_is_abandoned(self):
        """Concern: pick() ran without a deadline. Past it, the measurement stops and logs `late`."""
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            settings.set_mode(self.state, 'shadow')
            self.build()
            config = settings.load_config(self.state)
            query = settings._vectors({'data': [{'index': 0, 'embedding': vector(QUERY)}]}, 1)[0]
            with self.assertRaises(TimeoutError):
                embedding_index.turn_candidates(self.store, config, query, None, time.monotonic() - 1)
            slow = lambda *a, **k: time.sleep(0.3) or {}
            payload = self.turn_payload()
            with patch.object(self.store.__class__, '_records', lambda store: time.sleep(0.4) or []):
                row = embedding_index.measure_turn(payload, transport=FakeEmbeddings(), deadline=0.3)
        self.assertEqual((row['outcome'], row['code']), ('late', 'rank_deadline_exceeded'))

    def test_the_detached_process_measures_against_a_loopback_server(self):
        """The real hand-off: launch() starts beyin_v3_embedding_index.py --measure-turn, returns at
        once although the server answers slowly, and the process logs the measured row."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Slow(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                time.sleep(1.0)
                raw = json.dumps(dict(data=[dict(index=i, embedding=vector(t)) for i, t in enumerate(body['input'])])).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Slow)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url=f'http://127.0.0.1:{server.server_port}/v1',
                          model='bge-m3')
        self.build(fake=FakeEmbeddings(provider=None))
        payload = self.turn_payload(pool=['deploy'], delivered=['deploy'])
        env = {k: v for k, v in os.environ.items() if k != 'BEYIN_V3_NO_SPAWN'}
        env['PYTHONPATH'] = str(SCRIPTS)
        with patch.dict(os.environ, env, clear=True):
            started = time.monotonic()
            process = embedding_index.launch(payload)
            handed = time.monotonic() - started
        self.assertIsNotNone(process)
        self.assertLess(handed, 0.5)
        process.wait(timeout=30)
        rows = [r for r in self.log() if r.get('event') == 'hook_shadow']
        self.assertEqual(rows[-1]['outcome'], 'measured', rows)
        self.assertEqual(rows[-1]['in_delivered'], 1)
        with patch.dict(os.environ, {'BEYIN_V3_NO_SPAWN': '1'}):
            self.assertIsNone(embedding_index.launch(payload))

    def test_without_embedding_json_the_module_is_never_imported(self):
        self.assertEqual(self.imported_by_hook(), [])

    def test_the_log_holds_counters_only(self):
        _off_out, _on_out, _a, _b, _fake, _off, on = self.pair()
        text = (on / settings.LOG_NAME).read_text(encoding='utf-8')
        for marker in ('quartz', 'deploy', 'pricing', 'rollback', OR_KEY, 'notes/'):
            self.assertNotIn(marker, text.lower() if marker.islower() else text)


# ---------------------------------------------------------------------- 1, 5. context commands

class ContextTest(Base):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_context_output_is_identical_with_shadow_configured(self):
        before, _ = self.cli('context', QUERY)
        flagged_off, _ = self.cli('context', QUERY, '--embedding')
        self.shadow()
        self.build()
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            after, _ = self.cli('context', QUERY)
            flagged, _ = self.cli('context', QUERY, '--embedding')
        self.assertEqual(json.dumps(after, sort_keys=True), json.dumps(before, sort_keys=True))
        self.assertEqual(len(fake.calls), 1)  # only the explicit --embedding call
        block = flagged.pop('embedding')
        flagged_off.pop('embedding')
        self.assertEqual(json.dumps(flagged, sort_keys=True), json.dumps(before, sort_keys=True))
        self.assertEqual(flagged_off, flagged)
        self.assertEqual((block['outcome'], block['delivers'], block['sent']), ('measured', False, True))
        text = json.dumps(block)
        for ident in ('deploy', 'pricing', 'rollback', 'garden', 'notes/'):
            self.assertNotIn(ident, text)
        human = entry.human_result(dict(flagged, embedding=block), 'context')
        self.assertIn('Embedding golge olcumu', human)

    def test_context_jev_is_identical_with_shadow_configured(self):
        client.set_mode(self.state, 'on')
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY}), patch.object(client, '_transport', jev_transport()):
            before, _ = self.cli('context', QUERY, '--project', 'x', '--jev')
            self.shadow()
            self.build()
            shutil.rmtree(self.state / '.cache', ignore_errors=True)
            fake = FakeEmbeddings()
            with patch.object(settings, '_transport', fake):
                after, _ = self.cli('context', QUERY, '--project', 'x', '--jev')
        strip = lambda r: json.dumps({k: v for k, v in r.items() if k != 'jev'}, sort_keys=True)
        self.assertEqual(strip(after), strip(before))
        self.assertEqual(fake.calls, [])

    def test_embedding_flag_works_without_jev(self):
        self.assertFalse((self.state / 'jev.json').exists())
        self.shadow()
        self.build()
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            result, _ = self.cli('context', QUERY, '--embedding')
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(result['embedding']['outcome'], 'measured')
        for flags in (('--jev', '--project', 'x'), ('--list',), ('--no-sync',)):
            refused, code = self.cli('context', QUERY, '--embedding', *flags)
            self.assertEqual(code, 1, flags)


# ---------------------------------------------------------------------- 2. rollback and versions

class RollbackTest(Base):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY, 'TYPESAFE_API_KEY': TS_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        client.set_mode(self.state, 'on', enable=['auto_context'])

    def test_a_release_without_the_embedding_modules_sends_nothing(self):
        """What an older release sees: embedding.json and the index exist, a key is set, but the
        modules are absent. The hook and the commands run as without embedding; no request."""
        baseline = self.root / 'baseline'
        shutil.copytree(self.state, baseline)
        self.shadow()
        self.build()
        fake = FakeEmbeddings()
        outputs = []
        for state in (baseline, self.state):
            with patch.dict(sys.modules, {'beyin_v3_embedding': None, 'beyin_v3_embedding_index': None}), \
                    patch.object(settings, '_transport', fake), patch.object(client, '_transport', jev_transport()), \
                    patch('beyin_v3_companion.receipt_header', lambda session: 'Receipt session=S; '):
                outputs.append(self.run_hook(QUERY, state=state))
                context, _ = self.cli('context', QUERY, state=state)
                outputs.append(json.dumps(context, sort_keys=True))
        self.assertEqual(outputs[:2], outputs[2:])
        self.assertEqual(fake.calls, [])

    def test_files_of_another_version_send_nothing(self):
        self.shadow()
        self.build()
        path = self.state / settings.CONFIG_NAME
        good = path.read_text()
        for data, code in ((dict(json.loads(good), version=2), 'config_version_unsupported'),
                           ({'mode': 'on', 'provider': 'openrouter', 'model': 'baai/bge-m3'}, 'config_invalid'),
                           (dict(json.loads(good), endpoint='vertex'), 'endpoint_unknown'),
                           (dict(json.loads(good), extra=True), 'config_invalid')):
            with self.subTest(data=data):
                path.write_text(json.dumps(data), encoding='utf-8')
                fake = FakeEmbeddings()
                with patch.object(settings, '_transport', fake), patch.object(client, '_transport', jev_transport()):
                    self.run_hook(QUERY, session=code)
                    measured, _ = self.cli('context', QUERY, '--embedding')
                    status, _ = self.cli('embedding', 'status')
                    refused, exit_code = self.cli('embedding', 'index', '--folder', 'notes')
                self.assertEqual(fake.calls, [])
                self.assertEqual(measured['embedding']['diagnostics'], [code])
                self.assertEqual((status['mode'], status['config_valid']), ('off', False))
                self.assertEqual((refused['message'], exit_code), (code, 1))
                with self.assertRaises(ValueError):
                    settings.set_mode(self.state, 'shadow')  # never rewrites a file it does not understand
                self.assertEqual(path.read_text(), json.dumps(data))
        path.write_text(good, encoding='utf-8')

    def test_an_index_of_another_schema_is_never_used(self):
        self.shadow()
        self.build()
        with closing(sqlite3.connect(embedding_index.index_path(self.state))) as db, db:
            db.execute("UPDATE meta SET value='99' WHERE key='schema'")
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake), patch.object(client, '_transport', jev_transport()):
            self.run_hook(QUERY)
            measured, _ = self.cli('context', QUERY, '--embedding')
        self.assertEqual((fake.calls, measured['embedding']['diagnostics']), ([], ['index_missing']))
        self.assertFalse(settings.status(self.state)['index']['schema_supported'])

    def test_the_draft_index_layout_is_ignored(self):
        self.shadow()
        with closing(sqlite3.connect(embedding_index.index_path(self.state))) as db, db:
            db.executescript("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT); INSERT INTO meta VALUES ('schema', '2');"
                             "CREATE TABLE vectors(record_id TEXT, ordinal INTEGER, start INTEGER, end INTEGER, data BLOB);")
        self.assertEqual(embedding_index.read_meta(self.state), {})
        _preview, applied, _fake = self.build()
        self.assertEqual(applied['embedded'], 3)


# ---------------------------------------------------------------------- review fixes (#1195 second round)

class KillMidRunTest(Base):
    """Defect 2: a kill switch or `embedding off` during `--apply` stops the next request."""

    def setUp(self):
        super().setUp()
        for i in range(32 * 8):
            note(self.vault, f'notes/bulk/n{i:03}.md', f'n{i:03}', f'quartz note {i}')
        self.sync()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shadow()

    def run_with(self, action):
        config = settings.load_config(self.state)
        preview = embedding_index.plan(self.store, config, ['notes'])
        preview.pop('_work')
        fake = FakeEmbeddings(delay=0.6)
        arrived, lock = [], threading.Lock()

        def transport(url, body, key, timeout):
            # The stop comes when the whole first round is in the transport, i.e. past its last
            # check (Windows CI: a stop 0.2 s after the start came before the first request).
            with lock:
                arrived.append(1)
                if len(arrived) == embedding_index.INDEX_CONCURRENCY:
                    action()
            return fake(url, body, key, timeout)
        with patch.object(settings, '_transport', transport):
            result = embedding_index.apply(self.store, config, ['notes'], preview['plan_id'])
        return preview, result, fake

    def test_the_kill_file_stops_the_run(self):
        preview, result, fake = self.run_with(lambda: (self.state / settings.DISABLE_FILE).write_text(''))
        self.assertEqual(preview['requests'], 9)
        self.assertEqual(len(fake.calls), embedding_index.INDEX_CONCURRENCY)  # only those already in flight
        self.assertEqual((result['status'], result['code']), ('stopped', 'embedding_kill_switch'))
        self.assertEqual(result['http_requests'], 4)
        self.assertEqual(result['requests_not_sent'], 5)
        self.assertEqual(result['embedded'], 4 * settings.BATCH)  # what was sent is kept, consistently
        self.assertEqual(result['pending'], preview['to_embed'] - 4 * settings.BATCH)
        with sqlite3.connect(embedding_index.index_path(self.state)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM notes').fetchone()[0], 4 * settings.BATCH)
        db.close()
        human = entry.human_result(result, 'embedding')
        self.assertIn('Durduruldu', human)

    def test_embedding_off_and_a_changed_endpoint_stop_the_run(self):
        for label, action, code in (('off', lambda: settings.set_mode(self.state, 'off'), 'embedding_off'),
                                    ('endpoint', lambda: settings.set_mode(self.state, 'shadow', endpoint='local',
                                                                           base_url='http://127.0.0.1:9/v1', model='m'),
                                     'configuration_changed')):
            with self.subTest(label=label):
                self.shadow('openrouter')
                embedding_index.delete_index(self.state)
                _preview, result, fake = self.run_with(action)
                self.assertEqual((len(fake.calls), result['code'], result['status']), (4, code, 'stopped'))

    def test_the_environment_kill_switch_is_read_before_every_request(self):
        config = settings.load_config(self.state)
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake), patch.dict(os.environ, {settings.DISABLE_ENV: '1'}):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz'], purpose='index', timeout=1)
        self.assertEqual((caught.exception.code, caught.exception.sent, fake.calls), ('embedding_kill_switch', False, []))


class ExactFoldersTest(Base):
    """Defect 3: folder matching for what is sent is exact on path components."""

    def setUp(self):
        super().setUp()
        patcher = patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shadow()

    def test_dotless_i_and_case_are_different_folders(self):
        note(self.vault, 'kitap/a.md', 'dotted', 'KITAPMARK quartz book.')
        note(self.vault, 'kıtap/b.md', 'dotless', 'DOTLESSMARK quartz book.')
        note(self.vault, 'Notes2/c.md', 'upper', 'UPPERMARK quartz.')
        self.sync()
        preview, _applied, fake = self.build(folders=('kitap',))
        sent = '\n'.join(fake.texts())
        self.assertIn('KITAPMARK', sent)
        self.assertNotIn('DOTLESSMARK', sent)
        self.assertEqual(preview['send'], ['kitap/a.md'])
        preview, _applied, fake = self.build(folders=('kıtap',))
        self.assertEqual(preview['send'], ['kıtap/b.md'])
        for wrong in ('notes2', 'NOTES2', 'KITAP', 'Kitap', 'kİtap'):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ValueError) as caught:
                    embedding_index.normalize_folders(self.vault, [wrong])
                self.assertEqual(str(caught.exception), 'embedding_folder_missing')
        self.assertEqual(embedding_index.normalize_folders(self.vault, ['Notes2/']), ['Notes2'])

    def test_in_folders_is_a_component_prefix(self):
        inside = embedding_index.in_folders
        self.assertTrue(inside('notes/a.md', ['notes']))
        self.assertTrue(inside('notes/sub/a.md', ['notes']))
        for source in ('Notes/a.md', 'NOTES/a.md', 'notes2/a.md', 'notesx/a.md', 'notes', 'other/notes/a.md'):
            self.assertFalse(inside(source, ['notes']), source)
        self.assertFalse(inside('kıtap/b.md', ['kitap']))
        self.assertFalse(inside('KITAP/b.md', ['kitap']))
        import unicodedata
        decomposed = unicodedata.normalize('NFD', 'çalışma/a.md')
        self.assertTrue(inside(decomposed, ['çalışma']))  # NFC on both sides, nothing else

    def test_paths_outside_the_vault_links_and_parents_are_refused(self):
        outside = self.root / 'outside'
        outside.mkdir()
        note(outside, 'o.md', 'out', 'OUTSIDEMARK quartz.')
        (self.vault / 'linked').symlink_to(outside, target_is_directory=True)
        (self.vault / 'notes' / 'inner-link').symlink_to(self.vault / 'elsewhere', target_is_directory=True)
        self.sync()
        for folder, code in (('../outside', 'embedding_folder_invalid'), (str(outside), 'embedding_folder_invalid'),
                             ('/notes', 'embedding_folder_invalid'), ('notes/../elsewhere', 'embedding_folder_invalid'),
                             ('.', 'embedding_folder_invalid'), ('linked', 'embedding_folder_missing'),
                             ('notes/inner-link', 'embedding_folder_missing'), ('missing', 'embedding_folder_missing')):
            with self.subTest(folder=folder):
                result, exit_code = self.cli('embedding', 'index', '--folder', folder)
                self.assertEqual((result['message'], exit_code), (code, 1))
        preview, _applied, fake = self.build(folders=('notes',))
        sent = '\n'.join(fake.texts())
        self.assertNotIn('OUTSIDEMARK', sent)
        self.assertNotIn('garden', sent.lower())
        self.assertTrue(all(source.startswith('notes/') for source in preview['send']))

    def test_the_preview_lists_exactly_what_is_sent(self):
        note(self.vault, 'notes/private.md', 'private', 'Private quartz.', visibility='private')
        self.sync()
        result, _ = self.cli('embedding', 'index', '--folder', 'notes')
        self.assertEqual(result['send'], ['notes/deploy.md', 'notes/pricing.md', 'notes/rollback.md'])
        human = entry.human_result(result, 'embedding')
        for source in result['send']:
            self.assertIn(source, human)
        fake = FakeEmbeddings()
        with patch.object(settings, '_transport', fake):
            applied, _ = self.cli('embedding', 'index', '--folder', 'notes', '--apply', result['plan_id'])
        records = {r['source']: r for r in self.store._records()}
        self.assertEqual(fake.texts(), [embedding_index.sent_text(records[source]) for source in result['send']])
        self.assertNotIn('send', applied)


class BudgetFailsClosedTest(Base):
    """Concern: an unreadable or corrupt embedding-budget.json counted as 0."""

    def test_a_corrupt_counter_sends_nothing(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            config = settings.load_config(self.state)
            path = self.state / settings.BUDGET_NAME
            for content in ('garbage', '[]', '{"day": "2026-01-01"}', '{"day": 5, "calls": 1}', '{"day": "x", "calls": -1}',
                            '{"day": "x", "calls": "3"}', b'\xff\xfe'):
                with self.subTest(content=content):
                    path.write_bytes(content if isinstance(content, bytes) else content.encode())
                    fake = FakeEmbeddings()
                    with patch.object(settings, '_transport', fake):
                        with self.assertRaises(settings.EmbeddingError) as caught:
                            settings.embed(self.state, config, ['quartz'], purpose='query', timeout=1)
                        preview = embedding_index.plan(self.store, config, ['notes'])
                    self.assertEqual((caught.exception.code, fake.calls), ('budget_unavailable', []))
                    self.assertEqual(preview['blocked'], ['budget_unavailable'])
                    status = settings.status(self.state)
                    self.assertTrue(status['budget_today']['unavailable'])
                    self.assertIn('budget_unavailable', status['diagnostics'])
                    self.assertIn('embedding-budget.json', entry.human_result(status, 'embedding'))
            # Another day's valid count, and no file, start at 0.
            path.write_text(json.dumps(dict(day='2000-01-01', calls=99999)))
            self.assertEqual(settings._budget_calls(self.state), 0)
            path.unlink()
            self.assertEqual(settings._budget_calls(self.state), 0)


class CommandOutputTest(Base):
    def test_a_blocked_preview_offers_no_apply_command(self):
        self.shadow()
        settings.set_mode(self.state, 'off')
        result, _ = self.cli('embedding', 'index', '--folder', 'notes')
        self.assertEqual((result['blocked'][0], result['next']), ('embedding_off', None))
        human = entry.human_result(result, 'embedding')
        self.assertIn('Uygulanamaz: embedding_off', human)
        self.assertNotIn('--apply', human)

    def test_the_apply_command_is_quoted_for_the_shell(self):
        folders = ['My Notes', "Bob's"]
        posix = cli.embedding_confirm_command(folders, 'abc', windows=False)
        windows = cli.embedding_confirm_command(folders, 'abc', windows=True)
        import shlex
        self.assertEqual(shlex.split(posix)[3:], ['--folder', 'My Notes', '--folder', "Bob's", '--apply', 'abc'])
        self.assertEqual(windows, 'beyin.py embedding index --folder "My Notes" --folder Bob\'s --apply abc')

    def test_human_status_shows_latency_candidates_and_cost(self):
        status = dict(mode='shadow', saved_mode='shadow', configured=True, config_valid=True, kill_switch=False,
                      endpoint=dict(kind='local', url='http://127.0.0.1:9/v1/embeddings', model='m'),
                      index=dict(present=True, notes=3, folders=['notes'], matches_config=True),
                      last_24h=dict(measured_turns=2, query_requests=2, index_requests=1, degraded=0,
                                    query_median_latency_ms=120.4, query_p95_latency_ms=300.2, candidates=7, in_jev_pool=3,
                                    in_delivered=2, new=4, jev_judged=3, jev_accepted=1, cost=0.0004),
                      budget_today=dict(calls=3, limit=2000))
        human = entry.human_result(status, 'embedding')
        for text in ('ortanca 120 ms, p95 300 ms', 'Adaylar (toplam): 7', 'Jev kabul ederdi 1', 'Maliyet', 'Bugunku istek: 3 / 2000'):
            self.assertIn(text, human)


# ---------------------------------------------------------------------- round 2 (#1195 third round)

def served(handler):
    from http.server import ThreadingHTTPServer
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def answering(seen=None, delay=0.0):
    from http.server import BaseHTTPRequestHandler

    class Answer(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if seen is not None:
                seen.append(body)
            time.sleep(delay)
            raw = json.dumps(dict(data=[dict(index=i, embedding=vector(t)) for i, t in enumerate(body['input'])])).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass
    return Answer


class HandoffRulesTest(Base):
    """Round 2 defect: the measurement process did not re-apply the rule that a prompt Jev kept on
    this machine never goes to a remote endpoint, and was not bound to the hook's decision."""

    LAYA = dict(cache_hit=False, http_requests=1, degraded=False, diagnostics=[], mode='shadow',
                confidence_provenance=dict(origin='laya_max_probability'))

    def test_what_jev_did_comes_from_its_result(self):
        turn = embedding_index.jev_turn
        remote = dict(self.LAYA, confidence_provenance=dict(origin='provider_response_unverified'))
        self.assertEqual(turn(self.LAYA, 'laya')[1], 'laya')
        self.assertEqual(turn(remote, 'typesafe')[1], 'typesafe')
        self.assertEqual(turn(dict(remote, reported_provider='Parasail'), 'openrouter')[1], 'openrouter')
        self.assertIsNone(turn(self.LAYA, 'typesafe')[1])               # a Laya answer under remote settings
        self.assertIsNone(turn(remote, 'laya')[1])                       # a remote answer under Laya settings
        self.assertIsNone(turn(dict(remote, reported_provider=None), 'typesafe')[1])  # only OpenRouter reports one
        self.assertIsNone(turn(remote, 'openrouter')[1])
        self.assertIsNone(turn(remote, 'something')[1])
        self.assertEqual(turn(self.LAYA, 'laya')[0]['http_requests'], 1)

    def test_a_laya_turn_never_reaches_openrouter_after_a_switch(self):
        """r2/laya_switch.py: Jev on Laya, embedding endpoint local at hand-off, switched to
        openrouter (its index already built) before the process reads embedding.json."""
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()                                               # an openrouter index
            client.set_mode(self.state, 'shadow', provider='laya', enable=['auto_context'])
            self.shadow('local', base_url='http://127.0.0.1:9/v1', model='m')
            shadow = embedding_index.HookShadow(self.store, QUERY + ' LAYAONLY', None)
            shadow.called(self.LAYA, ['deploy'], set(), 'laya')
            payload = shadow.payload(dict(records=[]))
            self.assertIsNotNone(payload)                               # allowed: the prompt stays local
            self.assertEqual((payload['endpoint'], payload['jev_provider']), ('local', 'laya'))
            self.shadow('openrouter')
            fake = FakeEmbeddings()
            row = embedding_index.measure_turn(payload, transport=fake)
            self.assertEqual((fake.calls, row['outcome'], row['code']), ([], 'skipped', 'configuration_changed'))
            # Even a hand-off claiming the openrouter endpoint is refused for a Laya turn.
            forged = dict(payload, endpoint='openrouter', model=settings.OPENROUTER_MODEL, url=settings.OPENROUTER_URL)
            row = embedding_index.measure_turn(forged, transport=fake)
            self.assertEqual((fake.calls, row['code']), ([], 'jev_provider_local'))

    def test_the_hand_off_is_bound_and_every_rule_applies_again(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            fake = FakeEmbeddings()
            cases = (
                ('model', dict(model='other/model'), None, 'configuration_changed'),
                ('url', dict(url='https://example.invalid/v1/embeddings'), None, 'configuration_changed'),
                ('cache', dict(advice=dict(cache_hit=True, http_requests=0, degraded=False, diagnostics=[])), None,
                 'jev_did_not_send'),
                ('refused', dict(advice=dict(cache_hit=False, http_requests=1, degraded=True,
                                             diagnostics=['provider_unreachable'])), None, 'jev_did_not_send'),
                ('unknown', dict(jev_provider='mystery'), None, 'jev_provider_unknown'),
                ('jev_off', {}, lambda: client.set_mode(self.state, 'off'), 'jev_off'),
                ('jev_killed', {}, lambda: (self.state / 'jev.disabled').write_text(''), 'jev_off'),
                ('jev_switched', {}, lambda: client.set_mode(self.state, 'shadow', provider='laya',
                                                             enable=['auto_context']), 'configuration_changed'),
                ('late', dict(handed_at=time.time() - embedding_index.SEND_WINDOW - 1), None, 'send_window_passed'),
                ('future', dict(handed_at=time.time() + 60), None, 'send_window_passed'),
            )
            for label, changes, after, code in cases:
                with self.subTest(label=label):
                    (self.state / 'jev.disabled').unlink(missing_ok=True)
                    payload = self.turn_payload(**changes)
                    if after:
                        after()
                    row = embedding_index.measure_turn(payload, transport=fake)
                    self.assertEqual((fake.calls, row['outcome'], row['code']), ([], 'skipped', code))
            (self.state / 'jev.disabled').unlink(missing_ok=True)
            row = embedding_index.measure_turn(self.turn_payload(), transport=fake)
            self.assertEqual((row['outcome'], len(fake.calls)), ('measured', 1))

    def test_a_provider_changed_during_the_turn_hands_nothing_off(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            client.set_mode(self.state, 'shadow', provider='laya', enable=['auto_context'])
            remote = dict(self.LAYA, confidence_provenance=dict(origin='provider_response_unverified'))
            shadow = embedding_index.HookShadow(self.store, QUERY, None)
            shadow.called(dict(remote, degraded=True, diagnostics=['http_server_error']), [], set(), 'typesafe')
            self.assertIsNone(shadow.payload(dict(records=[])))         # settings now say laya
            shadow.called(self.LAYA, [], set(), 'typesafe')            # Laya's answer, remote snapshot
            self.assertIsNone(shadow.payload(dict(records=[])))

    def test_the_send_window_is_checked_right_before_sending(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            config = settings.load_config(self.state)
            fake = FakeEmbeddings()
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz'], purpose='query', timeout=1, transport=fake,
                               send_by=time.time() - 0.01)
        self.assertEqual((caught.exception.code, caught.exception.sent, fake.calls), ('send_window_passed', False, []))
        self.assertEqual(settings._budget_calls(self.state), 0)


class LocalFallbackTest(Base):
    """Hardening 1: `localhost` is ::1 first on macOS; a server on 127.0.0.1 only was unreachable,
    and the attempt was counted in the daily budget."""

    def both(self, port):
        """`localhost` answers ::1 then 127.0.0.1; a literal address resolves to itself, as the real
        resolver does (create_connection looks the literal up again)."""
        real = socket.getaddrinfo

        def resolve(host, *a, **k):
            if host == 'localhost':
                return [(socket.AF_INET6, socket.SOCK_STREAM, 6, '', ('::1', port, 0, 0)),
                        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', port))]
            return real(host, *a, **k)
        return resolve

    def test_each_checked_loopback_address_is_tried_in_order(self):
        seen = []
        server = served(answering(seen))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url=f'http://localhost:{port}/v1', model='m')
        config = settings.load_config(self.state)
        connects, real = [], socket.create_connection
        with patch.object(socket, 'getaddrinfo', self.both(port)), \
                patch.object(socket, 'create_connection', lambda address, *a, **k: connects.append(address[0]) or real(address, *a, **k)):
            vectors, _ = settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=2)
        self.assertEqual((len(vectors), len(seen)), (1, 1))
        self.assertEqual(connects[-1], '127.0.0.1')
        self.assertIn('::1', connects)
        self.assertEqual(settings._budget_calls(self.state), 1)

    def test_a_request_that_never_connected_is_not_counted(self):
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url='http://localhost:9/v1', model='m')
        config = settings.load_config(self.state)
        refused = []

        def connect(address, *a, **k):
            refused.append(address[0])
            raise ConnectionRefusedError
        with patch.object(socket, 'getaddrinfo', self.both(9)), patch.object(socket, 'create_connection', connect):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, caught.exception.sent, refused),
                         ('local_endpoint_unreachable', False, ['::1', '127.0.0.1']))
        self.assertEqual(settings._budget_calls(self.state), 0)
        self.assertEqual([r for r in self.log() if r.get('purpose') == 'query'], [])
        # A request whose body was sent and failed is counted, as before.
        with patch.object(socket, 'getaddrinfo', self.both(9)), \
                patch.object(settings, '_transport', FakeEmbeddings(error=OSError('reset'))):
            with self.assertRaises(settings.EmbeddingError):
                settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual(settings._budget_calls(self.state), 1)


class ChildProcessTest(Base):
    """Hardening 2-5: lifetime, send window, concurrency, environment, read-only store."""

    def test_the_watchdog_ends_the_process(self):
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); import beyin_v3_embedding_index as e; '
                'e.watchdog(0.5); time.sleep(20)')
        started = time.monotonic()
        result = subprocess.run([sys.executable, '-c', code, str(SCRIPTS)], capture_output=True, timeout=30)
        self.assertLess(time.monotonic() - started, 5)
        self.assertNotEqual(result.returncode, 0)
        self.assertLessEqual(embedding_index.MEASURE_DEADLINE, embedding_index.HARD_LIMIT)
        called = []
        with patch.object(embedding_index, 'watchdog', called.append), patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(b''))):
            embedding_index._measure_main()
        self.assertEqual(called, [embedding_index.HARD_LIMIT])

    def test_a_write_locked_store_does_not_delay_the_prompt(self):
        """The process opened memory.sqlite3 read-write and waited for a writer's lock (5 s seen),
        then sent the prompt long after the turn. It now opens it read-only."""
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            payload = self.turn_payload()
            opened = []
            real = runtime.MemoryStore
            with patch.object(runtime, 'MemoryStore', lambda *a, **k: opened.append(k) or real(*a, **k)):
                embedding_index.measure_turn(self.turn_payload(), transport=FakeEmbeddings())
            self.assertEqual([(k.get('read_only'), k.get('busy_timeout')) for k in opened], [(True, 1.0)])
            holder = sqlite3.connect(self.state / 'memory.sqlite3', timeout=5)
            holder.execute('BEGIN EXCLUSIVE')
            try:
                fake = FakeEmbeddings()
                started = time.monotonic()
                row = embedding_index.measure_turn(payload, transport=fake)
                elapsed = time.monotonic() - started
            finally:
                holder.rollback()
                holder.close()
            # Either measured without waiting for the writer, or nothing was sent at all.
            self.assertLess(elapsed, embedding_index.SEND_WINDOW)
            self.assertTrue(row['outcome'] == 'measured' or fake.calls == [], row)

    def test_at_most_two_measurements_run_at_once(self):
        from contextlib import ExitStack
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            self.assertEqual(embedding_index.MEASURE_SLOTS, 2)
            with ExitStack() as held:
                for path in embedding_index._slot_paths(self.state):
                    held.enter_context(settings.file_lock(path, 0.0))
                self.assertFalse(embedding_index.slot_free(self.state))
                fake = FakeEmbeddings()
                row = embedding_index.measure_turn(self.turn_payload(), transport=fake)
                self.assertEqual((fake.calls, row['outcome'], row['code']), ([], 'skipped', 'measure_busy'))
                launched = []
                shadow = embedding_index.HookShadow(self.store, QUERY, None)
                shadow.called(dict(cache_hit=False, http_requests=1, degraded=False, diagnostics=[],
                                   confidence_provenance=dict(origin='provider_response_unverified')), [], set(), 'typesafe')
                with patch.object(embedding_index, 'launch', launched.append):
                    shadow.finish(dict(records=[]))
                self.assertEqual(launched, [])
            self.assertTrue(embedding_index.slot_free(self.state))
            status = settings.status(self.state)
            self.assertEqual(status['last_24h']['busy_turns'], 2)
            self.assertIn('Olculmeyen tur', entry.human_result(status, 'embedding'))

    def test_the_process_gets_only_what_it_needs(self):
        environ = {'PATH': '/bin', 'HOME': '/h', 'PYTHONPATH': '/p', 'LC_ALL': 'C', 'TYPESAFE_API_KEY': TS_KEY,
                   'LAYA_API_KEY': 'laya-secret', 'OPENROUTER_API_KEY': OR_KEY, 'BEYIN_EMBEDDING_DISABLE': '0',
                   'BEYIN_JEV_DISABLE': '0', 'AWS_SECRET_ACCESS_KEY': 'x', 'HTTPS_PROXY': 'http://proxy:1',
                   'BEYIN_V3_NO_SPAWN': '0', 'TYPESAFE_BASE_URL': 'http://x'}
        local = embedding_index.child_environment('local', environ)
        remote = embedding_index.child_environment('openrouter', environ)
        self.assertEqual(set(local), {'PATH', 'HOME', 'PYTHONPATH', 'LC_ALL', 'BEYIN_EMBEDDING_DISABLE',
                                      'BEYIN_JEV_DISABLE', 'HTTPS_PROXY'})
        self.assertEqual(set(remote), set(local) | {'OPENROUTER_API_KEY'})
        started = []

        class Popen:
            def __init__(self, args, **options):
                started.append(options)
                self.stdin = io.BytesIO()
        with patch.dict(os.environ, {'TYPESAFE_API_KEY': TS_KEY, 'OPENROUTER_API_KEY': OR_KEY}), \
                patch('subprocess.Popen', Popen):
            os.environ.pop('BEYIN_V3_NO_SPAWN', None)
            embedding_index.launch(dict(endpoint='local', query='x'))
        self.assertNotIn('TYPESAFE_API_KEY', started[0]['env'])
        self.assertNotIn('OPENROUTER_API_KEY', started[0]['env'])


class BackslashFolderTest(Base):
    """Hardening 6: `--folder notes\\sub` was read as `notes/sub` on every system."""

    def test_a_backslash_is_a_separator_only_on_windows(self):
        note(self.vault, 'notes/sub/a.md', 'sub', 'SUBMARK quartz.')
        self.sync()
        with self.assertRaises(ValueError) as caught:
            embedding_index.normalize_folders(self.vault, ['notes\\sub'], windows=False)
        self.assertEqual(str(caught.exception), 'embedding_folder_invalid')
        self.assertEqual(embedding_index.normalize_folders(self.vault, ['notes\\sub'], windows=True), ['notes/sub'])
        self.assertEqual(embedding_index.normalize_folders(self.vault, ['notes/sub'], windows=False), ['notes/sub'])
        if os.name != 'nt':
            self.shadow()
            result, exit_code = self.cli('embedding', 'index', '--folder', 'notes\\sub')
            self.assertEqual((result['message'], exit_code), ('embedding_folder_invalid', 1))
            self.assertIn('Windows', result['hint'])


# ---------------------------------------------------------------------- round 3

class Round3Test(Base):
    def test_a_backslash_in_a_note_path_is_a_separator_only_on_windows(self):
        """`--folder a/b` also sent notes of a sibling folder literally named `a\b` (POSIX)."""
        inside = embedding_index.in_folders
        self.assertFalse(inside('a\\b/lit.md', ['a/b'], windows=False))
        self.assertTrue(inside('a\\b/lit.md', ['a/b'], windows=True))
        self.assertTrue(inside('a/b/nested.md', ['a/b'], windows=False))
        self.assertFalse(inside('a/b/x.md', ['a\\b'], windows=False))
        if os.name == 'nt':
            return
        note(self.vault, 'a\\b/lit.md', 'lit', 'MARKLIT quartz literal backslash folder')
        note(self.vault, 'a/b/nested.md', 'nested', 'MARKNESTED quartz nested folder')
        self.sync()
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            preview, applied, fake = self.build(folders=('a/b',))
        self.assertEqual(preview['send'], ['a/b/nested.md'])
        sent = '\n'.join(fake.texts())
        self.assertIn('MARKNESTED', sent)
        self.assertNotIn('MARKLIT', sent)

    def test_the_child_environment_is_an_exact_list(self):
        environ = {'PYTHONPATH': '/p', 'PYTHONANYWHERE_API_TOKEN': 'x', 'PYTHONSECRET': 'x', 'LC_ALL': 'C',
                   'LC_SECRET': 'x', 'LC_CTYPE': 'UTF-8', 'PATH': '/bin', 'TYPESAFE_API_KEY': TS_KEY}
        self.assertEqual(set(embedding_index.child_environment('openrouter', environ)), {'PYTHONPATH', 'LC_ALL', 'LC_CTYPE', 'PATH'})
        self.assertTrue(all('*' not in name and name for name in embedding_index.CHILD_ENV))

    def test_skip_codes_name_the_real_reason(self):
        refusal = embedding_index.handoff_refusal
        cached = dict(cache_hit=True, http_requests=0, degraded=False, diagnostics=[])
        sent = dict(cache_hit=False, http_requests=1, degraded=False, diagnostics=[])
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url='http://127.0.0.1:9/v1', model='m')
        local = settings.load_config(self.state)
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            settings.set_mode(self.state, 'shadow', endpoint='openrouter')
            remote = settings.load_config(self.state)
        self.assertEqual((local['endpoint'], remote['endpoint']), ('local', 'openrouter'))
        bound = lambda config, advice: dict(advice=advice, jev_provider='laya', endpoint=config['endpoint'],
                                            model=config['model'], url=config['url'], handed_at=time.time())
        self.assertEqual(refusal(bound(local, cached), local, self.state), 'jev_did_not_send')
        self.assertEqual(refusal(bound(remote, cached), remote, self.state), 'jev_did_not_send')
        self.assertEqual(refusal(bound(remote, sent), remote, self.state), 'jev_provider_local')

    def test_the_watchdog_fires_with_alarm_blocked_or_ignored_by_the_parent(self):
        if not hasattr(signal, 'pthread_sigmask'):
            self.skipTest('POSIX signal masks only')
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); import beyin_v3_embedding_index as e; '
                'e.watchdog(0.5); time.sleep(20)')
        for label, before in (('blocked', lambda: signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})),
                              ('ignored', lambda: signal.signal(signal.SIGALRM, signal.SIG_IGN))):
            with self.subTest(label=label):
                started = time.monotonic()
                try:
                    result = subprocess.run([sys.executable, '-c', code, str(SCRIPTS)], capture_output=True,
                                            timeout=10, preexec_fn=before)
                except subprocess.TimeoutExpired:
                    self.fail(label + ': still running after 10 s')
                self.assertLess(time.monotonic() - started, 5)
                self.assertEqual(result.returncode, -signal.SIGALRM)


class Round3BudgetTest(Base):
    """A local request is counted exactly when its body was written."""

    def setUp(self):
        super().setUp()
        self.seen = []
        self.server = served(answering(self.seen))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        settings.set_mode(self.state, 'shadow', endpoint='local',
                          base_url=f'http://127.0.0.1:{self.server.server_port}/v1', model='m')
        self.config = settings.load_config(self.state)

    def test_a_connection_still_pending_when_the_wait_ends_is_not_counted_and_never_writes(self):
        real = socket.create_connection

        def slow(address, *a, **k):
            time.sleep(0.8)  # a listener whose backlog is full: connect hangs
            return real(address, *a, **k)
        with patch.object(socket, 'create_connection', slow):
            with self.assertRaises(settings.EmbeddingError) as caught:
                settings.embed(self.state, self.config, ['quartz deploy'], purpose='query', timeout=0.3)
            time.sleep(1.2)  # the abandoned transport thread connects now; it must not write
        self.assertEqual((caught.exception.code, caught.exception.sent), ('deadline_exceeded', False))
        self.assertEqual((self.seen, settings._budget_calls(self.state)), ([], 0))
        self.assertEqual([r for r in self.log() if r.get('purpose') == 'query'], [])

    def test_a_written_body_is_counted_even_without_an_answer(self):
        self.server.shutdown()
        self.server.server_close()
        slow = served(answering(self.seen, delay=1.0))
        self.addCleanup(slow.server_close)
        self.addCleanup(slow.shutdown)
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url=f'http://127.0.0.1:{slow.server_port}/v1', model='m')
        config = settings.load_config(self.state)
        with self.assertRaises(settings.EmbeddingError) as caught:
            settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=0.3)
        self.assertEqual((caught.exception.code, caught.exception.sent), ('deadline_exceeded', True))
        self.assertEqual(settings._budget_calls(self.state), 1)


class Round4Test(Base):
    """Live verification (2026-12-11): an overloaded Parasail failed 22% of pinned requests, the
    1.5 s query timeout cut 9 of 32 hook queries, and a kill switch seen at the measurement
    process's start left no row."""

    def test_the_pin_falls_back_only_between_the_two_zdr_endpoints(self):
        routing = settings.openrouter_routing()
        self.assertEqual(routing, PIN)
        self.assertIs(routing['zdr'], True)
        self.assertEqual(routing['only'], ['parasail', 'deepinfra/fp32'])
        # A fallback is allowed, but only inside `only` (live: `only: ["parasail"]` with fallbacks
        # answered 429 every time, never DeepInfra; an unmeetable `only` still answered 404).
        self.assertIs(routing['allow_fallbacks'], True)
        self.assertEqual(sorted(routing['order']), sorted(routing['only']))
        self.assertEqual(set(routing), {'zdr', 'only', 'order', 'allow_fallbacks'})
        # The answer's provider is still checked against the same two names.
        self.assertEqual(settings.OPENROUTER_PROVIDERS, ('Parasail', 'DeepInfra'))

    def test_the_query_timeout_fits_the_send_window_and_the_lifetime(self):
        self.assertEqual(settings.DEFAULTS['query_timeout'], 2.5)
        low, high = settings.LIMITS['query_timeout']
        # Sent at most SEND_WINDOW after the hand-off, so even the longest allowed request ends
        # before the soft deadline and well before the hard lifetime.
        self.assertLessEqual(embedding_index.SEND_WINDOW + high, embedding_index.MEASURE_DEADLINE)
        self.assertLess(embedding_index.MEASURE_DEADLINE, embedding_index.HARD_LIMIT)
        self.assertLessEqual(settings.DEFAULTS['query_timeout'], high)
        data = dict(version=settings.VERSION, mode='shadow', endpoint='openrouter', query_timeout=3.5)
        self.assertEqual(settings.validate(data)['query_timeout'], 3.5)
        with self.assertRaises(ValueError):
            settings.validate(dict(data, query_timeout=high + 0.5))
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            fake = FakeEmbeddings()
            row = embedding_index.measure_turn(self.turn_payload(), transport=fake)
        self.assertEqual((row['outcome'], fake.calls[0]['timeout']), ('measured', 2.5))

    def test_a_stop_present_when_the_process_starts_is_a_counters_only_skipped_row(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            self.build()
            fake = FakeEmbeddings()
            cases = (
                ('file', lambda: (self.state / settings.DISABLE_FILE).write_text(''), 'embedding_kill_switch'),
                ('env', lambda: os.environ.__setitem__(settings.DISABLE_ENV, '1'), 'embedding_kill_switch'),
                ('off', lambda: settings.set_mode(self.state, 'off'), 'embedding_off'),
            )
            for label, stop, code in cases:
                with self.subTest(label=label):
                    self.shadow()
                    payload = self.turn_payload(query=QUERY + ' MARKSTOPPED')
                    before = len(self.log())
                    stop()
                    try:
                        row = embedding_index.measure_turn(payload, transport=fake)
                    finally:
                        (self.state / settings.DISABLE_FILE).unlink(missing_ok=True)
                        os.environ.pop(settings.DISABLE_ENV, None)
                    self.assertEqual((fake.calls, row['outcome'], row['code']), ([], 'skipped', code))
                    rows = self.log()[before:]
                    self.assertEqual([(r.get('event'), r.get('outcome'), r.get('code')) for r in rows],
                                     [('hook_shadow', 'skipped', code)])
                    self.assertNotIn('MARKSTOPPED', json.dumps(rows))
                    self.assertNotIn('http_requests', rows[0])
            self.assertEqual(settings._budget_calls(self.state), 1)          # the index request only
        # No settings file at all: nothing to measure, nothing written.
        payload = self.turn_payload()
        (self.state / settings.CONFIG_NAME).unlink()
        before = len(self.log())
        self.assertIsNone(embedding_index.measure_turn(payload, transport=fake))
        self.assertEqual(len(self.log()), before)

    def test_an_upstream_429_is_http_rate_limited_and_counted_as_sent(self):
        import urllib.error
        overloaded = urllib.error.HTTPError(settings.OPENROUTER_URL, 429, 'Too Many Requests', {}, None)
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            config = settings.load_config(self.state)
            with patch.object(settings, '_transport', FakeEmbeddings(error=overloaded)):
                with self.assertRaises(settings.EmbeddingError) as caught:
                    settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=1)
        self.assertEqual((caught.exception.code, caught.exception.sent), ('http_rate_limited', True))
        self.assertEqual(settings._budget_calls(self.state), 1)


class WindowsCiTest(Base):
    """windows-latest CI (cebaa580): behaviour that only passed on POSIX by luck."""

    def test_a_slowly_refused_address_leaves_time_for_the_next(self):
        """Windows refuses a loopback connection only after ~2 s of retries: `localhost` (::1
        first) with a server on 127.0.0.1 used up the whole 2 s request on the ::1 attempt."""
        seen = []
        server = served(answering(seen))
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        settings.set_mode(self.state, 'shadow', endpoint='local', base_url=f'http://localhost:{port}/v1', model='m')
        config = settings.load_config(self.state)
        given, real = [], socket.create_connection

        def connect(address, timeout=None, *a, **k):
            given.append((address[0], timeout))
            if address[0] == '::1':
                time.sleep(min(timeout, 2.0))  # what Windows does before WSAECONNREFUSED
                raise ConnectionRefusedError
            return real(address, timeout, *a, **k)
        with patch.object(socket, 'getaddrinfo', LocalFallbackTest.both(self, port)), \
                patch.object(socket, 'create_connection', connect):
            started = time.monotonic()
            vectors, _ = settings.embed(self.state, config, ['quartz deploy'], purpose='query', timeout=2)
            elapsed = time.monotonic() - started
        self.assertEqual((len(vectors), len(seen)), (1, 1))
        self.assertEqual([address for address, _ in given], ['::1', '127.0.0.1'])
        self.assertLessEqual(given[0][1], settings.LOCAL_CONNECT_TRY)
        self.assertGreater(given[1][1], 1.0)                     # the last address gets the rest
        self.assertLess(elapsed, 1.5)
        self.assertEqual(settings._budget_calls(self.state), 1)

    def test_a_reader_holding_the_target_delays_a_write_instead_of_failing_it(self):
        """Windows: os.replace fails while another handle has the target open (a request reading
        the budget file, a process reading embedding.json before each request)."""
        source, target = self.root / 'source.json', self.root / 'target.json'
        real, attempts = os.replace, []

        def busy(a, b):
            attempts.append(1)
            if len(attempts) < 3:
                error = PermissionError(13, 'in use')
                error.winerror = 32
                raise error
            return real(a, b)
        source.write_text('1')
        with patch.object(settings.os, 'replace', busy):
            settings._replace(source, target, windows=True)
        self.assertEqual((len(attempts), target.read_text()), (3, '1'))
        attempts.clear()
        source.write_text('2')
        with patch.object(settings.os, 'replace', busy), self.assertRaises(PermissionError):
            settings._replace(source, target, windows=False)   # POSIX: a real EACCES, at once
        self.assertEqual(len(attempts), 1)
        # A refused write leaves no temporary copy behind.
        before = sorted(p.name for p in self.state.iterdir())
        with patch.object(settings, '_replace', lambda a, b: (_ for _ in ()).throw(PermissionError(13, 'in use'))):
            with self.assertRaises(PermissionError):
                settings._write_private(self.state, settings.BUDGET_NAME, dict(day='x', calls=1))
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), before)


# ---------------------------------------------------------------------- human output

class HumanOutputTest(Base):
    def test_status_lines(self):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': OR_KEY}):
            self.shadow()
            status, _ = self.cli('embedding', 'status')
        human = entry.human_result(status, 'embedding')
        self.assertIn('Embedding: golge', human)
        self.assertIn('Indeks: yok', human)
        self.assertNotIn(OR_KEY, human)
        human.encode('ascii')


if __name__ == '__main__':
    unittest.main()
