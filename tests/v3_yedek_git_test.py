"""Exercise the actual local Git transport. No real credentials, GitHub, or age executable required."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_package_helpers import ScratchDirectory, inherited_env

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_yedek_git as transport  # noqa: E402


class Addresses(unittest.TestCase):
    def test_only_github_without_credentials_or_local_bare_path(self):
        for prefix in ('https://github.com/', 'git@github.com:'):
            address = prefix + 'user/repo.git'
            self.assertEqual(transport.validate_remote(address), address)
        for address in ('https://user:PRIVATE@github.com/a/b', 'https://github.com/a/b?PRIVATE',
                        'https://github.com.evil/a/b', 'git@github.com:x/..', 'https://github.com/a/b\n',
                        'file:///tmp/repo', 'ext::bad', '--upload-pack=bad', './repo', ''):
            with self.subTest(address=address), self.assertRaises(ValueError) as err:
                transport.validate_remote(address)
            self.assertNotIn('PRIVATE', str(err.exception))


@unittest.skipUnless(shutil.which('git'), 'Git required')
class CiphertextTransport(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.store = self.root / 'encrypted'
        self.store.mkdir()
        self.remote = str(self.root / 'Özel yedek.git')
        self.env = {k: v for k, v in inherited_env().items() if not k.upper().startswith('GIT_')}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        HOME=str(self.root), USERPROFILE=str(self.root))
        self.git('init', '--bare', '--template=', self.remote)
        self.head = self.store / 'head.age'
        self.body = self.store / ('a' * 32 + '.age')
        self.head.write_bytes(transport.HEADER + b'one')
        self.body.write_bytes(transport.HEADER + b'payload\0\r\n')

    def git(self, *args, data=b''):
        cmd = ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', *args]
        result = subprocess.run(cmd, input=data, env=self.env, cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def hashes(self):
        return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in self.store.iterdir()}

    def push(self):
        return transport.push(self.store, self.remote, expected=self.hashes())

    def test_private_history_reuses_unchanged_objects_and_restores_any_revision(self):
        trace = self.root / 'trace'
        (self.root / 'PRIVATE.md').write_text('PRIVATE', encoding='utf-8')
        other_git = self.root / 'unrelated'
        with patch.dict(os.environ, GIT_DIR=str(other_git), GIT_TRACE=str(trace),
                        GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='user.name', GIT_CONFIG_VALUE_0='PRIVATE'):
            first = self.push()
            self.head.write_bytes(transport.HEADER + b'two')
            second = self.push()
            self.assertEqual(self.push(), second)
            self.body.unlink()
            third = self.push()
            self.assertEqual(transport.fetch(self.root / 'latest', self.remote), third)
            self.assertEqual(transport.fetch(self.root / 'past', self.remote, first), first)
        self.assertFalse(trace.exists())
        self.assertFalse(other_git.exists())
        self.assertEqual((self.root / 'past/head.age').read_bytes(), transport.HEADER + b'one')
        self.assertEqual((self.root / 'past' / self.body.name).read_bytes(), transport.HEADER + b'payload\0\r\n')
        self.assertEqual([p.name for p in (self.root / 'latest').iterdir()], ['head.age'])
        history = self.git('-C', self.remote, 'log', '--all', '--name-only', '--format=%an <%ae> %s')
        self.assertNotIn(b'PRIVATE', history)
        self.assertEqual(history.count(b'Beyin backup'), 3)
        self.assertEqual(history.count(self.body.name.encode()), 2)  # added once, then deleted

    def test_rejects_unexpected_files_wrong_content_and_oversize(self):
        expected = self.hashes()
        unexpected = self.store / 'note.md'
        unexpected.write_bytes(b'PRIVATE')
        with self.assertRaises(ValueError):
            transport.push(self.store, self.remote, expected=expected)
        unexpected.unlink()
        with patch.object(transport, 'MAX_TOTAL', 40), self.assertRaises(ValueError):
            self.push()
        self.head.write_bytes(transport.HEADER + b'tampered')
        with self.assertRaises(ValueError):
            transport.push(self.store, self.remote, expected=expected)
        self.head.write_bytes(b'PRIVATE')
        with self.assertRaises(ValueError):
            self.push()
        self.assertEqual(self.git('ls-remote', self.remote), b'')

    def test_interrupted_push_retries_and_another_writer_cannot_take_over(self):
        real = transport._git

        def interrupted(repo, command, *args, **kwargs):
            if command == 'push':
                raise ValueError('interrupted')
            return real(repo, command, *args, **kwargs)

        with patch.object(transport, '_git', side_effect=interrupted), self.assertRaises(ValueError):
            self.push()
        self.assertEqual(self.git('ls-remote', self.remote), b'')
        self.head.write_bytes(transport.HEADER + b'replaced before publication')
        revision = self.push()
        self.assertEqual(self.git('-C', self.remote, 'rev-list', '--count', '--all'), b'1')
        clone = self.root / 'another' / 'encrypted'
        shutil.copytree(self.store, clone)
        with self.assertRaises(ValueError):
            transport.push(clone, self.remote, expected=self.hashes())
        self.assertIn(revision.encode(), self.git('ls-remote', self.remote))
        another = str(self.root / 'different.git')
        self.git('init', '--bare', '--template=', another)
        with self.assertRaises(ValueError):
            transport.push(self.store, another, expected=self.hashes())
        self.assertEqual(self.git('ls-remote', another), b'')

    def test_first_backup_has_time_on_a_slow_line(self):
        run, waits = subprocess.run, {}

        def timed(command, **kwargs):
            waits.update({word: kwargs['timeout'] for word in ('push', 'fetch', 'ls-remote') if word in command})
            return run(command, **kwargs)

        with patch.object(transport.subprocess, 'run', side_effect=timed):
            self.push()
            transport.fetch(self.root / 'latest', self.remote)
        for word in ('push', 'fetch'):
            self.assertGreater(waits[word] * 1_000_000 / 8, transport.MAX_TOTAL)  # the documented limit at 1 Mbit/s
        self.assertEqual(waits['ls-remote'], 600)

    def test_lost_response_is_reconciled_but_rolled_back_remote_is_refused(self):
        first = self.push()
        self.head.write_bytes(transport.HEADER + b'second')
        real = transport._git

        def lose_reply(repo, command, *args, **kwargs):
            result = real(repo, command, *args, **kwargs)
            if command == 'push':
                raise ValueError('lost reply')
            return result

        with patch.object(transport, '_git', side_effect=lose_reply), self.assertRaises(ValueError):
            self.push()
        self.assertNotEqual(first, self.push())
        self.assertEqual(self.git('-C', self.remote, 'rev-list', '--count', '--all'), b'2')
        self.git('-C', self.remote, 'update-ref', transport.REF, first)
        with self.assertRaises(ValueError):
            self.push()
        self.assertIn(first.encode(), self.git('ls-remote', self.remote))

    def test_fetch_rejects_non_files_untrusted_names_and_partial_ids_before_extraction(self):
        dest = self.root / 'restored'
        with self.assertRaises(ValueError):
            transport.fetch(dest, self.remote, 'HEAD')
        with self.assertRaises(ValueError):
            transport.fetch(dest, self.remote, 'abc')
        def git(*args, **kw):
            return self.git('-C', self.remote, *args, **kw)

        blob = git('hash-object', '-w', '--stdin', data=transport.HEADER + b'test')
        for entry in (b'120000 blob ' + blob + b'\thead.age', b'100644 blob ' + blob + b'\tnote.md'):
            tree = git('mktree', data=entry + b'\n')
            commit = git('commit-tree', tree.decode(), data=b'invalid\n')
            git('update-ref', transport.REF, commit.decode())
            with self.assertRaises(ValueError):
                transport.fetch(dest, self.remote)
            self.assertEqual(list(dest.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
