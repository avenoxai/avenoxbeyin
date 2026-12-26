"""A vault that was moved, copied or is reached under another spelling, and the state index bound to it.

memory.sqlite3 records the vault root it was built for and refuses any other one (#593). The
installer stops before writing anything, and --rebind-state moves the binding only when
the recorded folder is gone (or is this folder under another name), never onto a second copy
that still uses the same state.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unicodedata
import unittest

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import INSTALLER, ROOT, build_package, inherited_env, isolated_env, run_python, snapshot
from v3_update_test import PreparedFolder

CLI = ROOT / 'scripts/beyin_v3.py'
NOTE = '---\nid: zebra-note\nkind: fact\nstatus: active\n---\nZebra protokolu toplantisi persembe. Müşteri arşivi.\n'

# Runs a script and ends the process for good at the write of the pin.
STOP_AT_THE_PIN = '''import os, runpy, sys
real, when = os.replace, sys.argv.pop(1)
def replace(source, target, *args, **kwargs):
    pin = os.path.basename(target) == '.beyin-runtime.json'
    if pin and when == 'before': os._exit(137)
    result = real(source, target, *args, **kwargs)
    if pin: os._exit(137)
    return result
os.replace = replace
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
'''


def binding(state, name='memory.sqlite3'):
    with closing(sqlite3.connect(Path(state) / name)) as db:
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
        cls.old, cls.new = cls.base / 'Örnek Beyin', cls.base / 'Taşınan Beyin'
        cls.state = cls.base / 'state dışarıda'
        (cls.old / 'notes').mkdir(parents=True)
        (cls.old / 'notes/kural.md').write_text(NOTE, encoding='utf-8')
        for script, command in ((INSTALLER, []), (CLI, ['sync'])):
            done = run_python(script, ['--vault', cls.old, '--state', cls.state, *command], cls.base, cls.env)
            if done.returncode:
                raise AssertionError(done.stderr.decode('utf-8', errors='replace'))
        cls.before = counts(cls.state / 'memory.sqlite3')
        cls.prepared = PreparedFolder(cls.base)

    def setUp(self):
        self.prepared.restore()
        self.assertGreater(self.before[0], 0)

    def run_script(self, script, *args, start=run_here):
        # cwd outside every vault: Windows cannot rename a folder a process stands in.
        return as_text(start(script, args, self.base, self.env))

    def ok(self, script, *args, start=run_here):
        result = self.run_script(script, *args, start=start)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def cli(self, vault, *args, state=None):
        return self.ok(CLI, '--vault', vault, '--state', state or self.state, *args)

    def install(self, vault, *options, state=None, start=run_here):
        return self.ok(INSTALLER, '--vault', vault, '--state', state or self.state, *options, start=start)

    def error(self, script, *args, start=run_here):
        result = self.run_script(script, *args, start=start)
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)

    def refused(self, vault, *options, start=run_here):
        """The installer's message, after a run that wrote nothing."""
        before = snapshot(vault), snapshot(self.state)
        message = self.error(INSTALLER, '--vault', vault, '--state', self.state, *options, start=start)['message']
        self.assertEqual((snapshot(vault), snapshot(self.state)), before)
        return message

    def move(self):
        os.rename(self.old, self.new)

    def test_a_moved_vault_is_refused_before_any_write(self):
        self.move()
        message = self.refused(self.new, start=run_python)
        for part in (str(self.old), str(self.new), '--rebind-state'):
            self.assertIn(part, message)
        # The plan an installed `beyin.py update` asks for stops the same way.
        self.assertIn('--rebind-state', self.refused(self.new, '--plan'))
        error = self.error(CLI, '--vault', self.new, '--state', self.state, 'doctor')
        self.assertEqual(error['message'], 'runtime belongs to another vault')
        self.assertIn('--rebind-state', error['hint'])
        # The flag needs an explicit state and an install.
        for extra in ([], ['--state', self.state, '--uninstall'], ['--state', self.state, '--reconcile-hooks']):
            result = self.run_script(INSTALLER, '--vault', self.new, '--rebind-state', *extra)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn('--rebind-state', result.stderr)
        # Another vault cannot take the state of one that is gone.
        other = self.base / 'Başka Vault'
        other.mkdir()
        self.assertIn('.beyin-runtime.json', self.refused(other, '--rebind-state'))
        self.assertEqual(binding(self.state), str(self.old))
        # A path another system recorded says nothing about whether that folder is gone.
        foreign = '/home/eski/Beynim' if os.name == 'nt' else 'C:\\Users\\eski\\Beynim'
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            db.execute("UPDATE metadata SET value=? WHERE key='vault_root'", (foreign,))
        self.assertIn('not an absolute path', self.refused(self.new, '--rebind-state'))
        self.assertEqual(binding(self.state), foreign)

    def test_rebind_keeps_the_index_and_backs_it_up(self):
        self.move()
        plan = self.install(self.new, '--rebind-state', '--plan')
        self.assertEqual(plan['rebind'], {'from': str(self.old), 'to': str(self.new)})
        self.assertEqual(binding(self.state), str(self.old))
        backup = self.state / 'memory-before-rebind.sqlite3'
        self.assertFalse(backup.exists())

        result = self.install(self.new, '--rebind-state', start=run_python)
        self.assertEqual(result['status'], 'installed')
        self.assertEqual(result['rebound'], {'from': str(self.old), 'to': str(self.new), 'backup': str(backup)})
        self.assertEqual(binding(self.state), str(self.new))
        self.assertEqual(binding(self.state, backup.name), str(self.old))
        self.assertEqual(counts(backup), self.before)
        self.assertEqual(counts(self.state / 'memory.sqlite3'), self.before)
        self.cli(self.new, 'doctor')
        self.assertEqual(self.cli(self.new, 'sync')['status'], 'succeeded')
        self.assertEqual(counts(self.state / 'memory.sqlite3')[0], self.before[0])
        pin = json.loads((self.new / '.beyin-runtime.json').read_text(encoding='utf-8'))
        self.assertEqual(Path(pin['state']).resolve(), self.state.resolve())
        self.assertNotIn(self.old.name, (self.new / '.claude/settings.local.json').read_text(encoding='utf-8'))
        # Done once: a rerun has nothing to rebind and needs no flag.
        self.assertNotIn('rebound', self.install(self.new))
        self.assertNotIn('rebound', self.install(self.new, '--rebind-state'))
        self.assertFalse((self.state / 'memory-before-rebind.1.sqlite3').exists())

    def test_a_rollback_never_leads_back_to_the_folder_a_move_left(self):
        def refused(vault, state, left):
            before = snapshot(vault), snapshot(state)
            message = self.error(vault / 'beyin.py', 'rollback', '--json')['message']
            self.assertIn(str(left), message.replace('/', os.sep))
            after = snapshot(vault), snapshot(state)
            for old, new in zip(before, after):
                self.assertEqual({name for name in new if new[name] != old.get(name)}, set())
            self.assertFalse(left.exists())
            self.ok(vault / 'beyin.py', 'sync', '--json')
            self.assertFalse(left.exists())

        state = self.base / 'yeni state'
        os.rename(self.state, state)
        self.install(self.old, state=state)
        refused(self.old, state, self.state)
        self.move()
        self.install(self.new, '--rebind-state', state=state)
        refused(self.new, state, self.old)
        # A run after the move is backed up for the folders in use now.
        self.install(self.new, state=state)
        self.assertEqual(self.ok(self.new / 'beyin.py', 'rollback', '--json')['status'], 'rolled_back')
        self.assertEqual(json.loads((self.new / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'], str(state))

    def test_a_stopped_state_move_is_finished_or_cancelled_without_an_empty_memory(self):
        script = self.base / 'stop.py'
        script.write_text(STOP_AT_THE_PIN, encoding='utf-8')
        state, beyin = self.base / 'yeni state', self.old / 'beyin.py'

        def stopped(when):
            os.rename(self.state, state)
            result = self.run_script(script, when, INSTALLER, '--vault', self.old, '--state', state, start=run_python)
            self.assertEqual(result.returncode, 137, result.stderr)

        def pinned():
            return json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state']

        def files():
            return {name: data for folder in (self.old, state) for name, data in snapshot(folder).items()
                    if 'update-lock' not in name}

        # Cancelled: the folder goes back first.
        stopped('after')
        before = files()
        message = self.error(beyin, '--json', 'rollback', start=run_python)['message']
        self.assertIn(str(self.state), message)
        self.assertIn('--state "' + str(state) + '" recover', message)
        self.assertEqual(files(), before)
        self.assertFalse(self.state.exists())
        # A command or a hook that ran meanwhile made the old folder again: it is still not the memory.
        self.state.mkdir()
        self.assertIn('recover', self.error(beyin, '--state', state, '--json', 'rollback')['message'])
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
                self.assertIn('recover', self.error(beyin, '--state', state, '--json', 'rollback')['message'])
                recovered = self.ok(beyin, '--state', state, '--json', 'recover', start=run_python)
                self.assertEqual(recovered['status'], 'recovered')
                self.assertEqual(pinned(), str(state))
                self.assertEqual(self.ok(beyin, '--json', 'sync')['status'], 'succeeded')
                self.assertEqual(counts(state / 'memory.sqlite3')[0], self.before[0])
                self.assertFalse(self.state.exists())
                os.rename(state, self.state)
                self.install(self.old)
        # A target changed since stops recover, so rollback stays open as the way out.
        stopped('after')
        beyin.write_bytes(beyin.read_bytes() + b'# user edit\n')
        self.error(beyin, '--json', 'recover')
        result = self.ok(beyin, '--json', 'rollback')
        self.assertEqual((result['status'], result['memory_left_in']), ('rolled_back', str(state)))
        # The folder it names is the way back to the memory.
        beyin.write_bytes((ROOT / 'scripts/beyin_entry.py').read_bytes())
        self.install(self.old, state=result['memory_left_in'])
        self.assertEqual(self.ok(beyin, '--json', 'sync')['status'], 'succeeded')
        self.assertEqual(counts(state / 'memory.sqlite3')[0], self.before[0])

    def test_rebind_keeps_the_session_goals_and_repairs_those_an_earlier_one_left_behind(self):
        self.cli(self.old, 'preferences', '--session-goal', 'on')
        goal = ('goal', '--session', 's1', '--harness', 'claude')
        self.assertEqual(self.cli(self.old, *goal, '--set', 'ilk hedef')['goals'], ['ilk hedef'])
        self.move()
        self.install(self.new, '--rebind-state')
        self.assertEqual(self.cli(self.new, *goal)['goals'], ['ilk hedef'])
        second = self.cli(self.new, 'goal', '--session', 's2', '--harness', 'claude', '--set', 'ikinci hedef')
        self.assertEqual(second['goals'], ['ikinci hedef'])
        # What a release without the goals move left: index and backup moved, goals still on the old path.
        with closing(sqlite3.connect(self.goals_database())) as db, db:
            db.execute("UPDATE log_binding SET value=? WHERE key='vault_root'", (str(self.old),))
        self.error(CLI, '--vault', self.new, '--state', self.state, *goal)
        self.install(self.new, '--rebind-state')
        self.assertEqual(self.cli(self.new, *goal)['goals'], ['ilk hedef'])

    def goals_database(self):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:
            index_id = db.execute("SELECT value FROM metadata WHERE key='index_id'").fetchone()[0]
        return self.state / ('session-goals-' + index_id + '.sqlite3')

    def test_a_goals_file_without_the_binding_columns_does_not_block_the_move(self):
        goals = self.goals_database()
        with closing(sqlite3.connect(goals)) as db, db:
            db.execute('CREATE TABLE log_binding(key TEXT PRIMARY KEY)')
        self.move()
        result = self.install(self.new, '--rebind-state')
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual(result['rebound']['unusable'], [goals.name])
        self.assertEqual(binding(self.state), str(self.new))

    def test_a_copy_gets_its_own_index_and_never_the_state_its_original_still_uses(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        message = self.refused(self.new, '--rebind-state')
        self.assertIn(str(self.old), message)
        self.assertIn('still exists', message)
        copy = self.base / 'state kopyası'
        shutil.copytree(self.state, copy)
        result = self.install(self.new, '--rebind-state', state=copy)
        self.assertEqual(result['rebound']['to'], str(self.new))
        self.assertEqual((binding(copy), binding(self.state)), (str(self.new), str(self.old)))
        self.cli(self.new, 'doctor', state=copy)
        self.cli(self.old, 'doctor')

    def test_the_same_folder_under_another_name_is_rebound(self):
        self.move()
        try:
            os.symlink(self.new, self.old, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('directory links unavailable: ' + str(exc))
        result = self.install(self.new, '--rebind-state')
        self.assertEqual(result['rebound']['from'], str(self.old))
        self.assertEqual(binding(self.state), str(self.new))


class UnrecordedVaultTest(unittest.TestCase):
    """A vault installed elsewhere whose state is gone (#1148): the steps in docs/v3/MULTI-MACHINE.md.

    Moving exactly the files the installer lists out of the vault and running it again must be
    enough, without touching a note or losing an edited file."""

    def test_moving_the_listed_files_out_is_enough(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-unrecorded-')
        self.addCleanup(temp.cleanup)
        # Windows TEMP may use an 8.3 alias; the installer persists resolved paths.
        root = Path(temp.name).resolve()
        env = isolated_env(root / 'home')
        other, vault = root / 'other machine/vault', root / 'here/vault'

        def install(vault, state, *options):
            return install_here(vault, root / state, env, *options, text=True, repeated=False)
        other.mkdir(parents=True)
        (other / 'Müşteri.md').write_text('Sentetik not.\n', encoding='utf-8', newline='\n')
        done = install(other, 'other state')
        self.assertEqual(done.returncode, 0, done.stderr)
        shutil.copytree(other, vault, symlinks=True)
        # One user edit and one engine file of another release, besides the files that pin paths.
        skill, old_engine = '.agents/skills/beyin/SKILL.md', '.claude/scripts/beyin_v3_hook.py'
        for name, line in ((skill, '\nKullanıcının kendi satırı\n'), (old_engine, '# another release\n')):
            path = vault / name
            path.write_bytes(path.read_bytes() + line.encode('utf-8'))
        edited, before = (vault / skill).read_bytes(), snapshot(vault)
        plan = install(vault, 'state here', '--plan')
        self.assertEqual(plan.returncode, 1, plan.stdout)
        self.assertEqual(snapshot(vault), before)
        listed = re.findall(r'Unmanaged file conflict (.+?)(?:; |$)', json.loads(plan.stderr)['message'])
        self.assertLessEqual({'.beyin-runtime.json', '.omp/hooks/pre/beyin-v3.ts', skill, old_engine}, set(listed))
        aside = root / 'aside'
        for name in listed:
            (aside / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(vault / name, aside / name)
        done = install(vault, 'state here')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['status'], 'installed')
        self.assertEqual((vault / 'Müşteri.md').read_text(encoding='utf-8'), 'Sentetik not.\n')
        self.assertEqual((aside / skill).read_bytes(), edited)
        self.assertNotIn(b'# another release', (vault / old_engine).read_bytes())
        doctor = run_here(vault / 'beyin.py', ['doctor'], vault, env)
        self.assertEqual(json.loads(doctor.stdout)['hook_paths']['status'], 'ok', doctor.stdout)
        # Nothing the installer wrote still names the other machine's vault or state.
        old = (str(other), str(root / 'other state'))
        for name in listed:
            text = (vault / name).read_text(encoding='utf-8')
            self.assertFalse(any(path in text or json.dumps(path)[1:-1] in text for path in old), name)


def aliases(path, other):
    try:
        return other != path and os.path.samefile(path, other)
    except OSError:
        return False


class VaultSpellingTest(unittest.TestCase):
    """On a case-insensitive or normalization-insensitive volume (APFS, NTFS) one folder answers to `Kasa` and
    `kasa`, or to the NFC and NFD forms of a Turkish name. A binding that differs only in letter case or
    Unicode form and names this same directory is this vault; a link under another name is not."""
    real_name = 'Kasa'
    typed_name = 'kasa'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-vault-spelling-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.real = self.base / self.real_name
        self.typed = self.base / self.typed_name
        (self.real / 'notes').mkdir(parents=True)
        (self.real / 'notes/zebra.md').write_text(NOTE, encoding='utf-8')
        if not aliases(self.real, self.typed):
            self.skipTest('this file system keeps the two spellings apart')
        self.state = self.base / 'state'
        env = inherited_env(**isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')
        for name in ('BEYIN_V3_SKIP', 'BEYIN_V3_INTERNAL'):
            env.pop(name, None)
        self.env = env
        self.ok(INSTALLER, '--vault', self.typed, '--state', self.state)

    def run_python(self, script, *args, stdin=''):
        return subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, text=True,
                              encoding='utf-8', env=self.env, cwd=self.base, input=stdin, timeout=300)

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

    def cli(self, vault, *args):
        return self.ok(CLI, '--vault', vault, '--state', self.state, *args)

    def test_hook_first_then_cli_and_update(self):
        self.assertIn(str(self.typed), (self.real / '.claude/settings.local.json').read_text(encoding='utf-8'))
        started = self.hook('SessionStart')
        self.assertEqual(started.returncode, 0, started.stderr)
        self.drain()
        bound = binding(self.state)
        self.assertEqual(bound, str(self.typed))
        self.assertEqual(self.cli(self.real, 'sync')['status'], 'succeeded')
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
        self.assertEqual(binding(self.state), bound)
        self.assertEqual(self.cli(self.real, *goal)['goals'], ['ilk hedef'])

    def test_receipt_preview_reads_an_index_bound_under_the_other_spelling(self):
        started = self.hook('SessionStart')
        self.assertEqual(started.returncode, 0, started.stderr)
        self.drain()
        self.assertEqual(binding(self.state), str(self.typed))
        preview = self.cli(self.real, 'receipt-forget-preview', '--hash', '0' * 64)
        self.assertEqual(preview['indexed_rows'], 0)

    def test_cli_first_then_hooks_keep_syncing(self):
        self.assertEqual(self.cli(self.real, 'sync')['status'], 'succeeded')
        self.assertEqual(binding(self.state), str(self.real))
        prompt = self.hook('UserPromptSubmit')
        self.assertEqual(prompt.returncode, 0, prompt.stderr)
        self.assertNotIn('sync failed', prompt.stdout)
        self.assertGreaterEqual(self.drain()['processed'], 1)
        self.assertEqual(list((self.state / 'hook-queue').glob('*.json')), [])
        self.assertEqual(binding(self.state), str(self.real))
        self.assertEqual(self.cli(self.typed, 'sync')['status'], 'succeeded')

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
        # session-undo journals record the vault as the plan saw it (str(store.vault_root)). One saved
        # under the other spelling is this index's own plan: it blocks a newer plan over the same note
        # and can be rerun here. The same index reached through a link under another name is foreign.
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
            if vault is None:
                continue
            (undo / name).mkdir(parents=True)
            selection = {'entries': [{'source': 'notes/zebra.md'}], 'vault': str(vault), 'index': store.index_id}
            (undo / name / 'transaction.json').write_text(json.dumps({'status': 'pending', 'selection': selection}),
                                                          encoding='utf-8')
        blocking, foreign = writelog.restore_journals(self.typed, {'notes/zebra.md'}, store=store)
        self.assertEqual([name for name, _ in blocking], ['a' * 24])
        self.assertEqual([name for name, _ in foreign], [] if link is None else ['b' * 24])

    def test_an_update_made_under_one_spelling_is_undone_and_recovered_under_the_other(self):
        def run(vault, *args):
            return self.run_python(vault / 'beyin.py', '--json', *args)

        def done(result, status):
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'], status)

        package = build_package(self.base / 'next.zip', '99.0.0', self.env)
        before = (self.real / '.beyin-version').read_text(encoding='utf-8')
        done(run(self.real, 'update', '--package', package), 'updated')
        # Stopped at its last step: the journal is still there beside the finished backup.
        journal = self.state / 'update-journal.json'
        journal.write_bytes((self.state / 'last-update.json').read_bytes())
        done(run(self.typed, 'recover'), 'recovered')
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
            self.assertIn(str(self.real), hint)
            self.assertIn('beyin.py recover', hint)
        if link is not None:
            link.unlink()
        os.rename(moved, self.real)
        done(run(self.typed, 'recover'), 'recovered')
        done(run(self.typed, 'rollback'), 'rolled_back')
        self.assertEqual((self.real / '.beyin-version').read_text(encoding='utf-8'), before)

    def test_a_link_under_another_name_is_still_another_vault(self):
        self.cli(self.real, 'sync')
        moved = self.base / 'Tasinan'
        os.rename(self.real, moved)
        try:
            os.symlink(moved, self.real, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks are not available here')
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


if __name__ == '__main__':
    unittest.main()
