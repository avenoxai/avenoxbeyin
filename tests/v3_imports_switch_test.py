"""skill-off and skill-on: an imported outside skill switched off without deleting anything, and back on.

docs/v3/DIS-PARCALAR.md, "Kapatma ve açma". Off, the skill is in no skill root and the mirror never
brings it back; its copies wait, unchanged, in their roots' backup folders; the record says
"state": "off". The plans write nothing, the applies are held to the plan's digest and put every step
back when one fails, exactly like skill-remove, whose code they share.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import sqlite3
import time
import unicodedata
import unittest
from unittest import mock

from v3_imports_plan_test import POSIX, ROOT, imports, parts, skill_md, skills, strings, tree, write
from v3_imports_remove_test import MODES, SKILL_ROOTS, Fixture, baseline, files_under, record
from v3_package_helpers import inherited_env, isolated_env, run_python

SOURCE_CLI = ROOT / 'scripts/beyin_v3.py'
PARK = '.v3-off-'


def roots_view(vault, name):
    """What each root holds for name: files by content and links by where they really lead."""
    found = {}
    for root in SKILL_ROOTS:
        path = vault / root / name
        if path.is_symlink():
            found[root] = 'link:' + os.path.realpath(path)
        elif path.is_dir():
            found[root] = files_under(path)
        else:
            found[root] = None
    return found


def parked(vault, root_parent, name):
    return vault / root_parent / '.skill-backups' / (PARK + name)


class Switch(Fixture):
    def off(self, vault, state, name='ornek'):
        plan = skills.switch_plan(vault, name, 'off')
        return plan, skills.switch_skill(vault, state, name, 'off', plan['plan_sha256'])

    def on(self, vault, state, name='ornek'):
        plan = skills.switch_plan(vault, name, 'on')
        return plan, skills.switch_skill(vault, state, name, 'on', plan['plan_sha256'])

    def assert_off(self, vault, name='ornek'):
        for root in SKILL_ROOTS:
            self.assertFalse(os.path.lexists(vault / root / name), root)
        self.assertEqual(record(vault)['imports'][imports.record_key(name)]['state'], 'off')


class PlanTest(Switch):
    """Decisions 1 and 3, invariant B: the plans write nothing and say what would move where."""

    def test_plans_write_nothing(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('plan', mode)
                before = self.everything(vault, state)
                missing = self.base / ('yok-' + mode)
                plan = skills.switch_plan(vault, 'plan', 'off')
                self.assertEqual((plan['id'], plan['turn'], plan['state'], plan['applicable']),
                                 ('external/plan', 'off', 'on', True))
                self.assertEqual(plan['roots']['.agents/skills']['park'], '.agents/.skill-backups/' + PARK + 'plan')
                moves = {(item['from'], item['to']) for item in plan['moves']}
                self.assertIn(('.agents/skills/plan', '.agents/.skill-backups/' + PARK + 'plan'), moves)
                self.assertEqual(plan['links'], [] if mode == 'copy' else ['.claude/skills/plan', '.kiro/skills/plan'])
                self.assertEqual(len(moves), 3 if mode == 'copy' else 1)
                self.assertIs(plan['record_write'], True)
                refused = skills.switch_plan(vault, 'plan', 'on')
                self.assertEqual((refused['applicable'], [i['code'] for i in refused['refused']]), (False, ['not_off']))
                for turn in ('off', 'on'):
                    with self.assertRaisesRegex(ValueError, 'nothing was written'):
                        skills.switch_skill(vault, missing, 'plan', turn, '0' * 64)
                self.assertEqual(self.everything(vault, state), before)
                self.assertFalse(missing.exists())
                json.dumps(plan)
                text = imports.format_switch(plan)
                self.assertIn('plan_sha256', text)
                self.assertIn('--apply ' + plan['plan_sha256'], text)

    def test_the_name_gates_are_skill_removes(self):
        vault, state, _ = self.imported('kapi')
        write(vault, {'.agents/skills/kendi/SKILL.md': skill_md('kendi')})
        data = record(vault)
        data['imports']['Beyin-Doktor'] = dict(data['imports']['kapi'])
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')
        before = self.everything(vault, state)
        for name in ('kendi', 'Beyin-Doktor', 'beyin', 'yok', '..', 'a/b', '.gizli', ''):
            for turn in ('off', 'on'):
                with self.subTest(name=name, turn=turn):
                    with self.assertRaises(ValueError):
                        skills.switch_plan(vault, name, turn)
                    with self.assertRaises(ValueError):
                        skills.switch_skill(vault, state, name, turn, '0' * 64)
        with self.assertRaises(ValueError):
            skills.switch_plan(vault, 'kapi', 'sideways')
        self.assertEqual(self.everything(vault, state), before)

    def test_a_taken_park_refuses(self):
        vault, state, _ = self.imported('dolu')
        write(parked(vault, '.agents', 'dolu'), {'x.md': 'eski'})
        plan = skills.switch_plan(vault, 'dolu', 'off')
        self.assertIs(plan['applicable'], False)
        self.assertIn('park_taken', {item['code'] for item in plan['refused']})
        before = self.everything(vault, state)
        with self.assertRaisesRegex(ValueError, 'nothing was written'):
            skills.switch_skill(vault, state, 'dolu', 'off', plan['plan_sha256'])
        self.assertEqual(self.everything(vault, state), before)


class RoundTripTest(Switch):
    """Invariants C and D: off leaves no root, the mirror leaves it alone; on brings back what was there."""

    def synced_view(self, vault, state, mode, name):
        result = skills.sync_skills(vault, state, mode)
        return result['conflicts'], roots_view(vault, name), baseline(state)

    def test_off_and_on_in_both_modes(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('tur', mode)
                own = vault / '.agents/skills/tur'
                (own / 'b.md').write_text('kendi ekim', encoding='utf-8')
                write(own, {'yeni/not.md': 'yeni'})
                before_sync = self.synced_view(vault, state, mode, 'tur')
                self.assertEqual(before_sync[0], [])
                recorded = (vault / imports.RECORD).read_bytes()
                plan, result = self.off(vault, state, 'tur')
                self.assertEqual(result['state'], 'off')
                self.assert_off(vault, 'tur')
                self.assertEqual(files_under(parked(vault, '.agents', 'tur')), before_sync[1]['.agents/skills'])
                self.assertNotIn('tur', [row[0] for row in baseline(state)])
                # D: the mirror, with this state folder or a fresh one, never brings it back
                for folder in (state, self.base / ('taze-' + mode)):
                    synced = skills.sync_skills(vault, folder, mode)
                    self.assertEqual(synced['conflicts'], [])
                    self.assertNotIn('tur', synced['synced'])
                    self.assert_off(vault, 'tur')
                plan, result = self.on(vault, state, 'tur')
                self.assertEqual(result['state'], 'on')
                self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)
                self.assertFalse(parked(vault, '.agents', 'tur').exists())
                self.assertEqual(self.synced_view(vault, state, mode, 'tur'), before_sync)

    def test_a_copy_that_differs_comes_back_as_it_was(self):
        """C in copy mode: the mirror's verdict before off is its verdict after on."""
        for label, edits in (('one', {'.claude/skills': 'tek fark'}),
                             ('two', {'.claude/skills': 'birinci', '.kiro/skills': 'ikinci'})):
            with self.subTest(label):
                vault, state, _ = self.imported('fark', 'copy', tag=label)
                for root, text in edits.items():
                    (vault / root / 'fark/b.md').write_text(text, encoding='utf-8')
                view, rows = roots_view(vault, 'fark'), baseline(state)
                twin = self.base / ('ikiz-' + label)
                shutil.copytree(vault.parent, twin, symlinks=True,
                                ignore=lambda folder, names: [] if Path(folder) != vault.parent else
                                [n for n in names if n not in (vault.name, state.name)])
                expected = skills.sync_skills(twin / vault.name, twin / state.name, 'copy')
                self.off(vault, state, 'fark')
                self.on(vault, state, 'fark')
                self.assertEqual((roots_view(vault, 'fark'), baseline(state)), (view, rows))
                got = skills.sync_skills(vault, state, 'copy')
                self.assertEqual((got['conflicts'], got['synced']), (expected['conflicts'], expected['synced']))
                self.assertEqual(roots_view(vault, 'fark'), roots_view(twin / vault.name, 'fark'))

    def test_a_copy_put_back_by_hand_does_not_spread(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('elle', mode)
                self.off(vault, state, 'elle')
                shutil.copytree(parked(vault, '.agents', 'elle'), vault / '.claude/skills/elle')
                for folder in (state, self.base / ('elle-taze-' + mode)):
                    result = skills.sync_skills(vault, folder, mode)
                    self.assertEqual(result['conflicts'], [])
                    self.assertEqual(result.get('off'), ['elle'])
                    self.assertNotIn('elle', [row[0] for row in baseline(folder)])
                    for root in ('.agents/skills', '.kiro/skills'):
                        self.assertFalse(os.path.lexists(vault / root / 'elle'), root)

    def test_a_record_that_cannot_be_read_skips_nothing(self):
        vault, state, _ = self.imported('acik')
        self.off(vault, state, 'acik')
        shutil.copytree(parked(vault, '.agents', 'acik'), vault / '.agents/skills/acik')
        (vault / imports.RECORD).write_text('{bozuk', encoding='ascii')
        self.assertIn('acik', skills.sync_skills(vault, state, 'copy')['synced'])


class NothingIsDeletedTest(Switch):
    """Invariant E on generated trees: through off and on, every file is somewhere, byte for byte."""

    TRIALS = 200

    def test_every_byte_survives(self):
        rng = random.Random(2412)
        for trial in range(self.TRIALS):
            mode = rng.choice(MODES)
            files = {'SKILL.md': skill_md('r')}
            for _ in range(rng.randint(0, 6)):
                rel = '/'.join('d%d' % rng.randint(0, 2) for _ in range(rng.randint(0, 2)))
                rel = (rel + '/' if rel else '') + 'f%d' % rng.randint(0, 20)
                files[rel] = bytes(rng.randrange(256) for _ in range(rng.choice((0, 1, 9, 50))))
            source = write(self.base / ('rp%d' % trial) / 'r', files)
            vault, state = self.fresh('r%d' % trial)
            skills.import_skill(vault, state, source, mode=mode)
            folders = [root for root in SKILL_ROOTS if not (vault / root / 'r').is_symlink()]
            for root in folders:
                here = vault / root / 'r'
                for _ in range(rng.randint(0, 3)):
                    action = rng.choice(('edit', 'add', 'delete', 'folder', 'link'))
                    present = sorted(rel for rel, data in files_under(here).items() if data != 'link')
                    if action == 'edit' and present:
                        target = here / rng.choice(present)
                        target.write_bytes(target.read_bytes() + b'!')
                    elif action == 'delete' and present:
                        (here / rng.choice(present)).unlink()
                    elif action == 'add':
                        write(here, {'ek/%d.txt' % rng.randint(0, 9): 'ek'})
                    elif action == 'folder':
                        (here / 'bos').mkdir(exist_ok=True)
                    elif action == 'link' and POSIX:
                        with contextlib.suppress(FileExistsError):
                            (here / 'bag').symlink_to('SKILL.md')
            before = {root: files_under(vault / root / 'r') for root in folders}
            with self.subTest(trial=trial, mode=mode):
                self.off(vault, state, 'r')
                for root in folders:
                    self.assertEqual(files_under(parked(vault, root.split('/')[0], 'r')), before[root])
                self.assert_off(vault, 'r')
                self.on(vault, state, 'r')
                for root in folders:
                    self.assertEqual(files_under(vault / root / 'r'), before[root])


class RollbackTest(Switch):
    """Invariant F: a failure in any step puts the vault, the record and the baseline back."""

    def run_failure(self, mode, turn, patcher):
        vault, state, _ = self.imported('geri', mode, tag=turn + str(len(os.listdir(self.base))))
        (vault / '.agents/skills/geri/b.md').write_text('kendi', encoding='utf-8')
        skills.sync_skills(vault, state, mode)
        if turn == 'on':
            self.off(vault, state, 'geri')
        plan = skills.switch_plan(vault, 'geri', turn)
        before = self.everything(vault, state)
        with patcher(mode, turn), self.assertRaises((OSError, ValueError, sqlite3.Error, KeyboardInterrupt)):
            skills.switch_skill(vault, state, 'geri', turn, plan['plan_sha256'])
        self.assertEqual(self.everything(vault, state), before)
        skills.switch_skill(vault, state, 'geri', turn, plan['plan_sha256'])  # the same plan still applies

    def test_failure_while_moving(self):
        real = os.rename  # Path.rename and a rename between folder descriptors both end here

        def patcher(mode, turn):
            calls = []

            def second_move_fails(path, target, *args, **kwargs):
                moving = PARK in Path(target).name if turn == 'off' else PARK in Path(path).name
                if moving:
                    calls.append(target)
                    if len(calls) == (2 if mode == 'copy' else 1):
                        raise OSError(13, 'denied')
                return real(path, target, *args, **kwargs)
            return mock.patch('os.rename', second_move_fails)

        for mode in MODES:
            for turn in ('off', 'on'):
                with self.subTest(mode=mode, turn=turn):
                    self.run_failure(mode, turn, patcher)

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_failure_while_removing_links(self):
        real = Path.unlink

        def patcher(mode, turn):
            calls = []

            def second_link_fails(path, *args, **kwargs):
                if path.is_symlink() and path.parent.name == 'skills':
                    calls.append(path)
                    if len(calls) == 2:
                        raise OSError(13, 'denied')
                return real(path, *args, **kwargs)
            return mock.patch.object(Path, 'unlink', second_link_fails)

        self.run_failure('symlink', 'off', patcher)

    def test_failure_while_writing_the_record(self):
        for mode in MODES:
            for turn in ('off', 'on'):
                with self.subTest(mode=mode, turn=turn):
                    self.run_failure(mode, turn, lambda mode, turn: mock.patch.object(
                        skills, '_write_atomic', side_effect=OSError(28, 'no space')))

    def test_failure_while_writing_the_baseline(self):
        def patcher(mode, turn):
            def write_then_fail(db, name, *args):
                db.execute('DELETE FROM skills WHERE name=?', (name,))
                raise sqlite3.OperationalError('disk I/O error')
            return mock.patch.object(skills, '_switch_baseline', write_then_fail)

        for mode in MODES:
            for turn in ('off', 'on'):
                with self.subTest(mode=mode, turn=turn):
                    self.run_failure(mode, turn, patcher)

    def test_an_interrupt_right_after_a_move_is_undone(self):
        real = os.rename
        fired = []

        def patcher(mode, turn):
            def after(path, target, *args, **kwargs):
                done = real(path, target, *args, **kwargs)
                if not fired and PARK in (Path(target).name if turn == 'off' else Path(path).name):
                    fired.append(True)
                    raise KeyboardInterrupt
                return done
            return mock.patch('os.rename', after)

        for turn in ('off', 'on'):
            with self.subTest(turn=turn):
                fired.clear()
                self.run_failure('copy', turn, patcher)
                self.assertTrue(fired)

    def test_errors_carry_no_local_path(self):
        vault, state, _ = self.imported('yol')
        plan = skills.switch_plan(vault, 'yol', 'off')

        def denied(path, target, *args, **kwargs):
            raise PermissionError(13, 'Permission denied', str(path), None, str(target))

        with mock.patch('os.rename', denied), self.assertRaises(ValueError) as raised:
            skills.switch_skill(vault, state, 'yol', 'off', plan['plan_sha256'])
        self.assertNotIn(self.base.name, str(raised.exception))
        self.assertIn('EACCES', str(raised.exception))


class DigestTest(Switch):
    """Invariant G: a root, a park folder or the record changed after the plan refuses the old digest."""

    def test_stale_plans_write_nothing(self):
        off_changes = {'file': lambda v: (v / '.agents/skills/eski/b.md').write_text('x', encoding='utf-8'),
                       'root': lambda v: shutil.rmtree(v / '.kiro/skills/eski'),
                       'park': lambda v: write(parked(v, '.claude', 'eski'), {'x': 'x'}),
                       'record': lambda v: (v / imports.RECORD).write_text(json.dumps(
                           {**record(v), 'imports': {'eski': {**record(v)['imports']['eski'], 'pinned': True}}}),
                           encoding='ascii')}
        on_changes = {'park_file': lambda v: (parked(v, '.agents', 'eski') / 'b.md').write_text('x', encoding='utf-8'),
                      'park_gone': lambda v: shutil.rmtree(parked(v, '.kiro', 'eski')),
                      'record': off_changes['record']}
        for turn, changes in (('off', off_changes), ('on', on_changes)):
            for label, change in changes.items():
                with self.subTest(turn=turn, change=label):
                    vault, state, _ = self.imported('eski', tag=turn + label)
                    if turn == 'on':
                        self.off(vault, state, 'eski')
                    plan = skills.switch_plan(vault, 'eski', turn)
                    change(vault)
                    before = self.everything(vault, state)
                    with self.assertRaisesRegex(ValueError, 'nothing was written'):
                        skills.switch_skill(vault, state, 'eski', turn, plan['plan_sha256'])
                    self.assertEqual(self.everything(vault, state), before)

    def test_the_second_check_under_the_lock(self):
        vault, state, _ = self.imported('kilit')
        plan = skills.switch_plan(vault, 'kilit', 'off')
        real, calls = skills.switch_plan, []

        def second_sees_a_change(*args):
            calls.append(args)
            if len(calls) == 2:
                (vault / '.agents/skills/kilit/b.md').write_text('arada', encoding='utf-8')
            return real(*args)

        with mock.patch.object(skills, 'switch_plan', second_sees_a_change):
            with self.assertRaisesRegex(ValueError, 'nothing was written'):
                skills.switch_skill(vault, state, 'kilit', 'off', plan['plan_sha256'])
        self.assertEqual(len(calls), 2)
        self.assertTrue((vault / '.agents/skills/kilit').is_dir())
        self.assertNotIn('state', record(vault)['imports']['kilit'])


@unittest.skipUnless(POSIX, 'symlinks')
class LinkTest(Switch):
    """Decision 11 and invariant H: nothing moves through a link or out of the vault."""

    def test_unexpected_roots_and_parks(self):
        trap = write(self.base / 'tuzak', {'SKILL.md': skill_md('ornek'), 'b.md': 'b'})

        def link_outside(vault):
            (vault / '.kiro/skills/ornek').unlink()
            (vault / '.kiro/skills/ornek').symlink_to(trap, target_is_directory=True)

        def backup_link(vault):
            shutil.rmtree(vault / '.agents/.skill-backups')
            (vault / '.agents/.skill-backups').symlink_to(trap, target_is_directory=True)

        def root_outside(vault):
            (vault / '.kiro/skills/ornek').unlink()
            (vault / '.kiro/skills').rmdir()
            (vault / '.kiro/skills').symlink_to(trap.parent, target_is_directory=True)

        def park_link(vault):  # on: the park folder itself is a link out of the vault
            shutil.move(str(parked(vault, '.agents', 'ornek')), str(self.base / 'tasinan-park'))
            parked(vault, '.agents', 'ornek').symlink_to(self.base / 'tasinan-park', target_is_directory=True)

        def on_root_outside(vault):
            (vault / '.claude/skills').rmdir()
            (vault / '.claude/skills').symlink_to(trap.parent, target_is_directory=True)

        cases = {'off': {'link_outside': link_outside, 'backup_folder': backup_link, 'root_not_plain': root_outside},
                 'on': {'park_not_plain': park_link, 'root_not_plain': on_root_outside}}
        for turn, prepared in cases.items():
            for code, prepare in prepared.items():
                with self.subTest(turn=turn, code=code):
                    vault, state, _ = self.imported('ornek', 'symlink', tag=turn + code)
                    if turn == 'on':
                        self.off(vault, state, 'ornek')
                    prepare(vault)
                    before = self.everything(vault, state, trap)
                    plan = skills.switch_plan(vault, 'ornek', turn)
                    self.assertIs(plan['applicable'], False)
                    self.assertIn(code, {item['code'] for item in plan['refused']})
                    for digest in (plan['plan_sha256'], '0' * 64):
                        with self.assertRaisesRegex(ValueError, 'nothing was written'):
                            skills.switch_skill(vault, state, 'ornek', turn, digest)
                    self.assertEqual(self.everything(vault, state, trap), before)


class DecisionsTest(Switch):
    """Invariant I: decisions 6, 7, 8 and 9."""

    def test_an_off_name_is_not_imported_again(self):
        vault, state, source = self.imported('tekrar')
        self.off(vault, state, 'tekrar')
        plan = imports.review(source, vault=vault)
        self.assertIs(plan['importable'], False)
        self.assertIn({'code': 'skill_off', 'path': 'tekrar'}, plan['findings'])
        before = self.everything(vault, state, source)
        missing = self.base / 'tekrar-durum-yok'
        for folder in (state, missing):  # refused before anything opens, the state folder included
            with self.assertRaisesRegex(ValueError, 'skill-on or skill-remove.*nothing was written'):
                skills.import_skill(vault, folder, source)
        self.assertEqual(self.everything(vault, state, source), before)
        self.assertFalse(missing.exists())
        self.assertIn('skill_off', imports.REFUSED)
        for root in ('.agents', '.claude', '.kiro'):  # a second machine: off in the record, no park here
            if parked(vault, root, 'tekrar').exists():
                shutil.rmtree(parked(vault, root, 'tekrar'))
        with self.assertRaisesRegex(ValueError, 'skill-on or skill-remove.*nothing was written'):
            skills.import_skill(vault, missing, source)
        self.assertFalse(missing.exists())

    def test_removing_an_off_skill_uses_its_parked_copies(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, _ = self.imported('park', mode)
                (vault / '.agents/skills/park/b.md').write_text('kendi', encoding='utf-8')
                self.off(vault, state, 'park')
                plan = skills.removal_plan(vault, 'park')
                self.assertIs(plan['removable'], True)
                self.assertIn((('.agents/.skill-backups/' + PARK + 'park'), 'b.md', 'changed'),
                              {(i['root'], i['path'], i['reason']) for i in plan['keep']})
                result = skills.remove_skill(vault, state, 'park', plan['plan_sha256'])
                for root in ('.agents', '.claude', '.kiro'):
                    self.assertFalse(parked(vault, root, 'park').exists(), root)
                left = vault / result['moved']['.agents/.skill-backups/' + PARK + 'park']
                self.assertEqual(files_under(left), {'b.md': b'kendi'})
                self.assertNotIn('park', record(vault)['imports'])
                with contextlib.closing(sqlite3.connect(state / 'skills.sqlite3')) as db:
                    self.assertEqual(db.execute('SELECT name FROM skills_off').fetchall(), [])
                text = imports.format_removal(plan)
                self.assertIn('  .agents/.skill-backups/' + PARK + 'park/b.md', text)

    def test_the_import_asks_again_under_the_lock(self):
        """Switched off between the import's first check and its lock: refused there, nothing imported."""
        vault, state, source = self.imported('arada')
        self.off(vault, state, 'arada')
        real, calls = imports.switched_off, []

        def first_no(*args):
            calls.append(args)
            return False if len(calls) == 1 else real(*args)

        for root in ('.agents', '.claude', '.kiro'):
            shutil.rmtree(parked(vault, root, 'arada'))
        before = self.everything(vault, state)
        with mock.patch.object(imports, 'switched_off', first_no):
            with self.assertRaisesRegex(ValueError, 'skill-on or skill-remove'):
                skills.import_skill(vault, state, source)
        self.assertEqual(len(calls), 2)
        self.assertEqual(record(vault), json.loads(before[0][imports.RECORD][1]))
        for root in SKILL_ROOTS:
            self.assertFalse(os.path.lexists(vault / root / 'arada'), root)

    def test_removing_an_off_skill_whose_park_is_elsewhere_drops_the_entry(self):
        vault, state, _ = self.imported('uzak')
        self.off(vault, state, 'uzak')
        for root in ('.agents', '.claude', '.kiro'):
            shutil.rmtree(parked(vault, root, 'uzak'))
        plan = skills.removal_plan(vault, 'uzak')
        self.assertEqual((plan['record_only'], plan['removable']), (True, True))
        self.assertIn('park klasörü bu makinede yok', imports.format_removal(plan))
        skills.remove_skill(vault, state, 'uzak', plan['plan_sha256'])
        self.assertNotIn('uzak', record(vault)['imports'])

    def test_parts_shows_off(self):
        vault, state, _ = self.imported('liste')
        on_part = next(p for p in parts.status(vault)['parts'] if p['id'] == 'external/liste')
        self.off(vault, state, 'liste')
        part = next(p for p in parts.status(vault)['parts'] if p['id'] == 'external/liste')
        self.assertEqual((part['state'], part['parked'], part['unexpected_copy']), ('off', 'folder', False))
        self.assertEqual(set(part) - set(on_part), {'parked', 'unexpected_copy'})
        human = parts.format_human(parts.status(vault))
        self.assertIn('kapalı', human)
        self.assertIn('skill-on', human)
        shutil.copytree(parked(vault, '.agents', 'liste'), vault / '.claude/skills/liste')
        shutil.rmtree(parked(vault, '.agents', 'liste'))
        part = next(p for p in parts.status(vault)['parts'] if p['id'] == 'external/liste')
        self.assertEqual((part['parked'], part['unexpected_copy']), ('missing', True))
        self.assertIn('skill-off', parts.switch_text(part))
        self.assertIn('skill-on', parts.switch_text(part))

    def test_no_off_entry_lists_what_it_listed_before(self):
        vault, state, _ = self.imported('ayni')
        part = next(p for p in parts.status(vault)['parts'] if p['id'] == 'external/ayni')
        self.assertEqual(set(part), {'id', 'kind', 'paths', 'switch', 'group', 'state', 'imported_at', 'pinned',
                                     'tree_sha256', 'origin', 'roots'})
        self.assertNotIn('kapalı', parts.format_human(parts.status(vault)))
        self.assertNotIn('off', skills.sync_skills(vault, state, 'copy'))

    def test_another_machine(self):
        """Decision 9: the record says off, the copies are still in the roots here, the park is elsewhere."""
        vault, state, _ = self.imported('iki', 'copy')
        data = record(vault)
        data['imports']['iki']['state'] = 'off'  # as synced from the machine that switched it off
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')
        on = skills.switch_plan(vault, 'iki', 'on')
        self.assertIs(on['applicable'], False)
        self.assertIn('root_taken', {item['code'] for item in on['refused']})
        plan = skills.switch_plan(vault, 'iki', 'off')
        self.assertEqual((plan['applicable'], plan['state'], plan['record_write']), (True, 'off', False))
        recorded = (vault / imports.RECORD).read_bytes()
        skills.switch_skill(vault, state, 'iki', 'off', plan['plan_sha256'])
        self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)
        self.assert_off(vault, 'iki')
        again = skills.switch_plan(vault, 'iki', 'off')
        self.assertEqual([item['code'] for item in again['refused']], ['already_off'])
        # On a machine without the parked copy, skill-on says what to do and writes nothing.
        for root in ('.agents', '.claude', '.kiro'):
            shutil.rmtree(parked(vault, root, 'iki'))
        plan = skills.switch_plan(vault, 'iki', 'on')
        self.assertEqual([item['code'] for item in plan['refused']], ['park_missing'])
        self.assertIn('skill-remove', imports.format_switch(plan))
        before = self.everything(vault, state)
        with self.assertRaisesRegex(ValueError, 'nothing was written'):
            skills.switch_skill(vault, state, 'iki', 'on', plan['plan_sha256'])
        self.assertEqual(self.everything(vault, state), before)

    def test_an_unknown_state_is_on(self):
        vault, state, _ = self.imported('gelecek')
        data = record(vault)
        data['imports']['gelecek']['state'] = 'yarin'
        (vault / imports.RECORD).write_text(json.dumps(data), encoding='ascii')
        self.assertEqual(skills.switch_plan(vault, 'gelecek', 'off')['state'], 'on')
        # N3: a value this version does not know is never written over, by either command
        before = self.everything(vault, state)
        for turn in ('off', 'on'):
            plan = skills.switch_plan(vault, 'gelecek', turn)
            self.assertEqual([item['code'] for item in plan['refused']], ['unknown_state'])
            with self.assertRaisesRegex(ValueError, 'nothing was written'):
                skills.switch_skill(vault, state, 'gelecek', turn, plan['plan_sha256'])
        self.assertEqual(self.everything(vault, state), before)
        self.assertIn('gelecek', skills.sync_skills(vault, state, 'copy')['synced'])
        self.assertEqual(next(p for p in parts.status(vault)['parts'] if p['id'] == 'external/gelecek')['state'], 'on')


real_partial = __import__('functools').partial


def at_the_move(action):
    """Run action() once, right when the undo of a move is listed: after the last check by path, before
    the folders are opened and the rename runs (review D2's window)."""
    fired = []

    def partial(func, *args, **kwargs):
        if getattr(func, '__name__', '') in ('_move_back', '_move_back_at') and not fired:
            fired.append(True)
            action()
        return real_partial(func, *args, **kwargs)
    return mock.patch.object(skills.functools, 'partial', partial), fired


def swap_for_link(folder, trap):
    os.rename(folder, str(folder) + '-saklanan')
    os.symlink(trap, folder, target_is_directory=True)


def put_back(folder):
    if os.path.islink(folder):
        os.unlink(folder)
        os.rename(str(folder) + '-saklanan', folder)


class ReviewTest(Switch):
    """The second review of skill-off and skill-on: D1, D2, D3, K1, K2, K3, N3 and the gates it found untested."""

    def test_a_forged_off_entry_does_not_stop_the_mirror(self):
        """D1: only an entry that looks like a real import, for a name Beyin does not install, is skipped."""
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state = self.fresh('sahte-' + mode)
                for root in SKILL_ROOTS[:1]:
                    write(vault / root, {'beyin-doktor/SKILL.md': skill_md('beyin-doktor'),
                                         'notlarim/SKILL.md': skill_md('notlarim')})
                skills.sync_skills(vault, state, mode)
                (vault / imports.RECORD).write_text(json.dumps({'version': 1, 'imports': {
                    # a full-form entry under a name Beyin installs, and a half-formed one for the user's skill
                    'beyin-doktor': {'state': 'off', 'tree_sha256': '0' * 64, 'files': []},
                    'notlarim': {'state': 'off', 'files': 'yok'}}}), encoding='ascii')
                (vault / '.agents/skills/beyin-doktor/SKILL.md').write_text(skill_md('beyin-doktor') + 'x\n',
                                                                          encoding='utf-8')
                result = skills.sync_skills(vault, state, mode)
                self.assertNotIn('off', result)
                self.assertEqual(result['conflicts'], [])
                self.assertEqual(set(result['synced']) & {'beyin-doktor', 'notlarim'}, {'beyin-doktor', 'notlarim'})
                for root in SKILL_ROOTS:
                    self.assertTrue(os.path.lexists(vault / root / 'notlarim'), root)

    @unittest.skipUnless(POSIX, 'symlinks and dir_fd')
    def test_a_folder_turned_into_a_link_at_the_move_is_not_followed(self):
        """D2: right before the rename, the folder it lands in or leaves turns into a link out of the vault."""
        cases = (('on', '.agents/skills'), ('off', '.agents/.skill-backups'), ('remove', '.agents/.skill-backups'))
        for mode in MODES:
            for turn, which in cases:
                with self.subTest(mode=mode, turn=turn):
                    vault, state, _ = self.imported('pencere', mode, tag=turn)
                    if turn == 'on':
                        self.off(vault, state, 'pencere')
                    trap = self.base / ('pencere-tuzak-' + mode + turn)
                    trap.mkdir()
                    plan = (skills.removal_plan(vault, 'pencere') if turn == 'remove' else
                            skills.switch_plan(vault, 'pencere', turn))
                    recorded = (vault / imports.RECORD).read_bytes()
                    patcher, fired = at_the_move(lambda: swap_for_link(vault / which, trap))
                    with patcher, self.assertRaises(ValueError):
                        if turn == 'remove':
                            skills.remove_skill(vault, state, 'pencere', plan['plan_sha256'])
                        else:
                            skills.switch_skill(vault, state, 'pencere', turn, plan['plan_sha256'])
                    self.assertTrue(fired)
                    self.assertEqual(os.listdir(trap), [])
                    put_back(vault / which)
                    self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)
                    held = parked(vault, '.agents', 'pencere') if turn == 'on' else vault / '.agents/skills/pencere'
                    self.assertTrue(held.is_dir())

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_the_copy_itself_is_checked_at_the_move(self):
        """Test gap: the folder being moved turns into a link (off: the root's copy, on: the park)."""
        for turn in ('off', 'on'):
            with self.subTest(turn=turn):
                vault, state, _ = self.imported('kopya', 'copy', tag=turn)
                if turn == 'on':
                    self.off(vault, state, 'kopya')
                moving = parked(vault, '.agents', 'kopya') if turn == 'on' else vault / '.agents/skills/kopya'
                inside = vault / 'Notlar'
                inside.mkdir()
                plan = skills.switch_plan(vault, 'kopya', turn)
                patcher, fired = at_the_move(lambda: swap_for_link(moving, inside))
                with patcher, self.assertRaises(ValueError):
                    skills.switch_skill(vault, state, 'kopya', turn, plan['plan_sha256'])
                self.assertTrue(fired)
                self.assertTrue(moving.is_symlink())  # left where it was: never moved as if it were the copy

    def test_a_destination_taken_at_the_move_is_not_replaced(self):
        """Test gap: an empty folder appears where the copy is about to go; a rename would replace it."""
        for turn in ('off', 'on'):
            with self.subTest(turn=turn):
                vault, state, _ = self.imported('hedef', 'copy', tag=turn)
                if turn == 'on':
                    self.off(vault, state, 'hedef')
                target = vault / '.agents/skills/hedef' if turn == 'on' else parked(vault, '.agents', 'hedef')
                plan = skills.switch_plan(vault, 'hedef', turn)
                patcher, fired = at_the_move(lambda: target.mkdir())
                with patcher, self.assertRaises(ValueError):
                    skills.switch_skill(vault, state, 'hedef', turn, plan['plan_sha256'])
                self.assertTrue(fired)
                self.assertTrue(target.is_dir())
                self.assertEqual(os.listdir(target), [])

    def test_a_second_machine_parks_whatever_copy_it_holds(self):
        """D3: the record is off; here the copy is only in one other root, or only a broken link is left."""
        cases = [('claude', 'copy', ('.agents/skills', '.kiro/skills')), ('kiro', 'copy', ('.agents/skills', '.claude/skills'))]
        if POSIX:
            cases.append(('kirik', 'symlink', ('.agents/skills',)))
        for label, mode, cleared in cases:
            with self.subTest(label):
                vault, state, _ = self.imported('ikinci', mode, tag=label)
                for root in cleared:
                    shutil.rmtree(vault / root / 'ikinci')
                data = record(vault)
                data['imports']['ikinci']['state'] = 'off'
                (vault / imports.RECORD).write_bytes(imports.record_bytes(data))
                plan = skills.switch_plan(vault, 'ikinci', 'off')
                self.assertIs(plan['applicable'], True, plan['refused'])
                held = {root: files_under(vault / root / 'ikinci') for root in SKILL_ROOTS
                        if (vault / root / 'ikinci').is_dir() and not (vault / root / 'ikinci').is_symlink()}
                skills.switch_skill(vault, state, 'ikinci', 'off', plan['plan_sha256'])
                self.assert_off(vault, 'ikinci')
                for root, files in held.items():
                    self.assertEqual(files_under(parked(vault, root.split('/')[0], 'ikinci')), files)

    def test_a_short_name_never_lands_on_a_long_names_park(self):
        """K1: a name of exactly 16 hexadecimal characters parks under a digest too, never as the long one."""
        long = 'uzun-' + 'x' * 120
        short = imports.name_label(long)
        self.assertNotEqual(imports.name_label(short), short)
        self.assertEqual(imports.name_label('ornek'), 'ornek')
        vault, state = self.fresh('etiket')
        for name in (long, short):
            skills.import_skill(vault, state, write(self.base / ('etiket-paket-' + name[:8]) / name,
                                                    {'SKILL.md': skill_md('e'), 'own.md': name[:10]}), mode='copy')
        self.off(vault, state, long)
        self.off(vault, state, short)
        parks = sorted(p.name for p in (vault / '.agents/.skill-backups').iterdir() if p.name.startswith(PARK))
        self.assertEqual(len(parks), 2)
        self.on(vault, state, short)
        self.assertEqual(files_under(vault / '.agents/skills' / short)['own.md'], short[:10].encode())
        self.on(vault, state, long)
        self.assertEqual(files_under(vault / '.agents/skills' / long)['own.md'], long[:10].encode())

    @unittest.skipUnless(POSIX, 'symlinks')
    def test_links_come_back_even_when_the_mirror_reports_a_conflict(self):
        """K2: off keeps the links it removed; on puts them back."""
        vault, state, _ = self.imported('bag', 'symlink')
        (vault / '.agents/skills/bag/ic-bag').symlink_to('b.md')
        self.assertIn('bag', skills.sync_skills(vault, state, 'symlink')['conflicts'])
        before = roots_view(vault, 'bag')
        self.off(vault, state, 'bag')
        self.on(vault, state, 'bag')
        self.assertEqual(roots_view(vault, 'bag'), before)
        for root in ('.claude/skills', '.kiro/skills'):
            self.assertTrue((vault / root / 'bag').is_symlink(), root)

    def test_an_old_row_without_links_still_reads(self):
        vault, state, _ = self.imported('eski-satir')
        self.off(vault, state, 'eski-satir')
        with contextlib.closing(sqlite3.connect(state / 'skills.sqlite3')) as db:
            row = db.execute('SELECT hash FROM skills_off WHERE name=?', ('eski-satir',)).fetchone()
            db.execute('DROP TABLE skills_off')
            db.execute('CREATE TABLE skills_off(name TEXT PRIMARY KEY, hash TEXT NOT NULL)')
            db.execute('INSERT INTO skills_off VALUES (?,?)', ('eski-satir', row[0]))
            db.commit()
        self.on(vault, state, 'eski-satir')
        self.assertIn('eski-satir', [r[0] for r in baseline(state)])

    def test_an_interrupted_off_is_finished_and_blocks_an_import(self):
        """K3: copies parked, the record still on. skill-off finishes; an import is refused meanwhile."""
        for mode in MODES:
            with self.subTest(mode=mode):
                vault, state, source = self.imported('yarim', mode)
                plan = skills.switch_plan(vault, 'yarim', 'off')
                with mock.patch.object(skills, '_rewrite_record', side_effect=SystemExit('kesildi')), \
                        mock.patch.object(skills, '_put_back'):  # the process dies: nothing is put back
                    with self.assertRaises(SystemExit):
                        skills.switch_skill(vault, state, 'yarim', 'off', plan['plan_sha256'])
                self.assertNotIn('state', record(vault)['imports']['yarim'])
                self.assertTrue(parked(vault, '.agents', 'yarim').is_dir())
                review = imports.review(source, vault=vault)
                self.assertIs(review['importable'], False)
                self.assertIn('skill_parked', {item['code'] for item in review['findings']})
                missing = self.base / ('yarim-yok-' + mode)
                for folder in (state, missing):
                    with self.assertRaisesRegex(ValueError, 'parked.*nothing was written'):
                        skills.import_skill(vault, folder, source)
                self.assertFalse(missing.exists())
                plan = skills.switch_plan(vault, 'yarim', 'off')
                self.assertEqual((plan['applicable'], plan['moves'], plan['record_write']), (True, [], True))
                skills.switch_skill(vault, state, 'yarim', 'off', plan['plan_sha256'])
                self.assert_off(vault, 'yarim')
                self.on(vault, state, 'yarim')
                self.assertEqual(skills.sync_skills(vault, state, mode)['conflicts'], [])

    def test_the_import_asks_about_parked_copies_again_under_the_lock(self):
        vault, state, source = self.imported('kilitli')
        for root in SKILL_ROOTS[1:]:
            shutil.rmtree(vault / root / 'kilitli')
        (vault / '.agents/.skill-backups').mkdir(exist_ok=True)
        os.rename(vault / '.agents/skills/kilitli', parked(vault, '.agents', 'kilitli'))
        recorded = (vault / imports.RECORD).read_bytes()
        real, calls = imports.parked_copy, []

        def first_no(*args):
            calls.append(args)
            return False if len(calls) == 1 else real(*args)

        with mock.patch.object(imports, 'parked_copy', first_no):
            with self.assertRaisesRegex(ValueError, 'parked'):
                skills.import_skill(vault, state, source)
        self.assertEqual(len(calls), 2)
        self.assertEqual((vault / imports.RECORD).read_bytes(), recorded)
        for root in SKILL_ROOTS:
            self.assertFalse(os.path.lexists(vault / root / 'kilitli'), root)

    def test_the_park_name_must_be_exact(self):
        """Test gap: on a file system that folds case or Unicode form, another skill's park is not this one's."""
        for label, name, other in (('harf', 'Ornek', 'ornek'), ('nfd', unicodedata.normalize('NFD', 'çay'), 'çay')):
            with self.subTest(label):
                vault, state, _ = self.imported(other, 'copy', tag=label)
                self.off(vault, state, other)
                data = record(vault)
                data['imports'][imports.record_key(name)] = dict(data['imports'][other])
                (vault / imports.RECORD).write_bytes(imports.record_bytes(data))
                if not os.path.lexists(parked(vault, '.agents', name)):
                    continue  # this file system keeps the names apart: nothing to fold
                plan = skills.switch_plan(vault, name, 'on')
                self.assertIs(plan['applicable'], False)
                self.assertIn('name_differs', {item['code'] for item in plan['refused']})

    def test_a_stale_baseline_row_of_an_off_name_goes(self):
        vault, state, _ = self.imported('bayat')
        data = record(vault)
        data['imports']['bayat']['state'] = 'off'
        (vault / imports.RECORD).write_bytes(imports.record_bytes(data))
        self.assertIn('bayat', [row[0] for row in baseline(state)])
        skills.sync_skills(vault, state, 'copy')
        self.assertNotIn('bayat', [row[0] for row in baseline(state)])

    def test_on_needs_each_skills_folder(self):
        vault, state, _ = self.imported('klasor', 'copy')
        self.off(vault, state, 'klasor')
        (vault / '.claude/skills').rename(vault / '.claude/eski-skills')
        plan = skills.switch_plan(vault, 'klasor', 'on')
        self.assertIs(plan['applicable'], False)
        self.assertIn('root_not_plain', {item['code'] for item in plan['refused']})


class CostTest(Switch):
    """Decision 5: what reading the record adds to the mirror (printed; the report quotes it)."""

    def test_measure(self):
        def best(vault, state):
            times = []
            for _ in range(15):
                start = time.perf_counter()
                skills.sync_skills(vault, state, 'copy')
                times.append(time.perf_counter() - start)
            return min(times)

        vault, state = self.fresh('olcum')
        write(vault, {'.agents/skills/kendi/SKILL.md': skill_md('kendi')})
        none = best(vault, state)
        (vault / imports.RECORD).write_text(json.dumps({'version': 1, 'imports': {'a': {'name': 'a', 'files': []}}}),
                                            encoding='ascii')
        one = best(vault, state)
        entries = {'s%03d' % i: {'name': 's%03d' % i, 'state': 'off' if i % 2 else 'on', 'files': [
            {'path': 'd/f%02d.md' % j, 'size': 10, 'sha256': '0' * 64} for j in range(50)]} for i in range(200)}
        (vault / imports.RECORD).write_bytes(imports.record_bytes({'version': 1, 'imports': entries}))
        many = best(vault, state)
        print('\nskill-sync: no record %.2f ms, 1 entry %.2f ms, 200 entries x 50 files %.2f ms (record %d bytes)' % (
            none * 1000, one * 1000, many * 1000, (vault / imports.RECORD).stat().st_size))
        self.assertLess(many - none, 0.25)


class CliTest(Switch):
    def test_source_cli(self):
        vault, state, _ = self.imported('cli')
        missing = self.base / 'cli-yok'
        env = inherited_env(**isolated_env(self.base / 'home'))
        before = tree(vault)

        def cli(*args, state_folder=missing, code=0):
            done = run_python(SOURCE_CLI, ['--vault', vault, '--state', state_folder, *args], vault, env)
            self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
            return json.loads(done.stdout or done.stderr) if code != 2 else done.stderr.decode('utf-8')

        plan = cli('skill-off', '--name', 'cli')
        self.assertEqual(cli('skill-off', '--name', 'cli', '--plan'), plan)
        self.assertIn('not allowed with', cli('skill-on', '--name', 'cli', '--plan', '--apply', '0' * 64, code=2))
        self.assertIs(cli('skill-on', '--name', 'cli')['applicable'], False)
        self.assertEqual(tree(vault), before)
        self.assertFalse(missing.exists())
        done = cli('skill-off', '--name', 'cli', '--apply', plan['plan_sha256'], state_folder=state)
        self.assertEqual(done['state'], 'off')
        plan = cli('skill-on', '--name', 'cli', state_folder=state)
        self.assertEqual(cli('skill-on', '--name', 'cli', '--apply', plan['plan_sha256'], state_folder=state)['state'],
                         'on')
        self.assertNotIn('state', record(vault)['imports']['cli'])


if __name__ == '__main__':
    unittest.main()
