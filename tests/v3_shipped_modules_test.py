"""Every engine module the package copies into a vault has a caller in the product (#1255)."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'


class ShippedModulesTest(unittest.TestCase):
    def test_no_shipped_module_is_named_only_by_its_own_test(self):
        modules = sorted(SCRIPTS.glob('beyin_v3*.py'))
        self.assertGreater(len(modules), 20)
        texts = {path: path.read_text(encoding='utf-8')
                 for path in [*modules, *(ROOT / 'scripts').glob('*.py'), *(ROOT / 'extras').rglob('*.py')]}
        unused = [module.name for module in modules
                  if not any(re.search(r'\b' + module.stem + r'\b', text)
                             for path, text in texts.items() if path != module)]
        self.assertEqual(unused, [])


if __name__ == '__main__':
    unittest.main()
