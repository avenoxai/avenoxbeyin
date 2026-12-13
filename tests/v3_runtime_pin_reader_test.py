"""Every reader of .beyin-runtime.json reads it the same tolerant, bounded way.

The installer writes a small regular UTF-8 file. A hand edit on Windows (Notepad, PowerShell 5)
adds a BOM, which the installer and the hook reconciler accept; the CLI, the web view, the usage
panel, Yakala and the OpenCode, OMP and Pi adapters must accept it too, and land in the same
state. A pipe, device or oversized file at that name is treated as unreadable: no reader may
block on it or buffer it without end, least of all the adapters, which run inside the client.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
INSTALLER = ROOT / 'scripts/install_v3.py'
PANEL = ROOT / 'extras/kullanim-paneli'
RUNTIMES = [path for path in (shutil.which('node'), shutil.which('bun')) if path]
POSIX_FIFO = hasattr(os, 'mkfifo') and sys.platform != 'win32'
BOM = b'\xef\xbb\xbf'

# Loads every Python reader of the pin and prints the state each one picks, as JSON.
PY_READERS = textwrap.dedent(r'''
    import importlib.util, json, sys
    from pathlib import Path
    root, vault = Path(sys.argv[1]), Path(sys.argv[2])
    scripts = root / 'template/.claude/scripts'
    sys.path[:0] = [str(scripts), str(root / 'extras/kullanim-paneli')]

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    cli = load('pin_cli', root / 'scripts/beyin_v3.py')
    web = load('pin_web', scripts / 'beyin_v3_web.py')
    yakala = load('pin_yakala', scripts / 'beyin_v3_yakala.py')
    notice = load('pin_notice', scripts / 'beyin_v3_yakala_notice.py')
    panel = load('pin_panel', root / 'extras/kullanim-paneli/panel.py')
    result = {
        'web': str(web._state_for(vault, cli)),
        'panel': str(panel.resolve_state(vault, None, cli)[1]),
        'yakala': str(yakala.resolve_state(vault)),
        'notice': str(notice.resolve_state(vault)),
        'doctor_pin': cli.state_location(vault, cli.default_state(vault))['pin_status'],
        'default': str(cli.default_state(vault)),
    }
    print(json.dumps(result))
''')

# Loads each generated adapter the way its host does: import, then call the factory.
JS_DRIVER = r'''
import { pathToFileURL } from "node:url"
const [kind, plugin] = process.argv.slice(2)
const mod = await import(pathToFileURL(plugin).href)
let keys
if (kind === "opencode") keys = Object.keys(await mod.BeyinV3({}))
else {
  const seen = {}
  mod.default({ on: (name) => { seen[name] = 1 }, registerFlag() {}, getFlag() {}, events: { emit() {}, on() {} } })
  keys = Object.keys(seen)
}
console.log(JSON.stringify({ kind, keys }))
process.exit(0)
'''


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    with patch.object(sys, 'path', [str(SCRIPTS), *sys.path]):
        spec.loader.exec_module(module)
    return module


class RuntimePinReaderTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='beyin-runtime-pin-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault = self.root / 'vault'
        self.home = self.root / 'home'
        self.state = self.root / 'ozel-state'
        for folder in (self.vault, self.home):
            folder.mkdir()
        self.pin = self.vault / '.beyin-runtime.json'
        self.env = inherited_env(HOME=str(self.home), USERPROFILE=str(self.home),
                                 XDG_STATE_HOME=str(self.root / 'xdg'),
                                 LOCALAPPDATA=str(self.home / 'local'), APPDATA=str(self.home / 'roaming'),
                                 BEYIN_UPDATES_OFF='1', BEYIN_V3_NO_SPAWN='1', BEYIN_V3_SKIP='1',
                                 BEYIN_V3_INTERNAL='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 BROWSER=os.devnull)

    def write_pin(self, data=None, bom=False):
        raw = json.dumps({'state': str(self.state), 'schema': 1} if data is None else data).encode('utf-8')
        self.pin.write_bytes((BOM if bom else b'') + raw)

    def make_fifo(self):
        os.mkfifo(self.pin)

    def make_oversized(self):
        # Valid JSON naming the custom state, behind 1 MiB of whitespace: never the installer's file.
        self.pin.write_bytes(b' ' * (1024 * 1024) + json.dumps({'state': str(self.state)}).encode('utf-8'))

    def python_readers(self):
        try:
            result = subprocess.run([sys.executable, '-c', PY_READERS, str(ROOT), str(self.vault)],
                                    cwd=self.root, env=self.env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=120)
        except subprocess.TimeoutExpired:
            self.fail('a Python reader of .beyin-runtime.json blocked')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return json.loads(result.stdout)

    def test_cli_accepts_a_bom_pin_like_the_installer(self):
        result = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state)],
                                cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8',
                                timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.pin.write_bytes(BOM + self.pin.read_bytes())
        for command in (['doctor'], ['context', 'x']):
            with self.subTest(command=command[0]):
                result = subprocess.run([sys.executable, 'beyin.py', '--json', *command], cwd=self.vault,
                                        env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=600)
                self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-3000:])
                self.assertNotIn('Kurulum ayari okunamadi', result.stdout + result.stderr)
                if command[0] == 'doctor':
                    location = json.loads(result.stdout)['state_location']
                    self.assertEqual(location['pin_status'], 'present')
                    self.assertEqual(Path(location['effective_state']).resolve(), self.state.resolve())

    def test_python_readers_take_the_pinned_state_from_a_bom_pin(self):
        self.write_pin(bom=True)
        picked = self.python_readers()
        for reader in ('web', 'panel', 'yakala', 'notice'):
            with self.subTest(reader=reader):
                self.assertEqual(Path(picked[reader]).resolve(), self.state.resolve())
        self.assertEqual(picked['doctor_pin'], 'present')

    def test_python_readers_ignore_an_oversized_pin(self):
        self.make_oversized()
        picked = self.python_readers()
        for reader in ('web', 'panel', 'yakala', 'notice'):
            with self.subTest(reader=reader):
                self.assertEqual(Path(picked[reader]).resolve(), Path(picked['default']).resolve())

    def make_deeply_nested(self):
        # Under the size cap, nested past the json decoder's limit (RecursionError on python3.11),
        # the case beyin_v3.load_json turns into malformed JSON for every other vault file.
        depth = 30000
        self.pin.write_bytes(b'{"state": ' + b'[' * depth + b']' * depth + b'}')
        self.assertLessEqual(self.pin.stat().st_size, 64 * 1024)

    def test_python_readers_treat_a_deeply_nested_pin_as_malformed(self):
        self.make_deeply_nested()
        picked = self.python_readers()
        for reader in ('web', 'panel', 'yakala', 'notice'):
            with self.subTest(reader=reader):
                self.assertEqual(Path(picked[reader]).resolve(), Path(picked['default']).resolve())
        self.assertEqual(picked['doctor_pin'], 'unreadable')

    def test_cli_names_a_deeply_nested_pin_instead_of_crashing(self):
        result = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state)],
                                cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf-8',
                                timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        self.make_deeply_nested()
        for command in (['doctor'], ['context', 'x']):
            with self.subTest(command=command[0]):
                result = subprocess.run([sys.executable, 'beyin.py', '--json', *command], cwd=self.vault,
                                        env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=600)
                output = result.stdout + result.stderr
                self.assertNotIn('RecursionError', output)
                # python3.11 cannot decode it: the named-file error. A newer decoder reads a list,
                # which is no state path, so the local default is used and the command succeeds.
                if result.returncode:
                    self.assertIn('Kurulum ayari okunamadi: .beyin-runtime.json', output)

    @unittest.skipUnless(POSIX_FIFO, 'named pipes at a vault path exist only on POSIX')
    def test_python_readers_do_not_block_on_a_pipe(self):
        self.make_fifo()
        picked = self.python_readers()
        for reader in ('web', 'panel', 'yakala', 'notice'):
            with self.subTest(reader=reader):
                self.assertEqual(Path(picked[reader]).resolve(), Path(picked['default']).resolve())

    def adapters(self):
        plugins = {}
        for kind, name in (('opencode', 'beyin_v3_opencode'), ('omp', 'beyin_v3_omp'), ('pi', 'beyin_v3_pi')):
            module = _load('runtime_pin_' + name, SCRIPTS / (name + '.py'))
            for relative, data in module.plan_plugin(self.vault, None).items():
                path = self.vault / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix == '.ts':  # the same bytes; Node needs a module extension
                    path = path.with_suffix('.mjs')
                path.write_bytes(data)
                plugins[kind] = path
        driver = self.root / 'driver.mjs'
        driver.write_text(JS_DRIVER, encoding='utf-8')
        return driver, plugins

    def load_adapters(self, driver, plugins):
        env = dict(self.env, BEYIN_PYTHON=str(self.root / 'no-python'))
        loaded = {}
        for runtime in RUNTIMES:
            for kind, plugin in plugins.items():
                try:
                    result = subprocess.run([runtime, str(driver), kind, str(plugin)], cwd=self.root, env=env,
                                            capture_output=True, text=True, encoding='utf-8', timeout=30)
                except subprocess.TimeoutExpired:
                    self.fail(f'{Path(runtime).name}: the {kind} adapter blocked while loading the runtime pin')
                self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                loaded[(Path(runtime).name, kind)] = json.loads(result.stdout.strip().splitlines()[-1])['keys']
        return loaded

    @unittest.skipUnless(RUNTIMES, 'node or bun is required to load the generated adapters')
    def test_adapters_accept_a_bom_pin(self):
        driver, plugins = self.adapters()
        self.write_pin(bom=True)
        for (runtime, kind), keys in self.load_adapters(driver, plugins).items():
            with self.subTest(runtime=runtime, kind=kind):
                self.assertTrue(keys, 'a BOM pin must register the lifecycle handlers')

    @unittest.skipUnless(RUNTIMES, 'node or bun is required to load the generated adapters')
    def test_adapters_ignore_an_oversized_pin(self):
        driver, plugins = self.adapters()
        self.make_oversized()
        for (runtime, kind), keys in self.load_adapters(driver, plugins).items():
            with self.subTest(runtime=runtime, kind=kind):
                self.assertEqual(keys, [])

    @unittest.skipUnless(RUNTIMES and POSIX_FIFO, 'node or bun and POSIX named pipes are required')
    def test_adapters_do_not_block_the_client_on_a_pipe(self):
        driver, plugins = self.adapters()
        self.make_fifo()
        for (runtime, kind), keys in self.load_adapters(driver, plugins).items():
            with self.subTest(runtime=runtime, kind=kind):
                self.assertEqual(keys, [])


if __name__ == '__main__':
    unittest.main()
