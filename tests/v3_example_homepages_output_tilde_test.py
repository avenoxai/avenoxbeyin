import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import example_workspace_homepages


class _FakeExample:
    def __init__(self, base):
        self.vault = base / 'vault'
        (self.vault / 'notes/Kariyer').mkdir(parents=True)
        (self.vault / 'notes/Dersler').mkdir(parents=True)
        (self.vault / 'sources/Ornek-Dersler').mkdir(parents=True)
        (self.vault / 'notes/Kariyer/sample.md').write_text('# Sample\n', encoding='utf-8')
        self.outputs = {'career-created.md': '# Exported\n'}
        self.checks = ['synthetic check']

    def verify_links(self):
        return None


class ExampleHomepagesOutputTildeTest(unittest.TestCase):
    def test_main_expands_tilde_output_directory(self):
        with tempfile.TemporaryDirectory(prefix='avx-example-homepages-tilde-') as tmp:
            root = Path(tmp)
            home = root / 'home'
            home.mkdir()
            cwd = root / 'cwd'
            cwd.mkdir()
            env = {
                'HOME': str(home),
                'USERPROFILE': str(home),
                'APPDATA': str(home / 'AppData' / 'Roaming'),
                'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
            }
            stdout = io.StringIO()
            previous = Path.cwd()
            try:
                os.chdir(cwd)
                with patch.dict(os.environ, env, clear=False), \
                     patch.object(sys, 'argv', ['example_workspace_homepages.py', '--output', '~/exported-examples']), \
                     patch.object(example_workspace_homepages, 'Example', _FakeExample), \
                     patch.object(example_workspace_homepages, 'career', lambda ex: None), \
                     patch.object(example_workspace_homepages, 'lessons', lambda ex: None), \
                     patch.object(sys, 'stdout', stdout):
                    example_workspace_homepages.main()
            finally:
                os.chdir(previous)

            target = home / 'exported-examples'
            self.assertTrue((target / 'result.json').is_file())
            self.assertTrue((target / 'career-created.md').is_file())
            self.assertFalse((cwd / '~').exists())
            data = json.loads(stdout.getvalue())
            self.assertEqual(data['exported_links'], 'passed')


if __name__ == '__main__':
    unittest.main()
