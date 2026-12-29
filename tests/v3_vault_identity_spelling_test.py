"""A binding follows equivalent case or Unicode on a volume that aliases those spellings."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, build_package, inherited_env, isolated_env
from v3_vault_rebind_test import CLI, INSTALLER, binding

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_hermes as hermes  # noqa: E402

NOTE = '---\nid: zebra-note\nkind: fact\nstatus: active\n---\nZebra protokolu toplantisi persembe.\n'


def aliases(path, other):
    try:
        return other != path and os.path.samefile(path, other)
    except OSError:
        return False


class VaultSpellingTest(unittest.TestCase):
    real_name = 'Kasa'
    typed_name = 'kasa'

    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.real = self.base / self.real_name
        self.typed = self.base / self.typed_name
        (self.real / 'notes').mkdir(parents=True, exist_ok=True)
        (self.real / 'notes/zebra.md').write_text(NOTE, encoding='utf-8')
        if not aliases(self.real, self.typed):
            self.skipTest('this file system keeps the two spellings apart')
        self.state = self.base / 'state'
        env = inherited_env(**isolated_env(self.base / 'home'), BEYIN_UPDATES_OFF='1')
        for name in ('BEYIN_V3_SKIP', 'BEYIN_V3_INTERNAL'):
            env.pop(name, None)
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
            self.assertIn(str(self.real), hint)
            self.assertIn('beyin.py recover', hint)
        if link is not None:
            link.unlink()
        os.rename(moved, self.real)
        self.assertEqual(self.ok(self.typed / 'beyin.py', '--json', 'recover')['status'], 'recovered')
        self.assertEqual(self.ok(self.typed / 'beyin.py', '--json', 'rollback')['status'], 'rolled_back')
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
