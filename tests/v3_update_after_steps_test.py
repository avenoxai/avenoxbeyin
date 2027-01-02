"""Tests for condition-filtered after-update steps (#784)."""
import json
import os
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, rewrite_zip
from v3_update_test import InstalledUpdate, load, release_file


class UpdateAfterStepsTest(InstalledUpdate):
    changed = False

    def test_shipped_update_preserves_doctor_guide_and_advises_hermes_restart(self):
        (self.state / 'hermes-local-context.json').write_text('{}', encoding='utf-8')  # the plugin writes it in Hermes
        result = self.cli('update', '--package', self.package)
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

    def test_shipped_hermes_step_follows_the_use_and_the_exclusion_of_hermes(self):
        # The group excludes Hermes too; another adapter's exclusion does not.
        used = self.state / 'hermes-local-context.json'
        for number, excluded in enumerate(([], ['adapters/hermes'], ['adapters'], ['adapters/kiro']), start=2):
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
                    result = self.update(package)
                self.assertEqual(result['status'], 'updated')
                ids = [row['id'] for row in result.get('after_update_steps', [])]
                self.assertIn('local-skill-additions', ids)
                self.assertEqual('restart-hermes-backend' in ids, excluded == ['adapters/kiro'])
                used.write_text('{}', encoding='utf-8')

    def test_news_of_an_older_release_is_not_told_again(self):
        steps = json.loads((ROOT / 'after-update.json').read_text(encoding='utf-8'))['steps']

        def told(old):
            return [step['id'] for step in self.module._filter_after_update_steps(
                steps, self.vault, self.state, {'from_version': old})]
        self.assertEqual(told('3.18.0'), ['local-skill-additions', 'threads-parked-section'])
        self.assertEqual(told('3.20.0'), ['threads-parked-section'])
        self.assertEqual(told('3.33.0'), [])

    def conditions(self, *expected):
        # Make traversal tempting. A missing outside file proves nothing.
        (self.base / 'outside').touch()
        (self.vault / 'user-note.md').touch()
        (self.vault / 'foo').mkdir()
        (self.vault / 'foo/bar').touch()
        cases = ['always', 'yakala_installed', 'vault_in_git', 'trust_review_required',
                 'file_exists:user-note.md', 'file_exists:../outside', r'file_exists:foo\bar',
                 f'file_exists:{self.base / "outside"}']

        steps = [dict(id=f'step-{i}', text=cond, condition=cond) for i, cond in enumerate(cases)]
        change = release_file('after-update.json', json.dumps(steps).encode())
        res = self.update(rewrite_zip(self.package, self.base / 'steps.zip', change))
        self.assertEqual(res['status'], 'updated')
        self.assertEqual([s['text'] for s in res['after_update_steps']], ['always', *expected, 'file_exists:user-note.md'])

    def test_conditions_and_local_files_only(self):
        self.conditions()

    def test_after_update_steps_yakala_and_git_matching(self):
        (self.state / 'yakala.json').write_text('{}', encoding='utf-8')
        (self.vault / '.git').mkdir()
        self.conditions('yakala_installed', 'vault_in_git')

    def test_human_result_formatting_for_after_update_steps(self):
        beyin_entry = load(ROOT / 'scripts/beyin_entry.py', 'entry_steps')
        steps = [
            {'id': 'step-1', 'text': 'Run migration command', 'command': 'python3 migrate.py'},
            {'id': 'step-2', 'text': 'Check docs'}
        ]
        result = {'status': 'updated', 'from_version': '3.0.0', 'version': '3.0.1', 'after_update_steps': steps}
        output = beyin_entry.human_result(result, 'update')
        self.assertIn('Run migration command (python3 migrate.py)', output)
        self.assertIn('Check docs', output)

    def test_legacy_package_without_after_update_updates_cleanly(self):
        def remove_steps(files):
            metadata = json.loads(files['manifest.json'])
            metadata.pop('after_update_steps', None)
            files['manifest.json'] = json.dumps(metadata).encode()
        rewrite_zip(self.package, self.package, remove_steps)
        res = self.update()
        self.assertEqual(res['status'], 'updated')
        self.assertNotIn('after_update_steps', res)

if __name__ == '__main__':
    unittest.main()
