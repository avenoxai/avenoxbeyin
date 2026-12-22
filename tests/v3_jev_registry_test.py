"""Exercise provider registrations through the same dispatch and cache as the CLI."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client


class RegistryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.cards = [dict(id='one', title='Sample', statement='Example', scope='user', domains=['all'])]

    def evaluate(self, transport):
        return client.evaluate(self.state, 'question', self.cards, transport=transport)

    def test_isolated_keys(self):
        names = {client.key_variable(p) for p in client.PROVIDERS}
        self.assertEqual(len(names), 8)
        os.environ.update({name: 'fixture' for name in names})
        for name in client.PROVIDERS:
            # The block is what set_mode saves for a chosen provider.
            self.assertEqual(set(client._environment({'provider': name, name: {}})), {client.key_variable(name)})

    def test_explicit_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'provider_unknown'):
            client.set_mode(self.state, 'on', provider='hand-written')

    def test_the_setting_is_saved_with_the_shared_windows_retry(self):
        # A hook that is reading jev.json must not make `jev off` fail and leave the advisor on.
        import beyin_v3_sync as sync
        client.set_mode(self.state, 'on')
        with patch.object(sync, '_safe_replace', wraps=sync._safe_replace) as replace:
            client.set_mode(self.state, 'off')
        self.assertEqual(replace.call_args.args[1], self.state / 'jev.json')
        self.assertEqual(client.load_config(self.state)['mode'], 'off')
        before = (self.state / 'jev.json').read_bytes()
        with patch.object(sync, '_safe_replace', side_effect=PermissionError(13, 'busy')), self.assertRaises(PermissionError):
            client.set_mode(self.state, 'on')
        self.assertEqual([p.name for p in self.state.iterdir()], ['jev.json'])  # no temporary file stays behind
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)

    def test_vercel_never_sends_credentials_to_default_typesafe_endpoint(self):
        os.environ.update(VERCEL_API_KEY='fixture', TYPESAFE_BASE_URL='https://wrong.invalid')
        self.assertEqual(client.set_mode(self.state, 'on', provider='vercel')['mode'], 'on')
        result = self.evaluate(None)
        self.assertEqual(result['network_requests'], 0)
        self.assertIn('endpoint_invalid', result['diagnostics'])

    def sent(self, result=None):
        calls = []
        result = self.evaluate(lambda endpoint, body, key, timeout: calls.append((endpoint, key)) or {})
        return calls, result

    def test_a_name_saved_before_its_provider_existed_is_not_a_choice(self):
        # 3.29.0 sent any unknown label to TypeSafe; the update must not send it to the new service.
        for provider in set(client.PROVIDERS) - set(client.NAMES_BEFORE_BLOCKS):
            saved = dict(mode='shadow', provider=provider, base_url='http://127.0.0.1:9000', features=['context'])
            env = {client.key_variable(provider): 'other-app', 'TYPESAFE_API_KEY': 'fixture'}
            with self.subTest(provider=provider), patch.dict(os.environ, env):
                (self.state / 'jev.json').write_text(json.dumps(saved))
                self.assertEqual(self.sent()[0], [])
                status = client.status(self.state)
                self.assertEqual((status['mode'], status['config_issue']), ('off', 'provider_not_chosen'))
                for command in (dict(mode='on'), dict(enable=['auto_context'])):
                    with self.assertRaisesRegex(ValueError, 'provider_not_chosen'):
                        client.set_mode(self.state, **command)
                self.assertEqual(json.loads((self.state / 'jev.json').read_text()), saved)
                # Off always works, still saves no choice, and on asks again.
                self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
                self.assertTrue(client.status(self.state)['config_valid'])
                self.assertNotIn(provider, json.loads((self.state / 'jev.json').read_text()))
                with self.assertRaisesRegex(ValueError, 'provider_not_chosen'):
                    client.set_mode(self.state, 'on')
                options = dict(base_url='https://chosen.invalid/v1', model='m') if provider == 'openai-compatible' else None
                client.set_mode(self.state, 'shadow', provider=provider, laya=options)
                (_, key), = self.sent()[0]
                self.assertEqual(key, 'other-app')

    def test_choosing_vercel_with_only_a_typesafe_key_sends_nothing(self):
        os.environ['TYPESAFE_API_KEY'] = 'fixture'
        status = client.set_mode(self.state, 'shadow', provider='vercel')
        self.assertFalse(status['key_present'])
        self.assertEqual((status['key_variable'], status['vercel']['endpoint']), ('VERCEL_API_KEY', None))
        calls, result = self.sent()
        self.assertEqual((calls, result['network_requests']), ([], 0))
        self.assertIn('endpoint_invalid', result['diagnostics'])
        # An address without its own key is no pair either.
        os.environ['VERCEL_BASE_URL'] = 'https://bridge.invalid'
        calls, result = self.sent()
        self.assertEqual(calls, [])
        self.assertIn('credentials_missing', result['diagnostics'])

    OWN_ENV = dict(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://own.invalid')
    OWN_CALL = ('https://own.invalid/v1/systemone', 'own')

    def environments(self):
        """Every combination of Vercel's and TypeSafe's variables."""
        variables = dict(self.OWN_ENV, TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL='https://gateway-b.invalid')
        return [{k: v for i, (k, v) in enumerate(variables.items()) if mask >> i & 1} for mask in range(16)]

    def save(self, config):
        (self.state / 'jev.json').write_text(json.dumps(config))

    def saved(self):
        return json.loads((self.state / 'jev.json').read_text())

    def test_a_chosen_vercel_sends_only_with_its_own_pair(self):
        gateway = dict(base_url='https://gateway-a.invalid')
        for before in (None, dict(gateway, mode='on'), dict(gateway, mode='on', provider='openrouter'),
                       dict(gateway, mode='on', provider='vercel', vercel={})):
            for chosen_in in self.environments():
                (self.state / 'jev.json').unlink(missing_ok=True)
                if before: self.save(before)
                with patch.dict(os.environ, chosen_in, clear=True):
                    client.set_mode(self.state, 'on', provider='vercel')
                self.assertEqual(self.saved(), dict(before or {}, mode='on', provider='vercel', vercel={}))
                for later in self.environments():
                    with self.subTest(before=before, chosen_in=sorted(chosen_in), later=sorted(later)), \
                            patch.dict(os.environ, later, clear=True):
                        missing = [name for name in self.OWN_ENV if name not in later]
                        calls, result = self.sent()
                        self.assertEqual(calls, [] if missing else [self.OWN_CALL])
                        status = client.status(self.state)
                        self.assertEqual((status['vercel']['missing'], status['key_variable']), (missing, 'VERCEL_API_KEY'))
                        if missing:
                            self.assertEqual(result['network_requests'], 0)
                            self.assertIn(result['diagnostics'], (['endpoint_invalid'], ['credentials_missing']))

    def test_an_older_vercel_file_is_replaced_only_by_the_complete_pair(self):
        for before in (dict(mode='on', provider='vercel'), dict(mode='on', provider='vercel', base_url='https://gateway-a.invalid')):
            for env in self.environments() + [dict(self.OWN_ENV, VERCEL_BASE_URL='https://api.typesafe.ai'),
                                              dict(self.OWN_ENV, VERCEL_BASE_URL='https://own%2einvalid')]:
                with self.subTest(before=before, env=env), patch.dict(os.environ, env, clear=True):
                    self.save(before)
                    original = (self.state / 'jev.json').read_bytes()
                    working = self.sent()[0]
                    if env.items() >= self.OWN_ENV.items():
                        client.set_mode(self.state, provider='vercel')
                        self.assertEqual(self.saved(), dict(mode='on', provider='vercel', vercel={}))
                        self.assertEqual(self.sent()[0], [self.OWN_CALL])
                        continue
                    for mode in ('on', 'shadow', 'off'):
                        with self.assertRaisesRegex(ValueError, '^vercel_pair_missing$') as refused:
                            client.set_mode(self.state, mode, provider='vercel')
                    named = refused.exception.beyin_hint.partition('. ')[0]
                    self.assertEqual([name for name in self.OWN_ENV if name in named],
                                     [name for name, value in self.OWN_ENV.items() if env.get(name) != value])
                    self.assertEqual((self.state / 'jev.json').read_bytes(), original)
                    self.assertEqual(self.sent()[0], working)

    def test_leaving_an_older_vercel_file_hands_its_address_to_nobody(self):
        os.environ.update(TYPESAFE_API_KEY='old')
        self.save(dict(mode='on', provider='vercel', base_url='https://gateway-a.invalid'))
        client.set_mode(self.state, provider='typesafe')
        self.assertEqual(self.sent()[0], [('https://api.typesafe.ai/v1/systemone', 'old')])
        # Away and back with an address that only the environment names: neither address gets anything.
        os.environ.update(TYPESAFE_BASE_URL='https://gateway-b.invalid')
        self.save(dict(mode='on', provider='vercel', base_url='https://gateway-a.invalid'))
        client.set_mode(self.state, provider='openrouter')
        client.set_mode(self.state, provider='vercel')
        self.assertEqual(self.sent()[0], [])
        self.assertEqual(client.status(self.state)['vercel']['missing'], list(self.OWN_ENV))

    def test_no_spelling_of_the_typesafe_host_gets_the_vercel_key(self):
        # urllib or the name lookup turns each of these into api.typesafe.ai.
        for base in ('https://api.typesafe.ai', 'https://API.TypeSafe.ai/v1', 'https://api.typesafe.ai.', 'https://api.typesafe.ai:443',
                     'https://api%2etypesafe.ai', 'https://api.typesafe.ai%3a443', 'https://%61pi.typesafe.ai',
                     'https://\uff41pi.typesafe.ai', 'https://api\u3002typesafe\u3002ai'):
            with self.subTest(base=ascii(base)), patch.dict(os.environ, dict(VERCEL_API_KEY='own', VERCEL_BASE_URL=base), clear=True):
                (self.state / 'jev.json').write_text(json.dumps(dict(mode='shadow', provider='vercel', vercel={})))
                calls, result = self.sent()
                self.assertEqual(calls, [])
                self.assertIn('endpoint_invalid', result['diagnostics'])
                self.assertIsNone(client.status(self.state)['vercel']['endpoint'])

    def test_a_vercel_file_saved_by_3_29_0_keeps_its_destination(self):
        other_app = dict(VERCEL_API_KEY='other-app', VERCEL_BASE_URL='https://other-app.invalid')
        for config, env, expected in (
                ({}, dict(TYPESAFE_API_KEY='old'), [('https://api.typesafe.ai/v1/systemone', 'old')]),
                (dict(base_url='https://old.invalid'), dict(TYPESAFE_API_KEY='old'), [('https://old.invalid/v1/systemone', 'old')]),
                ({}, dict(TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL='https://old.invalid'), [('https://old.invalid/v1/systemone', 'old')]),
                ({}, {}, [])):
            with self.subTest(config=config, env=env), patch.dict(os.environ, dict(env, **other_app), clear=True):
                saved = dict(config, mode='shadow', provider='vercel')
                (self.state / 'jev.json').write_text(json.dumps(saved))
                self.assertEqual(self.sent()[0], expected)
                client.set_mode(self.state, 'off')
                client.set_mode(self.state, 'shadow')
                self.assertEqual(self.sent()[0], expected)
                self.assertEqual(client.status(self.state)['key_present'], bool(env))
                self.assertNotIn('vercel', json.loads((self.state / 'jev.json').read_text()))

    def test_choosing_vercel_saves_a_block_older_releases_reject(self):
        client.set_mode(self.state, 'shadow', provider='vercel')
        written = json.loads((self.state / 'jev.json').read_text())
        self.assertEqual(written, dict(mode='shadow', provider='vercel', vercel={}))
        # Every top-level key 3.29.0 accepted: it reads this file as invalid and stays off.
        self.assertTrue(set(written) - set(client.DEFAULTS) - {'env_file', 'laya', 'openrouter'})
        for block in (dict(base_url='https://x.invalid'), dict(key='TYPESAFE_API_KEY', base_url='https://x.invalid'), [], None):
            (self.state / 'jev.json').write_text(json.dumps(dict(written, vercel=block)))
            self.assertFalse(client.inspect_config(self.state)['valid'])

    def test_saved_vercel_on_uses_legacy_pair(self):
        (self.state / 'jev.json').write_text('{"provider":"vercel","mode":"on"}')
        os.environ.update(TYPESAFE_API_KEY='fixture', TYPESAFE_BASE_URL='https://legacy.invalid')
        calls = []
        def capture(endpoint, body, key, *args):
            calls.append((endpoint, key))
            return {}
        self.assertEqual(client.status(self.state)['mode'], 'on')
        self.evaluate(capture)
        self.assertEqual(calls[0], ('https://legacy.invalid/v1/systemone', 'fixture'))

    def test_complete_legacy_vercel_pair_ignores_unrelated_vercel_variables(self):
        # A setup that worked before VERCEL_* existed keeps its key and address.
        cases = [('{"provider":"vercel","mode":"on","base_url":"http://127.0.0.1:8765"}',
                  dict(TYPESAFE_API_KEY='fixture', VERCEL_API_KEY='unrelated'), 'http://127.0.0.1:8765/v1/systemone'),
                 ('{"provider":"vercel","mode":"on"}',
                  dict(TYPESAFE_API_KEY='fixture', TYPESAFE_BASE_URL='https://legacy.invalid', VERCEL_API_KEY='unrelated'),
                  'https://legacy.invalid/v1/systemone'),
                 ('{"provider":"vercel","mode":"on"}',
                  dict(TYPESAFE_API_KEY='fixture', TYPESAFE_BASE_URL='https://legacy.invalid',
                       VERCEL_BASE_URL='https://unrelated.invalid'), 'https://legacy.invalid/v1/systemone')]
        for config, env, endpoint in cases:
            with self.subTest(env=sorted(env)), patch.dict(os.environ, env, clear=True):
                (self.state / 'jev.json').write_text(config)
                calls = []
                def capture(endpoint, body, key, *args):
                    calls.append((endpoint, key))
                    return {}
                self.assertTrue(client.status(self.state)['key_present'])
                self.evaluate(capture)
                self.assertTrue(calls)
                self.assertEqual(set(calls), {(endpoint, 'fixture')})

    def test_anthropic_dispatch_sends_its_own_auth_headers(self):
        client.set_mode(self.state, 'shadow', provider='anthropic')
        os.environ['ANTHROPIC_API_KEY'] = 'fixture'
        reply = dict(stop_reason='end_turn', content=[dict(type='text', text='{"answers":[[0.1,0.2,0.7]]}')])
        with patch.object(client, '_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = json.dumps(reply).encode()
            result = self.evaluate(None)
            request = opener.return_value.open.call_args.args[0]
        self.assertFalse(result['degraded'], result)
        self.assertEqual(request.full_url, 'https://api.anthropic.com/v1/messages')
        self.assertEqual(request.get_header('X-api-key'), 'fixture')
        self.assertFalse(request.has_header('Authorization'))

    def test_user_agent_on_both_transports(self):
        for transport in (client._transport, client._google_transport):
            with self.subTest(transport=transport.__name__), patch.object(client, '_opener') as opener:
                send = opener.return_value.open
                send.return_value.__enter__.return_value.read.return_value = b'{}'
                transport('https://example.invalid', {}, 'fixture', 1)
                request = send.call_args.args[0]
                self.assertEqual(request.get_header('User-agent'), 'beyin-v3-jev/1.0')

    def test_register_and_dispatch_with_cache(self):
        with patch.dict(client.PROVIDER_SPECS):
            spec = client.ProviderSpec('fixture', 'FIXTURE_API_KEY', 'https://example.invalid/chat/completions', 'test')
            client.register_provider(spec)
            with self.assertRaises(ValueError):
                client.register_provider(spec)
            with self.assertRaises(ValueError):
                client.register_provider(spec._replace(name='duplicate'))
            for provider in ('fixture', 'openai-compatible', 'anthropic'):
                with self.subTest(provider=provider):
                    self.check_shadow(provider)

    def check_shadow(self, provider):
        opts = dict(base_url='http://127.0.0.1:8123/v1/', model='org/test') if provider == 'openai-compatible' else {}
        status = client.set_mode(self.state, 'on', provider=provider, laya=opts)
        self.assertEqual(status['mode'], 'shadow')
        self.assertEqual(client.thresholds(provider, 'test'), {'verified': False})
        calls = []
        os.environ[client.key_variable(provider)] = 'fixture-' + provider

        def send(endpoint, body, key, timeout):
            calls.append((endpoint, key))
            if provider == 'anthropic':
                return dict(stop_reason='end_turn', usage=dict(input_tokens=42, output_tokens=3),
                            content=[dict(type='text', text='{"answers":[[0.1,0.2,0.7]]}')])
            tokens = [dict(token='{"answers":['), dict(token='2', top_logprobs=[
                dict(token=str(i), logprob=math.log(p)) for i, p in enumerate([.1, .2, .7])]), dict(token=']}')]
            return dict(choices=[dict(message=dict(content='{"answers":[2]}'), finish_reason='stop',
                                      logprobs=dict(content=tokens))], usage=dict(prompt_tokens=42, completion_tokens=3))

        first = self.evaluate(send)
        self.assertFalse(first['degraded'], first)
        self.assertEqual(first['usage'], dict(input_tokens=42, output_tokens=3))
        second = self.evaluate(send)
        self.assertTrue(second['cache_hit'])
        for result in (first, second):
            self.assertEqual(result['mode'], 'shadow')
            self.assertAlmostEqual(result['scores']['one'], 1.6)
            self.assertEqual(result['calibration'], 'unverified_for_model')
        self.assertEqual(calls, [(status[provider]['endpoint'], 'fixture-' + provider)])
        rows = [json.loads(line) for line in (self.state / 'jev-calls.jsonl').read_text().splitlines()]
        self.assertEqual([row.get('provider') for row in rows[-2:]], [provider] * 2)
        if opts:
            self.assertEqual(calls[0][0], 'http://127.0.0.1:8123/v1/chat/completions')

    def test_compatible_base_url_is_https_or_loopback_http(self):
        # The key goes to this address: plain http only to loopback, never another scheme.
        os.environ['OPENAI_COMPATIBLE_API_KEY'] = 'fixture'
        for base in ('http://example.invalid/v1', 'http://sub.localhost:8123/v1',
                     'ftp://example.invalid/v1', 'file:///tmp/v1',
                     'https://example%2einvalid/v1', 'https://\uff45xample.invalid/v1'):
            with self.subTest(base=base):
                with self.assertRaises(ValueError):
                    client.set_mode(self.state, 'shadow', provider='openai-compatible',
                                    laya=dict(base_url=base, model='org/test'))
                self.assertFalse((self.state / 'jev.json').exists())
                (self.state / 'jev.json').write_text(json.dumps(
                    {'mode': 'shadow', 'provider': 'openai-compatible',
                     'openai-compatible': {'base_url': base, 'model': 'org/test'}}), encoding='utf-8')
                self.assertFalse(client.inspect_config(self.state)['valid'])
                calls = []
                result = self.evaluate(lambda *args: calls.append(args) or {})
                self.assertEqual(calls, [])
                self.assertEqual(result['network_requests'], 0)
                (self.state / 'jev.json').unlink()

    def test_a_key_in_the_address_or_model_is_neither_saved_nor_shown_nor_sent(self):
        key = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        name = 'openai-compatible'
        os.environ['OPENAI_COMPATIBLE_API_KEY'] = 'fixture'
        good = dict(base_url='https://gateway.invalid/v1/0123456789abcdef0123456789abcdef/compat', model='org/test')
        for form in (key, key.replace('sk-', '%73k%2d'), key.replace('sk-', '%2573k%252d')):
            for block in (dict(good, base_url='https://gateway.invalid/' + form + '/v1'),
                          dict(good, base_url='https://' + key + '.gateway.invalid/v1'), dict(good, model='org/' + key)):
                with self.subTest(block=block):
                    with self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                        client.set_mode(self.state, 'shadow', provider=name, laya=block)
                    self.assertFalse((self.state / 'jev.json').exists())
                    (self.state / 'jev.json').write_text(json.dumps({'mode': 'shadow', 'provider': name, name: block}))
                    calls, result = self.sent()
                    self.assertEqual((calls, result['diagnostics']), ([], ['credential_in_setting']))
                    self.assertNotIn(key[3:], json.dumps([result, client.status(self.state)]))
                    (self.state / 'jev.json').unlink()
        client.set_mode(self.state, 'shadow', provider=name, laya=good)
        self.assertEqual(len(self.sent()[0]), 1)
        # A Vercel address comes from the environment: refused the same way, before a request.
        os.environ.update(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://gateway.invalid/' + key)
        status = client.set_mode(self.state, 'shadow', provider='vercel')
        calls, result = self.sent()
        self.assertEqual((calls, result['diagnostics'], status['vercel']['endpoint']), ([], ['credential_in_setting'], None))
        self.assertNotIn(key, (self.state / 'jev-calls.jsonl').read_text())

    def test_the_value_of_a_key_variable_is_recognized_in_any_form(self):
        opaque = 'Zq81LmPx77TtVw20'  # no pattern knows it
        path = self.state / 'jev.json'
        name = 'openai-compatible'
        good = dict(base_url='https://gateway.invalid/v1', model='org/test')
        blocks = [dict(good, model=opaque), dict(good, model='org_' + opaque), dict(good, base_url='https://gateway.invalid/' + opaque),
                  dict(good, base_url='https://gateway.invalid/%5A' + opaque[1:]), dict(good, base_url='https://gateway.invalid/%255A' + opaque[1:])]
        keyfile = self.state / 'keys.env'
        keyfile.write_text('TYPESAFE_API_KEY=' + opaque + '\n')
        for source in ('environment', 'env_file'):
            for provider, block in [(name, block) for block in blocks] + [('anthropic', dict(model=opaque))]:
                saved = dict(mode='shadow')
                if source == 'env_file': saved['env_file'] = str(keyfile)
                env = {} if source == 'env_file' else {'ANTHROPIC_API_KEY': opaque}
                with self.subTest(source=source, block=block), patch.dict(os.environ, env):
                    path.write_text(json.dumps(saved))
                    with self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                        client.set_mode(self.state, provider=provider, laya=block)
                    self.assertEqual(json.loads(path.read_text()), saved)
                    # Written by hand it is not shown either.
                    path.write_text(json.dumps({**saved, 'provider': provider, provider: block}))
                    status = client.status(self.state)
                    self.assertEqual(status['config_issue'], 'credential_in_setting')
                    calls, result = self.sent()
                    self.assertEqual((calls, result['diagnostics']), ([], ['credential_in_setting']))
                    self.assertNotIn(opaque[1:], json.dumps([status, result]) + (self.state / 'jev-calls.jsonl').read_text())
                    self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
        # A chosen Vercel shows the saved top-level model.
        with patch.dict(os.environ, dict(self.OWN_ENV, VERCEL_API_KEY=opaque)):
            for model in (opaque, 'sk-' + 'abcdefghijklmnopqrstuvwxyz'):
                with self.subTest(vercel_model=model):
                    path.write_text(json.dumps(dict(mode='shadow', model=model)))
                    with self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                        client.set_mode(self.state, provider='vercel')
                    path.write_text(json.dumps(dict(mode='shadow', model=model, provider='vercel', vercel={})))
                    status = client.status(self.state)
                    self.assertEqual(status['config_issue'], 'credential_in_setting')
                    self.assertNotIn(model, json.dumps(status))
            # The address is compared as well, with the key of every provider.
            path.write_text(json.dumps(dict(mode='shadow', provider='vercel', vercel={})))
            for address in ('https://own.invalid/' + opaque, 'https://own.invalid/%5A' + opaque[1:], 'https://own.invalid/other-' + 'app-key-0123'):
                with patch.dict(os.environ, dict(VERCEL_BASE_URL=address, OPENAI_API_KEY='other-app-key-0123')):
                    calls, result = self.sent()
                    self.assertEqual((calls, result['diagnostics']), ([], ['credential_in_setting']))
                    self.assertEqual(client.status(self.state)['vercel']['missing'], ['VERCEL_BASE_URL'])
            # A TypeSafe file shows no model and keeps working as in 3.29.0.
            path.write_text(json.dumps(dict(mode='shadow', model=opaque)))
            self.assertNotIn('config_issue', client.status(self.state))
        # A short stand-in for a local server that needs no key is not a key.
        with patch.dict(os.environ, dict(OPENAI_COMPATIBLE_API_KEY='ollama')):
            path.unlink()
            client.set_mode(self.state, 'shadow', provider=name, laya=dict(good, model='ollama/llama3'))
            self.assertNotIn('config_issue', client.status(self.state))

    def test_a_key_sent_back_by_the_service_is_not_kept(self):
        def answers(body):
            return {n: dict(type='score', score=1.8) for n in body['questions']}
        known = 'Zq81LmPx77TtVw20'
        pattern = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        for key, echoed in (('short9', 'short9'), ('short9', 'x-SHORT9-y'), ('a-longer-key-0123456', 'longer-key'),
                            ('short9', known), ('short9', pattern)):
            os.environ.update(OPENROUTER_API_KEY=key, TYPESAFE_API_KEY=key, GEMINI_API_KEY=known)
            replies = (('openrouter', None, lambda body: dict(provider=echoed, answers={})),
                       ('openrouter', '~typesafe/jev-latest', lambda body: dict(
                           provider='TypeSafe', model='typesafe/jev-' + echoed, answers=answers(body))),
                       ('typesafe', None, lambda body: dict(model=echoed, answers=answers(body))))
            for number, (provider, model, reply) in enumerate(replies):
                with self.subTest(key=key, echoed=echoed, reply=number):
                    client.set_mode(self.state, 'on', provider=provider, laya=dict(model=model) if model else None)
                    result = self.evaluate(lambda endpoint, body, key, timeout: reply(body))
                    self.assertEqual(result['network_requests'], 1)
                    self.assertIsNone(result['reported_model'])
                    self.assertEqual(result.get('reported_provider'), 'TypeSafe' if number == 1 else None)
                    kept = [json.dumps(result)] + [p.read_text() for p in self.state.rglob('*') if p.is_file()]
                    self.assertNotIn(echoed.casefold(), ''.join(kept).casefold())
        # Ordinary names stay, so a wrong provider or model can still be told from the log, and a key
        # that itself starts with a vendor name does not hide the measured model.
        os.environ.update(OPENROUTER_API_KEY='typesafe/jev-1.15-key')
        client.set_mode(self.state, 'on', provider='openrouter', laya=dict(model='~typesafe/jev-latest'))
        result = self.evaluate(lambda e, body, k, t: dict(provider='DeepInfra', answers={}))
        self.assertEqual(result['reported_provider'], 'DeepInfra')
        result = self.evaluate(lambda e, body, k, t: dict(provider='TypeSafe', model='typesafe/jev-1.15-20270115', answers=answers(body)))
        self.assertEqual(result['reported_model'], 'typesafe/jev-1.15-20270115')

    def test_a_hand_written_label_is_not_logged(self):
        os.environ['TYPESAFE_API_KEY'] = 'fixture'
        (self.state / 'jev.json').write_text('{"mode":"shadow","provider":"my-own-label"}')
        self.sent()
        self.assertNotIn('my-own-label', (self.state / 'jev-calls.jsonl').read_text())

    def test_custom_protocol_checks_translated_budget_before_reading_credentials(self):
        with patch.dict(client.PROVIDER_SPECS):
            spec = client.ProviderSpec('custom', 'CUSTOM_API_KEY', 'https://example.invalid/score',
                                       'test', 'custom', encode=lambda body: {'input': 'x' * 24001},
                                       decode=lambda raw, body: raw)
            client.register_provider(spec)
            client.set_mode(self.state, 'on', provider='custom')
            self.assertIsNone(client.packages(self.state, 'question', self.cards))
            with patch.object(client, '_environment') as env:
                result = self.evaluate(None)
                env.assert_not_called()
            self.assertEqual(result['diagnostics'], ['budget_exceeded'])
            self.assertEqual(result['network_requests'], 0)

    def test_anthropic_auth(self):
        with patch.object(client, '_opener') as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{}'
            client._transport('https://example.invalid', {}, 'fixture', 1, anthropic=True)
            req = opener.return_value.open.call_args.args[0]
            self.assertEqual(req.get_header('X-api-key'), 'fixture')
            self.assertEqual(req.get_header('Anthropic-version'), '2023-06-01')
            self.assertFalse(req.has_header('Authorization'))


if __name__ == '__main__':
    unittest.main()
