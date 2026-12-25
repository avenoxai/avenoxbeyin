"""A write that dies before its rename leaves a staging copy of the note in the vault.

`state-compact` must remove those copies: only this engine's exact temp names, only in the folders the
engine writes, only regular entries that are not links, and only once they are old enough that no live
writer can still own them. Everything else in the vault stays as it is.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
from v3_package_helpers import ScratchDirectory, install, isolated_env  # noqa: E402

# Loaded only by a child that names this folder in PYTHONPATH: the process ends at once, without any
# cleanup handler, right before the rename whose source matches KILL_ON_REPLACE, as a hook timeout kill,
# a closed terminal or a power loss would end it.
KILL_BEFORE_RENAME = r'''
import os, re
_pattern = os.environ.get('KILL_ON_REPLACE')
if _pattern:
    _replace = os.replace
    def replace(source, destination, *args, **kwargs):
        if re.search(_pattern, os.fspath(source).replace(os.sep, '/')):
            os._exit(9)
        return _replace(source, destination, *args, **kwargs)
    os.replace = replace
'''
TEMP_NAME = re.compile(r'\.beyin-[a-z0-9_]{8}|\.?beyin-note-[a-z0-9_]{8}(?:\.tmp)?')
HOUR = 3600
PRIVATE = 'GIZLI-PLAN-GOVDESI'


def _age_windows_link(path, when):
    """Set a Windows symbolic link's own write and access times, not its target's."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.SetFileTime.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME),
                                     ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME))
    kernel32.SetFileTime.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    file_write_attributes, share_all, open_existing = 0x100, 0x7, 3
    open_reparse_point, backup_semantics = 0x00200000, 0x02000000
    handle = kernel32.CreateFileW(str(path), file_write_attributes, share_all, None, open_existing,
                                  open_reparse_point | backup_semantics, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ticks = int(when * 10_000_000) + 116444736000000000  # 100 ns steps since 1601-01-01
        stamp = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        if not kernel32.SetFileTime(handle, None, ctypes.byref(stamp), ctypes.byref(stamp)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)


class VaultStagingSweepTest(unittest.TestCase):
    def setUp(self):
        self.temp = ScratchDirectory(prefix='v3-staging-sweep-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'vault-state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        self.vault, self.state = self.vault.resolve(), self.state.resolve()
        self.inject = self.root / 'inject'
        self.inject.mkdir()
        (self.inject / 'sitecustomize.py').write_text(KILL_BEFORE_RENAME, encoding='utf-8')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/plan.md').write_text('---\ntitle: Plan\nvisibility: private\n---\n' + PRIVATE + '\n',
                                                  encoding='utf-8')
        self.cli('sync')

    def cli(self, *args, request=None, kill=None, check=True):
        env = dict(self.env)
        if kill:
            env.update(PYTHONPATH=str(self.inject), KILL_ON_REPLACE=kill)
        done = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *args], cwd=str(self.vault), env=env,
                              input=None if request is None else json.dumps(request), text=True, encoding='utf-8',
                              capture_output=True, timeout=300)
        if check:
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def json(self, *args, **kwargs):
        return json.loads(self.cli(*args, **kwargs).stdout)

    def edit(self, old, new, kill=None):
        sha = self.json('note-read', 'notes/plan.md')['sha256']
        return self.cli('note-edit', '--file', '-', kill=kill, check=kill is None,
                        request={'source': 'notes/plan.md', 'expected_sha256': sha, 'edits': [{'old': old, 'new': new}]})

    def leftovers(self):
        found = []
        for path in sorted(self.vault.rglob('*')):
            parts = path.relative_to(self.vault).parts
            if '.claude' in parts or '.beyin-note-write' in parts:
                continue
            if TEMP_NAME.fullmatch(path.name):
                found.append(path.relative_to(self.vault).as_posix())
        return found

    @staticmethod
    def age(path, seconds):
        past = time.time() - seconds
        if os.utime in os.supports_follow_symlinks:
            os.utime(path, (past, past), follow_symlinks=False)
        elif os.path.islink(path):
            _age_windows_link(path, past)  # os.utime has no follow_symlinks=False on Windows
        else:
            os.utime(path, (past, past))  # not a link: nothing to follow
        # The sweep reads lstat times: the entry itself, never a link's target, must now be old.
        if os.lstat(path).st_mtime > past + 60:
            raise AssertionError('could not age ' + str(path))

    def age_tree(self, path, seconds):
        if path.is_dir() and not path.is_symlink():
            for child in path.iterdir():
                self.age(child, seconds)
        self.age(path, seconds)

    def test_interrupted_writer_stages_expire_but_completed_backups_stay(self):
        folder = self.vault / '.beyin-note-write'
        folder.mkdir(exist_ok=True)
        ignore = folder / '.gitignore'
        ignore.write_bytes(b'')
        killed = self.cli('note-read', 'notes/plan.md', check=False,
                          kill=r'/\.beyin-note-write/\.beyin-[0-9a-f]{8}$')
        self.assertEqual(killed.returncode, 9)
        saved = self.vault / json.loads(self.edit(PRIVATE, 'İlk plan').stdout)['backup']
        before = saved.read_bytes()
        self.age(saved, 2 * HOUR)
        note = self.vault / 'notes/plan.md'
        original = note.read_bytes()
        killed = self.edit('İlk plan', 'Son plan', kill=r'/backups/\.beyin-[0-9a-f]{8}$')
        self.assertEqual(killed.returncode, 9)
        dead = [*folder.glob('.beyin-*'), *saved.parent.glob('.beyin-*')]
        self.assertEqual(len(dead), 2)
        self.assertEqual(self.json('state-compact', '--dry-run')['stale_vault_temp_files'], 0)
        for path in dead:
            self.age(path, 2 * HOUR)
        self.assertEqual(self.json('state-compact', '--dry-run')['stale_vault_temp_files'], 2)
        self.json('state-compact')
        self.assertFalse(any(path.exists() for path in dead))
        self.assertEqual((note.read_bytes(), saved.read_bytes(), ignore.read_bytes()), (original, before, b'*\n'))

    def test_state_compact_removes_dead_staging_copies_and_nothing_else(self):
        # A note edit and a receipt die right before their final rename.
        killed = self.edit(PRIVATE + '\n', PRIVATE + '\nikinci satir\n', kill=r'beyin-note-[^/]*\.tmp$')
        self.assertNotEqual(killed.returncode, 0)
        killed = self.cli('receipt', '--harness', 'claude', '--event-id', 'olu-yazim', '--summary', 'plan',
                          '--ref', 'notes/plan.md', kill=r'/daily/v3/\.beyin-[a-z0-9_]{8}$', check=False)
        self.assertNotEqual(killed.returncode, 0)
        dead = self.leftovers()
        self.assertTrue(any(name.startswith('notes/') for name in dead), dead)
        self.assertTrue(any(name.startswith('daily/v3/') for name in dead), dead)
        staged = [self.vault / name for name in dead if (self.vault / name).is_file()]
        self.assertTrue(any(PRIVATE.encode() in path.read_bytes() for path in staged), dead)
        # Recovery and retries succeed; the dead process's copies stay until the sweep.
        self.cli('sync')
        self.cli('receipt', '--harness', 'claude', '--event-id', 'olu-yazim', '--summary', 'plan', '--ref', 'notes/plan.md')
        self.edit(PRIVATE + '\n', PRIVATE + '\nikinci satir\n')

        # A journal entry staged in state by the dead receipt's kind of writer.
        journal_temp = self.state / 'markdown-journal' / '.beyin-k1ll3d_x'
        journal_temp.write_text('{"source": "notes/plan.md"}', encoding='utf-8')

        # Foreign entries that only look like ours, or sit where the engine never writes.
        foreign_dir = self.vault / 'notes/.beyin-note-us3rd1r_'
        foreign_dir.mkdir()
        (foreign_dir / 'kendi-notum.md').write_text('kullanicinin\n', encoding='utf-8')
        (self.vault / 'notes/.beyin-uzun-ad-123456').write_text('kullanicinin\n', encoding='utf-8')
        (self.vault / 'notes/.beyin-abcdefgh.md').write_text('kullanicinin\n', encoding='utf-8')
        (self.vault / 'baska').mkdir()
        (self.vault / 'baska/.beyin-abcdefgh').write_text('yazilmayan klasor\n', encoding='utf-8')
        outside = self.root / 'outside.txt'
        outside.write_text('dis dosya\n', encoding='utf-8')
        link = self.vault / 'notes/.beyin-l1nkl1nk'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            link = None  # Windows without the symlink privilege
        foreign = [foreign_dir, foreign_dir / 'kendi-notum.md', self.vault / 'notes/.beyin-uzun-ad-123456',
                   self.vault / 'notes/.beyin-abcdefgh.md', self.vault / 'baska/.beyin-abcdefgh']
        # Pending journal entries that name a folder outside the vault, directly or through a link.
        away = self.root / 'disari'
        away.mkdir()
        (away / '.beyin-d1sar1_x').write_text('vault disi\n', encoding='utf-8')
        foreign.append(away / '.beyin-d1sar1_x')
        journal = self.state / 'markdown-journal'
        (journal / ('a' * 64 + '.json')).write_text(json.dumps({'source': '../disari/x.md'}), encoding='utf-8')
        try:
            (self.vault / 'bagli').symlink_to(away, target_is_directory=True)
            (journal / ('b' * 64 + '.json')).write_text(json.dumps({'source': 'bagli/x.md'}), encoding='utf-8')
        except (OSError, NotImplementedError):
            pass

        # A fresh copy may still belong to a live writer: never touched.
        fresh = self.vault / 'knowledge/v3/.beyin-c4nl1ve_'
        fresh.write_text('yazilmakta\n', encoding='utf-8')

        for name in dead:
            self.age_tree(self.vault / name, 2 * HOUR)
        for path in foreign:
            self.age_tree(path, 2 * HOUR)
        if link is not None:
            self.age(link, 2 * HOUR)
        self.age(journal_temp, 2 * 86400)

        plan = self.json('state-compact', '--dry-run')
        # A staging folder and the file in it are one leftover.
        top = [name for name in dead if not Path(name).parent.name.startswith('.beyin-note-')]
        self.assertEqual(plan.get('stale_vault_temp_files'), len(top), plan)
        self.assertGreaterEqual(plan.get('stale_temp_files', 0), 1, plan)
        self.assertTrue(all((self.vault / name).exists() for name in dead), 'dry run must not delete')

        result = self.json('state-compact')
        remaining = [name for name in self.leftovers()
                     if self.vault / name not in foreign and self.vault / name not in (fresh, link)]
        self.assertEqual(remaining, [], result)
        self.assertEqual(result.get('vault_temp_files_removed'), len(top), result)
        self.assertFalse(journal_temp.exists())
        for path in foreign:
            self.assertTrue(path.exists(), path)
        self.assertTrue(fresh.exists())
        if link is not None:
            self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(encoding='utf-8'), 'dis dosya\n')
        note = (self.vault / 'notes/plan.md').read_text(encoding='utf-8')
        self.assertEqual(note.count('ikinci satir'), 1)


class StateCompactTextTest(unittest.TestCase):
    def test_text_names_removed_staging_copies_and_keeps_old_wording_otherwise(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('staging_sweep_entry', ROOT / 'scripts/beyin_entry.py')
        entry = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(entry)
        done = {'status': 'compacted', 'vacuum': 'done', 'database_bytes_before': 0, 'database_bytes_after': 0}
        self.assertIn('Vault dosyalarina dokunulmadi.', entry.human_result(dict(done), 'state-compact'))
        self.assertIn('Vault dosyalarina dokunulmadi.',
                      entry.human_result(dict(done, vault_temp_files_removed=0), 'state-compact'))
        text = entry.human_result(dict(done, vault_temp_files_removed=2), 'state-compact')
        self.assertIn('gecici kopya silindi: 2', text)
        self.assertNotIn('Vault dosyalarina dokunulmadi.', text)
        plan = entry.human_result({'status': 'planned', 'stale_vault_temp_files': 3}, 'state-compact')
        self.assertIn('yarim kalmis yazim kopyasi: 3', plan)
        self.assertNotIn('yarim kalmis', entry.human_result({'status': 'planned'}, 'state-compact'))


if __name__ == '__main__':
    unittest.main()
