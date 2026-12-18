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
        result = json.loads(self.cli('shadow', '--provider', 'vercel', keys=['TYPESAFE_API_KEY']).stdout)
        self.assertIn('VERCEL_API_KEY', result['warning'])
        self.assertNotIn('TYPESAFE_API_KEY', load_script('beyin_entry').human_result(result, 'jev'))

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
        self.assertEqual((self.state / 'jev.json').read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
