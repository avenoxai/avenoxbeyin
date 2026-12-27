import subprocess, unittest
from v3_devices_test import Base, GIT, devices, git

@unittest.skipUnless(GIT, 'git is required')
class DevicesDetachedHeadPlanTest(Base):
    def test_detached_head_does_not_suggest_set_upstream_to(self):
        vault, state, _ = self.repository()
        git(vault, 'checkout', '--detach', 'HEAD')
        detected = devices.detect(vault, state)
        self.assertIsNone(detected['computers']['branch'])
        plan = devices.plan(vault, state, {'level': 'computers'})
        for steps in (detected['levels']['computers']['needs'], plan['manual_steps']):
            text = ' '.join(steps).lower()
            self.assertIn('detached', text)
            self.assertNotIn('--set-upstream-to', text)
    def test_a_stopped_rebase_does_not_suggest_another_branch(self):
        vault, state, note = self.repository()
        git(vault, 'branch', 'other')
        for branch in ('main', 'other'):
            git(vault, 'checkout', branch)
            note.write_text(branch, encoding='utf-8')
            git(vault, 'commit', '-am', branch)
        result = subprocess.run([GIT, '-C', str(vault), 'rebase', 'main'], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        plan = devices.plan(vault, state, {'level': 'computers'})
        self.assertNotIn('checkout', ' '.join(plan['manual_steps']).lower())
        self.assertIn('rebase', ' '.join(plan['warnings']).lower())
        needs = devices.detect(vault, state)['levels']['computers']['needs']
        self.assertEqual(len(needs), 1)
        self.assertIn('rebase', needs[0])
        self.assertIn('devices --sync-once', needs[0])
