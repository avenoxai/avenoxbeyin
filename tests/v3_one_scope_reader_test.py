"""One reader for .beyin-projects.json: beyin_v3_projects.py; the engine borrows it."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3  # noqa: E402
import beyin_v3_projects as projects  # noqa: E402
from v3_package_helpers import inherited_env  # noqa: E402


class OneScopeReader(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()

    def test_the_engine_reads_the_file_with_the_projects_module(self):
        (self.base / 'İşler').mkdir()
        (self.base / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'İşler': 'iş', '../dış': 'x'}}), encoding='utf-8')
        with patch.object(projects, '_scope_warning') as warning:
            scopes = beyin_v3.read_project_scopes(self.base)
        self.assertEqual(warning.call_count, 1)  # the entry outside the vault, once
        self.assertEqual(beyin_v3.record_scope({'source': 'işler/not.md'.replace('i', 'İ', 1)}, scopes), 'iş')
        self.assertEqual(beyin_v3.record_scope({'source': 'işler/not.md'}, scopes), 'iş')
        self.assertIsNone(beyin_v3.record_scope({'source': 'başka/not.md'}, scopes))
        # Lowercase 'işler' in config also matches the existing 'İşler' folder, while dotless 'ı' stays distinct.
        (self.base / 'kız').mkdir()
        (self.base / '.beyin-projects.json').write_text(
            json.dumps({'folders': {'işler': 'iş', 'kiz': 'kiz'}}), encoding='utf-8')
        with patch.object(projects, '_scope_warning'):
            folded = beyin_v3.read_project_scopes(self.base)
        self.assertEqual(beyin_v3.record_scope({'source': 'İşler/not.md'}, folded), 'iş')
        self.assertIsNone(beyin_v3.record_scope({'source': 'kız/not.md'}, folded))

    def test_the_path_rules_live_once_where_every_release_has_them(self):
        # An update writes beyin_v3.py first: the old Jev and projects modules beside it, and the new ones
        # beside an old engine after a stopped rollback, take these names from the engine.
        for name in ('_scope_folder_exists', '_scope_key', '_scope_path'):
            self.assertEqual(getattr(beyin_v3, name).__module__, 'beyin_v3')
            self.assertIs(getattr(projects, name), getattr(beyin_v3, name))

    def test_an_update_stopped_before_the_projects_module_keeps_search_working(self):
        scripts, vault = self.base / 'scripts', self.base / 'kasa'
        shutil.copytree(SCRIPTS, scripts, ignore=shutil.ignore_patterns('beyin_v3_projects.py', '__pycache__'))
        vault.mkdir()
        ran = subprocess.run([sys.executable, '-B', '-c', (
            'import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3\n'
            's = beyin_v3.MemoryStore(sys.argv[2], sys.argv[3])\n'
            'print(len(s.retrieve("zirkon")["records"]))'), str(scripts), str(self.base / 'durum'), str(vault)],
            capture_output=True, text=True, encoding='utf-8', env=inherited_env())
        self.assertEqual((ran.returncode, ran.stdout.strip()), (0, '0'), ran.stderr)


if __name__ == '__main__':
    unittest.main()
