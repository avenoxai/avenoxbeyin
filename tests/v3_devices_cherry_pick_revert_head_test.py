import subprocess, unittest
from v3_devices_test import Base, GIT, devices, git

@unittest.skipUnless(GIT, 'git is required')
class DevicesCherryPickRevertHeadTest(Base):
    def test_staged_resolution_still_needs_continue(self):
        for command in ('revert', 'cherry-pick'):
            with self.subTest(command=command):
                vault, state, note = self.repository(command)
                devices.apply(vault, state, {'level': 'computers'})
                note.write_text('second', encoding='utf-8')
                git(vault, 'commit', '-am', 'second')
                commit = git(vault, 'rev-parse', 'HEAD')
                if command == 'cherry-pick':
                    git(vault, 'checkout', '-b', 'side', 'HEAD^')
                note.write_text('third', encoding='utf-8')
                git(vault, 'commit', '-am', 'third')
                conflict = subprocess.run([GIT, '-C', str(vault), command, '--no-edit', commit], capture_output=True)
                self.assertNotEqual(conflict.returncode, 0)
                note.write_text('resolved', encoding='utf-8')
                git(vault, 'add', '-A')
                self.assertTrue(devices.detect(vault, state)['computers']['in_progress_conflict'])
                result = devices.sync_once(vault, state)
                self.assertEqual((result['status'], result['phase']), ('conflict', 'preflight'))
                self.assertIn('git ' + command, ' '.join(result['recovery_steps']))
