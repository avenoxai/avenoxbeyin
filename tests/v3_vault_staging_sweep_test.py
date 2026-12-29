"""Only dead stages can be removed. Live writes, backups, links and other files survive."""
import json
import os
from pathlib import Path
import re
import runpy
import sys
import time
import unittest

from v3_in_process import as_text, run_here
from v3_package_helpers import ScratchDirectory, install, isolated_env, run_python

# Injected only into a child. Terminate before rename without running cleanup handlers.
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
        self.root = Path(self.enterContext(ScratchDirectory(prefix='v3-staging-sweep-'))).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'vault-state'
        self.vault.mkdir()
        self.env = isolated_env(self.root / 'home')
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace'))
        self.inject = self.root / 'inject'
        self.inject.mkdir()
        (self.inject / 'sitecustomize.py').write_text(KILL_BEFORE_RENAME, encoding='utf-8')
        (self.vault / 'notes').mkdir()
        (self.vault / 'notes/plan.md').write_text('---\ntitle: Plan\nvisibility: private\n---\n' + PRIVATE + '\n',
                                                  encoding='utf-8')
        self.cli('sync')

    def cli(self, *args, request=None, kill=None):
        env = dict(self.env)
        if kill:
            env.update(PYTHONPATH=str(self.inject), KILL_ON_REPLACE=kill)
        runner = run_python if kill else run_here
        done = as_text(runner(self.vault / 'beyin.py', args, self.vault, env, request))
        self.assertEqual(done.returncode, 9 if kill else 0, done.stdout + done.stderr)
        return done

    def json(self, *args, **kwargs):
        return json.loads(self.cli(*args, **kwargs).stdout)

    def edit(self, old, new, kill=None):
        sha = self.json('note-read', 'notes/plan.md')['sha256']
        return self.cli('note-edit', '--file', '-', kill=kill,
                        request={'source': 'notes/plan.md', 'expected_sha256': sha, 'edits': [{'old': old, 'new': new}]})

    def leftovers(self):
        return {p for p in self.vault.rglob('*') if TEMP_NAME.fullmatch(p.name)
                and not {'.claude', '.beyin-note-write'}.intersection(p.relative_to(self.vault).parts)}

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
        self.cli('note-read', 'notes/plan.md', kill=r'/\.beyin-note-write/\.beyin-[0-9a-f]{8}$')
        saved = self.vault / json.loads(self.edit(PRIVATE, 'İlk plan').stdout)['backup']
        before = saved.read_bytes()
        self.age(saved, 2 * HOUR)
        note = self.vault / 'notes/plan.md'
        original = note.read_bytes()
        self.edit('İlk plan', 'Son plan', kill=r'/backups/\.beyin-[0-9a-f]{8}$')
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
        edit = (PRIVATE + '\n', PRIVATE + '\nikinci satir\n')
        receipt = ('receipt', '--harness', 'claude', '--event-id', 'olu-yazim', '--summary', 'plan', '--ref', 'notes/plan.md')
        self.edit(*edit, kill=r'beyin-note-[^/]*\.tmp$')
        self.cli(*receipt, kill=r'/daily/v3/\.beyin-[a-z0-9_]{8}$')
        dead = self.leftovers()
        for prefix in ('notes', 'daily/v3'):
            self.assertTrue(any(p.is_relative_to(self.vault / prefix) for p in dead), dead)
        self.assertTrue(any(PRIVATE.encode() in p.read_bytes() for p in dead if p.is_file()), dead)
        # Recovery and retries succeed; dead copies stay until the sweep.
        self.cli('sync')
        self.cli(*receipt)
        self.edit(*edit)

        # A journal entry staged in state by the dead receipt's kind of writer.
        journal_temp = self.state / 'markdown-journal' / '.beyin-k1ll3d_x'
        journal_temp.write_text('{"source": "notes/plan.md"}', encoding='utf-8')

        # Foreign entries that only look like ours, or sit where the engine never writes.
        folder = self.vault / 'notes/.beyin-note-us3rd1r_'
        foreign = {folder / 'kendi-notum.md', self.vault / 'notes/.beyin-uzun-ad-123456',
                   self.vault / 'notes/.beyin-abcdefgh.md', self.vault / 'baska/.beyin-abcdefgh'}
        away = self.root / 'disari'
        outside = self.root / 'outside.txt'
        foreign.update([outside, away / '.beyin-d1sar1_x'])
        for path in foreign:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'user text\n')
        link = self.vault / 'notes/.beyin-l1nkl1nk'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            link = None  # Windows without the symlink privilege
        # Pending entries point outside the vault directly and through a link.
        journal = self.state / 'markdown-journal'
        (journal / ('a' * 64 + '.json')).write_text(json.dumps({'source': '../disari/x.md'}), encoding='utf-8')
        try:
            (self.vault / 'bagli').symlink_to(away, target_is_directory=True)
            (journal / ('b' * 64 + '.json')).write_text(json.dumps({'source': 'bagli/x.md'}), encoding='utf-8')
        except (OSError, NotImplementedError):
            pass

        # A fresh copy may still belong to a live writer: never touched.
        fresh = self.vault / 'knowledge/v3/.beyin-c4nl1ve_'
        fresh.write_bytes(b'yazilmakta\n')

        for path in dead | foreign | {folder}:
            self.age_tree(path, 2 * HOUR)
        if link is not None:
            self.age(link, 2 * HOUR)
        self.age(journal_temp, 2 * 86400)

        plan = self.json('state-compact', '--dry-run')
        # A staging folder and the file in it are one leftover.
        top = [p for p in dead if p.parent not in dead]
        self.assertEqual(plan.get('stale_vault_temp_files'), len(top), plan)
        self.assertGreaterEqual(plan.get('stale_temp_files', 0), 1, plan)
        self.assertTrue(all(p.exists() for p in dead), 'dry run must not delete')

        result = self.json('state-compact')
        self.assertEqual(self.leftovers() - foreign - {fresh, link, folder}, set(), result)
        self.assertEqual(result.get('vault_temp_files_removed'), len(top), result)
        scripts = str(self.vault / '.claude/scripts')  # beyin_v3_human; main() adds the folder itself
        sys.path.append(scripts)
        self.addCleanup(sys.path.remove, scripts)
        human = runpy.run_path(str(self.vault / 'beyin.py'))['human_result']
        self.assertIn(f'yarım kalmış yazım kopyası: {len(top)}', human(plan, 'state-compact'))
        self.assertIn(f'geçici kopya silindi: {len(top)}', human(result, 'state-compact'))
        empty = dict(result, vault_temp_files_removed=0)
        self.assertIn('Vault dosyalarına dokunulmadı.', human(empty, 'state-compact'))
        self.assertFalse(journal_temp.exists())
        for path in foreign:
            self.assertEqual(path.read_bytes(), b'user text\n', path)
        self.assertEqual(fresh.read_bytes(), b'yazilmakta\n')
        if link is not None:
            self.assertTrue(link.is_symlink())
        note = (self.vault / 'notes/plan.md').read_text(encoding='utf-8')
        self.assertEqual(note.count('ikinci satir'), 1)


if __name__ == '__main__':
    unittest.main()
