"""Exercise provider registrations through the same dispatch and cache as the CLI."""
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from v3_in_process import run_here
from v3_jev_openrouter_test import CLI, CommandCase, client, load_module
from v3_package_helpers import ROOT, run_python

class RegistryTest(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.cards = [dict(id='one', title='Sample', statement='Example', scope='user', domains=['all'])]

    def evaluate(self, transport):
        return client.evaluate(self.state, 'question', self.cards, transport=transport)

    def test_isolated_keys(self):
        names = {client.key_variable(p) for p in client.PROVIDERS}
        self.assertEqual(len(names), len(client.PROVIDERS))
        os.environ.update({name: 'fixture' for name in names})
        for name in client.PROVIDERS:
            self.assertEqual(set(client._environment({'provider': name, name: {}})), {client.key_variable(name)})

    def test_the_setting_is_saved_with_the_shared_windows_retry(self):
        # A hook that is reading jev.json must not make `jev off` fail and leave the advisor on.
        client.set_mode(self.state, 'off')
        before = (self.state / 'jev.json').read_bytes()
        with patch.object(os, 'replace', side_effect=PermissionError(13, 'busy')), self.assertRaises(PermissionError):
            client.set_mode(self.state, 'on')
        self.assertEqual([p.name for p in self.state.iterdir()], ['jev.json'])  # no temporary file stays behind
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)

    def sent(self):
        calls = []
        result = self.evaluate(lambda endpoint, body, key, timeout: calls.append((endpoint, key)) or {})
        return calls, result

    def test_a_name_saved_before_its_provider_existed_is_not_a_choice(self):
        # 3.29.0 sent any unknown label to TypeSafe; the update must not send it to the new service.
        for provider in set(client.PROVIDERS) - set(client.NAMES_BEFORE_BLOCKS):
            saved = dict(mode='shadow', provider=provider, base_url='http://127.0.0.1:9000', features=['context'])
            env = {client.key_variable(provider): 'other-app', 'TYPESAFE_API_KEY': 'fixture'}
            with self.subTest(provider=provider), patch.dict(os.environ, env):
                self.save(saved)
                self.assertEqual(self.sent()[0], [])
                status = client.status(self.state)
                self.assertEqual((status['mode'], status['config_issue']), ('off', 'provider_not_chosen'))
                for command in (dict(mode='on'), dict(enable=['auto_context'])):
                    with self.assertRaisesRegex(ValueError, 'provider_not_chosen'):
                        client.set_mode(self.state, **command)
                self.assertEqual(self.saved(), saved)
                self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
                self.assertTrue(client.status(self.state)['config_valid'])
                self.assertNotIn(provider, self.saved())
                with self.assertRaisesRegex(ValueError, 'provider_not_chosen'):
                    client.set_mode(self.state, 'on')
                options = dict(base_url='https://chosen.invalid/v1', model='m') if provider == 'openai-compatible' else None
                client.set_mode(self.state, 'shadow', provider=provider, laya=options)
                (_, key), = self.sent()[0]
                self.assertEqual(key, 'other-app')

    OWN_ENV = dict(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://own.invalid')
    OWN_CALL = ('https://own.invalid/v1/systemone', 'own')

    def environments(self):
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
                    status = client.set_mode(self.state, 'on', provider='vercel')
                    self.assertEqual(status['key_present'], 'VERCEL_API_KEY' in chosen_in)
                self.assertEqual(self.saved(), dict(before or {}, mode='on', provider='vercel', vercel={}))
            # All choices wrote the same file. Try each subsequent environment once.
            for later in self.environments():
                with self.subTest(before=before, later=sorted(later)), \
                        patch.dict(os.environ, later, clear=True):
                    missing = [name for name in self.OWN_ENV if name not in later]
                    calls, result = self.sent()
                    self.assertEqual(calls, [] if missing else [self.OWN_CALL])
                    status = client.status(self.state)
                    self.assertEqual((status['vercel']['missing'], status['key_variable']), (missing, 'VERCEL_API_KEY'))
                    if missing:
                        self.assertEqual(result['network_requests'], 0)
                        reason = 'endpoint_invalid' if 'VERCEL_BASE_URL' in missing else 'credentials_missing'
                        self.assertIn(reason, result['diagnostics'])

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

    def test_legacy_vercel_pairs_keep_their_destination_across_mode_changes(self):
        old_url = 'https://old.invalid'
        local = 'http://127.0.0.1:8765'
        for saved_url, env_url, expected in [(None, None, 'https://api.typesafe.ai'), (old_url, None, old_url),
                                              (None, old_url, old_url), (local, None, local)]:
            for env in self.environments():
                env.pop('TYPESAFE_BASE_URL', None)
                if env_url:
                    env['TYPESAFE_BASE_URL'] = env_url
                saved = dict(mode='on', provider='vercel')
                if saved_url:
                    saved['base_url'] = saved_url
                with self.subTest(saved=saved, variables=sorted(env)), patch.dict(os.environ, env, clear=True):
                    self.save(saved)
                    keyed = 'TYPESAFE_API_KEY' in env
                    for mode in ('on', 'shadow'):
                        if mode == 'shadow':
                            client.set_mode(self.state, 'off')
                            client.set_mode(self.state, mode)
                        self.assertEqual(client.status(self.state)['mode'], mode)
                        self.assertEqual(self.sent()[0], [(expected + '/v1/systemone', 'old')] if keyed else [])
                        self.assertEqual(client.status(self.state)['key_present'], keyed)
                        self.assertNotIn('vercel', self.saved())

    def test_choosing_vercel_saves_a_block_older_releases_reject(self):
        client.set_mode(self.state, 'shadow', provider='vercel')
        written = self.saved()
        self.assertEqual(written, dict(mode='shadow', provider='vercel', vercel={}))
        # Every top-level key 3.29.0 accepted: it reads this file as invalid and stays off.
        self.assertTrue(set(written) - set(client.DEFAULTS) - {'env_file', 'laya', 'openrouter'})
        for block in (dict(base_url='https://x.invalid'), dict(key='TYPESAFE_API_KEY', base_url='https://x.invalid'), [], None):
            (self.state / 'jev.json').write_text(json.dumps(dict(written, vercel=block)))
            self.assertFalse(client.inspect_config(self.state)['valid'])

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
        self.assertEqual(request.get_header('Anthropic-version'), '2023-06-01')

    def test_user_agent_on_both_transports(self):
        # #1548 Cloudflare blocks urllib's default. The product name must carry no user data.
        from v3_jev_google_test import wire
        for transport in (client._transport, client._google_transport):
            request = wire(transport, 'https://example.invalid', {}, 'fixture', 1)
            self.assertEqual(request['headers']['user-agent'], 'beyin-v3-jev/1.0')
            if transport == client._transport:
                self.assertEqual(request['headers']['authorization'], 'Bearer fixture')

    def test_register_and_dispatch_with_cache(self):
        parser = load_module(CLI).parser()
        with patch.dict(client.PROVIDER_SPECS):
            spec = client.ProviderSpec('fixture', 'FIXTURE_API_KEY', 'https://example.invalid/chat/completions', 'test')
            client.register_provider(spec)
            parsed = parser.parse_args(['--vault', str(self.state), 'jev', 'shadow', '--provider', 'fixture'])
            self.assertEqual(parsed.provider, 'fixture')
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
                self.assertEqual((calls, result['network_requests']), ([], 0))
                (self.state / 'jev.json').unlink()

    def test_provider_tokens_in_settings(self):
        for name, token in (
            ("groq", "gsk_" + "A1b2" * 13),
            ("xai", "xai-" + "Cd34" * 20),
            ("replicate", "r8_" + "Ef56" * 9 + "x"),
            ("nvidia", "nvapi-" + "Gh78" * 16),
            ("docker", "dckr_pat_" + "Ij90" * 6 + "abc"),
            ("supabase", "sbp_" + "ab12" * 10),
            ("google_oauth", "ya29." + "Kl34Mn56Op78Qr90"),
        ):
            # quote(..., safe='') leaves every character of these tokens unchanged.
            for value in (token, f'%{ord(token[0]):02x}' + token[1:]):
                with self.subTest(provider=name, encoded=value != token), self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                    client._refuse_credential('https://example.invalid/' + value)
        with self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
            client._refuse_credential('gsk_\u200b' + 'A1b2' * 13)
        for safe in ('https://api.example.invalid/v1', 'xai-grok-4', 'xai-sdk', 'gsk_short',
                     'nvapi-short', 'sbp_short', 'model-ornek-2026'):
            client._refuse_credential(safe)

    def test_off_works_when_a_saved_setting_holds_a_key(self):
        # `jev off` works on any file: a key-shaped saved setting is still refused, not shown, not sent.
        key = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        name = 'openai-compatible'
        saved_files = [
            dict(mode='on', provider='anthropic', anthropic=dict(model=key)),
            dict(mode='shadow', provider=name, **{name: dict(base_url='https://gateway.invalid/v1', model='org/' + key)}),
            dict(mode='shadow', provider=name, **{name: dict(base_url='https://gateway.invalid/' + key + '/v1', model='org/test')}),
            dict(mode='on', provider='vercel', vercel={}, model=key),
        ]
        for saved in saved_files:
            with self.subTest(saved=saved), patch.dict(os.environ, self.OWN_ENV):
                self.save(saved)
                self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
                self.assertEqual(self.saved(), dict(saved, mode='off'))
                status = client.status(self.state)
                self.assertEqual((status['mode'], status['config_issue']), ('off', 'credential_in_setting'))
                self.assertNotIn(key[3:], json.dumps(status))
                calls, result = self.sent()
                self.assertEqual((calls, result['diagnostics'], result['network_requests']),
                                 ([], ['credential_in_setting'], 0))
                # Choosing a provider or turning it on still refuses the key-shaped setting.
                with self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                    client.set_mode(self.state, 'on')
                self.assertEqual(self.saved(), dict(saved, mode='off'))

    def test_off_works_when_openai_compatible_base_url_is_invalid_or_holds_key(self):
        for bad_url in (
            'https://gateway.invalid/v1?api_key=sk-abcdefghijklmnopqrstuvwxyz',
            'https://sk-abcdefghijklmnopqrstuvwxyz@gateway.invalid/v1',
            'http://example.invalid/v1',
        ):
            with self.subTest(base_url=bad_url), patch.dict(os.environ, self.OWN_ENV):
                saved = {
                    'mode': 'shadow',
                    'provider': 'openai-compatible',
                    'openai-compatible': {'model': 'org/test', 'base_url': bad_url},
                }
                self.save(saved)
                self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
                self.assertEqual(self.saved()['mode'], 'off')
                with self.assertRaisesRegex(ValueError, 'endpoint_invalid'):
                    client.set_mode(self.state, 'shadow')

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
            self.assertEqual((result['diagnostics'], result['network_requests']), (['budget_exceeded'], 0))

class ProviderCommandTest(CommandCase):
    def cli(self, *arguments, keys=(), **options):
        return super().cli(*arguments, **{name: 'SYNTHETIC_' + name + '_MARKER' for name in keys}, **options)

    def test_help_tracks_providers_and_unknown_names_fail_before_writing(self):
        help_text = self.cli('--help', run=run_python).stdout.decode()
        for provider in client.PROVIDERS:
            self.assertIn(provider, help_text)
        self.assertEqual(self.cli('shadow', '--provider', 'not-a-provider', run=run_python).returncode, 2)
        self.assertFalse((self.state / 'jev.json').exists())

    def test_keys_do_not_select_or_replace_a_provider(self):
        names = [client.key_variable(p) for p in ('anthropic', 'openai-compatible', 'openai')]
        result = self.ok('shadow', keys=names)
        self.assertEqual(result['provider'], 'typesafe')
        self.assertFalse(result['key_present'])
        other = self.ok('shadow', '--provider', 'anthropic', keys=names[1:])
        self.assertFalse(other['key_present'])
        self.assertIn(names[0], other['warning'])
        saved = self.ok('status', keys=names[:1])
        self.assertEqual(saved['provider'], 'anthropic')
        self.assertTrue(saved['key_present'])
        self.assertIn('shadow', saved['calibration_notice'])

    def test_a_missing_key_is_named(self):
        for provider, variable in (('google', 'GEMINI_API_KEY'), ('openai', 'OPENAI_API_KEY')):
            self.assertIn(variable, self.ok('shadow', '--provider', provider)['warning'], provider)
        vercel = self.ok('shadow', '--provider', 'vercel')
        self.assertIn('VERCEL_API_KEY', vercel['warning'])
        self.assertNotIn('TYPESAFE_API_KEY', self.human(vercel))

    def test_vercel_output_names_the_variables_and_the_address_in_use(self):
        missing = self.ok('shadow', '--provider', 'vercel', keys=['VERCEL_API_KEY', 'TYPESAFE_API_KEY'])
        self.assertIn('VERCEL_BASE_URL', missing['warning'])
        self.assertNotIn('provider_notice', missing)
        self.assertNotIn('VERCEL_API_KEY,', missing['warning'])
        for command, shown in (('jev', missing), ('doctor', {'jev': missing})):
            self.assertIn('kullanilamaz: VERCEL_BASE_URL.', self.human(shown, command).replace('ı', 'i'))
        self.env['VERCEL_BASE_URL'] = 'https://bridge.invalid/private-path'
        ready = self.ok('status', keys=['VERCEL_API_KEY'])
        self.assertNotIn('warning', ready)
        self.assertIn('https://bridge.invalid,', ready['provider_notice'])
        self.assertNotIn('private-path', json.dumps(ready) + self.human(ready))
        self.assertIn('Anahtar (VERCEL_API_KEY): var', self.human(ready))
        (self.state / 'jev.json').write_text('{"mode":"shadow","provider":"vercel"}')
        saved = self.ok('status', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY'])
        self.assertEqual((saved['key_variable'], saved['key_present']), ('TYPESAFE_API_KEY', True))
        self.assertIn('api.typesafe.ai', saved['provider_notice'])
        self.assertIn('Anahtar (TYPESAFE_API_KEY): var', self.human(saved))
        del self.env['VERCEL_BASE_URL']
        refused = self.refused('on', '--provider', 'vercel', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY'])
        self.assertEqual(refused['message'], 'vercel_pair_missing')
        self.assertIn('kullanilamaz: VERCEL_BASE_URL.', refused['hint'])
        self.assertIn('Hicbir sey degismedi', refused['hint'])

    def test_a_name_from_an_older_file_is_explained_with_the_next_step(self):
        self.state.mkdir()
        (self.state / 'jev.json').write_text('{"mode":"on","provider":"google"}')
        status = self.ok('status', keys=['GEMINI_API_KEY'])
        self.assertEqual(status['mode'], 'off')
        self.assertIn('--provider <ad>', self.human(status))
        self.assertNotIn('bozuk', self.human(status))
        self.assertIn('jev shadow --provider <ad>', self.human({'jev': status}, 'doctor'))
        refused = self.refused('on', keys=['GEMINI_API_KEY'])
        self.assertEqual(refused['message'], 'provider_not_chosen')
        self.assertIn('--provider', refused['hint'])
        self.assertIn('Anahtar: yok', self.human(self.ok('off')))

    def test_a_key_written_into_the_file_is_named_but_not_shown(self):
        self.state.mkdir()
        self.env['ANTHROPIC_API_KEY'] = 'SYNTHETIC_ANTHROPIC_API_KEY_MARKER'
        for model in (self.env['ANTHROPIC_API_KEY'], 'sk-' + 'abcdefghijklmnopqrstuvwxyz'):
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', provider='anthropic', anthropic=dict(model=model))))
            result = self.cli('status')
            self.assertNotIn(model.encode(), result.stdout + result.stderr)
            status = json.loads(result.stdout)
            for command, shown in (('jev', status), ('doctor', {'jev': status})):
                self.assertIn('bir anahtar var', self.human(shown, command))

    def test_a_key_typed_as_the_model_is_never_repeated(self):
        known = 'ab/cdefgh12-ijkl3456'  # the shape of a model name, but the value of a key variable
        self.env['GEMINI_API_KEY'] = known
        for model in ('sk-' + 'abcdefghijklmnopqrstuvwxyz', 'Zq81LmPx77TtVw20', 'org/Zq81LmPx77TtVw20', 'gpt-4o', known):
            for provider in ('openai', 'google', 'openrouter', 'typesafe', 'laya'):
                with self.subTest(model=model, provider=provider):
                    result = self.cli('shadow', '--provider', provider, '--model', model)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(model.encode(), result.stdout + result.stderr)
                    self.assertIn(b'value not repeated', result.stderr)
        self.assertFalse((self.state / 'jev.json').exists())
        shown = self.cli('shadow', '--provider', 'google', '--model', 'openai/gpt-5')
        self.assertEqual(shown.returncode, 2)
        self.assertIn(b"'openai/gpt-5'", shown.stderr)

    def test_a_key_typed_anywhere_else_is_never_repeated(self):
        key = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        for arguments, said in (
                (('jev', 'shadow', '--key', key), '--key'), (('jev', 'shadow', '--api-key=' + key), '--api-key'),
                (('jev', 'shadow', key), 'unrecognized'), (('jev', 'shadow', '--provider', key), '--provider'),
                (('jev', key), 'argument mode'), (('jev', 'shadow', '--check=' + key), '--check'),
                (('jev', 'shadow', '--enable', key), '--enable'),
                (('--json', 'jev', 'shadow', '--key', key), '--key')):
            with self.subTest(arguments=arguments):
                result = run_here(CLI, ['--vault', self.vault, '--state', self.state, *arguments], ROOT, self.env)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(key.encode(), result.stdout + result.stderr)
                self.assertIn(said.encode(), result.stdout + result.stderr)

    def test_compatible_service_saves_model_and_never_uses_openai_credentials(self):
        provider = 'openai-compatible'
        base = 'https://example.invalid/v1'
        result = self.ok('shadow', '--base-url', base, '--model', 'org/model-v1', '--provider', provider,
                         keys=['OPENAI_API_KEY'])
        self.assertEqual(result[provider]['model'], 'org/model-v1')
        self.assertIn(base, result['provider_notice'])
        self.assertFalse(result['key_present'])
        key = client.key_variable(provider)
        saved = self.ok('shadow', '--model', 'org/model-v2', keys=[key])
        self.assertTrue(saved['key_present'])
        self.assertEqual(saved[provider]['model'], 'org/model-v2')
        for part in (provider, key, base, 'org/model-v2', 'ölçülmedi'):
            self.assertIn(part, self.human(saved))
        self.refused('shadow', '--provider', provider, '--base-url', 'https://user@example.invalid/v1')
        secret = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        refused = self.refused('shadow', '--provider', provider, '--base-url', base + '/' + secret)
        self.assertNotIn(secret, json.dumps(refused))
        self.assertIn('ortam değişkenine', refused['hint'])

if __name__ == '__main__':
    unittest.main()
