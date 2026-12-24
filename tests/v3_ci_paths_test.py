"""The offline contracts workflow runs for every tree its test modules cover."""
from pathlib import Path
import re
import unittest

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/v3.yml'


class CiPathsTest(unittest.TestCase):
    def test_a_change_to_an_optional_pack_runs_its_tests(self):
        # The v3_extras_* modules test extras/, and no other workflow runs them.
        filters = re.findall(r'^    paths:\n((?:      - .+\n)+)', WORKFLOW.read_text(encoding='utf-8'), re.M)
        self.assertEqual(len(filters), 2, 'pull_request and push each have a path filter')
        for listed in filters:
            self.assertIn("- 'extras/**'\n", listed)


if __name__ == '__main__':
    unittest.main()
