#!/usr/bin/env python3
"""Skill mirroring keeps its backups inside the vault and never wedges the hook queue.

Vault content is not trusted: a shared or cloned vault can carry links in the skill folders.
A linked `.skill-backups` folder must not carry parked or staged skill folders out of the vault,
and a looping or broken link must not stop the hook worker from acknowledging events.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock
from v3_package_helpers import clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
SIDES = ('.agents', '.claude', '.kiro')


class _CrtFile(io.FileIO):
    """A descriptor as the Windows C runtime writes it: text mode turns LF into CRLF."""

    def __init__(self, fd, text):
        super().__init__(fd, 'w')
        self.text = text

    def write(self, data):
        data = bytes(data)
        super().write(data.replace(b'\n', b'\r\n') if self.text else data)
        return len(data)


class WindowsCrt(types.ModuleType):
    """`os` with Windows descriptor semantics, so the newline handling is testable on any host.

    `os.open` without O_BINARY gives a text-mode descriptor, and a text `os.fdopen`
    writes os.linesep (CRLF) on top of that.
    """
    O_BINARY = 0x8000

    def __init__(self):
        super().__init__('os')
        self.text_fds = set()
        self.opened = []

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, flags, mode=0o777, *args, **kwargs):
        # The real descriptor is always binary, so only this double decides the newline
        # translation: on Windows 0x8000 is the real O_BINARY, elsewhere an unrelated flag.
        real_flags = (flags & ~self.O_BINARY) | getattr(os, 'O_BINARY', 0)
        fd = os.open(path, real_flags, mode, *args, **kwargs)
        self.opened.append(path)
        if not flags & self.O_BINARY:
            self.text_fds.add(fd)
        return fd

    def fdopen(self, fd, mode='r', buffering=-1, encoding=None, *args, **kwargs):
        if 'w' not in mode:
            return os.fdopen(fd, mode, buffering, encoding, *args, **kwargs)
        stream = io.BufferedWriter(_CrtFile(fd, fd in self.text_fds))
        if 'b' in mode:
            return stream
        return io.TextIOWrapper(stream, encoding=encoding or 'utf-8', newline='\r\n')


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class SkillLinkConfinementTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-skill-links-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.fresh('main')
        home = self.root / 'home'
        home.mkdir()
        environment = clean_environ(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1')
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(lambda: sys.path.remove(str(SCRIPTS)))
        self.hook = load('v3_skill_links_hook', 'beyin_v3_hook.py')
        self.skills = load('v3_skill_links_skills', 'beyin_v3_skills.py')

    def fresh(self, tag):
        """A new vault, state and outside folder, so subtests never share leftovers."""
        base = self.root / tag
        self.vault = base / 'vault'
        self.vault.mkdir(parents=True)
        self.state = base / 'state outside vault'
        self.outside = base / 'outside'
        self.outside.mkdir()

    def link(self, path, target):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(target, path, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable on host')

    def skill(self, side, name, text):
        path = self.vault / side / 'skills' / name / 'SKILL.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
        return path

    def outside_entries(self):
        return sorted(p.relative_to(self.outside).as_posix() for p in self.outside.rglob('*'))

    def drain_one(self):
        """Queue one real hook event and drain it the way the hook worker does."""
        note = self.vault / 'knowledge/a.md'
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text('---\ntitle: A\n---\n# A\nhello\n', encoding='utf-8')
        payload = {'hook_event_name': 'Stop', 'session_id': 'synthetic-session', 'cwd': str(self.vault)}
        self.hook.enqueue_event(self.vault, self.state, payload, 'claude')
        result = self.hook.drain_queue(self.vault, self.state)
        health_path = self.state / 'hook-health.json'
        health = json.loads(health_path.read_text(encoding='utf-8')) if health_path.exists() else None
        return result, health

    def test_linked_backup_folder_keeps_parked_skills_in_the_vault(self):
        for side in SIDES:
            with self.subTest(side=side):
                self.fresh('side' + side)
                self.link(self.vault / side / '.skill-backups', self.outside)
                parked = self.vault / side / 'skills' / '.v3-backup-planted'
                parked.mkdir(parents=True)
                (parked / 'SKILL.md').write_text('planted', encoding='utf-8')
                result, health = self.drain_one()
                self.assertEqual(self.outside_entries(), [])
                self.assertEqual((parked / 'SKILL.md').read_text(encoding='utf-8'), 'planted')
                self.assertEqual(result['processed'], 1)
                self.assertEqual(result['failed'], 0)
                self.assertIn('.v3-backup-planted', health['sync']['skill_conflicts'])
                self.assertNotIn('relocated_backups', health['sync'])

    def test_linked_backup_folder_never_stages_a_copy_outside(self):
        self.link(self.vault / '.claude' / '.skill-backups', self.outside)
        self.skill('.agents', 'sample', 'one')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(self.outside_entries(), [])
        self.assertIn('sample', result['conflicts'])
        self.assertFalse((self.vault / '.claude/skills/sample').exists())

    def test_backup_folder_linked_inside_the_vault_is_refused_too(self):
        # A link is never how this folder is made, so even one that stays in the vault
        # must not let parked folders land in another skills root.
        self.link(self.vault / '.agents' / '.skill-backups', self.vault / '.claude' / 'skills')
        parked = self.vault / '.agents/skills/.v3-skill-stale'
        parked.mkdir(parents=True)
        (parked / 'SKILL.md').write_text('stale', encoding='utf-8')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertTrue((parked / 'SKILL.md').is_file())
        self.assertFalse((self.vault / '.claude/skills/.v3-skill-stale').exists())
        self.assertIn('.v3-skill-stale', result['conflicts'])

    def test_planted_gitignore_link_is_never_written_through(self):
        backups = self.vault / '.agents' / '.skill-backups'
        backups.mkdir(parents=True)
        try:
            os.symlink(self.outside / 'created.txt', backups / '.gitignore')
        except (OSError, NotImplementedError):
            self.skipTest('symlink unavailable on host')
        parked = self.vault / '.agents/skills/.v3-backup-old'
        parked.mkdir(parents=True)
        (parked / 'SKILL.md').write_text('original', encoding='utf-8')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(self.outside_entries(), [])
        self.assertEqual(result['relocated_backups'], ['.v3-backup-old'])
        self.assertEqual((backups / '.v3-backup-old/SKILL.md').read_text(encoding='utf-8'), 'original')

    def test_backup_gitignore_is_one_plain_pattern_line(self):
        # Runs as is on Windows CI; the next test replays the Windows C runtime elsewhere.
        self.skill('.agents', 'sample', 'one')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('sample', result['synced'])
        self.assertEqual((self.vault / '.claude/.skill-backups/.gitignore').read_bytes(), b'*\n')

    def test_backup_gitignore_survives_windows_text_mode_descriptors(self):
        # git strips one trailing CR only, so `*\r\r\n` stops ignoring the backups.
        crt = WindowsCrt()
        self.skill('.agents', 'sample', 'one')
        with mock.patch.object(self.skills, 'os', crt):
            result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('sample', result['synced'])
        self.assertTrue(crt.opened)
        self.assertEqual((self.vault / '.claude/.skill-backups/.gitignore').read_bytes(), b'*\n')

    def test_backup_folder_is_never_created_through_a_linked_parent(self):
        # `.agents` leaves the vault while its `skills` link comes back in: the skills root
        # itself is inside, but the backup folder beside it would not be.
        inside = self.vault / 'real-skills'
        parked = inside / '.v3-backup-old'
        parked.mkdir(parents=True)
        (parked / 'SKILL.md').write_text('original', encoding='utf-8')
        self.link(self.outside / 'skills', inside)
        self.link(self.vault / '.agents', self.outside)
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(self.outside_entries(), ['skills'])
        self.assertTrue((parked / 'SKILL.md').is_file())
        self.assertIn('.v3-backup-old', result['conflicts'])

    def long_link(self, link, target):
        """A link in the vault that reaches `target` through folders too deep to name.

        Each hop stays short for the OS, but the folder chain is longer than the path limit,
        so a lookup by absolute path cannot follow it while the OS itself still can.
        """
        if os.name == 'nt' or not {os.mkdir, os.open, os.symlink} <= os.supports_dir_fd:
            self.skipTest('needs POSIX folder descriptors')
        try:
            limit = os.pathconf(self.vault, 'PC_PATH_MAX')
        except (OSError, ValueError):
            limit = 4096
        chain = self.vault / '.deep'
        chain.mkdir()
        names, hops = [], ['.hop0']
        # `.hop0` -> `.deep`, then each `hopN` sits two folders above the next one.
        os.symlink('.deep', self.vault / '.hop0')
        fd = os.open(chain, os.O_RDONLY)
        anchor = os.dup(fd)
        try:
            while len(str(chain)) + 201 * len(names) <= limit + 400:
                name = chr(ord('a') + len(names) % 26) * 200
                os.mkdir(name, dir_fd=fd)
                child = os.open(name, os.O_RDONLY, dir_fd=fd)
                os.close(fd)
                fd = child
                names.append(name)
                if len(names) % 2 == 0:
                    hops.append(f'hop{len(hops)}')
                    os.symlink(f'{names[-2]}/{names[-1]}', hops[-1], dir_fd=anchor)
                    os.close(anchor)
                    anchor = os.dup(fd)
            os.symlink(str(target), 'out', dir_fd=fd)
        finally:
            os.close(fd)
            os.close(anchor)
        tail = [names[-1]] if len(names) % 2 else []
        self.link(link, os.path.relpath(self.vault, link.parent) + '/' + '/'.join(hops + tail + ['out']))
        self.assertTrue(link.exists(), 'the OS must follow the long link')

    def test_link_through_folders_past_the_path_limit_never_leaves_the_vault(self):
        # The lookup by absolute name gives up partway and would join the rest as plain names,
        # which looks like a path inside the vault; the OS follows the links out of it.
        cases = {
            'harness folder': lambda: self.long_link(self.vault / '.agents', self.outside),
            'skills root': lambda: self.long_link(self.vault / '.agents/skills', self.outside / 'skills'),
        }
        for label, plant in cases.items():
            with self.subTest(link=label):
                self.fresh('long-' + label.replace(' ', '-'))
                (self.outside / 'skills').mkdir()
                plant()
                self.skill('.claude', 'helper', 'vault skill')
                result, health = self.drain_one()
                self.assertEqual(self.outside_entries(), ['skills'])
                self.assertEqual(result['processed'], 1)
                self.assertEqual(result['failed'], 0)
                self.assertTrue(health['sync']['skill_conflicts'])

    def test_skill_link_through_folders_past_the_path_limit_is_not_imported(self):
        secret = self.outside / 'secret'
        secret.mkdir()
        (secret / 'SKILL.md').write_text('outside the vault', encoding='utf-8')
        (self.vault / '.agents/skills').mkdir(parents=True)
        self.long_link(self.vault / '.agents/skills/secret', secret)
        self.skill('.agents', 'good', 'kept')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('secret', result['unmanaged'])
        self.assertIn('good', result['synced'])
        for side in ('.claude', '.kiro'):
            self.assertFalse(os.path.lexists(self.vault / side / 'skills/secret'))

    def test_overlong_link_chain_does_not_stop_other_skills(self):
        # Python 3.11 resolves a link chain recursively; a very long one must stay one entry.
        chain = self.vault / 'chain'
        chain.mkdir()
        (chain / 'c0').mkdir()
        for index in range(1, 1200):
            try:
                os.symlink(f'c{index - 1}', chain / f'c{index}', target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest('symlink unavailable on host')
        self.link(self.vault / '.claude/skills/deep', os.path.join('..', '..', 'chain', 'c1199'))
        self.skill('.agents', 'good', 'kept')
        result = self.skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('good', result['synced'])
        self.assertIn('deep', result['unmanaged'] + result['conflicts'])

    def test_looping_skill_link_does_not_wedge_the_queue(self):
        self.link(self.vault / '.claude/skills/loop', 'loop')
        result, health = self.drain_one()
        self.assertEqual(result, {'processed': 1, 'failed': 0, 'pending': 0})
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertEqual(health['sync']['skill_unmanaged'], ['loop'])
        self.assertEqual(self.skills.sync_skills(self.vault, self.state)['unmanaged'], ['loop'])

    def test_looping_or_broken_skills_root_does_not_wedge_the_queue(self):
        for target in ('skills', 'missing'):
            with self.subTest(target=target):
                self.fresh('root-' + target)
                root = self.vault / '.kiro/skills'
                self.link(root, target)
                result, health = self.drain_one()
                self.assertEqual(result['processed'], 1)
                self.assertEqual(result['failed'], 0)
                self.assertFalse((self.state / 'hook-error.json').exists())
                self.assertTrue(health['sync']['skill_error'])
                self.assertTrue(health['sync']['skill_conflicts'])


if __name__ == '__main__':
    unittest.main()
