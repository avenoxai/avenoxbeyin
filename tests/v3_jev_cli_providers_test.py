"""Offline checks for explicit Jev provider selection and credential isolation."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_jev_client as client


def load_script(name):
    spec = importlib.util.spec_from_file_location('test_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProviderCommandTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.env = isolated_env(root / 'home')

    def cli(self, *args, keys=(), code=0):
        markers = {name: 'SYNTHETIC_' + name + '_MARKER' for name in keys}
        result = run_python(ROOT / 'scripts/beyin_v3.py',
                            ['--vault', self.vault, '--state', self.state, 'jev', *args],
                            ROOT, dict(self.env, **markers))
        self.assertEqual(result.returncode, code, result.stderr)
        config = self.state / 'jev.json'
        for marker in markers.values():
            self.assertNotIn(marker.encode(), result.stdout + result.stderr)
            if config.exists():
                self.assertNotIn(marker.encode(), config.read_bytes())
        return result

    def test_parser_observes_new_registrations_without_rebuilding(self):
        cli = load_script('beyin_v3')
        parser = cli.parser()
        with patch.dict(client.PROVIDER_SPECS):
            client.register_provider(client.ProviderSpec('fixture', 'FIXTURE_API_KEY',
                                                         'https://example.invalid/chat/completions', 'fixture-model'))
            parsed = parser.parse_args(['--vault', str(self.vault), 'jev', 'shadow', '--provider', 'fixture'])
        self.assertEqual(parsed.provider, 'fixture')

    def test_help_tracks_providers_and_unknown_names_fail_before_writing(self):
        help_text = self.cli('--help').stdout.decode()
        for provider in client.PROVIDERS:
            self.assertIn(provider, help_text)
        self.cli('shadow', '--provider', 'not-a-provider', code=2)
        self.assertFalse((self.state / 'jev.json').exists())

    def test_keys_do_not_select_or_replace_a_provider(self):
        names = [client.key_variable(p) for p in ('anthropic', 'openai-compatible', 'openai')]
        self.assertEqual(len(set(names)), len(names))
        result = json.loads(self.cli('shadow', keys=names).stdout)
        self.assertEqual(result['provider'], 'typesafe')
        self.assertFalse(result['key_present'])
        other = json.loads(self.cli('shadow', '--provider', 'anthropic', keys=names[1:]).stdout)
        self.assertFalse(other['key_present'])
        self.assertIn(names[0], other['warning'])
        saved = json.loads(self.cli('status', keys=names[:1]).stdout)
        self.assertEqual(saved['provider'], 'anthropic')
        self.assertTrue(saved['key_present'])
        self.assertIn('shadow', saved['calibration_notice'])

    def test_vercel_missing_key_warning_does_not_name_typesafe(self):
        result = json.loads(self.cli('shadow', '--provider', 'vercel', keys=[]).stdout)
        self.assertIn('VERCEL_API_KEY', result['warning'])
        self.assertNotIn('TYPESAFE_API_KEY', load_script('beyin_entry').human_result(result, 'jev'))

    def test_vercel_output_names_the_variables_and_the_address_in_use(self):
        human = load_script('beyin_entry').human_result
        missing = json.loads(self.cli('shadow', '--provider', 'vercel', keys=['VERCEL_API_KEY', 'TYPESAFE_API_KEY']).stdout)
        self.assertIn('VERCEL_BASE_URL', missing['warning'])
        self.assertNotIn('provider_notice', missing)
        self.assertNotIn('VERCEL_API_KEY,', missing['warning'])
        for command, shown in (('jev', missing), ('doctor', {'jev': missing})):
            self.assertIn('kullanilamaz: VERCEL_BASE_URL.', human(shown, command).replace('ı', 'i'))
        self.env['VERCEL_BASE_URL'] = 'https://bridge.invalid/private-path'
        ready = json.loads(self.cli('status', keys=['VERCEL_API_KEY']).stdout)
        self.assertNotIn('warning', ready)
        self.assertIn('https://bridge.invalid,', ready['provider_notice'])
        self.assertNotIn('private-path', json.dumps(ready) + human(ready, 'jev'))
        self.assertIn('Anahtar (VERCEL_API_KEY): var', human(ready, 'jev'))
        # A file from 3.29.0 reads the TypeSafe variables; the output must say so.
        (self.state / 'jev.json').write_text('{"mode":"shadow","provider":"vercel"}')
        saved = json.loads(self.cli('status', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY']).stdout)
        self.assertEqual((saved['key_variable'], saved['key_present']), ('TYPESAFE_API_KEY', True))
        self.assertIn('api.typesafe.ai', saved['provider_notice'])
        self.assertIn('Anahtar (TYPESAFE_API_KEY): var', human(saved, 'jev'))
        # Choosing Vercel again without its pair changes nothing and says what is missing.
        before = (self.state / 'jev.json').read_bytes()
        del self.env['VERCEL_BASE_URL']
        refused = json.loads(self.cli('on', '--provider', 'vercel', keys=['TYPESAFE_API_KEY', 'VERCEL_API_KEY'], code=1).stderr)
        self.assertEqual(refused['message'], 'vercel_pair_missing')
        self.assertIn('kullanilamaz: VERCEL_BASE_URL.', refused['hint'])
        self.assertIn('Hicbir sey degismedi', refused['hint'])
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)

    def test_a_name_from_an_older_file_is_explained_with_the_next_step(self):
        self.state.mkdir()
        (self.state / 'jev.json').write_text('{"mode":"on","provider":"google"}')
        entry = load_script('beyin_entry')
        status = json.loads(self.cli('status', keys=['GEMINI_API_KEY']).stdout)
        self.assertEqual(status['mode'], 'off')
        self.assertIn('--provider <ad>', entry.human_result(status, 'jev'))
        self.assertNotIn('bozuk', entry.human_result(status, 'jev'))
        self.assertIn('jev shadow --provider <ad>', entry.human_result({'jev': status}, 'doctor'))
        refused = json.loads(self.cli('on', keys=['GEMINI_API_KEY'], code=1).stderr)
        self.assertEqual(refused['message'], 'provider_not_chosen')
        self.assertIn('--provider', refused['hint'])
        off = json.loads(self.cli('off').stdout)
        self.assertIn('Anahtar: yok', entry.human_result(off, 'jev'))

    def test_a_key_written_into_the_file_is_named_but_not_shown(self):
        self.state.mkdir()
        entry = load_script('beyin_entry')
        for model in ('SYNTHETIC_ANTHROPIC_API_KEY_MARKER', 'sk-' + 'abcdefghijklmnopqrstuvwxyz'):
            (self.state / 'jev.json').write_text(json.dumps(dict(mode='on', provider='anthropic', anthropic=dict(model=model))))
            result = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'jev', 'status'],
                                ROOT, dict(self.env, ANTHROPIC_API_KEY='SYNTHETIC_ANTHROPIC_API_KEY_MARKER'))
            self.assertNotIn(model.encode(), result.stdout + result.stderr)
            status = json.loads(result.stdout)
            for command, shown in (('jev', status), ('doctor', {'jev': status})):
                self.assertIn('bir anahtar var', entry.human_result(shown, command))

    def test_a_key_typed_as_the_model_is_never_repeated(self):
        known = 'ab/cdefgh12-ijkl3456'  # the shape of a model name, but the value of a key variable
        for model in ('sk-' + 'abcdefghijklmnopqrstuvwxyz', 'Zq81LmPx77TtVw20', 'org/Zq81LmPx77TtVw20', 'gpt-4o', known):
            for provider in ('openai', 'google', 'openrouter', 'typesafe', 'laya'):
                with self.subTest(model=model, provider=provider):
                    result = run_python(ROOT / 'scripts/beyin_v3.py', [
                        '--vault', self.vault, '--state', self.state, 'jev', 'shadow', '--provider', provider, '--model', model],
                        ROOT, dict(self.env, GEMINI_API_KEY=known))
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertNotIn(model.encode(), result.stdout + result.stderr)
                    self.assertIn(b"invalid choice: (value not repeated) (choose from 'multilingual', 'english')", result.stderr)
        self.assertFalse((self.state / 'jev.json').exists())
        # The same for every other place of the command: --key does not exist, but people try it.
        key = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        for arguments, said in ((('shadow', '--key', key), '--key'), (('shadow', '--api-key=' + key), '--api-key'), (('shadow', key), 'unrecognized'),
                                (('shadow', '--provider', key), '--provider'), ((key,), 'argument mode'), (('shadow', '--check=' + key), '--check'),
                                (('shadow', '--enable', key), '--enable'), (('--json', 'shadow', '--key', key), '--key')):
            with self.subTest(arguments=arguments):
                result = run_python(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, *(
                    ('--json', 'jev', *arguments[1:]) if arguments[0] == '--json' else ('jev', *arguments))], ROOT, self.env)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(key.encode(), result.stdout + result.stderr)
                self.assertIn(said.encode(), result.stdout + result.stderr)
        self.assertIn(b"'openai/gpt-5'", self.cli('shadow', '--provider', 'google', '--model', 'openai/gpt-5', code=2).stderr)

    def test_compatible_service_saves_model_and_never_uses_openai_credentials(self):
        provider = 'openai-compatible'
        base = 'https://example.invalid/v1'
        result = json.loads(self.cli('shadow', '--base-url', base, '--model', 'org/model-v1',
                                     '--provider', provider, keys=['OPENAI_API_KEY']).stdout)
        self.assertEqual(result[provider]['model'], 'org/model-v1')
        self.assertIn(base, result['provider_notice'])
        self.assertFalse(result['key_present'])
        key = client.key_variable(provider)
        saved = json.loads(self.cli('shadow', '--model', 'org/model-v2', keys=[key]).stdout)
        self.assertTrue(saved['key_present'])
        self.assertEqual(saved[provider]['model'], 'org/model-v2')
        human = load_script('beyin_entry').human_result(saved, 'jev')
        for part in (provider, key, base, 'org/model-v2', 'olculmedi'):
            self.assertIn(part, human)
        before = (self.state / 'jev.json').read_bytes()
        self.cli('shadow', '--provider', provider, '--base-url', 'https://user@example.invalid/v1', code=1)
        secret = 'sk-' + 'abcdefghijklmnopqrstuvwxyz'
        refused = self.cli('shadow', '--provider', provider, '--base-url', base + '/' + secret, code=1)
        self.assertNotIn(secret.encode(), refused.stdout + refused.stderr)
        self.assertIn('ortam degiskenine', json.loads(refused.stderr)['hint'])
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
