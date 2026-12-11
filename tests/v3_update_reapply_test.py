"""`beyin.py update --reapply`: the installed release's plan run again for a changed exclusion.

Same version only, a plan that writes nothing and lists only what changes, the same file sets in
plan and apply, and a rollback that still returns to the release before the last update.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from v3_package_helpers import ROOT, build_package, changed_runtime_release, install, isolated_env, rewrite_zip, run_python

SCRIPTS = str(ROOT / 'template/.claude/scripts')
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)
MODULE = ROOT / 'template/.claude/scripts/beyin_v3_update.py'
SKILL = 'skills/beyin-doktor'
SKILL_FILES = [root + '/skills/beyin-doktor/SKILL.md' for root in ('.agents', '.claude', '.kiro')]
KIRO = 'adapters/kiro'
KIRO_FILE = '.kiro/hooks/beyin-v3.json'


def load_updater():
    spec = importlib.util.spec_from_file_location('beyin_v3_update_reapply_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def tree(root):
    """Relative path -> digest for files, link targets and empty folders; mtimes are not compared."""
    root, found = Path(root), {}
    if not root.exists():
        return None
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            path = Path(folder) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                found[rel] = 'link:' + Path(path).resolve().as_posix()
            elif path.is_file():
                found[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
            elif not any(path.iterdir()):
                found[rel + '/'] = 'folder'
    return found


def diff(before, after):
    """The file sets an apply changed: added, updated and removed vault paths."""
    files = lambda snap: {k: v for k, v in snap.items() if not k.endswith('/')}
    before, after = files(before), files(after)
    return {'added': sorted(set(after) - set(before)), 'removed': sorted(set(before) - set(after)),
            'updated': sorted(k for k in set(before) & set(after) if before[k] != after[k])}


def actions(report):
    found = {'added': [], 'updated': [], 'removed': []}
    for name, action in report['files'].items():
        found[action].append(name)
    return {key: sorted(value) for key, value in found.items()}


class ReapplyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.packages = tempfile.TemporaryDirectory(prefix='v3-reapply-packages-')
        base = Path(cls.packages.name)
        cls.next = base / 'next.zip'
        cls.next.write_bytes(changed_runtime_release())  # 3.0.1, one runtime file differs
        cls.same = build_package(base / 'same.zip', '3.0.0', isolated_env(base / 'home'))

    @classmethod
    def tearDownClass(cls):
        cls.packages.cleanup()

    def setUp(self):
        self.module = load_updater()
        self.tmp = tempfile.TemporaryDirectory(prefix='v3-reapply-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / 'run'
        self.fresh()

    def fresh(self):
        """A new 3.0.0 install at the same paths, so two scenarios compare byte for byte."""
        if self.root.exists():
            shutil.rmtree(self.root)
        self.vault, self.state = self.root / 'Synthetic Vault', self.root / 'state'
        self.vault.mkdir(parents=True)
        self.env = isolated_env(self.root / 'home')
        done = install(self.vault, self.state, self.env)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
        (self.vault / 'user-note.md').write_text('Synthetic user note.\n', encoding='utf-8', newline='\n')

    def beyin(self, *args, env=None, code=0):
        done = run_python(self.vault / 'beyin.py', args, self.vault, env or self.env)
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
        return done

    def beyin_json(self, *args):
        return json.loads(self.beyin('--json', *args).stdout)

    def exclude(self, *names):
        self.beyin_json('preferences', *[flag for name in names for flag in ('--exclude-component', name)])

    def include(self, *names):
        self.beyin_json('preferences', *[flag for name in names for flag in ('--include-component', name)])

    def plan(self, package=None):
        return self.module.update(self.vault, self.state, package or self.next, preview=True, reapply=True)

    def reapply(self, package=None):
        return self.module.update(self.vault, self.state, package or self.next, reapply=True)

    def both(self):
        return tree(self.vault), tree(self.state)

    def version(self):
        return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

    def manifest(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))

    def pending(self):
        return self.beyin_json('doctor').get('pending_exclusions', [])

    def updated(self):
        self.assertEqual(self.module.update(self.vault, self.state, self.next)['status'], 'updated')
        self.assertEqual(self.version(), '3.0.1')

    # A: no flag, no change -------------------------------------------------------------------
    def test_same_version_update_without_the_flag_stays_noop(self):
        self.updated()
        self.exclude(SKILL)
        before = self.both()
        self.assertEqual(self.module.update(self.vault, self.state, self.next)['status'], 'noop')
        self.assertEqual(self.module.update(self.vault, self.state, self.next, preview=True)['status'], 'noop')
        self.assertEqual(self.both(), before)
        self.assertEqual(self.pending(), [SKILL])

    # B and C: the plan writes nothing and names exactly what the apply does ------------------
    def test_plan_writes_nothing_not_even_bytecode(self):
        self.updated()
        self.exclude(SKILL, KIRO)
        before = self.both()
        env = {key: value for key, value in self.env.items() if key != 'PYTHONDONTWRITEBYTECODE'}
        for flags in (['--json'], ['--human']):
            with self.subTest(flags=flags):
                self.beyin(*flags, 'update', '--reapply', '--plan', '--package', self.next, env=env)
                self.assertEqual(self.both(), before)
        # Another state folder: the plan stops on the vault's own files and still creates nothing.
        missing = self.root / 'never-created-state'
        with self.assertRaisesRegex(ValueError, 'conflict'):
            self.module.update(self.vault, missing, self.next, preview=True, reapply=True)
        self.assertFalse(missing.exists())
        self.assertEqual(self.both(), before)

    def test_plan_matches_apply_for_exclude_include_and_both(self):
        self.updated()

        def both():
            self.exclude(SKILL)
            self.reapply()
            self.beyin_json('preferences', '--exclude-component', KIRO, '--include-component', SKILL)

        for label, change in (('exclude', lambda: self.exclude(SKILL)),
                              ('include', lambda: self.include(SKILL)), ('both', both)):
            with self.subTest(label):
                change()
                plan = self.plan()
                self.assertEqual(plan['status'], 'plan')
                self.assertTrue(plan['reapply'])
                self.assertNotIn('unchanged', plan['files'].values())
                # A removed hook definition goes through the client's trust review like an update.
                self.assertEqual(plan['trust_review_files'], [KIRO_FILE] if label == 'both' else [])
                before = tree(self.vault)
                result = self.reapply()
                self.assertEqual(result['status'], 'reapplied')
                self.assertEqual(result['files'], plan['files'])
                self.assertEqual(diff(before, tree(self.vault)), actions(plan))
                self.assertEqual(self.pending(), [])
                self.assertEqual(self.version(), '3.0.1')
        self.assertTrue(all((self.vault / name).is_file() for name in SKILL_FILES))
        self.assertFalse((self.vault / KIRO_FILE).exists())

    # D: switching off and on ------------------------------------------------------------------
    def test_exclude_keeps_an_edited_file_and_a_second_reapply_has_nothing_to_do(self):
        self.updated()
        edited = self.vault / SKILL_FILES[1]
        edited.write_bytes(edited.read_bytes() + b'\nlocal paragraph\n')
        kept = edited.read_bytes()
        self.exclude(SKILL)
        plan = self.plan()
        self.assertEqual(actions(plan)['removed'], sorted(SKILL_FILES[::2]))
        self.assertEqual(plan['preserved_excluded'], [SKILL_FILES[1]])
        human = self.beyin('--human', 'update', '--reapply', '--plan', '--package', self.next).stdout.decode('utf-8')
        self.assertIn('Kaldırılacak: ' + SKILL_FILES[0], human)
        self.assertIn('Korunacak', human)
        self.assertIn(SKILL_FILES[1], human)
        result = self.reapply()
        self.assertEqual(edited.read_bytes(), kept)
        self.assertFalse((self.vault / SKILL_FILES[0]).exists())
        self.assertEqual(result['preserved_excluded'], [SKILL_FILES[1]])
        self.assertEqual(self.pending(), [])
        self.assertIn(SKILL, self.manifest()['excluded_components'])
        before = self.both()
        mtime = (self.state / 'last-update.json').stat().st_mtime_ns
        self.assertEqual(self.plan()['status'], 'noop')
        again = self.reapply()
        self.assertEqual(again['status'], 'noop')
        self.assertTrue(again['reapply'])
        self.assertEqual(self.both(), before)
        self.assertEqual((self.state / 'last-update.json').stat().st_mtime_ns, mtime)
        human = self.beyin('--human', 'update', '--reapply', '--package', self.next).stdout.decode('utf-8')
        self.assertIn('Fark yok', human)

    def test_include_brings_the_package_files_back(self):
        self.updated()
        self.exclude(SKILL)
        self.reapply()
        self.assertFalse(any((self.vault / name).exists() for name in SKILL_FILES))
        self.include(SKILL)
        self.assertEqual(self.pending(), [SKILL])
        self.assertEqual(actions(self.plan())['added'], sorted(SKILL_FILES))
        self.reapply()
        with zipfile.ZipFile(self.next) as archive:
            shipped = archive.read('template/.agents/skills/beyin-doktor/SKILL.md')
        for name in SKILL_FILES:
            self.assertEqual((self.vault / name).read_bytes(), shipped)
        self.assertEqual(self.pending(), [])
        self.assertEqual(self.plan()['status'], 'noop')

    def test_parts_names_the_pending_exclusion_and_the_command(self):
        self.updated()
        quiet = self.beyin_json('parts')
        self.assertNotIn('pending_exclusions', quiet)
        self.assertNotIn('Bekleyen', self.beyin('--human', 'parts').stdout.decode('utf-8'))
        self.exclude(SKILL)
        listed = self.beyin_json('parts')
        self.assertEqual(listed['pending_exclusions'], [SKILL])
        self.assertIn('update --reapply', listed['apply_command'])
        human = self.beyin('--human', 'parts').stdout.decode('utf-8')
        pending = [line for line in human.splitlines() if line.startswith('Bekleyen')]
        self.assertEqual(len(pending), 1, human)
        self.assertIn(SKILL, pending[0])
        self.assertIn('update --reapply', pending[0])
        doctor = self.beyin('--human', 'doctor').stdout.decode('utf-8')
        self.assertIn('update --reapply', doctor)

    def test_off_parts_file_is_not_written_by_a_reapply(self):
        self.updated()
        companion = self.vault / '🔮 850-Companion'
        if companion.exists():
            shutil.rmtree(companion)
        (self.vault / '.beyin-parts.json').write_text(
            json.dumps({'version': 1, 'parts': {'seed/companion': 'off', 'jobs/skill-mirror': 'off'}}) + '\n',
            encoding='utf-8', newline='\n')
        self.exclude(SKILL)
        self.reapply()
        self.assertFalse(companion.exists())
        self.assertFalse(any(name.startswith('.skill-backups') for name in tree(self.vault / '.claude')))

    # E: rollback returns to the release before the update, as if no reapply happened ---------
    def scenario(self, *steps):
        self.fresh()
        for step in steps:
            step()
        return tree(self.vault), (self.state / 'v3-install.json').read_bytes()

    def assert_previous_release(self, expected):
        self.assertEqual((tree(self.vault), (self.state / 'v3-install.json').read_bytes()), expected)
        self.assertEqual(self.version(), '3.0.0')
        self.assertFalse((self.state / 'last-update.json').exists())
        doctor = self.beyin_json('doctor')
        self.assertNotEqual(doctor['status'], 'needs_attention', doctor)
        self.assertEqual(doctor['katman']['degisen_yonetilen'], [])
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        started = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'],
                             self.vault, self.env, payload={'session_id': 'reapply-rollback', 'cwd': str(self.vault),
                                                            'hook_event_name': 'SessionStart', 'source': 'startup'})
        self.assertEqual(started.returncode, 0, started.stderr.decode('utf-8', errors='replace'))

    def rolled_back(self):
        self.assertEqual(self.module.rollback(self.vault, self.state)['status'], 'rolled_back')

    def test_rollback_after_an_exclusion_reapply_returns_the_previous_release(self):
        expected = self.scenario(self.updated, lambda: self.exclude(SKILL), self.rolled_back)
        self.scenario(self.updated, lambda: self.exclude(SKILL), self.reapply)
        self.assertFalse((self.vault / SKILL_FILES[0]).exists())
        record = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        self.assertEqual((record['from_version'], record['to_version']), ('3.0.0', '3.0.1'))
        self.rolled_back()
        self.assert_previous_release(expected)
        # The decision is still the user's: the next update applies it again.
        self.updated()
        self.assertFalse(any((self.vault / name).exists() for name in SKILL_FILES))
        self.assertEqual(self.pending(), [])

    def test_rollback_after_an_inclusion_reapply_returns_the_previous_release(self):
        # Excluded from the first install on, so the update record holds no line for these files.
        def installed_without():
            self.exclude(SKILL)
            done = install(self.vault, self.state, self.env)
            self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', errors='replace'))
            self.assertFalse(any((self.vault / name).exists() for name in SKILL_FILES))

        expected = self.scenario(installed_without, self.updated, lambda: self.include(SKILL), self.rolled_back)
        self.assertFalse(any((self.vault / name).exists() for name in SKILL_FILES))
        self.scenario(installed_without, self.updated, lambda: self.include(SKILL), self.reapply)
        record = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        added = {item['name']: item for item in record['operations']}
        self.assertTrue(all(added[name]['old'] is None for name in SKILL_FILES))
        self.assertTrue(all((self.vault / name).is_file() for name in SKILL_FILES))
        self.rolled_back()
        self.assert_previous_release(expected)
        self.updated()
        self.assertTrue(all((self.vault / name).is_file() for name in SKILL_FILES))

    def test_two_reapplies_still_roll_back_to_the_previous_release(self):
        expected = self.scenario(self.updated, lambda: self.exclude(KIRO), self.rolled_back)
        self.scenario(self.updated, lambda: self.exclude(KIRO, SKILL), self.reapply,
                      lambda: self.include(SKILL), self.reapply)
        self.rolled_back()
        self.assert_previous_release(expected)

    def test_without_an_update_record_reapply_writes_no_rollback_record(self):
        self.scenario(self.updated, self.rolled_back)
        self.assertFalse((self.state / 'last-update.json').exists())
        self.exclude(SKILL)
        plan = self.plan(self.same)
        self.assertEqual(plan['rollback'], 'none')
        human = self.beyin('--human', 'update', '--reapply', '--plan', '--package', self.same).stdout.decode('utf-8')
        self.assertIn('--include-component', human)
        result = self.reapply(self.same)
        self.assertEqual(result['rollback'], 'none')
        self.assertFalse((self.state / 'last-update.json').exists())
        with self.assertRaisesRegex(ValueError, 'no update backup available'):
            self.module.rollback(self.vault, self.state)
        # The way back is the setting and one more reapply.
        self.include(SKILL)
        self.reapply(self.same)
        self.assertTrue(all((self.vault / name).is_file() for name in SKILL_FILES))
        self.assertEqual(self.pending(), [])

    # F: an interrupted reapply ---------------------------------------------------------------
    def interrupted(self):
        def crash(phase, index=None):
            if phase == 'after_replace' and index == 0:
                raise OSError('Synthetic reapply interruption')
        with patch.object(self.module, 'transaction_hook', side_effect=crash):
            with self.assertRaises(OSError):
                self.reapply()
        journal = json.loads((self.state / 'update-journal.json').read_text(encoding='utf-8'))
        self.assertEqual(journal['direction'], 'update')
        self.assertIn('reapply', journal)

    def test_recover_finishes_an_interrupted_reapply_and_rollback_still_returns(self):
        expected = self.scenario(self.updated, lambda: self.exclude(SKILL), self.rolled_back)
        self.scenario(self.updated, lambda: self.exclude(SKILL), self.interrupted)
        self.assertEqual(self.module.recover(self.vault, self.state)['status'], 'recovered')
        self.assertFalse(any((self.vault / name).exists() for name in SKILL_FILES))
        self.assertEqual(self.pending(), [])
        record = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        self.assertEqual(record['from_version'], '3.0.0')
        self.rolled_back()
        self.assert_previous_release(expected)

    def test_rollback_over_an_interrupted_reapply_returns_the_previous_release(self):
        expected = self.scenario(self.updated, lambda: self.exclude(SKILL), self.rolled_back)
        self.scenario(self.updated, lambda: self.exclude(SKILL), self.interrupted)
        self.rolled_back()
        self.assert_previous_release(expected)

    # G: another version or a broken package is refused before any write ----------------------
    def test_version_mismatch_and_broken_package_are_refused_without_writes(self):
        self.exclude(SKILL)
        broken = rewrite_zip(self.same, self.root / 'broken.zip', lambda files: files.update(
            {'scripts/beyin_entry.py': files['scripts/beyin_entry.py'] + b'\n# tampered\n'}))
        cases = ((self.next, 'installed 3.0.0'), (broken, 'checksum mismatch'))
        for package, message in cases:
            for preview in (True, False):
                with self.subTest(package=package.name, preview=preview):
                    before = self.both()
                    with self.assertRaisesRegex(ValueError, message):
                        self.module.update(self.vault, self.state, package, preview=preview, reapply=True)
                    self.assertEqual(self.both(), before)
        done = self.beyin('--human', 'update', '--reapply', '--package', self.next, code=1)
        self.assertIn('--package', done.stderr.decode('utf-8'))
        self.updated()
        before = self.both()
        with self.assertRaisesRegex(ValueError, 'installed 3.0.1'):
            self.reapply(self.same)
        self.assertEqual(self.both(), before)

    def test_reapply_options_are_refused_where_they_do_not_belong(self):
        before = self.both()
        for args in (['update', '--reapply', '--check'], ['update', '--reapply', '--dismiss', '3.0.0'],
                     ['update', '--reapply', '--check', '--metadata-only'], ['rollback', '--reapply']):
            with self.subTest(args=args):
                done = self.beyin('--json', *args, code=2)
                self.assertEqual(json.loads(done.stderr)['error'], 'SystemExit')
        self.assertEqual(self.both(), before)

    # H: one writer at a time ------------------------------------------------------------------
    def test_a_held_runtime_lock_makes_reapply_busy(self):
        self.updated()
        self.beyin_json('sync')
        self.exclude(SKILL)
        before = tree(self.vault)
        connection = sqlite3.connect(self.state / 'memory.sqlite3', timeout=0)
        try:
            connection.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(ValueError, 'busy'):
                self.reapply()
        finally:
            connection.close()
        self.assertEqual(tree(self.vault), before)
        self.assertFalse((self.state / 'update-journal.json').exists())

    def test_parallel_reapplies_are_serialized(self):
        self.updated()
        self.exclude(SKILL)
        with ThreadPoolExecutor(max_workers=2) as pool:
            reports = list(pool.map(lambda _: self.reapply(), range(2)))
        self.assertEqual(sorted(report['status'] for report in reports), ['noop', 'reapplied'])
        self.assertEqual(self.pending(), [])


if __name__ == '__main__':
    unittest.main()
