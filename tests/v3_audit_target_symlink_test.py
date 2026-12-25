"""Regression tests: audit_memory must refuse symlink target_file inside the vault."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_audit as audit  # noqa: E402


class AuditTargetSymlinkTest(unittest.TestCase):
    def test_target_file_symlink_mocked_to_vault_note_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            notes = vault / 'notes'
            notes.mkdir(parents=True)
            real = notes / 'real.md'
            real.write_text(
                '---\ntitle: Real Note\n---\n\n'
                'Alpha beta gamma delta epsilon zeta eta theta.\n',
                encoding='utf-8',
            )
            alias = notes / 'alias.md'
            orig_resolve = Path.resolve
            orig_is_symlink = Path.is_symlink

            def fake_resolve(self, *args, **kwargs):
                if self == alias:
                    return orig_resolve(real, *args, **kwargs)
                return orig_resolve(self, *args, **kwargs)

            def fake_is_symlink(self):
                if self == alias:
                    return True
                return orig_is_symlink(self)

            with (
                mock.patch.object(Path, 'resolve', fake_resolve),
                mock.patch.object(Path, 'is_symlink', fake_is_symlink),
            ):
                with self.assertRaises(ValueError):
                    audit.audit_memory(vault, target_file='notes/alias.md')

    def test_target_file_symlink_to_vault_note_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            notes = vault / 'notes'
            notes.mkdir(parents=True)
            real = notes / 'real.md'
            real.write_text(
                '---\ntitle: Real Note\n---\n\n'
                'Alpha beta gamma delta epsilon zeta eta theta.\n',
                encoding='utf-8',
            )
            link = notes / 'alias.md'
            try:
                os.symlink(real, link)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f'symlinks unavailable on this platform: {exc}')

            with self.assertRaises(ValueError):
                audit.audit_memory(vault, target_file='notes/alias.md')

    def test_target_file_under_symlinked_dir_inside_vault_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            real_dir = vault / 'notes'
            real_dir.mkdir(parents=True)
            (real_dir / 'real.md').write_text(
                '---\ntitle: Real Note\n---\n\n'
                'Alpha beta gamma delta epsilon zeta eta theta.\n',
                encoding='utf-8',
            )
            link_dir = vault / 'alias_dir'
            try:
                os.symlink(real_dir, link_dir, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f'symlinks unavailable on this platform: {exc}')

            with self.assertRaises(ValueError):
                audit.audit_memory(vault, target_file='alias_dir/real.md')

    def test_target_file_regular_note_still_audits(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / 'vault'
            notes = vault / 'notes'
            notes.mkdir(parents=True)
            (notes / 'a.md').write_text(
                '---\ntitle: Alpha\n---\n\n'
                'Common words alpha beta gamma delta epsilon zeta.\n',
                encoding='utf-8',
            )
            (notes / 'b.md').write_text(
                '---\ntitle: Beta\n---\n\n'
                'Common words alpha beta gamma delta epsilon zeta.\n',
                encoding='utf-8',
            )
            report = audit.audit_memory(vault, target_file='notes/a.md')
            self.assertEqual(report['target'], 'notes/a.md')
            self.assertEqual(len(report['findings']), 1)


if __name__ == '__main__':
    unittest.main()
