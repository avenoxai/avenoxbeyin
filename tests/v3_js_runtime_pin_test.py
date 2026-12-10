"""The installed JavaScript adapters accept the same Unicode runtime locator."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from v3_package_helpers import install, isolated_env


NODE = shutil.which('node')
DRIVER = """
import { pathToFileURL } from "node:url"
const [path, harness, vault] = process.argv.slice(1)
const plugin = await import(pathToFileURL(path).href)
let hooks = {}
if (harness === "opencode") {
  hooks = await plugin.BeyinV3({directory: vault})
} else {
  plugin.default({on: (name, fn) => { hooks[name] = fn }, registerFlag: () => {}, getFlag: () => undefined})
}
console.log(JSON.stringify(Object.keys(hooks).sort()))
"""


@unittest.skipUnless(NODE, 'node is required to execute the installed JavaScript adapters')
class JavaScriptRuntimePinTest(unittest.TestCase):
    def test_installed_adapters_register_with_a_bom_runtime_pin(self):
        with tempfile.TemporaryDirectory(prefix='v3-js-runtime-pin-') as tmp:
            root = Path(tmp)
            vault, state = root / 'vault', root / 'pinned-state'
            vault.mkdir()
            env = isolated_env(root / 'home')
            installed = install(vault, state, env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
            # OpenCode loads the plugin as ESM, including on Node without syntax detection.
            (vault / '.opencode/plugins/package.json').write_text('{"type":"module"}\n', encoding='utf-8')
            pin = vault / '.beyin-runtime.json'
            config = pin.read_bytes()
            bom = b'\xef\xbb\xbf'
            paths = {
                'opencode': '.opencode/plugins/beyin-v3.js',
                'omp': '.omp/hooks/pre/beyin-v3.ts',
                'pi': '.pi/extensions/beyin-v3.ts',
            }
            for harness, relative in paths.items():
                with self.subTest(harness=harness):
                    path = vault / relative
                    command = [NODE, '--input-type=module', '-e', DRIVER, str(path), harness, str(vault)]
                    expected = None
                    for payload, absolute in (
                            (config, True),
                            (bom + config, True),
                            (bom + b'{"state":"relative/state"}', False)):
                        pin.write_bytes(payload)
                        result = subprocess.run(command, cwd=vault, env=env, capture_output=True, timeout=30)
                        if path.suffix == '.ts' and b'ERR_UNKNOWN_FILE_EXTENSION' in result.stderr:
                            self.skipTest('node cannot import the installed TypeScript extension')
                        self.assertEqual(result.returncode, 0, result.stderr)
                        hooks = json.loads(result.stdout)
                        if expected is None:
                            self.assertTrue(hooks)
                            expected = hooks
                        else:
                            self.assertEqual(hooks, expected if absolute else [])
                        self.assertEqual(pin.read_bytes(), payload)
