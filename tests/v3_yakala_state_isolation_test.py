"""Real captures must leave no card locks under the contributor's home."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

from v3_package_helpers import inherited_env, isolate_user_state
from v3_yakala_helpers import ROOT, SCRIPTS, YakalaCase, yakala

CHILD = '''
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import beyin_v3_yakala as y
if sys.argv[3] == 'isolated':
    from v3_package_helpers import isolate_user_state
    isolate_user_state(y)
vault = Path(sys.argv[4])
y.capture(vault, text='Isolation probe text', why='Isolation probe', state=Path(sys.argv[5]))
print(y._capture_lock_path(vault))
'''

class UserStateIsolationTest(YakalaCase):
    def test_isolated_capture_and_unpatched_control(self):
        self.assertIs(isolate_user_state(yakala), yakala.default_state)
        root = yakala.default_state._beyin_test_root
        self.assertEqual(yakala.default_state(self.vault).parent, root)
        self.assertNotEqual(yakala.default_state(self.vault), yakala.default_state(self.root / 'second'))
        self.assertEqual(yakala._capture_lock_path(self.vault).parent, root / 'yakala-card-locks')
        for mode in ('isolated', 'plain'):
            home = self.root / mode
            home.mkdir()
            env = inherited_env(PYTHONIOENCODING='utf-8', HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / 'local'),
                                APPDATA=str(home / 'roaming'), XDG_STATE_HOME=str(home / 'xdg'))
            result = subprocess.run([sys.executable, '-c', CHILD, str(ROOT / 'tests'), str(SCRIPTS), mode,
                                     str(self.vault), str(self.state)], env=env, capture_output=True,
                                    text=True, encoding='utf-8', timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr)
            lock = Path(result.stdout.strip().splitlines()[-1]).resolve()
            if mode == 'isolated':
                self.assertFalse(lock.is_relative_to(home.resolve()))
                self.assertFalse(any(p.is_file() for p in home.rglob('*')))
            elif os.name != 'nt':  # Windows uses a named mutex
                self.assertTrue(lock.is_relative_to(home.resolve()) and lock.is_file())

if __name__ == '__main__':
    unittest.main()
