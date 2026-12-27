"""All pin readers accept a Windows BOM and reject unsafe files without hanging."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import textwrap
import unittest

from v3_package_helpers import ScratchDirectory, inherited_env, run_installer

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
RUNTIMES = [path for path in (shutil.which('node'), shutil.which('bun')) if path]
POSIX_FIFO = hasattr(os, 'mkfifo') and sys.platform != 'win32'
BOM = b'\xef\xbb\xbf'

NESTED = b'{"state": ' + b'[' * 30000 + b']' * 30000 + b'}'  # below 64 KiB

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
const result = {}
for (const [kind, file] of Object.entries(JSON.parse(process.argv[2]))) {
  const mod = await import(pathToFileURL(file).href)
  const seen = {}
  if (kind === "opencode") Object.assign(seen, await mod.BeyinV3({}))
  else mod.default({ on: name => { seen[name] = 1 }, registerFlag() {}, getFlag() {}, events: { emit() {}, on() {} } })
  result[kind] = Object.keys(seen).length > 0
}
console.log(JSON.stringify(result))
process.exit(0)
'''


class RuntimePinReaderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory(prefix='beyin-runtime-pin-'))).resolve()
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

    def pins(self, nested=False):
        valid = json.dumps({'state': str(self.state), 'schema': 1}).encode()
        if nested:
            self.pin.write_bytes(NESTED)
            yield 'nested'
        self.pin.write_bytes(BOM + valid)
        yield 'bom'
        self.pin.write_bytes(b' ' * (1024 * 1024) + valid)
        yield 'oversized'
        if POSIX_FIFO:
            self.pin.unlink()
            os.mkfifo(self.pin)
            yield 'pipe'

    def python_readers(self):
        try:
            result = subprocess.run([sys.executable, '-c', PY_READERS, str(ROOT), str(self.vault)],
                                    cwd=self.root, env=self.env, capture_output=True, text=True,
                                    encoding='utf-8', timeout=120)
        except subprocess.TimeoutExpired:
            self.fail('a Python reader of .beyin-runtime.json blocked')
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        return json.loads(result.stdout)

    def test_installed_cli_handles_bom_and_deep_nesting(self):
        result = run_installer(self.vault, self.state, self.env, cwd=self.root, timeout=600, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])
        for kind, data in [('bom', BOM + self.pin.read_bytes()), ('nested', NESTED)]:
            self.pin.write_bytes(data)
            for command in (['doctor'], ['context', 'x']):
                with self.subTest(kind=kind, command=command):
                    result = subprocess.run([sys.executable, 'beyin.py', '--json', *command], cwd=self.vault,
                                            env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=600)
                    output = result.stdout + result.stderr
                    self.assertNotIn('RecursionError', output)
                    if kind == 'nested':
                        # A decoder that can read it falls back to the default. Otherwise identify the file.
                        if result.returncode:
                            self.assertIn('Kurulum ayarı okunamadı: .beyin-runtime.json', output)
                        elif command[0] == 'doctor':
                            self.assertNotEqual(json.loads(result.stdout)['state_location']['pin_status'], 'present')
                    else:
                        self.assertEqual(result.returncode, 0, output[-3000:])
                        self.assertNotIn('Kurulum ayarı okunamadı', output)
                        if command[0] == 'doctor':
                            location = json.loads(result.stdout)['state_location']
                            self.assertEqual(location['pin_status'], 'present')
                            self.assertEqual(Path(location['effective_state']).resolve(), self.state.resolve())

    def test_python_readers_agree(self):
        for kind in self.pins(nested=True):
            with self.subTest(kind=kind):
                picked = self.python_readers()
                expected = self.state if kind == 'bom' else Path(picked['default'])
                for reader in ('web', 'panel', 'yakala', 'notice'):
                    self.assertEqual(Path(picked[reader]).resolve(), expected.resolve(), reader)
                if kind in ('nested', 'bom'):
                    self.assertEqual(picked['doctor_pin'], 'present' if kind == 'bom' else 'unreadable')

    def adapters(self):
        plugins = {}
        for kind, name in (('opencode', 'beyin_v3_opencode'), ('omp', 'beyin_v3_omp'), ('pi', 'beyin_v3_pi')):
            plan = runpy.run_path(str(SCRIPTS / (name + '.py')))['plan_plugin']
            for relative, data in plan(self.vault, None).items():
                path = self.vault / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix == '.ts':  # the same bytes; Node needs a module extension
                    path = path.with_suffix('.mjs')
                path.write_bytes(data)
                plugins[kind] = str(path)
        driver = self.root / 'driver.mjs'
        driver.write_text(JS_DRIVER, encoding='utf-8')
        return driver, plugins

    @unittest.skipUnless(RUNTIMES, 'node or bun is required to load the generated adapters')
    def test_only_bom_pin_registers_handlers(self):
        driver, plugins = self.adapters()
        env = dict(self.env, BEYIN_PYTHON=str(self.root / 'no-python'))
        for pin in self.pins():
            for runtime in RUNTIMES:
                with self.subTest(pin=pin, runtime=runtime):
                    result = subprocess.run([runtime, str(driver), json.dumps(plugins)], cwd=self.root, env=env,
                                            capture_output=True, text=True, encoding='utf-8', timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr[-2000:])
                    self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]),
                                     dict.fromkeys(('opencode', 'omp', 'pi'), pin == 'bom'))
