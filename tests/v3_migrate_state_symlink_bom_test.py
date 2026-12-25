"""Tests for symlink fail-closed and UTF-8 BOM handling in beyin_v3_migrate state JSON reads."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template' / '.claude' / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_migrate as migrate


def _try_symlink(target, link):
    try:
        os.symlink(target, link)
        return True
    except OSError:
        return False


class MigrateStateSymlinkBomTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix='avx-migrate-state-')
        self.base = Path(self._tmp.name)
        self.vault = self.base / 'kasa-Şule'
        self.state = self.base / 'state'
        self.vault.mkdir()
        self.state.mkdir()
        (self.vault / 'note.md').write_text('# note\n', encoding='utf-8')
        self.env = mock.patch.dict(os.environ, {
            'HOME': str(self.base),
            'USERPROFILE': str(self.base),
            'APPDATA': str(self.base / 'appdata'),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_v2_migration_json_bom_is_accepted(self):
        prior_data = {'migration': 'v2-to-v3-source-cutover-1', 'status': 'succeeded'}
        (self.state / 'v2-migration.json').write_bytes(
            b'\xef\xbb\xbf' + json.dumps(prior_data).encode('utf-8')
        )
        with migrate.migration_guard(self.vault, self.state) as plan:
            self.assertEqual(plan['previous'], prior_data)

    def test_v3_install_json_bom_is_accepted(self):
        manifest = {'kept_legacy': ['.claude/scripts/compile.py']}
        (self.state / 'v3-install.json').write_bytes(
            b'\xef\xbb\xbf' + json.dumps(manifest).encode('utf-8')
        )
        with migrate.migration_guard(self.vault, self.state) as plan:
            self.assertEqual(plan['kept_legacy'], ['.claude/scripts/compile.py'])

    def test_dangling_symlink_v2_migration_json_fails_closed(self):
        target = self.base / 'missing-migration.json'
        link = self.state / 'v2-migration.json'
        if _try_symlink(target, link):
            with self.assertRaises(RuntimeError) as ctx:
                with migrate.migration_guard(self.vault, self.state):
                    pass
        else:
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_self):
                if path_self == link:
                    return True
                return real_is_symlink(path_self)

            with mock.patch.object(Path, 'is_symlink', fake_is_symlink):
                with self.assertRaises(RuntimeError) as ctx:
                    with migrate.migration_guard(self.vault, self.state):
                        pass
        self.assertIn('v2-migration.json', str(ctx.exception))
        self.assertIn('symlink', str(ctx.exception))

    def test_dangling_symlink_v3_install_json_fails_closed(self):
        target = self.base / 'missing-install.json'
        link = self.state / 'v3-install.json'
        if _try_symlink(target, link):
            with self.assertRaises(RuntimeError) as ctx:
                with migrate.migration_guard(self.vault, self.state):
                    pass
        else:
            real_is_symlink = Path.is_symlink

            def fake_is_symlink(path_self):
                if path_self == link:
                    return True
                return real_is_symlink(path_self)

            with mock.patch.object(Path, 'is_symlink', fake_is_symlink):
                with self.assertRaises(RuntimeError) as ctx:
                    with migrate.migration_guard(self.vault, self.state):
                        pass
        self.assertIn('v3-install.json', str(ctx.exception))
        self.assertIn('symlink', str(ctx.exception))

    def test_invalid_v2_migration_json_raises_runtime_error(self):
        (self.state / 'v2-migration.json').write_text('{broken', encoding='utf-8')
        with self.assertRaises(RuntimeError) as ctx:
            with migrate.migration_guard(self.vault, self.state):
                pass
        self.assertIn('v2-migration.json', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
