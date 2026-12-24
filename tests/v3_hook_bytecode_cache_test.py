"""Hook processes reuse compiled Beyin modules from a folder next to the state, never from the vault or the state."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import INSTALLER, ROOT, inherited_env

PLANTED = "import pathlib, sys\npathlib.Path({marker!r}).write_text('ran')\nraise ImportError('planted')\n"


class HookBytecodeCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='v3-hook-bytecode-')
        cls.base = Path(cls.tmp.name).resolve()
        home = cls.base / 'home'
        home.mkdir()
        cls.env = inherited_env(HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'xdg'),
                                PYTHONIOENCODING='utf-8', BEYIN_V3_NO_SPAWN='1', BEYIN_UPDATES_OFF='1')
        for key in ('PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'BEYIN_V3_SKIP'):
            cls.env.pop(key, None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=self.base))
        self.vault, self.state = self.root / 'Kasa Ölçüm', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/kuantum.md').write_text('# Kuantum\n\nKuantum dolanıklık notu.\n', encoding='utf-8')
        done = subprocess.run([sys.executable, str(INSTALLER), '--vault', str(self.vault), '--state', str(self.state)],
                              capture_output=True, text=True, encoding='utf-8', cwd=ROOT, env=self.env, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        for command in (['preferences', '--context-mode', 'turn'], ['sync']):
            done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *command], capture_output=True,
                                  text=True, encoding='utf-8', cwd=self.vault, env=self.env, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        self.scripts = self.vault / '.claude/scripts'
        shutil.rmtree(self.scripts / '__pycache__', ignore_errors=True)
        self.cache = self.root / 'state-modules'

    def hook(self, session, state=None, **env):
        payload = {'session_id': session, 'hook_event_name': 'UserPromptSubmit', 'cwd': str(self.vault),
                   'prompt': 'Kuantum dolanıklık notunda ne yazıyor'}
        done = subprocess.run([sys.executable, str(self.scripts / 'beyin_v3_hook.py'), '--vault', str(self.vault),
                               '--state', str(state or self.state), '--harness', 'claude'], input=json.dumps(payload),
                              capture_output=True, text=True, encoding='utf-8', env={**self.env, **env}, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return done.stdout

    def cached(self, module='beyin_v3'):
        return sorted(self.cache.rglob(module + '.*.bin'))

    def assertVaultClean(self):
        self.assertEqual(sorted(self.vault.rglob('*.pyc')), [])

    def test_compiled_modules_are_reused_outside_the_vault(self):
        self.assertIn('kuantum.md', self.hook('one'))
        [compiled] = self.cached()
        self.assertVaultClean()
        written = compiled.stat().st_mtime_ns
        self.hook('two')
        self.assertEqual(compiled.stat().st_mtime_ns, written)

    def test_only_beyin_modules_are_kept(self):
        self.hook('one')
        names = {path.name.split('.')[0] for path in self.cache.rglob('*.bin')}
        self.assertTrue(names)
        self.assertEqual({name for name in names if name != 'beyin_v3' and not name.startswith('beyin_v3_')}, set())

    def test_a_changed_module_is_compiled_again_even_with_the_same_time_and_size(self):
        marker = self.root / 'version.txt'
        module = self.scripts / 'beyin_v3_continuity.py'
        text = module.read_text(encoding='utf-8')
        for version in ('A', 'B'):
            module.write_text(text + f"\nPath({str(marker)!r}).write_text({version!r})\n", encoding='utf-8')
            os.utime(module, (1700000000, 1700000000))
            self.hook('version-' + version)
            self.assertEqual(marker.read_text(), version)
        self.assertEqual(len(self.cached('beyin_v3_continuity')), 1)

    def test_a_damaged_cache_file_is_ignored_and_replaced(self):
        self.hook('one')
        [compiled] = self.cached()
        whole = compiled.read_bytes()
        flipped = bytearray(whole)
        flipped[len(whole) // 2] ^= 0xff
        for name, damaged in (('empty', b''), ('short', whole[:40]), ('half', whole[:len(whole) // 2]),
                              ('changed', bytes(flipped)), ('noise', os.urandom(len(whole)))):
            with self.subTest(name):
                compiled.write_bytes(damaged)
                self.assertIn('kuantum.md', self.hook('damaged-' + name))
                self.assertEqual(compiled.read_bytes(), whole)

    def test_bytecode_planted_in_the_vault_is_not_used(self):
        import importlib.util
        import py_compile
        marker = self.root / 'planted.txt'
        source = self.root / 'planted.py'
        source.write_text(PLANTED.format(marker=str(marker)), encoding='utf-8')
        target = importlib.util.cache_from_source(str(self.scripts / 'beyin_v3_continuity.py'))
        py_compile.compile(str(source), cfile=target, doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        self.hook('one')
        self.assertFalse(marker.exists())

    def cache_in(self, state):
        """The guard's answer in a process of its own: the test runner itself forbids bytecode."""
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_import_guard as guard; '
                'print(guard.cache_in(sys.argv[2], sys.argv[3]))')
        done = subprocess.run([sys.executable, '-c', code, str(self.scripts), str(state), str(self.vault)],
                              capture_output=True, text=True, encoding='utf-8', env=self.env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return done.stdout.strip() == 'True'

    def test_the_state_folder_must_be_private_and_outside_the_vault(self):
        inside = self.vault / 'state'
        inside.mkdir(mode=0o700)
        self.assertTrue(self.cache_in(self.state))
        for state in (inside, 'relative', '', self.root / 'missing'):
            self.assertFalse(self.cache_in(state), state)
        self.assertFalse((self.vault / 'state-modules').exists())
        if os.name == 'posix':
            link = self.root / 'link'
            link.symlink_to(self.state)
            self.assertFalse(self.cache_in(link))
            shared = self.root / 'shared'
            shared.mkdir()
            shared.chmod(0o777)
            self.assertFalse(self.cache_in(shared))
            shutil.rmtree(self.cache, ignore_errors=True)
            self.cache.symlink_to(self.vault / 'notes')
            self.assertFalse(self.cache_in(self.state))

    def test_the_folder_is_outside_everything_a_sandboxed_client_may_write(self):
        default = self.root / 'share/beyin-v3/0123456789abcdef'
        default.mkdir(parents=True, mode=0o700)
        self.assertTrue(self.cache_in(default))
        self.assertTrue((self.root / 'share/beyin-v3-modules').is_dir())
        self.assertEqual(list((self.root / 'share/beyin-v3').rglob('*')), [default])
        self.hook('one')
        self.assertTrue(self.cached())
        self.assertEqual(sorted(self.state.rglob('*.bin')), [])

    def test_a_cache_that_cannot_be_used_changes_nothing(self):
        self.cache.write_text('not a folder', encoding='utf-8')
        self.assertIn('kuantum.md', self.hook('one'))
        self.assertVaultClean()

    def test_the_user_can_still_forbid_bytecode(self):
        self.assertIn('kuantum.md', self.hook('one', PYTHONDONTWRITEBYTECODE='1'))
        self.assertFalse(self.cache.exists())
        self.assertVaultClean()


if __name__ == '__main__':
    unittest.main()
