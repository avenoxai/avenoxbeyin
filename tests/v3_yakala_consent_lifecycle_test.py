import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from v3_in_process import run_here
from v3_package_helpers import build_package, inherited_env, isolated_env

# Load the installed module in a fresh process, not the checkout's imported module.
PROBE = r'''
import io, json, pathlib, socket, sys
from contextlib import nullcontext
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import beyin_v3_yakala as y
state, mode = pathlib.Path(sys.argv[2]), sys.argv[3]
approval = state / 'yakala/defuddle-approval.json'
if mode == 'approve':
    with patch('sys.stdin', io.StringIO('yes\n')) as terminal, patch.object(terminal, 'isatty', return_value=True):
        assert y._prompt_defuddle_approval(state)
else:
    saved = approval.read_bytes()
    data = json.loads(saved)
    for raw in (saved, None, b'{', b'[]', json.dumps(dict(data, schema=2)).encode(),
                json.dumps(dict(data, version='defuddle@0.0.0')).encode()):
        if raw is None:
            approval.unlink()
        elif raw != saved:
            approval.write_bytes(raw)
        with patch.object(y, '_safe_network_url'), patch.object(y, '_HelperNetwork', nullcontext), \
             patch.object(socket, 'create_connection', side_effect=AssertionError('offline fixture')), \
             patch.object(y, '_run', return_value=(0, json.dumps({'content': 'x' * 100}), '')) as run, \
             patch('sys.stdin', io.StringIO('yes\n')):
            text = y.via_defuddle('https://example.com/article', {'npx': 'synthetic-npx'}, state=state)
        assert run.call_count == int(raw == saved) and bool(text) == (raw == saved), raw
        assert (approval.read_bytes() if approval.exists() else None) == raw
    approval.write_bytes(saved)
'''

class ConsentPackageLifecycleTest(unittest.TestCase):
    def test_real_zip_update_and_rollback_preserve_consent_contract(self):
        with tempfile.TemporaryDirectory(prefix='consent-lifecycle-') as tmp:
            root = Path(tmp)
            env = inherited_env(**isolated_env(root / 'home'))
            for name in ('CONFIG', 'CACHE', 'DATA', 'STATE'):
                env['XDG_' + name + '_HOME'] = str(root / name.lower())
            env['XDG_RUNTIME_DIR'] = str(root / 'runtime-dir')
            def run(*args):
                result = subprocess.run([sys.executable, *map(str, args)], cwd=root, env=env,
                                        stdin=subprocess.DEVNULL, capture_output=True,
                                        text=True, encoding='utf-8', timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout

            def run_script(script, *args):
                result = run_here(script, list(args), root, env)
                out = result.stdout.decode('utf-8', errors='replace')
                err = result.stderr.decode('utf-8', errors='replace')
                self.assertEqual(result.returncode, 0, out + err)
                return out

            old = build_package(root / 'old.zip', '3.0.0', env)
            new = build_package(root / 'new.zip', '3.0.1', env)
            unpacked = root / 'package'
            with zipfile.ZipFile(old) as package:
                package.extractall(unpacked)
            vault, state = root / 'Synthetic Vault', root / 'state'
            vault.mkdir()
            run_script(unpacked / 'scripts/install_v3.py', '--vault', vault, '--state', state, '--version', '3.0.0')
            runtime = vault / '.claude/scripts'
            approval = state / 'yakala/defuddle-approval.json'
            run('-c', PROBE, runtime, state, 'approve')
            saved = approval.read_bytes()
            record = json.loads(saved)
            self.assertEqual(record['schema'], 1)
            self.assertIs(record['approved'], True)

            for arguments, status, version in (
                    (('update', '--package', new), 'updated', '3.0.1'),
                    (('rollback',), 'rolled_back', '3.0.0')):
                with self.subTest(operation=arguments[0]):
                    result = json.loads(run_script(vault / 'beyin.py', *arguments))
                    self.assertEqual(result['status'], status)
                    self.assertEqual((vault / '.beyin-version').read_text().strip(), version)
                    self.assertEqual(approval.read_bytes(), saved)
                    run('-c', PROBE, runtime, state, 'valid')
                    self.assertEqual(approval.read_bytes(), saved)
