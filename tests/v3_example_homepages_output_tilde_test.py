from contextlib import chdir, redirect_stdout
from v3_package_helpers import isolated_env
import io, json, os
from pathlib import Path
import sys, tempfile, unittest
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
            argv = ['example_workspace_homepages.py', '--output', '~/exported-examples']
            with (chdir(tmp), patch.dict(os.environ, isolated_env(home), clear=True),
                  patch.object(sys, 'argv', argv), redirect_stdout(io.StringIO()) as stdout,
                  patch.multiple(example_workspace_homepages, Example=_FakeExample, career=lambda ex: None, lessons=lambda ex: None)):
                example_workspace_homepages.main()
                self.assertFalse(Path('~').exists())
            target = home / 'exported-examples'
            self.assertTrue((target / 'result.json').is_file())
            self.assertTrue((target / 'career-created.md').is_file())
            self.assertEqual(json.loads(stdout.getvalue())['exported_links'], 'passed')
