import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from v3_package_helpers import ROOT, inherited_env

HOOK = ROOT / 'template/.claude/scripts/beyin_v3_hook.py'

class HookFuzzingTest(unittest.TestCase):
    def test_hook_malformed_inputs_never_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault, state = Path(tmp) / 'vault', Path(tmp) / 'state'
            vault.mkdir()
            state.mkdir()
            command = [sys.executable, HOOK, '--vault', vault, '--state', state, '--harness', 'codex']
            for payload in (b'', b'{', b'\xef\xbb\xbf{}', b'{"foo": "' + b'a' * 1100000 + b'"}'):
                with self.subTest(size=len(payload)):
                    # Strip BEYIN_V3_SKIP so the hook really parses the input (#169).
                    result = subprocess.run(command, input=payload, capture_output=True, env=inherited_env(), timeout=60)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIsInstance(json.loads(result.stdout), dict)

if __name__ == "__main__":
    unittest.main()
