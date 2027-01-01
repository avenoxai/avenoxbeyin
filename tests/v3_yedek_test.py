"""Offline workflow. Run real age as well when installed, never use the user's key, state or remotes."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, ScratchDirectory, inherited_env

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_yedek as y
import beyin_v3_yedek_pack as pack


class YedekTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault = self.root / 'Özel'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.note = self.vault / 'Müşteri-123.md'
        self.note.write_bytes(b'private-note-123')
        self.key = self.root / 'offline-key.txt'
        self.remote = 'https://github.com/example/backup.git'

    def execute(self, *args):
        return y.execute(y.parser().parse_args(list(map(str, args))), self.vault, self.state)

    def test_opt_in_read_only_preview_and_key_boundary(self):
        self.assertEqual(self.execute('durum'), {'status': 'off'})
        scope = self.execute('kapsam')
        self.assertEqual(scope['files'], 1)
        self.assertNotIn('123', str(scope))
        self.assertEqual(self.execute('kapsam', '--liste')['included'], [self.note.name])
        self.assertFalse(self.state.exists())
        with patch.object(pack, 'setup') as init:
            for key in [self.vault / 'key.txt', self.state / 'key.txt']:
                with self.assertRaises(ValueError):
                    self.execute('kur', '--depo', self.remote, '--anahtar', key)
            (self.vault / '.git').mkdir()
            with self.assertRaises(ValueError):
                self.execute('kur', '--depo', self.remote, '--anahtar', self.key)
            init.assert_not_called()

    def test_failure_does_not_publish_or_print_paths_or_plaintext(self):
        with patch.object(pack, 'setup', return_value='test'):
            self.execute('kur', '--depo', self.remote, '--anahtar', self.key)
        error = io.StringIO()
        with patch.object(pack, 'encrypt', side_effect=OSError(str(self.note))), \
                patch.object(y.transport, 'push') as send, patch.object(os, 'nice', create=True), \
                contextlib.redirect_stderr(error):
            self.assertEqual(y.main(['al'], self.vault, self.state), 1)
            send.assert_not_called()
        self.assertNotIn('123', error.getvalue())
        self.assertTrue(self.execute('durum')['pending'])
        self.assertIsNone(self.execute('durum')['last_push'])

    def test_locked_obsolete_cache_does_not_hide_a_completed_backup(self):
        with patch.object(pack, 'setup', return_value='test'):
            self.execute('kur', '--depo', self.remote, '--anahtar', self.key)
        home = self.state / 'yedek'
        profile = home / json.loads((home / 'config.json').read_bytes())['profile']
        cache = profile / 'cache'
        cache.mkdir(parents=True)
        stale = cache / ('a' * 32 + '.age')
        stale.write_bytes(b'obsolete')
        manifest = dict(files={'note.md': []}, objects={}, revision='b' * 40, proof='c' * 64)
        remove = y.files.remove_file

        def locked(path):
            if path == stale:
                raise PermissionError(str(stale))
            remove(path)

        with patch.object(pack, 'publish', return_value=(manifest, 1)) as send:
            with patch.object(y.files, 'remove_file', locked):
                result = self.execute('al')
            send.assert_called_once()
            self.assertEqual(result['status'], 'saved')
            self.assertEqual(result['warning'], 'cache_cleanup_failed')
            self.assertIn('önbellek', y._human(result))
            self.assertNotIn(str(stale), str(result))
            current = self.execute('durum')
            self.assertFalse(current['pending'])
            for field in ('revision', 'proof'):
                self.assertEqual(result[field], manifest[field])
                self.assertEqual(current[field], result[field])
            self.assertTrue(stale.exists())
            self.assertNotIn('warning', self.execute('al'))
            self.assertFalse(stale.exists())

    def test_concurrent_edit_detected_before_push(self):
        def changed(data, recipient):
            self.note.write_bytes(b'updated during encryption')
            return b'stub'
        with patch.object(pack, 'encrypt', side_effect=changed), patch.object(y.transport, 'push') as push:
            with self.assertRaisesRegex(ValueError, 'değişti'):
                pack.publish(self.vault, self.state, self.root, {'recipient': 'test'}, {})
            push.assert_not_called()

    def test_automatic_wait_releases_lock_and_runs_only_on_request(self):
        with patch.object(y, 'execute', return_value={'status': 'ok'}) as run, \
                patch.object(y.time, 'sleep', side_effect=KeyboardInterrupt) as wait, \
                patch.object(os, 'nice', create=True), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(y.main(['otomatik', '--dakika', '20'], self.vault, self.state), 0)
            run.assert_called_once()
            wait.assert_called_once_with(1200)

    def test_restore_checks_all_files_before_publishing(self):
        store = self.root / 'store'
        store.mkdir()
        (store / 'head.age').write_bytes(b'head')
        group = 'a' * 32 + '.age'
        (store / group).write_bytes(b'group')
        target = self.root / 'result'
        manifest = {'format': 1, 'objects': {group: pack.digest(b'group')},
                    'files': {'first.md': [group, 0, 1, pack.digest(b'a')],
                              'last.md': [group, 1, 1, pack.digest(b'b')]}}
        with patch.object(pack, 'decrypt', side_effect=[pack.encode(manifest), b'ac']):
            with self.assertRaises(ValueError):
                pack.restore(store, target, self.key, pack.digest(b'head'))
        self.assertFalse(target.exists())
        with patch.object(pack, 'decrypt') as decrypt, self.assertRaises(ValueError):
            pack.restore(store, target, self.key, '0' * 64)
        decrypt.assert_not_called()

    @unittest.skipUnless(all(shutil.which(c) for c in ('git', 'age', 'age-keygen')), 'optional age and Git')
    def test_installed_real_age_offline_recovery_and_history(self):
        env = {k: v for k, v in inherited_env().items() if not k.upper().startswith('GIT_')}
        env.update(HOME=str(self.root), USERPROFILE=str(self.root), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM='1', BEYIN_V3_NO_SPAWN='1')

        def call(*args, fail=False):
            result = subprocess.run(list(map(str, args)), env=env, cwd=self.root, capture_output=True, timeout=45)
            self.assertEqual(bool(result.returncode), fail, result.stderr[:200])
            self.assertNotIn(b'AGE-SECRET-KEY-', result.stdout + result.stderr)
            return result.stdout

        def install(vault, state):
            call(sys.executable, '-B', ROOT / 'scripts/install_v3.py', '--vault', vault, '--state', state)

        def here(*args, vault=self.vault, fail=False):
            out = call(sys.executable, '-B', vault / 'beyin.py', 'yedek', *args, '--json', fail=fail)
            if not fail:
                return json.loads(out)

        remote = self.root / 'test.git'
        call('git', 'init', '--bare', '--template=', remote)
        install(self.vault, self.state)
        here('kur', '--depo', remote, '--anahtar', self.key)
        self.assertFalse(call('git', 'ls-remote', remote))
        safe = self.root / 'offline.txt'
        self.key.rename(safe)  # automatic backups have no access to the configured identity path
        original = self.note.read_bytes()
        first = here('al')
        self.assertEqual(here('al')['revision'], first['revision'])
        self.note.write_bytes(b'new-private-text')
        second = here('al')
        self.assertEqual(second['encrypted'], 1)
        self.note.unlink()
        third = here('al')
        self.assertEqual(third['encrypted'], 0)
        self.assertNotEqual(third['revision'], second['revision'])
        call('age-keygen', '-o', self.key)
        target = self.root / 'recovered'
        here('ac', '--anahtar', self.key, '--hedef', target, fail=True)
        self.assertFalse(target.exists())
        here('ac', '--anahtar', safe, '--hedef', target)
        self.assertFalse((target / self.note.name).exists())
        self.assertTrue(here('durum')['last_restore'])
        here('ac', '--anahtar', safe, '--hedef', target, fail=True)
        fresh = self.root / 'fresh'
        fresh.mkdir()
        install(fresh, self.root / 'another-state')
        past = self.root / 'past'
        restore = ['ac', '--depo', remote, '--anahtar', safe, '--hedef', past, '--surum', first['revision']]
        here(*restore, vault=fresh, fail=True)
        here(*restore, '--kanit', second['proof'], vault=fresh, fail=True)
        self.assertFalse(past.exists())
        here(*restore, '--kanit', first['proof'], vault=fresh)
        self.assertEqual((past / self.note.name).read_bytes(), original)
        objects = call('git', '-C', remote, 'rev-list', '--objects', '--all')
        for row in objects.splitlines():
            data = call('git', '-C', remote, 'cat-file', '-p', row.split()[0].decode())
            for needle in [b'123.md', original, b'new-private-text']:
                self.assertNotIn(needle, data)
        last = next((self.state / 'yedek').glob('*/last.json'))
        last.write_bytes(b'{')
        here('al', fail=True)
        self.assertGreater(here('al', '--tam')['encrypted'], 0)
        newer = self.root / 'new.git'
        call('git', 'init', '--bare', '--template=', newer)
        here('kur', '--yenile', '--depo', newer, '--anahtar', self.key, '--mevcut')
        here('al')
        here('ac', '--anahtar', safe, '--hedef', self.root / 'new', fail=True)
        here('ac', '--anahtar', self.key, '--hedef', self.root / 'new')


if __name__ == '__main__':
    unittest.main()
