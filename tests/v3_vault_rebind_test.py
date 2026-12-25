"""A moved vault and its state index (#593).

memory.sqlite3 records the vault root it was built for and refuses any other one. Rerunning
the installer for a moved vault used to report "installed" and leave that binding behind, so
doctor, sync and every lifecycle hook stopped with "runtime belongs to another vault". The
installer now stops before writing anything, and --rebind-state moves the binding only when
the recorded folder is gone (or is this folder under another name), never onto a second copy
that still uses the same state.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env, isolated_env

INSTALLER = ROOT / 'scripts/install_v3.py'
CLI = ROOT / 'scripts/beyin_v3.py'
NOTE = '---\nid: rebind-note\nkind: fact\nstatus: active\n---\nŞifre politikası: Müşteri arşivi yerel kalır.\n'


def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]


def counts(database):
    with closing(sqlite3.connect(database)) as db:
        return tuple(db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for table in ('records', 'events'))


class VaultRebindTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-vault-rebind-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = inherited_env(**isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')
        self.old = self.base / 'Örnek Beyin'
        self.new = self.base / 'Taşınan Beyin'
        self.state = self.base / 'state dışarıda'
        (self.old / 'notes').mkdir(parents=True)
        (self.old / 'notes/kural.md').write_text(NOTE, encoding='utf-8')
        self.ok(INSTALLER, '--vault', self.old, '--state', self.state)
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        self.before = counts(self.state / 'memory.sqlite3')
        self.assertGreater(self.before[0], 0)

    def run_python(self, script, *args):
        # cwd outside every vault: Windows cannot rename a folder a process stands in.
        return subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True,
                              encoding='utf-8', env=self.env, cwd=self.base, timeout=120)

    def ok(self, script, *args):
        result = self.run_python(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def refused(self, *args):
        result = self.run_python(INSTALLER, *args)
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)['message']

    def move(self):
        os.rename(self.old, self.new)

    def snapshot(self, vault, state):
        files = {}
        for root in (vault, state):
            for path in sorted(Path(root).rglob('*')):
                if path.is_file():
                    files[str(path)] = path.read_bytes()
        return files

    def test_moved_vault_without_the_flag_stops_before_any_write(self):
        self.move()
        before = self.snapshot(self.new, self.state)
        message = self.refused('--vault', self.new, '--state', self.state)
        self.assertIn(str(self.old), message)
        self.assertIn(str(self.new), message)
        self.assertIn('--rebind-state', message)
        self.assertEqual(self.snapshot(self.new, self.state), before)
        # The plan an installed `beyin.py update` asks for stops the same way.
        self.assertIn('--rebind-state', self.refused('--vault', self.new, '--state', self.state, '--plan'))
        self.assertEqual(binding(self.state), str(self.old))

    def test_runtime_error_names_the_rebind_step(self):
        self.move()
        result = self.run_python(CLI, '--vault', self.new, '--state', self.state, 'doctor')
        self.assertEqual(result.returncode, 1)
        error = json.loads(result.stderr)
        self.assertEqual(error['message'], 'runtime belongs to another vault')
        self.assertIn('--rebind-state', error['hint'])

    def test_rebind_keeps_the_index_and_backs_it_up(self):
        self.move()
        plan = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state', '--plan')
        self.assertEqual(plan['rebind'], {'from': str(self.old), 'to': str(self.new)})
        self.assertEqual(binding(self.state), str(self.old))
        self.assertFalse((self.state / 'memory-before-rebind.sqlite3').exists())

        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        backup = self.state / 'memory-before-rebind.sqlite3'
        self.assertEqual(result['status'], 'installed')
        self.assertEqual(result['rebound'], {'from': str(self.old), 'to': str(self.new), 'backup': str(backup)})
        self.assertEqual(binding(self.state), str(self.new))
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0], str(self.old))
        self.assertEqual(counts(backup), self.before)
        self.assertEqual(counts(self.state / 'memory.sqlite3'), self.before)
        self.ok(CLI, '--vault', self.new, '--state', self.state, 'doctor')
        synced = self.ok(CLI, '--vault', self.new, '--state', self.state, 'sync')
        self.assertEqual(synced['status'], 'succeeded')
        self.assertEqual(counts(self.state / 'memory.sqlite3')[0], self.before[0])
        pin = json.loads((self.new / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(pin['state']).resolve(), self.state.resolve())
        hooks = (self.new / '.claude/settings.local.json').read_text(encoding='utf-8')
        self.assertNotIn(self.old.name, hooks)
        # Done once: a rerun has nothing to rebind and needs no flag.
        again = self.ok(INSTALLER, '--vault', self.new, '--state', self.state)
        self.assertNotIn('rebound', again)
        second = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertNotIn('rebound', second)
        self.assertFalse((self.state / 'memory-before-rebind.1.sqlite3').exists())

    def test_a_rollback_never_leads_back_to_the_folder_a_move_left(self):
        def refused(vault, state, left):
            before = self.snapshot(vault, state)
            result = self.run_python(vault / 'beyin.py', 'rollback', '--json')
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn(str(left), json.loads(result.stderr)['message'].replace('/', os.sep))
            self.assertEqual({name: data for name, data in self.snapshot(vault, state).items()
                              if data != before.get(name)}, {})
            self.assertFalse(left.exists())
            self.ok(vault / 'beyin.py', 'sync', '--json')
            self.assertFalse(left.exists())

        state = self.base / 'yeni state'
        os.rename(self.state, state)
        self.ok(INSTALLER, '--vault', self.old, '--state', state)
        refused(self.old, state, self.state)
        self.move()
        self.ok(INSTALLER, '--vault', self.new, '--state', state, '--rebind-state')
        refused(self.new, state, self.old)
        # A run after the move is backed up for the folders in use now.
        self.ok(INSTALLER, '--vault', self.new, '--state', state)
        self.assertEqual(self.ok(self.new / 'beyin.py', 'rollback', '--json')['status'], 'rolled_back')
        self.assertEqual(json.loads((self.new / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'], str(state))

    def test_a_stopped_state_move_is_finished_or_cancelled_without_an_empty_memory(self):
        stop = ("import os, runpy, sys\nreal, when = os.replace, sys.argv.pop(1)\n"
                "def replace(source, target, *args, **kwargs):\n"
                "    pin = os.path.basename(target) == '.beyin-runtime.json'\n"
                "    if pin and when == 'before': os._exit(137)\n"
                "    result = real(source, target, *args, **kwargs)\n"
                "    if pin: os._exit(137)\n"
                "    return result\n"
                "os.replace = replace\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
        script = self.base / 'stop.py'
        script.write_text(stop, encoding='utf-8')
        state, beyin = self.base / 'yeni state', self.old / 'beyin.py'
        def stopped(when):
            os.rename(self.state, state)
            result = self.run_python(script, when, INSTALLER, '--vault', self.old, '--state', state)
            self.assertEqual(result.returncode, 137, result.stderr)
        def pinned():
            return json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state']

        # Cancelled: the folder goes back first.
        stopped('after')
        before = self.snapshot(self.old, state)
        refused = self.run_python(beyin, '--json', 'rollback')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        message = json.loads(refused.stderr)['message']
        self.assertIn(str(self.state), message)
        self.assertIn('--state "' + str(state) + '" recover', message)
        after = self.snapshot(self.old, state)
        self.assertEqual([name for name in before.keys() | after.keys()
                          if 'update-lock' not in name and before.get(name) != after.get(name)], [])
        self.assertFalse(self.state.exists())
        # A command or a hook that ran meanwhile made the old folder again: it is still not the memory.
        self.state.mkdir()
        refused = self.run_python(beyin, '--state', state, '--json', 'rollback')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('recover', json.loads(refused.stderr)['message'])
        self.state.rmdir()
        os.rename(state, self.state)
        cancelled = self.ok(beyin, '--state', self.state, '--json', 'rollback')
        self.assertEqual(cancelled['status'], 'rolled_back')
        self.assertNotIn('memory_left_in', cancelled)
        self.assertEqual(pinned(), str(self.state))
        self.assertEqual(self.ok(beyin, '--json', 'sync')['status'], 'succeeded')
        # Finished: with the command the refusal names, whichever folder the vault names at that moment.
        for when in ('before', 'after'):
            with self.subTest(when=when):
                stopped(when)
                refused = self.run_python(beyin, '--state', state, '--json', 'rollback')
                self.assertIn('recover', json.loads(refused.stderr)['message'])
                self.assertEqual(self.ok(beyin, '--state', state, '--json', 'recover')['status'], 'recovered')
                self.assertEqual(pinned(), str(state))
                self.assertEqual(self.ok(beyin, '--json', 'sync')['status'], 'succeeded')
                self.assertEqual(counts(state / 'memory.sqlite3')[0], self.before[0])
                self.assertFalse(self.state.exists())
                os.rename(state, self.state)
                self.ok(INSTALLER, '--vault', self.old, '--state', self.state)
        # A target changed since stops recover, so rollback stays open as the way out.
        stopped('after')
        beyin.write_bytes(beyin.read_bytes() + b'# user edit\n')
        self.assertEqual(self.run_python(beyin, '--json', 'recover').returncode, 1)
        result = self.ok(beyin, '--json', 'rollback')
        self.assertEqual((result['status'], result['memory_left_in']), ('rolled_back', str(state)))
        # The folder it names is the way back to the memory.
        beyin.write_bytes((ROOT / 'scripts/beyin_entry.py').read_bytes())
        self.ok(INSTALLER, '--vault', self.old, '--state', result['memory_left_in'])
        self.assertEqual(self.ok(beyin, '--json', 'sync')['status'], 'succeeded')
        self.assertEqual(counts(state / 'memory.sqlite3')[0], self.before[0])

    def test_rebind_keeps_the_session_goals(self):
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'preferences', '--session-goal', 'on')
        goal = ('goal', '--session', 's1', '--harness', 'claude')
        self.assertEqual(self.ok(CLI, '--vault', self.old, '--state', self.state, *goal, '--set', 'ilk hedef')['goals'],
                         ['ilk hedef'])
        self.move()
        self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(self.ok(CLI, '--vault', self.new, '--state', self.state, *goal)['goals'], ['ilk hedef'])
        second = self.ok(CLI, '--vault', self.new, '--state', self.state,
                         'goal', '--session', 's2', '--harness', 'claude', '--set', 'ikinci hedef')
        self.assertEqual(second['goals'], ['ikinci hedef'])

    def goals_database(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            index_id = db.execute("SELECT value FROM metadata WHERE key='index_id'").fetchone()[0]
        return self.state / ('session-goals-' + index_id + '.sqlite3'), index_id

    def test_rebind_again_repairs_goals_an_earlier_rebind_left_behind(self):
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'preferences', '--session-goal', 'on')
        goal = ('goal', '--session', 's1', '--harness', 'claude')
        self.ok(CLI, '--vault', self.old, '--state', self.state, *goal, '--set', 'ilk hedef')
        self.move()
        self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        # What a release without the goals move left: index and backup moved, goals still on the old path.
        goals, _ = self.goals_database()
        with closing(sqlite3.connect(goals)) as db, db:
            db.execute("UPDATE log_binding SET value=? WHERE key='vault_root'", (str(self.old),))
        stuck = self.run_python(CLI, '--vault', self.new, '--state', self.state, *goal)
        self.assertEqual(stuck.returncode, 1, stuck.stdout)
        self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(self.ok(CLI, '--vault', self.new, '--state', self.state, *goal)['goals'], ['ilk hedef'])

    def test_a_goals_file_without_the_binding_columns_does_not_block_the_move(self):
        goals, _ = self.goals_database()
        with closing(sqlite3.connect(goals)) as db, db:
            db.execute('CREATE TABLE log_binding(key TEXT PRIMARY KEY)')
        self.move()
        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual(result['rebound']['unusable'], [goals.name])
        self.assertEqual(binding(self.state), str(self.new))

    def test_a_copy_never_takes_the_state_its_original_still_uses(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = self.snapshot(self.new, self.state)
        message = self.refused('--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertIn(str(self.old), message)
        self.assertIn('still exists', message)
        self.assertEqual(self.snapshot(self.new, self.state), before)
        self.assertEqual(binding(self.state), str(self.old))
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'doctor')

    def test_a_copy_installed_with_a_copy_of_the_state_gets_its_own_index(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        copy = self.base / 'state kopyası'
        shutil.copytree(self.state, copy)
        result = self.ok(INSTALLER, '--vault', self.new, '--state', copy, '--rebind-state')
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual(binding(copy), str(self.new))
        self.assertEqual(binding(self.state), str(self.old))
        self.ok(CLI, '--vault', self.new, '--state', copy, 'doctor')
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'doctor')

    def test_another_vault_cannot_take_a_gone_vaults_state(self):
        self.move()
        other = self.base / 'Başka Vault'
        other.mkdir()
        message = self.refused('--vault', other, '--state', self.state, '--rebind-state')
        self.assertIn('.beyin-runtime.json', message)
        self.assertEqual(binding(self.state), str(self.old))
        self.assertFalse((other / '.beyin-runtime.json').exists())

    def test_a_recorded_path_from_another_os_is_refused(self):
        self.move()
        foreign = '/home/eski/Beynim' if os.name == 'nt' else 'C:\\Users\\eski\\Beynim'
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute("UPDATE metadata SET value=? WHERE key='vault_root'", (foreign,))
        message = self.refused('--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertIn('not an absolute path', message)
        self.assertEqual(binding(self.state), foreign)

    def test_the_same_folder_under_another_name_is_rebound(self):
        self.move()
        try:
            os.symlink(self.new, self.old, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('directory links unavailable: ' + str(exc))
        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(result['rebound']['from'], str(self.old))
        self.assertEqual(binding(self.state), str(self.new))

    def test_the_flag_needs_an_explicit_state_and_an_install(self):
        self.move()
        for extra in ([], ['--state', self.state, '--uninstall'], ['--state', self.state, '--reconcile-hooks']):
            result = self.run_python(INSTALLER, '--vault', self.new, '--rebind-state', *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('--rebind-state', result.stderr)
        self.assertEqual(binding(self.state), str(self.old))


if __name__ == '__main__':
    unittest.main()
