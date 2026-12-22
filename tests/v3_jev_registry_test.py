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
        bound = dict(provider='vercel', vercel=dict(key='TYPESAFE_API_KEY', base_url='https://old.invalid'))
        self.assertEqual(set(client._environment(bound)), {'TYPESAFE_API_KEY'})

    def test_explicit_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'provider_unknown'):
            client.set_mode(self.state, 'on', provider='hand-written')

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

    OLD_ENV = dict(TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL='https://old.invalid')
    OWN_ENV = dict(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://own.invalid')
    OLD_CALL, OWN_CALL = ('https://old.invalid/v1/systemone', 'old'), ('https://own.invalid/v1/systemone', 'own')

    def choose_vercel(self, saved, env):
        """jev.json as `saved` (None: no file), then `--provider vercel` under `env`; the saved result."""
        path = self.state / 'jev.json'
        path.unlink(missing_ok=True)
        if saved is not None:
            path.write_text(json.dumps(saved))
        with patch.dict(os.environ, env, clear=True):
            status = client.set_mode(self.state, 'on', provider='vercel')
        return json.loads(path.read_text()), status

    def test_choosing_vercel_uses_one_complete_pair(self):
        file_3_29 = dict(mode='off', provider='vercel')
        with_address = dict(file_3_29, base_url='https://old.invalid')
        only_old_key = dict(TYPESAFE_API_KEY='old')
        for name, saved, env, expected in (
                ('old pair in the environment, no file', None, self.OLD_ENV, self.OLD_CALL),
                ('old pair in the environment', file_3_29, self.OLD_ENV, self.OLD_CALL),
                ('old pair with the saved address', with_address, only_old_key, self.OLD_CALL),
                ('an unrelated key does not replace it', file_3_29, dict(self.OLD_ENV, VERCEL_API_KEY='own'), self.OLD_CALL),
                ('nor with the saved address', with_address, dict(only_old_key, VERCEL_API_KEY='own'), self.OLD_CALL),
                ('nor does an unrelated address', file_3_29, dict(self.OLD_ENV, VERCEL_BASE_URL='https://own.invalid'), self.OLD_CALL),
                ('own pair', None, self.OWN_ENV, self.OWN_CALL),
                ('both complete: its own pair', with_address, dict(self.OLD_ENV, **self.OWN_ENV), self.OWN_CALL)):
            with self.subTest(name):
                _, status = self.choose_vercel(saved, env)
                self.assertTrue(status['key_present'])
                self.assertEqual(status['key_variable'], 'VERCEL_API_KEY' if expected is self.OWN_CALL else 'TYPESAFE_API_KEY')
                self.assertEqual(status['vercel']['endpoint'] + '/v1/systemone', expected[0])
                with patch.dict(os.environ, env, clear=True):
                    self.assertEqual(self.sent()[0], [expected])

    def test_no_later_environment_pairs_a_key_with_another_address(self):
        gateway = 'https://typesafe-gateway.invalid'
        typesafe = dict(mode='on', provider='typesafe', base_url=gateway)
        variables = dict(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://own.invalid', TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL=gateway)
        subsets = [{k: v for i, (k, v) in enumerate(variables.items()) if mask >> i & 1} for mask in range(16)]
        for name, saved, env, expected, needed in (
                ('own pair chosen over a TypeSafe setup', typesafe, self.OWN_ENV, self.OWN_CALL, set(self.OWN_ENV)),
                ('own pair chosen over a 3.29.0 bridge', dict(provider='vercel', base_url='https://old.invalid'), self.OWN_ENV,
                 self.OWN_CALL, set(self.OWN_ENV)),
                ('TypeSafe setup without a Vercel pair', typesafe, dict(TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL=gateway),
                 self.OWN_CALL, set(self.OWN_ENV)),
                ('older pair', dict(provider='vercel', base_url='https://old.invalid'), dict(TYPESAFE_API_KEY='old'),
                 self.OLD_CALL, {'TYPESAFE_API_KEY'}),
                ('older pair, key set later', dict(provider='vercel', base_url='https://old.invalid'), {},
                 self.OLD_CALL, {'TYPESAFE_API_KEY'})):
            self.choose_vercel(saved, env)
            for later in subsets:
                with self.subTest(name, later=sorted(later)), patch.dict(os.environ, later, clear=True):
                    calls, result = self.sent()
                    self.assertEqual(calls, [expected] if needed <= set(later) else [])
                    if not calls:
                        self.assertEqual(result['network_requests'], 0)
                        self.assertIn(result['diagnostics'], (['endpoint_invalid'], ['credentials_missing']))
                        status = client.status(self.state)
                        self.assertTrue(not status['key_present'] or status['vercel']['endpoint'] is None)
        # Choosing it again under the TypeSafe variables does not turn them into a Vercel pair either.
        self.choose_vercel(typesafe, {})
        again = json.loads((self.state / 'jev.json').read_text())
        written, _ = self.choose_vercel(again, dict(TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL=gateway))
        self.assertEqual(written['vercel'], {})

    def test_the_bridge_address_never_becomes_typesafes_and_survives_a_switch(self):
        saved = dict(mode='on', provider='vercel', base_url='https://old.invalid')
        path = self.state / 'jev.json'
        path.write_text(json.dumps(saved))
        with patch.dict(os.environ, dict(TYPESAFE_API_KEY='old'), clear=True):
            client.set_mode(self.state, 'on', provider='typesafe')
            self.assertEqual(self.sent()[0], [('https://api.typesafe.ai/v1/systemone', 'old')])
            self.assertNotIn('base_url', json.loads(path.read_text()))
            client.set_mode(self.state, 'on', provider='vercel')
            self.assertEqual(self.sent()[0], [self.OLD_CALL])
            # TypeSafe's own address stays TypeSafe's, whatever is chosen in between.
            path.write_text(json.dumps(dict(mode='on', base_url='https://typesafe-gateway.invalid')))
            client.set_mode(self.state, 'on', provider='vercel')
            self.assertEqual(self.sent()[0], [])
            client.set_mode(self.state, 'on', provider='typesafe')
            self.assertEqual(self.sent()[0], [('https://typesafe-gateway.invalid/v1/systemone', 'old')])

    def test_an_unusable_bridge_address_never_blocks_a_switch_or_off(self):
        for base in ('https://old%2einvalid', 'https://api.typesafe.ai/'):
            with self.subTest(base=base), patch.dict(os.environ, dict(TYPESAFE_API_KEY='old'), clear=True):
                (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', provider='vercel', base_url=base)))
                client.set_mode(self.state, 'off')
                self.assertEqual(client.set_mode(self.state, 'on', provider='typesafe')['mode'], 'on')
                self.assertEqual(self.sent()[0], [('https://api.typesafe.ai/v1/systemone', 'old')])
        # An older file that names TypeSafe's own address has no bridge to bind.
        written, status = self.choose_vercel(dict(mode='on', provider='vercel', base_url='https://api.typesafe.ai/'),
                                             dict(TYPESAFE_API_KEY='old'))
        self.assertEqual((written['vercel'], status['vercel']['endpoint']), ({}, None))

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
            with self.subTest(base=ascii(base), bound=True), patch.dict(os.environ, dict(TYPESAFE_API_KEY='old'), clear=True):
                (self.state / 'jev.json').write_text(json.dumps(dict(
                    mode='shadow', provider='vercel', vercel=dict(key='TYPESAFE_API_KEY', base_url=base))))
                calls, result = self.sent()
                self.assertEqual((calls, result['diagnostics']), ([], ['endpoint_invalid']))
                self.assertFalse(client.inspect_config(self.state)['valid'])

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
        for block in (dict(base_url='https://x.invalid'), dict(key='TYPESAFE_API_KEY'), [], None,
                      dict(key='GEMINI_API_KEY', base_url='https://x.invalid'), dict(key='TYPESAFE_API_KEY', base_url=7),
                      dict(key='TYPESAFE_API_KEY', base_url='https://x.invalid', model='m')):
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
