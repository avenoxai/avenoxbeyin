"""Security tests for beyin_v3_migrate.finalize_migration path containment."""
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import beyin_v3_migrate as migrate


class MigrateFinalizePathGuardTests(unittest.TestCase):
    def _make_plan(self, vault, legacy_state):
        return {
            'migration': 'v2-to-v3-source-cutover-1',
            'cutover_at': '2026-12-25T00:00:00+00:00',
            'sources': {},
            'legacy_state': legacy_state,
            'historical_receipts': [],
        }

    def test_rejects_traversal_and_absolute_legacy_state_names(self):
        with tempfile.TemporaryDirectory(prefix='avx-mig-trav-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            outside = root / 'secret.txt'
            vault.mkdir()
            state.mkdir()
            outside.write_text('top-secret', encoding='utf-8')
            digest = hashlib.sha256(outside.read_bytes()).hexdigest()

            bad_names = (
                '../secret.txt',
                '..\\secret.txt',
                str(outside),
                '/etc/passwd',
                'a\x00b',
                'C:secret.txt',
                '',
            )
            for name in bad_names:
                with self.subTest(name=name):
                    plan = self._make_plan(vault, {name: digest})
                    with self.assertRaises((ValueError, RuntimeError)):
                        migrate.finalize_migration(vault, state, plan)
            self.assertFalse((state / 'v2-preserved-state').exists())

    def test_rejects_symlinked_legacy_state_source(self):
        with tempfile.TemporaryDirectory(prefix='avx-mig-sym-src-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            outside = root / 'secret.txt'
            legacy = vault / '.claude/scripts/.state'
            legacy.mkdir(parents=True)
            state.mkdir()
            outside.write_text('top-secret', encoding='utf-8')
            link = legacy / 'flush-a.json'
            try:
                os.symlink(outside, link)
            except (OSError, NotImplementedError):
                self.skipTest('OS does not permit creating file symlinks')
            plan = self._make_plan(vault, {'.claude/scripts/.state/flush-a.json': hashlib.sha256(outside.read_bytes()).hexdigest()})
            with self.assertRaises((ValueError, RuntimeError)):
                migrate.finalize_migration(vault, state, plan)

    def test_rejects_symlinked_destination_in_preserved_state(self):
        with tempfile.TemporaryDirectory(prefix='avx-mig-sym-dst-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            legacy = vault / '.claude/scripts/.state'
            legacy.mkdir(parents=True)
            src = legacy / 'flush-a.json'
            src.write_text('{"status":"ok"}', encoding='utf-8')
            victim = root / 'victim.txt'
            victim.write_text('do-not-overwrite', encoding='utf-8')
            dst_dir = state / 'v2-preserved-state/.claude/scripts/.state'
            dst_dir.mkdir(parents=True)
            try:
                os.symlink(victim, dst_dir / 'flush-a.json')
            except (OSError, NotImplementedError):
                self.skipTest('OS does not permit creating file symlinks')
            plan = self._make_plan(vault, {'.claude/scripts/.state/flush-a.json': hashlib.sha256(src.read_bytes()).hexdigest()})
            with self.assertRaises((ValueError, RuntimeError)):
                migrate.finalize_migration(vault, state, plan)
            self.assertEqual(victim.read_text(encoding='utf-8'), 'do-not-overwrite')

    def test_rejects_directory_junction_legacy_state(self):
        if os.name != 'nt':
            self.skipTest('NTFS junction test is Windows-only')
        with tempfile.TemporaryDirectory(prefix='avx-mig-junc-src-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            secret_dir = root / 'secret_dir'
            secret_dir.mkdir()
            (secret_dir / 'secret.json').write_text('{"token":"SENSITIVE"}', encoding='utf-8')
            (vault / '.claude/scripts').mkdir(parents=True)
            subprocess.run(
                ['cmd', '/c', 'mklink', '/J', str(vault / '.claude/scripts/.state'), str(secret_dir)],
                check=True,
                capture_output=True,
            )
            with self.assertRaisesRegex(RuntimeError, 'symlink'):
                migrate.migrate_v2(vault, state)
            self.assertFalse((state / 'v2-preserved-state').exists())

    def test_valid_finalize_migration_preserves_legacy_state(self):
        with tempfile.TemporaryDirectory(prefix='avx-mig-ok-') as tmp:
            root = Path(tmp)
            vault = root / 'vault'
            state = root / 'state'
            legacy = vault / '.claude/scripts/.state'
            legacy.mkdir(parents=True)
            src = legacy / 'flush-a.json'
            src.write_text('{"status":"ok"}', encoding='utf-8')
            with migrate.migration_guard(vault, state) as plan:
                result = migrate.finalize_migration(vault, state, plan)
            self.assertEqual(result['status'], 'succeeded')
            copied = state / 'v2-preserved-state/.claude/scripts/.state/flush-a.json'
            self.assertTrue(copied.is_file())
            self.assertEqual(copied.read_text(encoding='utf-8'), '{"status":"ok"}')


if __name__ == '__main__':
    unittest.main()
