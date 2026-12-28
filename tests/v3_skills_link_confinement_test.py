#!/usr/bin/env python3
"""Skill mirroring keeps its backups inside the vault and never wedges the hook queue.

Vault content is not trusted: a shared or cloned vault can carry links in the skill folders.
A linked `.skill-backups` folder must not carry parked or staged skill folders out of the vault,
and a looping or broken link must not stop the hook worker from acknowledging events.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from types import SimpleNamespace
from v3_package_helpers import clean_environ

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
SIDES = ('.agents', '.claude', '.kiro')


sys.path.insert(0, str(SCRIPTS))
import beyin_v3_hook as hook
import beyin_v3_skills as skills


class SkillLinkConfinementTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='v3-skill-links-'))).resolve()
        self.fresh('main')
        home = self.root / 'home'
        home.mkdir()
        environment = clean_environ(HOME=str(home), USERPROFILE=str(home), BEYIN_V3_NO_SPAWN='1')
        environment.start()
        self.addCleanup(environment.stop)

    def fresh(self, tag):
        """A new vault, state and outside folder, so subtests never share leftovers."""
        base = self.root / tag
        self.vault = base / 'vault'
        self.vault.mkdir(parents=True)
        self.state = base / 'state outside vault'
        self.outside = base / 'outside'
        self.outside.mkdir()

    def link(self, path, target, directory=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(target, path, target_is_directory=directory)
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
        hook.enqueue_event(self.vault, self.state, payload, 'claude')
        result = hook.drain_queue(self.vault, self.state)
        self.assertEqual(result, {'processed': 1, 'failed': 0, 'pending': 0})
        return json.loads((self.state / 'hook-health.json').read_text(encoding='utf-8'))['sync']

    def test_linked_backup_folder_keeps_parked_skills_in_the_vault(self):
        for side in SIDES:
            with self.subTest(side=side):
                self.fresh('side' + side)
                self.link(self.vault / side / '.skill-backups', self.outside)
                parked = self.skill(side, '.v3-backup-planted', 'planted')
                health = self.drain_one()
                self.assertEqual(self.outside_entries(), [])
                self.assertEqual(parked.read_text(encoding='utf-8'), 'planted')
                self.assertIn('.v3-backup-planted', health['skill_conflicts'])
                self.assertNotIn('relocated_backups', health)

    def test_linked_backup_folder_never_stages_a_copy_outside(self):
        self.link(self.vault / '.claude' / '.skill-backups', self.outside)
        self.skill('.agents', 'sample', 'one')
        result = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(self.outside_entries(), [])
        self.assertIn('sample', result['conflicts'])
        self.assertFalse((self.vault / '.claude/skills/sample').exists())

    def test_backup_folder_linked_inside_the_vault_is_refused_too(self):
        # A link is never how this folder is made, so even one that stays in the vault
        # must not let parked folders land in another skills root.
        self.link(self.vault / '.agents' / '.skill-backups', self.vault / '.claude' / 'skills')
        parked = self.skill('.agents', '.v3-skill-stale', 'stale')
        result = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertTrue(parked.is_file())
        self.assertFalse((self.vault / '.claude/skills/.v3-skill-stale').exists())
        self.assertIn('.v3-skill-stale', result['conflicts'])

    def test_planted_gitignore_link_is_never_written_through(self):
        backups = self.vault / '.agents' / '.skill-backups'
        self.link(backups / '.gitignore', self.outside / 'created.txt', directory=False)
        self.skill('.agents', '.v3-backup-old', 'original')
        result = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertEqual(self.outside_entries(), [])
        self.assertEqual(result['relocated_backups'], ['.v3-backup-old'])
        self.assertEqual((backups / '.v3-backup-old/SKILL.md').read_text(encoding='utf-8'), 'original')

    def test_gitignore_keeps_backups_private(self):
        # On Windows a text descriptor plus newline conversion once wrote *\r\r\n. Git ignores only one CR.
        self.skill('.agents', 'sample', 'one')
        # Exercise the Windows binary flag even on hosts where text and binary descriptors behave alike.
        api = SimpleNamespace(**vars(os))
        api.O_BINARY = getattr(os, 'O_BINARY', 1 << 40)

        def check_open(path, flags, *args, **kwargs):
            if Path(path).name == '.gitignore':
                self.assertTrue(flags & api.O_BINARY)
            return os.open(path, flags if hasattr(os, 'O_BINARY') else flags & ~api.O_BINARY, *args, **kwargs)

        api.open = check_open
        with mock.patch.object(skills, 'os', api):
            self.assertIn('sample', skills.sync_skills(self.vault, self.state, mode='copy')['synced'])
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
        result = skills.sync_skills(self.vault, self.state, mode='copy')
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
                health = self.drain_one()
                self.assertEqual(self.outside_entries(), ['skills'])
                self.assertTrue(health['skill_conflicts'])

    def test_skill_link_through_folders_past_the_path_limit_is_not_imported(self):
        secret = self.outside / 'secret'
        secret.mkdir()
        (secret / 'SKILL.md').write_text('outside the vault', encoding='utf-8')
        (self.vault / '.agents/skills').mkdir(parents=True)
        self.long_link(self.vault / '.agents/skills/secret', secret)
        self.skill('.agents', 'good', 'kept')
        result = skills.sync_skills(self.vault, self.state, mode='copy')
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
            self.link(chain / f'c{index}', f'c{index - 1}')
        self.link(self.vault / '.claude/skills/deep', os.path.join('..', '..', 'chain', 'c1199'))
        self.skill('.agents', 'good', 'kept')
        result = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('good', result['synced'])
        self.assertIn('deep', result['unmanaged'] + result['conflicts'])

    def test_looping_skill_link_does_not_wedge_the_queue(self):
        self.link(self.vault / '.claude/skills/loop', 'loop')
        health = self.drain_one()
        self.assertFalse((self.state / 'hook-error.json').exists())
        self.assertEqual(health['skill_unmanaged'], ['loop'])
        self.assertEqual(skills.sync_skills(self.vault, self.state)['unmanaged'], ['loop'])

    def test_looping_or_broken_skills_root_does_not_wedge_the_queue(self):
        for target in ('skills', 'missing'):
            with self.subTest(target=target):
                self.fresh('root-' + target)
                root = self.vault / '.kiro/skills'
                self.link(root, target)
                health = self.drain_one()
                self.assertFalse((self.state / 'hook-error.json').exists())
                self.assertTrue(health['skill_error'])
                self.assertTrue(health['skill_conflicts'])

    def test_nested_reparse_point_is_refused_while_cloud_placeholder_passes(self):
        self.skill('.agents', 'demo', '# Demo\n')
        sub = self.vault / '.agents/skills/demo/sub'
        sub.mkdir()
        extra = sub / 'extra.txt'
        extra.write_text('extra\n', encoding='utf-8')
        src = self.root / 'ext-skill'
        (src / 'sub').mkdir(parents=True)
        (src / 'SKILL.md').write_text('# Ext\n', encoding='utf-8')
        (src / 'sub/extra.txt').write_text('ext\n', encoding='utf-8')

        original_lstat = Path.lstat
        stat_fields = ('st_mode', 'st_ino', 'st_dev', 'st_nlink', 'st_uid', 'st_gid', 'st_size',
                       'st_atime', 'st_mtime', 'st_ctime', 'st_atime_ns', 'st_mtime_ns', 'st_ctime_ns')

        def fake_lstat(tag, target_paths):
            def wrapper(path, *args, **kwargs):
                real = original_lstat(path, *args, **kwargs)
                if path in target_paths:
                    data = {name: getattr(real, name) for name in stat_fields}
                    data['st_reparse_tag'] = tag
                    return SimpleNamespace(**data)
                return real
            return wrapper

        # Name-surrogate reparse point (Windows NTFS junction, bit 0x20000000 set) must be refused.
        with mock.patch.object(Path, 'lstat', fake_lstat(0xA0000003, {sub, src / 'sub'})):
            res = skills.sync_skills(self.vault, self.state, mode='copy')
            self.assertIn('demo', res['conflicts'])
            self.assertNotIn('demo', res['synced'])
            self.assertFalse((self.vault / '.claude/skills/demo').exists())
            with self.assertRaisesRegex(ValueError, 'nested skill symlink'):
                skills.import_skill(self.vault, self.state, src, name='ext', mode='copy')
            self.assertFalse((self.vault / '.agents/skills/ext').exists())

        # Non-surrogate cloud placeholder (OneDrive/iCloud, bit 0x20000000 clear) must still sync.
        with mock.patch.object(Path, 'lstat', fake_lstat(0x9000001A, {extra})):
            res = skills.sync_skills(self.vault, self.state, mode='copy')
            self.assertIn('demo', res['synced'])
            self.assertNotIn('demo', res['conflicts'])

    @unittest.skipUnless(os.name == 'nt', 'NTFS junction test')
    def test_nested_windows_junction_cannot_copy_outside_files(self):
        import _winapi
        (self.outside / 'secret.txt').write_text('OUTSIDE_SECRET', encoding='utf-8')

        self.skill('.agents', 'demo', '# Demo\n')
        j1 = self.vault / '.agents/skills/demo/leak'
        _winapi.CreateJunction(str(self.outside), str(j1))
        self.addCleanup(lambda: j1.rmdir() if os.path.lexists(j1) else None)
        res = skills.sync_skills(self.vault, self.state, mode='copy')
        self.assertIn('demo', res['conflicts'])
        self.assertNotIn('demo', res['synced'])
        self.assertFalse((self.vault / '.claude/skills/demo/leak/secret.txt').exists())

        src = self.root / 'ext-skill'
        src.mkdir()
        (src / 'SKILL.md').write_text('# Ext\n', encoding='utf-8')
        j2 = src / 'leak'
        _winapi.CreateJunction(str(self.outside), str(j2))
        self.addCleanup(lambda: j2.rmdir() if os.path.lexists(j2) else None)
        with self.assertRaisesRegex(ValueError, 'nested skill symlink'):
            skills.import_skill(self.vault, self.state, src, name='ext', mode='copy')
        self.assertFalse((self.vault / '.agents/skills/ext').exists())


if __name__ == '__main__':
    unittest.main()
