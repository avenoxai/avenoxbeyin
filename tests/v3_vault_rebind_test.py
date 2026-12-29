"""A moved vault keeps its state, a second copy cannot take it (#593)."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
import hashlib
import re
import runpy
import subprocess
import sys
import time
import unicodedata
from unittest.mock import patch
from v3_in_process import install_here
from v3_package_helpers import ScratchDirectory, build_package, install
from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ROOT, INSTALLER, inherited_env, isolated_env, run_python
from v3_update_test import PreparedFolder
CLI = ROOT / 'scripts/beyin_v3.py'
NOTE = '---\nid: rebind-note\nkind: fact\nstatus: active\n---\nŞifre politikası: Müşteri arşivi yerel kalır.\n'

def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]

def counts(database):
    with closing(sqlite3.connect(database)) as db:
        return tuple(db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0] for table in ('records', 'events'))

class VaultRebindTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix='v3-vault-rebind-')
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name).resolve()
        cls.env = inherited_env(**isolated_env(cls.base / 'home'), BEYIN_UPDATES_OFF='1')
        cls.old = cls.base / 'Örnek Beyin'
        cls.new = cls.base / 'Taşınan Beyin'
        cls.state = cls.base / 'state dışarıda'
        (cls.old / 'notes').mkdir(parents=True)
        (cls.old / 'notes/kural.md').write_text(NOTE, encoding='utf-8')
        args = ['--vault', cls.old, '--state', cls.state]
        for script, options in ((INSTALLER, args), (CLI, [*args, 'sync'])):
            result = run_python(script, options, cls.base, cls.env)
            if result.returncode: raise AssertionError(result.stderr)
        cls.before = counts(cls.state / 'memory.sqlite3')
        cls.prepared = PreparedFolder(cls.base)
    def setUp(self):
        self.prepared.restore()
        self.assertGreater(self.before[0], 0)
    def run_python(self, script, *args):
        # Windows cannot rename the working folder. Keep the power-loss simulation in its own process.
        runner = run_python if script.name == 'stop.py' else run_here
        return as_text(runner(script, args, self.base, self.env))
    def ok(self, script, *args):
        result = self.run_python(script, *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)
    def refused(self, *args):
        result = self.run_python(INSTALLER, *args)
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)['message']
    def move(self): os.rename(self.old, self.new)
    def snapshot(self, vault, state):
        return {str(p): p.read_bytes() for root in (vault, state) for p in root.rglob('*') if p.is_file()}
    def test_moved_vault_without_the_flag_stops_before_any_write(self):
        self.move()
        before = self.snapshot(self.new, self.state)
        message = self.refused('--vault', self.new, '--state', self.state)
        for s in (str(self.old), str(self.new), '--rebind-state'): self.assertIn(s, message)
        self.assertEqual(self.snapshot(self.new, self.state), before)
        # The plan an installed `beyin.py update` asks for stops the same way.
        self.assertIn('--rebind-state', self.refused('--vault', self.new, '--state', self.state, '--plan'))
        self.assertEqual(binding(self.state), str(self.old))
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
        self.assertEqual((counts(backup), counts(self.state / 'memory.sqlite3')), (self.before, self.before))
        self.ok(CLI, '--vault', self.new, '--state', self.state, 'doctor')
        synced = self.ok(CLI, '--vault', self.new, '--state', self.state, 'sync')
        self.assertEqual((synced['status'], counts(self.state / 'memory.sqlite3')[0]), ('succeeded', self.before[0]))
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
                "    result = real(source, target, *args, **kwargs)\n" "    if pin: os._exit(137)\n"
                "    return result\n"
                "os.replace = replace\nsys.argv = sys.argv[1:]\nrunpy.run_path(sys.argv[0], run_name='__main__')\n")
        script = self.base / 'stop.py'
        script.write_text(stop, encoding='utf-8')
        state, beyin = self.base / 'yeni state', self.old / 'beyin.py'
        def stopped(when):
            os.rename(self.state, state)
            result = self.run_python(script, when, INSTALLER, '--vault', self.old, '--state', state)
            self.assertEqual(result.returncode, 137, result.stderr)
        def pinned(): return json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state']
        # Cancelled: the folder goes back first.
        stopped('after')
        before = self.snapshot(self.old, state)
        refused = self.run_python(beyin, '--json', 'rollback')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        message = json.loads(refused.stderr)['message']
        for s in (str(self.state), '--state "' + str(state) + '" recover'): self.assertIn(s, message)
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
        self.assertEqual((pinned(), self.ok(beyin, '--json', 'sync')['status']), (str(self.state), 'succeeded'))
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
        # What a release without the goals move left: index and backup moved, goals still on the old path.
        goals, _ = self.goals_database()
        with closing(sqlite3.connect(goals)) as db, db:
            db.execute("UPDATE log_binding SET value=? WHERE key='vault_root'", (str(self.old),))
        stuck = self.run_python(CLI, '--vault', self.new, '--state', self.state, *goal)
        self.assertEqual(stuck.returncode, 1, stuck.stdout)
        self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(self.ok(CLI, '--vault', self.new, '--state', self.state, *goal)['goals'], ['ilk hedef'])
    def goals_database(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            index_id = db.execute("SELECT value FROM metadata WHERE key='index_id'").fetchone()[0]
        return self.state / ('session-goals-' + index_id + '.sqlite3'), index_id
    def test_a_goals_file_without_the_binding_columns_does_not_block_the_move(self):
        goals, _ = self.goals_database()
        with closing(sqlite3.connect(goals)) as db, db: db.execute('CREATE TABLE log_binding(key TEXT PRIMARY KEY)')
        self.move()
        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual((result['rebound']['unusable'], binding(self.state)), ([goals.name], str(self.new)))
    def test_a_copy_never_takes_the_state_its_original_still_uses(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = self.snapshot(self.new, self.state)
        message = self.refused('--vault', self.new, '--state', self.state, '--rebind-state')
        for s in (str(self.old), 'still exists'): self.assertIn(s, message)
        self.assertEqual((self.snapshot(self.new, self.state), binding(self.state)), (before, str(self.old)))
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'doctor')
        copy = self.base / 'state kopyası'
        shutil.copytree(self.state, copy)
        result = self.ok(INSTALLER, '--vault', self.new, '--state', copy, '--rebind-state')
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual((binding(copy), binding(self.state)), (str(self.new), str(self.old)))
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
        try: os.symlink(self.new, self.old, target_is_directory=True)
        except (OSError, NotImplementedError) as exc: self.skipTest('directory links unavailable: ' + str(exc))
        result = self.ok(INSTALLER, '--vault', self.new, '--state', self.state, '--rebind-state')
        self.assertEqual((result['rebound']['from'], binding(self.state)), (str(self.old), str(self.new)))
    def test_the_flag_needs_an_explicit_state_and_an_install(self):
        self.move()
        for extra in ([], ['--state', self.state, '--uninstall'], ['--state', self.state, '--reconcile-hooks']):
            result = self.run_python(INSTALLER, '--vault', self.new, '--rebind-state', *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('--rebind-state', result.stderr)
        self.assertEqual(binding(self.state), str(self.old))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hermes as hermes
SPELLING_NOTE = '---\nid: zebra-note\nkind: fact\nstatus: active\n---\nZebra protokolu toplantisi persembe.\n'

def aliases(path, other):
    try:
        return other != path and os.path.samefile(path, other)
    except OSError: return False

class VaultSpellingTest(unittest.TestCase):
    real_name = 'Kasa'
    typed_name = 'kasa'
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.real = self.base / self.real_name
        self.typed = self.base / self.typed_name
        (self.real / 'notes').mkdir(parents=True, exist_ok=True)
        (self.real / 'notes/zebra.md').write_text(SPELLING_NOTE, encoding='utf-8')
        if not aliases(self.real, self.typed): self.skipTest('this file system keeps the two spellings apart')
        self.state = self.base / 'state'
        env = inherited_env(**isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')
        for name in ('BEYIN_V3_SKIP', 'BEYIN_V3_INTERNAL'): env.pop(name, None)
        self.env = env
        done = install_here(self.typed, self.state, self.env, cwd=self.base, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
    def run_python(self, script, *args, stdin=''):
        return as_text(run_here(script, args, self.base, self.env, payload=json.loads(stdin) if stdin else None))
    def ok(self, script, *args, stdin=''):
        result = self.run_python(script, *args, stdin=stdin)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout.strip() else {}
    def hook(self, event, *extra):
        # The installed hook command, as the harness runs it: pinned to the typed spelling.
        payload = json.dumps({'hook_event_name': event, 'session_id': 's1', 'cwd': str(self.typed),
                              'prompt': 'Zebra protokolu ne durumda?'}) if event else ''
        return self.run_python(self.real / '.claude/scripts/beyin_v3_hook.py', '--vault', self.typed,
                               '--state', self.state, '--harness', 'claude', *extra, stdin=payload)
    def drain(self):
        result = self.hook(None, '--drain-queue')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual((report['failed'], report['pending']), (0, 0), report)
        return report
    def cli(self, vault, *args): return self.ok(CLI, '--vault', vault, '--state', self.state, *args)
    def test_hook_first_then_cli_and_update(self):
        self.assertIn(str(self.typed), (self.real / '.claude/settings.local.json').read_text(encoding='utf-8'))
        started = self.hook('SessionStart')
        self.assertEqual(started.returncode, 0, started.stderr)
        self.drain()
        bound = binding(self.state)
        self.assertEqual((bound, self.cli(self.real, 'sync')['status']), (str(self.typed), 'succeeded'))
        self.assertIn('zebra', json.dumps(self.cli(self.real, 'context', 'Zebra protokolu'), ensure_ascii=False))
        self.cli(self.real, 'doctor')
        # The bound session goals log opens under either spelling (write log binding).
        self.cli(self.typed, 'preferences', '--session-goal', 'on')
        goal = ('goal', '--session', 's1', '--harness', 'claude')
        self.assertEqual(self.cli(self.typed, *goal, '--set', 'ilk hedef')['goals'], ['ilk hedef'])
        self.assertEqual(self.cli(self.real, *goal)['goals'], ['ilk hedef'])
        # The plan `beyin.py update` asks for, and the install itself, need no --rebind-state.
        plan = self.ok(INSTALLER, '--vault', self.real, '--state', self.state, '--plan')
        self.assertNotIn('rebind', plan)
        installed = self.ok(INSTALLER, '--vault', self.real, '--state', self.state)
        self.assertNotIn('rebound', installed)
        self.assertEqual((binding(self.state), self.cli(self.real, *goal)['goals']), (bound, ['ilk hedef']))
        preview = self.cli(self.real, 'receipt-forget-preview', '--hash', '0' * 64)
        self.assertEqual(preview['indexed_rows'], 0)
    def test_cli_first_then_hooks_keep_syncing(self):
        self.assertEqual((self.cli(self.real, 'sync')['status'], binding(self.state)), ('succeeded', str(self.real)))
        prompt = self.hook('UserPromptSubmit')
        self.assertEqual(prompt.returncode, 0, prompt.stderr)
        self.assertNotIn('sync failed', prompt.stdout)
        self.assertGreaterEqual(self.drain()['processed'], 1)
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])
        self.assertEqual((binding(self.state), self.cli(self.typed, 'sync')['status']), (str(self.real), 'succeeded'))
    def edit(self, session, harness, cwd, tool_input):
        """One editor turn: the queued write facts, the edit window and the Stop answer."""
        def run(event, **extra):
            payload = dict({'hook_event_name': event, 'session_id': session, 'cwd': str(cwd)}, **extra)
            done = self.run_python(self.real / '.claude/scripts/beyin_v3_hook.py', '--vault', self.typed,
                                   '--state', self.state, '--harness', harness, stdin=json.dumps(payload))
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)
        queue = self.state / 'hook-queue'
        before = set(queue.glob('*.json'))
        run('PostToolUse', tool_name='apply_patch' if 'command' in tool_input else 'Edit', tool_input=tool_input)
        event, = set(queue.glob('*.json')) - before
        writes = [write['source'] for write in json.loads(event.read_text(encoding='utf-8')).get('writes', [])]
        window = self.state / 'receipt-reminders' / (hashlib.sha256(session.encode()).hexdigest() + '.edited')
        window = json.loads(window.read_text(encoding='utf-8')) if window.exists() else None
        return writes, window, run('Stop').get('decision')
    def test_a_clean_install_is_not_another_vault_to_doctor(self):
        for vault in (self.typed, self.real):
            report = self.ok(vault / 'beyin.py', 'doctor')['hook_paths']
            self.assertEqual((report['status'], report.get('stale')), ('ok', None))
        copy = self.base / 'Kopya'
        shutil.copytree(self.real, copy)
        report = self.ok(copy / 'beyin.py', 'doctor')['hook_paths']  # a copy still names the original
        self.assertEqual({row['reason'] for row in report['stale']}, {'other_vault'})
    def test_the_beyin_command_still_opens_after_a_change_under_the_other_spelling(self):
        def launcher(vault, *args):
            result = self.run_python(vault / 'beyin.py', *args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        launcher(self.typed, 'launcher', 'install', '--default', 'claude')
        launcher(self.real, 'launcher', 'configure', '--default', 'codex')
        launcher(self.typed, 'user-launch', '--version')  # as the command calls it
    def test_the_beyin_command_opens_a_vault_that_left_a_link_at_its_old_path(self):
        self.assertEqual(self.run_python(self.real / 'beyin.py', 'launcher', 'install', '--default', 'claude').returncode, 0)
        moved = self.base / 'Yeni yer'
        self.real.rename(moved)
        os.symlink(moved, self.real, target_is_directory=True)
        for folder, action in ((self.real, 'user-launch'), (moved, 'launcher'), (self.real, 'user-launch')):
            args = [action, '--version'] if action == 'user-launch' else [action, 'repair']
            done = self.run_python(folder / 'beyin.py', *args)
            self.assertNotIn('başka kasaya', done.stdout + done.stderr)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
    def test_a_local_hermes_turn_in_the_vault_gets_context(self):
        folders = [self.real / 'notes', self.real, self.base]
        hooks = hermes.make_hooks(self.typed, self.state, is_viewer_submission=lambda: True,
                                  submission_cwd=lambda: str(folders.pop()))
        with patch.object(hermes, 'run_hook', return_value='ctx'):
            answers = [hooks['pre_llm_call'](session_id='s', platform='cli', user_message='m') for _ in range(3)]
        self.assertEqual(answers, [None, {'context': 'ctx'}, {'context': 'ctx'}])
    def test_kapi_set_up_under_the_other_spelling_is_this_vaults(self):
        (self.base / 'home/.claude').mkdir(parents=True, exist_ok=True)
        done = self.run_python(self.typed / 'beyin.py', 'kapi', 'kur')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.ok(self.real / 'beyin.py', 'doctor')['global_bridge_paths']['status'], 'ok')
    def test_an_editor_edit_counts_under_either_spelling(self):
        # The hook is pinned to the typed spelling; a client reports the stored one as its cwd.
        (self.real / 'knowledge/concepts').mkdir(parents=True, exist_ok=True)
        (self.real / 'knowledge/concepts/zebra.md').write_text('# Zebra\nDamitilmis not.\n', encoding='utf-8')
        outside = self.base / 'proje'
        outside.mkdir()
        (outside / 'zebra.md').write_text('x\n', encoding='utf-8')
        for name, cwd in (('typed', self.typed), ('stored', self.real)):
            for source in ('notes/zebra.md', 'knowledge/concepts/zebra.md'):
                key = hashlib.sha256(source.encode()).hexdigest()[:24]
                patch = f'*** Begin Patch\n*** Update File: {source}\n@@\n-x\n+y\n*** End Patch'
                for harness, tool_input in (('codex', {'command': patch}), ('claude', {'file_path': str(cwd / source)})):
                    with self.subTest(cwd=name, harness=harness, source=source):
                        writes, window, decision = self.edit(f'{name}-{source}-{harness}', harness, cwd, tool_input)
                        self.assertEqual((writes, decision), ([key], 'block'))
                        self.assertEqual(window.get('knowledge') is True, source.startswith('knowledge/'))
            with self.subTest(cwd=name, source='outside the vault'):
                self.assertEqual(self.edit(name + '-outside', 'claude', cwd, {'file_path': str(outside / 'zebra.md')}),
                                 ([], None, None))
    def test_an_interrupted_restore_saved_under_the_other_spelling_still_blocks_here(self):
        # A different alias to this same index is foreign, a change of spelling still blocks.
        sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'template/.claude/scripts'))
        import beyin_v3
        import beyin_v3_writelog as writelog
        self.cli(self.real, 'sync')
        store = beyin_v3.MemoryStore(self.state, self.typed)
        link = self.base / 'Baglanti'
        try:
            os.symlink(self.real, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            link = None
        undo = self.real / '.beyin-note-write/session-undo'
        for name, vault in (('a' * 24, self.real), ('b' * 24, link)):
            if vault is None: continue
            (undo / name).mkdir(parents=True)
            selection = {'entries': [{'source': 'notes/zebra.md'}], 'vault': str(vault), 'index': store.index_id}
            (undo / name / 'transaction.json').write_text(json.dumps({'status': 'pending', 'selection': selection}),
                                                          encoding='utf-8')
        blocking, foreign = writelog.restore_journals(self.typed, {'notes/zebra.md'}, store=store)
        self.assertEqual([name for name, _ in blocking], ['a' * 24])
        self.assertEqual([name for name, _ in foreign], [] if link is None else ['b' * 24])
    def test_an_update_made_under_one_spelling_is_undone_and_recovered_under_the_other(self):
        def run(vault, *args): return self.run_python(vault / 'beyin.py', '--json', *args)
        package = build_package(self.base / 'next.zip', '99.0.0', self.env)
        before = (self.real / '.beyin-version').read_text(encoding='utf-8')
        self.assertEqual(self.ok(self.real / 'beyin.py', '--json', 'update', '--package', package)['status'], 'updated')
        # Stopped at its last step: the journal is still there beside the finished backup.
        journal = self.state / 'update-journal.json'
        journal.write_bytes((self.state / 'last-update.json').read_bytes())
        self.assertEqual(self.ok(self.typed / 'beyin.py', '--json', 'recover')['status'], 'recovered')
        self.assertFalse(journal.exists())
        # Moved, with a link left under the old name: that is a move, not a spelling.
        moved, link = self.base / 'Tasinan', self.real
        os.rename(self.real, moved)
        try:
            os.symlink(moved, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            link = None
        refused = run(moved, 'rollback')
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('belongs to another vault: ' + str(self.real), json.loads(refused.stderr)['message'])
        # The same move with an update still unfinished: the refusal says how to finish it.
        journal.write_bytes((self.state / 'last-update.json').read_bytes())
        for command in (['recover'], ['update', '--package', package]):
            refused = run(moved, *command)
            self.assertEqual(refused.returncode, 1, refused.stdout)
            hint = json.loads(refused.stderr)['hint']
            for s in (str(self.real), 'beyin.py recover'): self.assertIn(s, hint)
        if link is not None: link.unlink()
        os.rename(moved, self.real)
        self.assertEqual(self.ok(self.typed / 'beyin.py', '--json', 'recover')['status'], 'recovered')
        self.assertEqual(self.ok(self.typed / 'beyin.py', '--json', 'rollback')['status'], 'rolled_back')
        self.assertEqual((self.real / '.beyin-version').read_text(encoding='utf-8'), before)
    def test_a_link_under_another_name_is_still_another_vault(self):
        self.cli(self.real, 'sync')
        moved = self.base / 'Tasinan'
        os.rename(self.real, moved)
        try: os.symlink(moved, self.real, target_is_directory=True)
        except (OSError, NotImplementedError): self.skipTest('symlinks are not available here')
        result = self.run_python(CLI, '--vault', moved, '--state', self.state, 'doctor')
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(json.loads(result.stderr)['message'], 'runtime belongs to another vault')
        refused = self.run_python(INSTALLER, '--vault', moved, '--state', self.state)
        self.assertEqual(refused.returncode, 1, refused.stdout)
        self.assertIn('--rebind-state', json.loads(refused.stderr)['message'])

class VaultUnicodeFormTest(VaultSpellingTest):
    # Stored decomposed (as some apps create it), typed composed.
    real_name = unicodedata.normalize('NFD', 'Kişisel Kasa')
    typed_name = unicodedata.normalize('NFC', 'Kişisel Kasa')
KILL_BEFORE_RENAME = r'''
import os, re
_pattern = os.environ.get('KILL_ON_REPLACE')
if _pattern:
    _replace = os.replace
    def replace(source, destination, *args, **kwargs):
        if re.search(_pattern, os.fspath(source).replace(os.sep, '/')): os._exit(9)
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
    if handle is None or handle == wintypes.HANDLE(-1).value: raise ctypes.WinError(ctypes.get_last_error())
    try:
        ticks = int(when * 10_000_000) + 116444736000000000  # 100 ns steps since 1601-01-01
        stamp = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        if not kernel32.SetFileTime(handle, None, ctypes.byref(stamp), ctypes.byref(stamp)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally: kernel32.CloseHandle(handle)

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
        if kill: env.update(PYTHONPATH=str(self.inject), KILL_ON_REPLACE=kill)
        runner = run_python if kill else run_here
        done = as_text(runner(self.vault / 'beyin.py', args, self.vault, env, request))
        self.assertEqual(done.returncode, 9 if kill else 0, done.stdout + done.stderr)
        return done
    def json(self, *args, **kwargs): return json.loads(self.cli(*args, **kwargs).stdout)
    def edit(self, old, new, kill=None):
        sha = self.json('note-read', 'notes/plan.md')['sha256']
        return self.cli('note-edit', '--file', '-', kill=kill,
                        request={'source': 'notes/plan.md', 'expected_sha256': sha, 'edits': [{'old': old, 'new': new}]})
    def leftovers(self): return {p for p in self.vault.rglob('*') if TEMP_NAME.fullmatch(p.name)
                and not {'.claude', '.beyin-note-write'}.intersection(p.relative_to(self.vault).parts)}
    @staticmethod
    def age(path, seconds):
        past = time.time() - seconds
        if os.utime in os.supports_follow_symlinks: os.utime(path, (past, past), follow_symlinks=False)
        elif os.path.islink(path): _age_windows_link(path, past)  # os.utime has no follow_symlinks=False on Windows
        else: os.utime(path, (past, past))  # not a link: nothing to follow
        # The sweep reads lstat times: the entry itself, never a link's target, must now be old.
        if os.lstat(path).st_mtime > past + 60: raise AssertionError('could not age ' + str(path))
    def age_tree(self, path, seconds):
        if path.is_dir() and not path.is_symlink():
            for child in path.iterdir(): self.age(child, seconds)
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
        self.assertEqual((len(dead), self.json('state-compact', '--dry-run')['stale_vault_temp_files']), (2, 0))
        for path in dead: self.age(path, 2 * HOUR)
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
        try: link.symlink_to(outside)
        except (OSError, NotImplementedError): link = None  # Windows without the symlink privilege
        # Pending entries point outside the vault directly and through a link.
        journal = self.state / 'markdown-journal'
        (journal / ('a' * 64 + '.json')).write_text(json.dumps({'source': '../disari/x.md'}), encoding='utf-8')
        try:
            (self.vault / 'bagli').symlink_to(away, target_is_directory=True)
            (journal / ('b' * 64 + '.json')).write_text(json.dumps({'source': 'bagli/x.md'}), encoding='utf-8')
        except (OSError, NotImplementedError): pass
        # A fresh copy may still belong to a live writer: never touched.
        fresh = self.vault / 'knowledge/v3/.beyin-c4nl1ve_'
        fresh.write_bytes(b'yazilmakta\n')
        for path in dead | foreign | {folder}: self.age_tree(path, 2 * HOUR)
        if link is not None: self.age(link, 2 * HOUR)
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
        for path in foreign: self.assertEqual(path.read_bytes(), b'user text\n', path)
        self.assertEqual(fresh.read_bytes(), b'yazilmakta\n')
        if link is not None: self.assertTrue(link.is_symlink())
        note = (self.vault / 'notes/plan.md').read_text(encoding='utf-8')
        self.assertEqual(note.count('ikinci satir'), 1)
if __name__ == '__main__': unittest.main()
