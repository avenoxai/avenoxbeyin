"""Exercise provider registrations through the same dispatch and cache as the CLI."""
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

from v3_package_helpers import ROOT

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client

COMPATIBLE = 'openai-compatible'
OPAQUE = 'Zq81LmPx77TtVw20'  # a key that no pattern knows
PATTERN_KEY = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'


class RegistryCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.path = self.state / 'jev.json'
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.cards = [dict(id='one', title='Sample', statement='Example', scope='user', domains=['all'])]

    def environ(self, env):
        return patch.dict(os.environ, env, clear=True)

    def save(self, config):
        self.path.write_text(json.dumps(config), encoding='utf-8')

    def saved(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def log(self):
        return (self.state / 'jev-calls.jsonl').read_text(encoding='utf-8')

    def evaluate(self, transport):
        return client.evaluate(self.state, 'question', self.cards, transport=transport)

    def sent(self):
        calls = []
        result = self.evaluate(lambda endpoint, body, key, timeout: calls.append((endpoint, key)) or {})
        return calls, result

    def assert_refused(self, code, *args, **options):
        with self.assertRaisesRegex(ValueError, '^' + code + '$') as refused:
            client.set_mode(self.state, *args, **options)
        return refused.exception

    def assert_key_in_setting(self):
        """A saved file that holds a key: no request, and neither result nor status shows it."""
        calls, result = self.sent()
        self.assertEqual((calls, result['diagnostics']), ([], ['credential_in_setting']))
        status = client.status(self.state)
        self.assertEqual(status['config_issue'], 'credential_in_setting')
        return json.dumps([result, status]) + self.log()


class RegistryTest(RegistryCase):
    def test_isolated_keys(self):
        names = {client.key_variable(p) for p in client.PROVIDERS}
        self.assertEqual(len(names), 8)
        os.environ.update({name: 'fixture' for name in names})
        for name in client.PROVIDERS:
            # The block is what set_mode saves for a chosen provider.
            self.assertEqual(set(client._environment({'provider': name, name: {}})), {client.key_variable(name)})

    def test_explicit_unknown_provider_is_rejected(self):
        self.assert_refused('provider_unknown', 'on', provider='hand-written')

    def test_the_setting_is_saved_with_the_shared_windows_retry(self):
        # A hook that is reading jev.json must not make `jev off` fail and leave the advisor on.
        import beyin_v3_sync  # noqa: F401  (set_mode finds the retry there)
        client.set_mode(self.state, 'on')
        with patch.object(os, 'replace', wraps=os.replace) as replace:
            client.set_mode(self.state, 'off')
        self.assertEqual(Path(replace.call_args.args[1]), self.path)
        self.assertEqual(client.load_config(self.state)['mode'], 'off')
        before = self.path.read_bytes()
        with patch.object(os, 'replace', side_effect=PermissionError(13, 'busy')), self.assertRaises(PermissionError):
            client.set_mode(self.state, 'on')
        self.assertEqual([p.name for p in self.state.iterdir()], ['jev.json'])  # no temporary file stays behind
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_name_saved_before_its_provider_existed_is_not_a_choice(self):
        # 3.29.0 sent any unknown label to TypeSafe; the update must not send it to the new service.
        for provider in set(client.PROVIDERS) - set(client.NAMES_BEFORE_BLOCKS):
            saved = dict(mode='shadow', provider=provider, base_url='http://127.0.0.1:9000', features=['context'])
            env = {client.key_variable(provider): 'other-app', 'TYPESAFE_API_KEY': 'fixture'}
            with self.subTest(provider=provider), self.environ(env):
                self.save(saved)
                self.assertEqual(self.sent()[0], [])
                status = client.status(self.state)
                self.assertEqual((status['mode'], status['config_issue']), ('off', 'provider_not_chosen'))
                self.assert_refused('provider_not_chosen', mode='on')
                self.assert_refused('provider_not_chosen', enable=['auto_context'])
                self.assertEqual(self.saved(), saved)
                # Off always works, still saves no choice, and on asks again.
                self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
                self.assertTrue(client.status(self.state)['config_valid'])
                self.assertNotIn(provider, self.saved())
                self.assert_refused('provider_not_chosen', 'on')
                options = dict(base_url='https://chosen.invalid/v1', model='m') if provider == COMPATIBLE else None
                client.set_mode(self.state, 'shadow', provider=provider, laya=options)
                (_, key), = self.sent()[0]
                self.assertEqual(key, 'other-app')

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
        self.assertEqual(request.get_header('Anthropic-version'), '2023-06-01')
        self.assertFalse(request.has_header('Authorization'))

    def test_user_agent_on_both_transports(self):
        for transport in (client._transport, client._google_transport):
            with self.subTest(transport=transport.__name__), patch.object(client, '_opener') as opener:
                send = opener.return_value.open
                send.return_value.__enter__.return_value.read.return_value = b'{}'
                transport('https://example.invalid', {}, 'fixture', 1)
                self.assertEqual(send.call_args.args[0].get_header('User-agent'), 'beyin-v3-jev/1.0')

    def test_register_and_dispatch_with_cache(self):
        with patch.dict(client.PROVIDER_SPECS):
            spec = client.ProviderSpec('fixture', 'FIXTURE_API_KEY', 'https://example.invalid/chat/completions', 'test')
            client.register_provider(spec)
            for taken in (spec, spec._replace(name='duplicate')):
                with self.assertRaises(ValueError):
                    client.register_provider(taken)
            for provider in ('fixture', COMPATIBLE, 'anthropic'):
                with self.subTest(provider=provider):
                    self.check_shadow(provider)

    def check_shadow(self, provider):
        opts = dict(base_url='http://127.0.0.1:8123/v1/', model='org/test') if provider == COMPATIBLE else {}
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
            return dict(usage=dict(prompt_tokens=42, completion_tokens=3), choices=[dict(
                message=dict(content='{"answers":[2]}'), finish_reason='stop', logprobs=dict(content=tokens))])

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
        rows = [json.loads(line) for line in self.log().splitlines()]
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
                self.path.unlink(missing_ok=True)
                block = dict(base_url=base, model='org/test')
                with self.assertRaises(ValueError):
                    client.set_mode(self.state, 'shadow', provider=COMPATIBLE, laya=block)
                self.assertFalse(self.path.exists())
                self.save({'mode': 'shadow', 'provider': COMPATIBLE, COMPATIBLE: block})
                self.assertFalse(client.inspect_config(self.state)['valid'])
                calls, result = self.sent()
                self.assertEqual((calls, result['network_requests']), ([], 0))

    def test_a_hand_written_label_is_not_logged(self):
        os.environ['TYPESAFE_API_KEY'] = 'fixture'
        self.save(dict(mode='shadow', provider='my-own-label'))
        self.sent()
        self.assertNotIn('my-own-label', self.log())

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


class VercelTest(RegistryCase):
    """The key and the address of a chosen Vercel are one pair; an older file keeps its TypeSafe pair."""

    OWN_ENV = dict(VERCEL_API_KEY='own', VERCEL_BASE_URL='https://own.invalid')
    OWN_CALL = ('https://own.invalid/v1/systemone', 'own')
    TYPESAFE = 'https://api.typesafe.ai/v1/systemone'

    def environments(self):
        """Every combination of Vercel's and TypeSafe's variables."""
        variables = dict(self.OWN_ENV, TYPESAFE_API_KEY='old', TYPESAFE_BASE_URL='https://gateway-b.invalid')
        return [{k: v for i, (k, v) in enumerate(variables.items()) if mask >> i & 1} for mask in range(16)]

    def test_a_chosen_vercel_sends_only_with_its_own_pair(self):
        gateway = dict(base_url='https://gateway-a.invalid')
        for before in (None, dict(gateway, mode='on'), dict(gateway, mode='on', provider='openrouter'),
                       dict(gateway, mode='on', provider='vercel', vercel={})):
            for chosen_in in self.environments():
                self.path.unlink(missing_ok=True)
                if before:
                    self.save(before)
                with self.environ(chosen_in):
                    client.set_mode(self.state, 'on', provider='vercel')
                self.assertEqual(self.saved(), dict(before or {}, mode='on', provider='vercel', vercel={}))
            # The file is the same whatever the environment of the choice was, so one of them is enough here.
            for later in self.environments():
                with self.subTest(before=before, later=sorted(later)), self.environ(later):
                    missing = [name for name in self.OWN_ENV if name not in later]
                    calls, result = self.sent()
                    self.assertEqual(calls, [] if missing else [self.OWN_CALL])
                    status = client.status(self.state)
                    self.assertEqual((status['vercel']['missing'], status['key_variable']), (missing, 'VERCEL_API_KEY'))
                    self.assertEqual(status['key_present'], 'VERCEL_API_KEY' in later)
                    if missing:
                        self.assertEqual(result['network_requests'], 0)
                        reason = 'endpoint_invalid' if 'VERCEL_BASE_URL' in missing else 'credentials_missing'
                        self.assertEqual(result['diagnostics'], [reason])

    def test_an_older_vercel_file_is_replaced_only_by_the_complete_pair(self):
        for before in (dict(mode='on', provider='vercel'),
                       dict(mode='on', provider='vercel', base_url='https://gateway-a.invalid')):
            for env in self.environments() + [dict(self.OWN_ENV, VERCEL_BASE_URL='https://api.typesafe.ai'),
                                              dict(self.OWN_ENV, VERCEL_BASE_URL='https://own%2einvalid')]:
                with self.subTest(before=before, env=env), self.environ(env):
                    self.save(before)
                    original = self.path.read_bytes()
                    working = self.sent()[0]
                    if env.items() >= self.OWN_ENV.items():
                        client.set_mode(self.state, provider='vercel')
                        self.assertEqual(self.saved(), dict(mode='on', provider='vercel', vercel={}))
                        self.assertEqual(self.sent()[0], [self.OWN_CALL])
                        continue
                    for mode in ('on', 'shadow', 'off'):
                        refused = self.assert_refused('vercel_pair_missing', mode, provider='vercel')
                    named = refused.beyin_hint.partition('. ')[0]
                    self.assertEqual([name for name in self.OWN_ENV if name in named],
                                     [name for name, value in self.OWN_ENV.items() if env.get(name) != value])
                    self.assertEqual(self.path.read_bytes(), original)
                    self.assertEqual(self.sent()[0], working)

    def test_leaving_an_older_vercel_file_hands_its_address_to_nobody(self):
        older = dict(mode='on', provider='vercel', base_url='https://gateway-a.invalid')
        os.environ.update(TYPESAFE_API_KEY='old')
        self.save(older)
        client.set_mode(self.state, provider='typesafe')
        self.assertEqual(self.sent()[0], [(self.TYPESAFE, 'old')])
        # Away and back with an address that only the environment names: neither address gets anything.
        os.environ.update(TYPESAFE_BASE_URL='https://gateway-b.invalid')
        self.save(older)
        client.set_mode(self.state, provider='openrouter')
        client.set_mode(self.state, provider='vercel')
        self.assertEqual(self.sent()[0], [])
        self.assertEqual(client.status(self.state)['vercel']['missing'], list(self.OWN_ENV))

    def test_no_spelling_of_the_typesafe_host_gets_the_vercel_key(self):
        # urllib or the name lookup turns each of these into api.typesafe.ai.
        self.save(dict(mode='shadow', provider='vercel', vercel={}))
        for base in ('https://api.typesafe.ai', 'https://API.TypeSafe.ai/v1', 'https://api.typesafe.ai.',
                     'https://api.typesafe.ai:443', 'https://api%2etypesafe.ai', 'https://api.typesafe.ai%3a443',
                     'https://%61pi.typesafe.ai', 'https://\uff41pi.typesafe.ai', 'https://api\u3002typesafe\u3002ai'):
            with self.subTest(base=ascii(base)), self.environ(dict(self.OWN_ENV, VERCEL_BASE_URL=base)):
                calls, result = self.sent()
                self.assertEqual(calls, [])
                self.assertIn('endpoint_invalid', result['diagnostics'])
                self.assertIsNone(client.status(self.state)['vercel']['endpoint'])

    def test_an_older_vercel_file_keeps_its_destination(self):
        # A setup that worked before VERCEL_* existed keeps its key and address, whatever those now hold.
        old, old_url = dict(TYPESAFE_API_KEY='old'), dict(TYPESAFE_BASE_URL='https://old.invalid')
        there = [('https://old.invalid/v1/systemone', 'old')]
        for config, env, expected in (
                ({}, old, [(self.TYPESAFE, 'old')]),
                (dict(base_url='https://old.invalid'), old, there),
                (dict(base_url='http://127.0.0.1:8765'), old, [('http://127.0.0.1:8765/v1/systemone', 'old')]),
                ({}, dict(old, **old_url), there),
                ({}, {}, [])):
            for unrelated in ({}, dict(VERCEL_API_KEY='own'), dict(VERCEL_BASE_URL='https://own.invalid'),
                              self.OWN_ENV):
                for mode in ('on', 'shadow'):
                    with self.subTest(config=config, env=env, unrelated=sorted(unrelated), mode=mode), \
                            self.environ(dict(env, **unrelated)):
                        self.save(dict(config, mode=mode, provider='vercel'))
                        self.assertEqual(self.sent()[0], expected)
                        client.set_mode(self.state, 'off')
                        client.set_mode(self.state, mode)
                        self.assertEqual(self.sent()[0], expected)
                        status = client.status(self.state)
                        self.assertEqual((status['mode'], status['key_present']), (mode, bool(env)))
                        self.assertNotIn('vercel', self.saved())

    def test_choosing_vercel_saves_a_block_older_releases_reject(self):
        client.set_mode(self.state, 'shadow', provider='vercel')
        written = self.saved()
        self.assertEqual(written, dict(mode='shadow', provider='vercel', vercel={}))
        # Every top-level key 3.29.0 accepted: it reads this file as invalid and stays off.
        self.assertTrue(set(written) - set(client.DEFAULTS) - {'env_file', 'laya', 'openrouter'})
        for block in (dict(base_url='https://x.invalid'), dict(key='TYPESAFE_API_KEY', base_url='https://x.invalid'),
                      [], None):
            self.save(dict(written, vercel=block))
            self.assertFalse(client.inspect_config(self.state)['valid'])


class KeyInSettingTest(RegistryCase):
    """A key pasted as an address or a model is neither saved nor shown nor sent."""

    good = dict(base_url='https://gateway.invalid/v1/0123456789abcdef0123456789abcdef/compat', model='org/test')

    def test_a_known_form_of_key_in_the_address_or_model(self):
        key = PATTERN_KEY
        os.environ['OPENAI_COMPATIBLE_API_KEY'] = 'fixture'
        client.set_mode(self.state, 'shadow', provider=COMPATIBLE, laya=self.good)
        self.assertEqual(len(self.sent()[0]), 1)
        for form in (key, key.replace('sk-', '%73k%2d'), key.replace('sk-', '%2573k%252d')):
            for block in (dict(self.good, base_url='https://gateway.invalid/' + form + '/v1'),
                          dict(self.good, base_url='https://' + key + '.gateway.invalid/v1'),
                          dict(self.good, model='org/' + key)):
                with self.subTest(block=block):
                    self.path.unlink(missing_ok=True)
                    self.assert_refused('credential_in_setting', 'shadow', provider=COMPATIBLE, laya=block)
                    self.assertFalse(self.path.exists())
                    self.save({'mode': 'shadow', 'provider': COMPATIBLE, COMPATIBLE: block})
                    self.assertNotIn(key[3:], self.assert_key_in_setting())

    def test_the_value_of_a_key_variable_is_recognized_in_any_form(self):
        site = 'https://gateway.invalid/'
        blocks = [(COMPATIBLE, dict(self.good, **change)) for change in (
            dict(model=OPAQUE), dict(model='org_' + OPAQUE), dict(base_url=site + OPAQUE),
            dict(base_url=site + '%5A' + OPAQUE[1:]), dict(base_url=site + '%255A' + OPAQUE[1:]))]
        keyfile = self.state / 'keys.env'
        keyfile.write_text('TYPESAFE_API_KEY=' + OPAQUE + '\n')
        for saved, env in ((dict(mode='shadow'), {'ANTHROPIC_API_KEY': OPAQUE}),
                           (dict(mode='shadow', env_file=str(keyfile)), {})):
            for provider, block in blocks + [('anthropic', dict(model=OPAQUE))]:
                with self.subTest(env=env, block=block), self.environ(env):
                    self.save(saved)
                    self.assert_refused('credential_in_setting', provider=provider, laya=block)
                    self.assertEqual(self.saved(), saved)
                    # Written by hand it is not shown either.
                    self.save({**saved, 'provider': provider, provider: block})
                    self.assertNotIn(OPAQUE[1:], self.assert_key_in_setting())
                    self.assertEqual(client.set_mode(self.state, 'off')['mode'], 'off')
        # A TypeSafe file shows no model and keeps working as in 3.29.0.
        with self.environ(dict(VERCEL_API_KEY=OPAQUE)):
            self.save(dict(mode='shadow', model=OPAQUE))
            self.assertNotIn('config_issue', client.status(self.state))
        # A short stand-in for a local server that needs no key is not a key.
        with self.environ(dict(OPENAI_COMPATIBLE_API_KEY='ollama')):
            self.path.unlink()
            client.set_mode(self.state, 'shadow', provider=COMPATIBLE, laya=dict(self.good, model='ollama/llama3'))
            self.assertNotIn('config_issue', client.status(self.state))

    def test_a_chosen_vercel_shows_no_key_from_the_saved_model_or_the_environment(self):
        chosen = dict(mode='shadow', provider='vercel', vercel={})
        with self.environ(dict(VERCEL_API_KEY=OPAQUE, VERCEL_BASE_URL='https://own.invalid')):
            for model in (OPAQUE, PATTERN_KEY):
                with self.subTest(model=model):
                    self.save(dict(mode='shadow', model=model))
                    self.assert_refused('credential_in_setting', provider='vercel')
                    self.save(dict(chosen, model=model))
                    self.assertNotIn(model, self.assert_key_in_setting())
        # The address is compared as well, with the key of every provider.
        self.save(chosen)
        for address in (OPAQUE, '%5A' + OPAQUE[1:], 'other-app-key-0123', PATTERN_KEY):
            env = dict(VERCEL_API_KEY=OPAQUE, VERCEL_BASE_URL='https://own.invalid/' + address,
                       OPENAI_API_KEY='other-app-key-0123')
            with self.subTest(address=address), self.environ(env):
                calls, result = self.sent()
                self.assertEqual((calls, result['diagnostics']), ([], ['credential_in_setting']))
                vercel = client.status(self.state)['vercel']
                self.assertEqual((vercel['endpoint'], vercel['missing']), (None, ['VERCEL_BASE_URL']))
                self.assertNotIn(address, self.log())

    def test_a_key_sent_back_by_the_service_is_not_kept(self):
        def answers(body):
            return {n: dict(type='score', score=1.8) for n in body['questions']}
        for key, echoed in (('short9', 'short9'), ('short9', 'x-SHORT9-y'), ('a-longer-key-0123456', 'longer-key'),
                            ('short9', OPAQUE), ('short9', PATTERN_KEY)):
            os.environ.update(OPENROUTER_API_KEY=key, TYPESAFE_API_KEY=key, GEMINI_API_KEY=OPAQUE)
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
        model = 'typesafe/jev-1.15-20270115'
        result = self.evaluate(lambda e, body, k, t: dict(provider='TypeSafe', model=model, answers=answers(body)))
        self.assertEqual(result['reported_model'], model)

    def test_provider_tokens_are_refused_and_ordinary_names_are_not(self):
        # Built from parts, so that static scanners do not flag them.
        tokens = dict(groq='gsk_' + 'A1b2' * 13, xai='xai-' + 'Cd34' * 20, replicate='r8_' + 'Ef56' * 9 + 'x',
                      nvidia='nvapi-' + 'Gh78' * 16, docker='dckr_pat_' + 'Ij90' * 6 + 'abc',
                      supabase='sbp_' + 'ab12' * 10, google_oauth='ya29.' + 'Kl34Mn56Op78Qr90')
        values = [('gsk_' + '\u200b' + 'A1b2' * 13, 'invisible character')]
        for name, token in tokens.items():
            values.append(('https://example.invalid/' + token, name))
            values.append(('https://example.invalid/' + urllib.parse.quote(token, safe=''), name + ' encoded'))
        for value, name in values:
            with self.subTest(name), self.assertRaisesRegex(ValueError, '^credential_in_setting$'):
                client._refuse_credential(value)
        for safe in ('https://api.example.invalid/v1', 'xai-grok-4', 'xai-sdk', 'gsk_short', 'nvapi-short', 'sbp_short',
                     'model-ornek-2026'):
            with self.subTest(value=safe):
                client._refuse_credential(safe)


if __name__ == '__main__':
    unittest.main()
