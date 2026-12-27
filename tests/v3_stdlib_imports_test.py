"""Only the standard library and packaged Python modules are available at runtime."""
import ast
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PACKAGED = sorted([ROOT / 'scripts' / name for name in ('install_v3.py', 'beyin_v3.py', 'beyin_entry.py')]
                  + list((ROOT / 'template/.claude/scripts').glob('beyin_v3*.py')))


def imported(path):
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name.split('.')[0]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.lineno, node.module.split('.')[0]


# #151. A local import must actually ship in the package.
LOCAL = {path.stem for path in PACKAGED}


class StdlibImportTest(unittest.TestCase):
    def test_packaged_runtime_has_no_third_party_import(self):
        self.assertGreater(len(PACKAGED), 20)
        offenders = [f'{path.relative_to(ROOT).as_posix()}:{line} {name}'
                     for path in PACKAGED for line, name in imported(path)
                     if name not in sys.stdlib_module_names and name not in LOCAL]
        self.assertEqual(offenders, [])

    def test_packaged_list_matches_the_builder_and_the_updater_allowlist(self):
        from unittest.mock import patch
        with patch.object(sys, 'path', [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'scripts'), *sys.path]):
            import build_v3_release as builder
            import beyin_v3_update as updater
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'release.zip'
            builder.build(archive, '3.0.0')
            with zipfile.ZipFile(archive) as release:
                names = [name for name in release.namelist() if name != 'manifest.json']
        shipped = sorted(ROOT / name for name in names if name.endswith('.py'))
        self.assertEqual(shipped, PACKAGED)
        self.assertEqual([name for name in names if not updater.allowed(name)], [])


if __name__ == '__main__':
    unittest.main()
