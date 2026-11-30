"""A JSON context request must not be able to ask for the private audience."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
from v3_package_helpers import inherited_env

PRIVATE_CANARY = 'zorbulaprivatecanary'
INTERNAL_CANARY = 'quenfarinternalcanary'
# The query is echoed back in unmatched_terms, so the private note body carries its own marker.
PRIVATE_BODY_MARK = 'confidentialbodymark'


class ContextJsonAudienceTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.vault = base / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.state = base / 'state'
        (self.vault / 'notes/secret.md').write_text(
            '---\n{"id":"secret","kind":"fact","project":"demo","visibility":"private"}\n---\n'
            + PRIVATE_CANARY + ' ' + PRIVATE_BODY_MARK + ' detail.\n', encoding='utf-8')
        (self.vault / 'notes/open.md').write_text(
            '---\n{"id":"open","kind":"fact","project":"demo","visibility":"internal"}\n---\n'
            + INTERNAL_CANARY + ' ordinary detail.\n', encoding='utf-8')
        result = self.run_cli('sync')
        self.assertEqual(result.returncode, 0, result.stderr)

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
             '--state', str(self.state), *args],
            capture_output=True, text=True, encoding='utf-8', env=inherited_env())

    def run_file(self, payload):
        path = Path(self.temp.name) / 'request.json'
        path.write_text(json.dumps(payload), encoding='utf-8')
        return self.run_cli('context', '--file', str(path))

    def test_private_audience_in_json_is_rejected(self):
        result = self.run_file({'query': PRIVATE_CANARY, 'audience': 'private'})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(PRIVATE_BODY_MARK, result.stdout + result.stderr)

    def test_internal_audience_in_json_still_works(self):
        result = self.run_file({'query': INTERNAL_CANARY, 'audience': 'internal'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(INTERNAL_CANARY, result.stdout)

    def test_internal_audience_does_not_return_private_note(self):
        result = self.run_file({'query': PRIVATE_CANARY, 'audience': 'internal'})
        self.assertNotIn(PRIVATE_BODY_MARK, result.stdout + result.stderr)

    def test_odd_audience_values_are_rejected(self):
        for value in ('PRIVATE', ['private'], None):
            with self.subTest(value=value):
                result = self.run_file({'query': PRIVATE_CANARY, 'audience': value})
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(PRIVATE_BODY_MARK, result.stdout + result.stderr)

    def test_private_audience_flag_is_rejected_by_argparse(self):
        result = self.run_cli('context', PRIVATE_CANARY, '--audience', 'private')
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(PRIVATE_BODY_MARK, result.stdout)


if __name__ == '__main__':
    unittest.main()
