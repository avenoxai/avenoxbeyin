"""Tests for condition-filtered after-update steps (#784)."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, build_package, isolated_env, rewrite_zip, run_installer, run_python
from v3_update_test import PreparedFolder, prove_releases_once

MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'


def load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_after_test_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class UpdateAfterStepsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-after-test-')
        cls.addClassCleanup(tmp.cleanup)
        base = cls.base = Path(tmp.name)
        (base / 'Vault').mkdir()
        env = isolated_env(base / 'home')
        result = run_installer(base / 'Vault', base / 'runtime', env, '--version', '3.0.0')
        if result.returncode:
            raise AssertionError(result.stderr.decode('utf-8', errors='replace'))
        build_package(base / 'release.zip', '3.0.1', env)
        cls.prepared = PreparedFolder(base)

    def setUp(self):
        self.prepared.restore()
        self.module = load_updater()
        prove_releases_once(self.module)
        self.vault = self.base / 'Vault'
        self.state = self.base / 'runtime'
        self.env = isolated_env(self.base / 'home')
        self.package = self.base / 'release.zip'

    def test_shipped_update_preserves_doctor_guide_and_advises_hermes_restart(self):
        proc = run_python(self.vault / 'beyin.py', ['update', '--package', self.package],
                          self.vault, self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result['status'], 'updated')
        step, = [row for row in result['after_update_steps'] if row['id'] == 'restart-hermes-backend']
        self.assertNotIn('command', step)
        self.assertIn('etkinse', step['text'])
        self.assertIn('yeniden başlat', step['text'])

        self.assertFalse((self.vault / 'docs').exists())
        for store in ('.agents', '.claude'):
            skill = (self.vault / store / 'skills/beyin-doktor/SKILL.md').read_text(encoding='utf-8')
            self.assertIn(
                'https://github.com/avenoxai/avenoxbeyin/blob/main/docs/v3/'
                'PREFERENCES.md#zamanlanmış-sağlık-denetimi-ve-bildirim', skill,
            )
            for path in ('PI.md', 'OPENBOT.md', 'PREFERENCES.md'):
                self.assertNotIn(f'`docs/v3/{path}`', skill)

    def test_shipped_hermes_step_follows_the_hermes_exclusion(self):
        # The group excludes Hermes too; another adapter's exclusion does not.
        for number, excluded in enumerate((['adapters/hermes'], ['adapters'], ['adapters/kiro']), start=2):
            with self.subTest(excluded=excluded):
                (self.vault / '.beyin-exclusions.json').write_text(
                    json.dumps({'excluded_components': excluded}), encoding='utf-8')
                version = f'3.0.{number}'

                def restamp(files, version=version):  # the shipped files and steps under the next version
                    metadata = json.loads(files['manifest.json'])
                    metadata['version'] = version
                    files['manifest.json'] = json.dumps(metadata).encode()
                package = rewrite_zip(self.package, self.base / f'release-{version}.zip', restamp)
                # The command itself is started in the test above; here only the choice of steps differs.
                with patch.dict(os.environ, self.env, clear=True), patch.dict(sys.modules), \
                        patch.object(sys, 'path', list(sys.path)):  # a step's condition may import from the vault
                    result = self.module.update(self.vault, self.state, package)
                self.assertEqual(result['status'], 'updated')
                ids = [row['id'] for row in result.get('after_update_steps', [])]
                self.assertIn('local-skill-additions', ids)
                self.assertEqual('restart-hermes-backend' in ids, excluded == ['adapters/kiro'])

    def test_after_update_steps_filtered_by_conditions(self):
        steps = [
            {'id': 'step-always', 'text': 'Always run step', 'condition': 'always'},
            {'id': 'step-yakala', 'text': 'Yakala installed step', 'condition': 'yakala_installed'},
            {'id': 'step-git', 'text': 'Vault in git step', 'condition': 'vault_in_git'},
            {'id': 'step-trust', 'text': 'Trust review required step', 'condition': 'trust_review_required'}
        ]
        def add_after_update(files):
            files['after-update.json'] = json.dumps(steps).encode()
            metadata = json.loads(files['manifest.json'])
            metadata['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
            files['manifest.json'] = json.dumps(metadata).encode()

        pkg = rewrite_zip(self.package, self.base / 'after-update-release.zip', add_after_update)

        res = self.module.update(self.vault, self.state, pkg)
        self.assertEqual(res['status'], 'updated')
        self.assertIn('after_update_steps', res)
        matching = res['after_update_steps']
        self.assertEqual([s['id'] for s in matching], ['step-always'])

    def test_after_update_steps_yakala_and_git_matching(self):
        steps = [
            {'id': 'step-always', 'text': 'Always run step', 'condition': 'always'},
            {'id': 'step-yakala', 'text': 'Yakala installed step', 'condition': 'yakala_installed'},
            {'id': 'step-git', 'text': 'Vault in git step', 'condition': 'vault_in_git'}
        ]
        def add_after_update(files):
            files['after-update.json'] = json.dumps(steps).encode()
            metadata = json.loads(files['manifest.json'])
            metadata['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
            files['manifest.json'] = json.dumps(metadata).encode()

        pkg = rewrite_zip(self.package, self.base / 'after-update-release-2.zip', add_after_update)

        (self.state / 'yakala.json').write_text('{}', encoding='utf-8')
        (self.vault / '.git').mkdir()

        res = self.module.update(self.vault, self.state, pkg)
        self.assertEqual(res['status'], 'updated')
        matching = res['after_update_steps']
        self.assertEqual(set(s['id'] for s in matching), {'step-always', 'step-yakala', 'step-git'})


    def test_human_result_formatting_for_after_update_steps(self):
        sys.path.insert(0, str(ROOT / 'scripts'))
        import beyin_entry
        steps = [
            {'id': 'step-1', 'text': 'Run migration command', 'command': 'python3 migrate.py'},
            {'id': 'step-2', 'text': 'Check docs'}
        ]
        result = {'status': 'updated', 'from_version': '3.0.0', 'version': '3.0.1', 'after_update_steps': steps}
        output = beyin_entry.human_result(result, 'update')
        self.assertIn('Guncelleme sonrasi adimlar:', output)
        self.assertIn('Run migration command (python3 migrate.py)', output)
        self.assertIn('Check docs', output)

    def test_file_exists_condition_path_traversal_rejected(self):
        steps = [
            {'id': 'bad-1', 'text': 'Traverse up', 'condition': 'file_exists:../secret.txt'},
            {'id': 'bad-2', 'text': 'Absolute path', 'condition': 'file_exists:/etc/passwd'},
            {'id': 'bad-3', 'text': 'Backslash', 'condition': 'file_exists:foo\\bar'},
            {'id': 'good-1', 'text': 'Normal file', 'condition': 'file_exists:user-note.md'}
        ]
        def add_after_update(files):
            files['after-update.json'] = json.dumps(steps).encode()
            metadata = json.loads(files['manifest.json'])
            metadata['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
            files['manifest.json'] = json.dumps(metadata).encode()

        pkg = rewrite_zip(self.package, self.base / 'traversal-release.zip', add_after_update)
        (self.vault / 'user-note.md').write_text('exists', encoding='utf-8')

        res = self.module.update(self.vault, self.state, pkg)
        self.assertEqual(res['status'], 'updated')
        matching = res['after_update_steps']
        # Only good-1 should match
        self.assertEqual([s['id'] for s in matching], ['good-1'])

    def test_legacy_package_without_after_update_updates_cleanly(self):
        def remove_steps(files):
            metadata = json.loads(files['manifest.json'])
            metadata.pop('after_update_steps', None)
            files['manifest.json'] = json.dumps(metadata).encode()
        rewrite_zip(self.package, self.package, remove_steps)
        res = self.module.update(self.vault, self.state, self.package)
        self.assertEqual(res['status'], 'updated')
        self.assertNotIn('after_update_steps', res)

if __name__ == '__main__':
    unittest.main()
