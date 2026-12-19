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
            self.assertEqual(set(client._environment(dict(provider=name))), {client.key_variable(name)})

    def test_explicit_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'provider_unknown'):
            client.set_mode(self.state, 'on', provider='hand-written')

    def test_vercel_never_sends_credentials_to_default_typesafe_endpoint(self):
        os.environ.update(VERCEL_API_KEY='fixture', TYPESAFE_BASE_URL='https://wrong.invalid')
        self.assertEqual(client.set_mode(self.state, 'on', provider='vercel')['mode'], 'on')
        result = self.evaluate(None)
        self.assertEqual(result['network_requests'], 0)
        self.assertIn('endpoint_invalid', result['diagnostics'])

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
        if opts:
            self.assertEqual(calls[0][0], 'http://127.0.0.1:8123/v1/chat/completions')

    def test_compatible_base_url_is_https_or_loopback_http(self):
        # The key goes to this address: plain http only to loopback, never another scheme.
        os.environ['OPENAI_COMPATIBLE_API_KEY'] = 'fixture'
        for base in ('http://example.invalid/v1', 'http://sub.localhost:8123/v1',
                     'ftp://example.invalid/v1', 'file:///tmp/v1'):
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
