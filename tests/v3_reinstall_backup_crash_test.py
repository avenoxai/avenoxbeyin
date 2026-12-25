"""Tests for reinstall crash window between writing last-update.json and removing update-journal.json."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch
import zipfile

from v3_package_helpers import (
    ROOT,
    ScratchDirectory,
    changed_runtime_release,
    install,
    isolated_env,
)

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_reinstall_crash_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ReinstallBackupCrashTest(unittest.TestCase):
    def setUp(self):
        self.updater = load_updater()
        self.tmp = ScratchDirectory(prefix='v3-reinstall-crash-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.vault = self.base / 'Synthetic Vault'
        self.vault.mkdir()
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        self.note = self.vault / 'notes/Proje.md'
        self.note.parent.mkdir()
        self.note.write_text('# Proje\nSynthetic note.\n', encoding='utf-8')
        self.package = self.base / 'release-3.0.1.zip'
        self.package.write_bytes(changed_runtime_release())

        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        self.original_core = (self.vault / '.claude/scripts/beyin_v3.py').read_bytes()
        self.assertEqual(self.updater.update(self.vault, self.state, self.package)['status'], 'updated')
        self.assertEqual((self.vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')

    def _extract_release(self, name):
        extracted = self.base / name
        if extracted.exists():
            shutil.rmtree(extracted)
        with zipfile.ZipFile(self.package) as archive:
            archive.extractall(extracted)
        return extracted

    def _reinstall_with_journal_unlink_failure(self, exclude_components=('launchers',)):
        """Run a 3.0.1 reinstall that stops right after merging into last-update.json."""
        extracted = self._extract_release('extracted-301-late')
        spec = importlib.util.spec_from_file_location(
            'install_v3_reinstall_late', extracted / 'scripts/install_v3.py'
        )
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)

        real_unlink = os.unlink

        def fail_journal_unlink(path, *args, **kwargs):
            if os.path.basename(path) == 'update-journal.json':
                raise OSError('Synthetic interruption before update-journal.json removal')
            return real_unlink(path, *args, **kwargs)

        with patch.object(os, 'unlink', fail_journal_unlink):
            with self.assertRaises(OSError):
                installer.install(self.vault, self.state, version='3.0.1', exclude_components=exclude_components)

    def test_rollback_after_reinstall_wrote_merged_backup_restores_previous_release(self):
        self._reinstall_with_journal_unlink_failure(exclude_components=('launchers',))
        self.assertTrue((self.state / 'update-journal.json').exists())
        last_update = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        self.assertEqual((last_update['from_version'], last_update['to_version']), ('3.0.0', '3.0.1'))

        # Rollback must recognise that this reinstall journal is already merged into
        # last-update.json, roll back directly to 3.0.0, and consume both files.
        result = self.updater.rollback(self.vault, self.state)
        self.assertEqual((result['status'], result['version']), ('rolled_back', '3.0.0'))
        self.assertEqual((self.vault / '.claude/scripts/beyin_v3.py').read_bytes(), self.original_core)
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertFalse((self.state / 'last-update.json').exists())
        self.assertTrue(self.note.exists())

    def test_recover_after_reinstall_wrote_merged_backup_preserves_rollback(self):
        self._reinstall_with_journal_unlink_failure(exclude_components=('launchers',))
        self.assertTrue((self.state / 'update-journal.json').exists())
        merged_backup = (self.state / 'last-update.json').read_bytes()

        recovered = self.updater.recover(self.vault, self.state)
        self.assertEqual((recovered['status'], recovered['version']), ('recovered', '3.0.1'))
        self.assertFalse((self.state / 'update-journal.json').exists())
        self.assertEqual((self.state / 'last-update.json').read_bytes(), merged_backup)

        rolled = self.updater.rollback(self.vault, self.state)
        self.assertEqual((rolled['status'], rolled['version']), ('rolled_back', '3.0.0'))
        self.assertEqual((self.vault / '.claude/scripts/beyin_v3.py').read_bytes(), self.original_core)
        self.assertFalse((self.state / 'last-update.json').exists())

    def test_reinstall_stopped_before_writing_backup_keeps_previous_release_backup(self):
        extracted = self._extract_release('extracted-301-early')
        before_backup = (self.state / 'last-update.json').read_bytes()

        spec = importlib.util.spec_from_file_location(
            'install_v3_reinstall_early', extracted / 'scripts/install_v3.py'
        )
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)

        def fail_mid_replace(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic interruption mid-reinstall')

        orig_exec = importlib.machinery.SourceFileLoader.exec_module

        def patched_exec(loader, module):
            orig_exec(loader, module)
            if module.__name__ == 'beyin_install_transaction':
                module.transaction_hook = fail_mid_replace

        with patch.object(importlib.machinery.SourceFileLoader, 'exec_module', patched_exec):
            with self.assertRaises(OSError):
                installer.install(self.vault, self.state, version='3.0.1', exclude_components=('launchers',))

        self.assertTrue((self.state / 'update-journal.json').exists())
        self.assertEqual((self.state / 'last-update.json').read_bytes(), before_backup)

        first = self.updater.rollback(self.vault, self.state)
        self.assertEqual((first['status'], first['version']), ('rolled_back', '3.0.1'))
        self.assertEqual((self.state / 'last-update.json').read_bytes(), before_backup)

        second = self.updater.rollback(self.vault, self.state)
        self.assertEqual((second['status'], second['version']), ('rolled_back', '3.0.0'))
        self.assertEqual((self.vault / '.claude/scripts/beyin_v3.py').read_bytes(), self.original_core)
        self.assertFalse((self.state / 'last-update.json').exists())


if __name__ == '__main__':
    unittest.main()
