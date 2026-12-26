"""First-time users and the installer: a renamed vault, an old Python, an edited AGENTS.md, a removal.

Everything runs against synthetic vaults in a temporary HOME; nothing opens a client.
"""
from contextlib import closing
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import unittest
from unittest import mock

from v3_in_process import as_text, beyin_here, install_here, run_here
from v3_package_helpers import (INSTALLER, ROOT, ScratchDirectory, build_package, inherited_env, isolated_env,
                                run_python, snapshot)

SCRIPTS = ROOT / 'template/.claude/scripts'
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
PY = 'py -3' if sys.platform == 'win32' else 'python3'
NOTE = '---\nid: deneme-notu\nkind: fact\nstatus: active\n---\nMercek kalibrasyonu salı günü yapılır.\n'
CLAUDE, CODEX, KIRO, ANTIGRAVITY = ('.claude/settings.local.json', '.codex/hooks.json', '.kiro/hooks/beyin-v3.json',
                                    '.agents/hooks.json')


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


entry = load(ROOT / 'scripts/beyin_entry.py', 'ilk_giris')


def hook_commands(vault):
    """[(file, event, command)] for every handler Beyin registered in the vault."""
    found = []
    for name in (CLAUDE, CODEX, ANTIGRAVITY):
        data = json.loads((vault / name).read_text(encoding='utf-8'))
        for event, groups in data['beyin-v3' if name == ANTIGRAVITY else 'hooks'].items():
            for group in groups:
                found += [(name, event, handler['command']) for handler in group.get('hooks', [group])]
    data = json.loads((vault / KIRO).read_text(encoding='utf-8'))
    return found + [(KIRO, item['trigger'], item['action']['command']) for item in data['hooks']]


def windows_script(command):
    return base64.b64decode(command.split(' -EncodedCommand ')[1]).decode('utf-16le')


def unguarded(installer):
    """installer.commands as every release up to 3.33.0 wrote it, without the missing-script guard."""
    def commands(argv, current=installer.commands, guard=False):
        posix, windows = current(argv, guard=True)
        script = re.sub(r'^if \(.*?\) \{ exit 0 \}; ', '', windows_script(windows))
        old = windows.split(' -EncodedCommand ')[0] + ' -EncodedCommand '
        return (posix.split(' && exec ', 1)[1].removesuffix(' ; exit 0'),
                old + base64.b64encode(script.encode('utf-16le')).decode())
    return commands


class Case(unittest.TestCase):
    def setUp(self):
        tmp = ScratchDirectory(prefix='v3-ilk-kullanim-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / 'ev'
        self.env = inherited_env(**isolated_env(self.home), BEYIN_UPDATES_OFF='1')
        for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
            self.env.pop(name, None)
        self.old, self.new = self.base / 'Örnek Beyin', self.base / 'Yeni Ad'
        self.vault, self.state = self.old, self.base / 'durum klasörü'
        (self.old / 'notlar').mkdir(parents=True)
        (self.old / 'notlar/mercek.md').write_text(NOTE, encoding='utf-8')

    def answer(self, done, code=0):
        """The JSON result, or the message of a refusal when code is None."""
        done = as_text(done)
        if code is None:
            self.assertNotEqual(done.returncode, 0, done.stdout)
            self.assertNotIn('"uninstalled"', done.stdout)
            return json.loads(done.stderr)['message']
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return json.loads(done.stdout)

    def installer(self, *args, code=0, process=False):
        """install_v3.py with exactly these arguments."""
        return self.answer((run_python if process else run_here)(INSTALLER, args, self.base, self.env), code)

    def install(self, *args, code=0, vault=None):
        return self.answer(install_here(vault or self.vault, self.state, self.env, *args, cwd=self.base), code)

    def beyin(self, *args, code=0, vault=None, process=False):
        vault = vault or self.vault
        args = ('--json', *args)
        return self.answer(run_python(vault / 'beyin.py', args, vault, self.env) if process else
                           beyin_here(vault, self.env, *args), code)

    def rename(self):
        os.rename(self.old, self.new)
        self.vault = self.new
        return self.new

    def rename_back(self):
        os.rename(self.new, self.old)
        self.vault = self.old

    def watched(self, *folders):
        return [snapshot(folder) for folder in (folders or (self.vault, self.state))]


class FirstAnswerTest(Case):
    """The first answer comes from a saved note, in the chat that installed Beyin."""

    def test_the_commands_of_the_recipe_find_the_example_with_its_source(self):
        recipe = (ROOT / 'beyin.md').read_text(encoding='utf-8')
        commands = recipe[recipe.index('\n## 5.'):].split('```text\n', 1)[1].split('```', 1)[0].splitlines()
        self.install()
        self.assertFalse((self.vault / 'notes').exists())
        request = self.base / 'istek.json'
        note = '# Örnek not (uydurma)\n\nPiknik için Çınar Parkı seçildi, çünkü gölgelik masaları var.'
        request.write_text(json.dumps({'source': 'notes/ornek-piknik.md', 'text': note}), encoding='utf-8')
        for line in commands:
            python, script, *args = shlex.split(line)
            self.assertEqual((python, script), ('<python>', 'beyin.py'))
            found = self.beyin(*(request if arg == 'NOTE_JSON' else arg for arg in args), process=True)
        record = next(item for item in found['records'] if item['source'] == 'notes/ornek-piknik.md')
        self.assertIn('gölgelik masaları', record['text'])

    def test_only_a_new_identity_gets_the_first_message(self):
        installer = load(INSTALLER, 'ilk_mesaj_kurucu')

        def suggestions(vault, state):
            with installer.runtime_modules():
                companion = installer._seed_companion(vault, state)
            lines = installer.install_lines({'companion': companion}, vault)
            return sum('Beni tanımak' in line for line in lines)

        self.assertEqual(suggestions(self.old, self.state), 1)
        self.assertEqual(suggestions(self.old, self.state), 0)
        (self.old / 'Echo').mkdir()  # two possible identity folders
        self.assertEqual(suggestions(self.old, self.base / 'ambiguous'), 0)
        # On another computer the notes arrive without the local state folder.
        for identity in ('Core.md', 'Soul.md'):
            with self.subTest(identity=identity):
                vault = self.base / identity / 'Kasa'
                (vault / 'Companion').mkdir(parents=True)
                (vault / 'Companion' / identity).write_text('Bana Ece de.\n', encoding='utf-8')
                self.assertEqual(suggestions(vault, vault.parent / 'state'), 0)


class HookCommandTest(Case):
    def shell(self, command, payload=b'{}'):
        return subprocess.run(command, shell=True, input=payload, cwd=self.vault, env=self.env, capture_output=True,
                              timeout=120)

    def test_a_missing_hook_script_ends_every_command_quietly(self):
        self.install()
        vault = self.rename()
        commands = hook_commands(vault)
        self.assertEqual({(name, event) for name, event, _ in commands}, {
            *((name, event) for name in (CLAUDE, CODEX) for event in
              ('SessionStart', 'UserPromptSubmit', 'Stop', 'PostToolUse', 'PreCompact', 'SessionEnd')),
            *((KIRO, event) for event in ('SessionStart', 'UserPromptSubmit', 'PostToolUse', 'Stop')),
            *((ANTIGRAVITY, event) for event in ('SessionStart', 'PreInvocation', 'PostToolUse', 'Stop'))})
        for name, event, command in commands:
            with self.subTest(file=name, event=event):
                done = self.shell(command, json.dumps({'hook_event_name': event, 'session_id': 's', 'cwd': str(vault),
                                                       'prompt': 'merhaba'}).encode())
                if name in (CODEX, ANTIGRAVITY):  # their command stays as it was: Codex would ask for /hooks again
                    self.assertNotEqual(done.returncode, 0)
                    continue
                self.assertEqual((done.returncode, done.stdout), (0, b''))
                if os.name != 'nt':  # PowerShell may write progress records there
                    self.assertEqual(done.stderr, b'')

    def test_a_present_hook_still_runs_and_its_exit_code_comes_back(self):
        self.install()
        (self.vault / '.claude/scripts/beyin_v3_hook.py').write_text('import sys\nsys.exit(2)\n', encoding='utf-8')
        commands = {(name, event): command for name, event, command in hook_commands(self.vault)}
        done = self.shell(commands[CLAUDE, 'Stop'])
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_installer_reconcile_and_bridge_write_one_command(self):
        installer, cli = load(INSTALLER, 'ilk_installer'), load(ROOT / 'scripts/beyin_v3.py', 'ilk_cli')
        bridge = load(SCRIPTS / 'beyin_v3_bridge.py', 'ilk_bridge')
        argv = [sys.executable, "/tmp/Ali'nin Kasası’/h.py", '--vault', "/tmp/ş 'x"]
        for words in (argv, [r'C:\Py\python.exe', r'C:\Ali B\h.py']):
            for guard in (False, True):
                self.assertEqual(cli._hook_commands(words, guard), installer.commands(words, guard))
        posix, windows = installer.commands(argv, guard=True)
        self.assertEqual(posix, 'test -f ' + shlex.quote(argv[1]) + ' && exec ' + shlex.join(argv) + ' ; exit 0')
        script = windows_script(windows)
        self.assertTrue(script.startswith(
            f'if (-not [IO.File]::Exists({bridge._powershell_literal(argv[1])})) {{ exit 0 }}; & '), script)
        self.assertTrue(script.endswith('; exit $LASTEXITCODE'))
        own = bridge.shell_command(argv)
        if os.name == 'nt':  # same launcher and arguments, different missing-file checks
            self.assertEqual(windows.split(' -EncodedCommand ')[0], own.split(' -EncodedCommand ')[0])
        else:
            self.assertEqual(posix, own)
        for command in (own, windows):
            self.assertEqual(bridge.hook_arguments(command), argv)
        self.assertEqual(bridge.hook_arguments(posix), argv)

    def test_windows_bridge_runs_without_the_management_module_in_full_language(self):
        bridge = load(SCRIPTS / 'beyin_v3_bridge.py', 'windows_bridge')
        path = self.old / "Çağrı'nın [iş] klasörü" / 'beyin_v3_bridge.py'
        argv = [sys.executable, str(path), '--vault', str(self.old), '--state', str(self.state)]
        with mock.patch.object(bridge, 'os') as windows:
            windows.name, windows.environ = 'nt', os.environ
            command = bridge.shell_command(argv)
        launcher, script = command.split(' -EncodedCommand ')[0], windows_script(command)
        self.assertEqual(bridge.hook_arguments(command), argv)
        self.assertIn('[IO.File]::Exists(', script)
        self.assertEqual(script.count(path.name), 1)  # check and launch the very same path
        if os.name != 'nt':
            return
        path.parent.mkdir()
        path.write_text('import json, sys\nprint(json.dumps(sys.argv))\nsys.exit(7)\n', encoding='utf-8')
        for setup in ('function Test-Path { exit 91 }; ',
                      '$ExecutionContext.SessionState.LanguageMode = "ConstrainedLanguage"; '):
            code = base64.b64encode((setup + script).encode('utf-16le')).decode()
            done = subprocess.run(launcher + ' -EncodedCommand ' + code, capture_output=True, env=self.env, timeout=120)
            self.assertEqual(done.returncode, 7, done.stderr)
            self.assertEqual(json.loads(done.stdout), argv[1:])


def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]


class UpdateAfterRenameTest(Case):
    REPAIR = PY + ' beyin.py update --rebind-state'

    def setUp(self):
        super().setUp()
        self.install()
        self.package = build_package(self.base / 'ayni.zip', VERSION, self.env)

    def update(self, *args, code=0, **options):
        return self.beyin('update', '--package', self.package, *args, code=code, **options)

    def human(self, *args, code=0):
        done = as_text(beyin_here(self.vault, self.env, *args, '--human'))
        self.assertEqual(done.returncode, code, done.stderr + done.stdout)
        return done.stdout if code == 0 else done.stderr

    def test_a_renamed_vault_is_told_the_way_out_and_one_option_repairs_it(self):
        self.beyin('sync')
        (self.home / '.claude').mkdir()
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')

        shutil.copytree(self.old, self.new, symlinks=True)
        before = self.watched(self.new, self.state)
        self.assertIn('still exists', self.update('--rebind-state', vault=self.new, code=None))
        self.assertEqual(self.watched(self.new, self.state), before)
        shutil.rmtree(self.new)

        self.rename()
        before = self.watched()
        package = ('--package', self.package)  # without it the move is named before the network is needed
        for args in ((), ('--plan',), package, ('--plan', *package), ('--check', *package)):
            with self.subTest(args=args):  # the same version does not hide the move
                self.assertIn('runtime belongs to another vault', self.beyin('update', *args, code=None))
        for args in (('context', 'mercek'), ('update', *package)):
            with self.subTest(args=args):
                self.assertIn(self.REPAIR, self.human(*args, code=1))
        plan = self.update('--plan', '--rebind-state')
        self.assertEqual((plan['status'], plan['rebind']), ('plan', {'from': str(self.old), 'to': str(self.new)}))
        self.assertIn(f'Kayıtlar bu klasöre bağlanacak: {self.old} -> {self.new}', entry.human_result(plan, 'update'))
        self.assertEqual((self.watched(), binding(self.state)), (before, str(self.old)))

        done = self.update('--rebind-state')
        self.assertEqual((done['status'], done['from_version'], done['version']), ('updated', VERSION, VERSION))
        self.assertEqual((done['rebound']['from'], done['rebound']['to']), (str(self.old), str(self.new)))
        self.assertIn(f'Kayıtlar bu klasöre bağlandı: {self.old} -> {self.new}', entry.human_result(done, 'update'))
        self.assertIn(CODEX, done['trust_review_files'])
        self.assertEqual([step.rsplit(' beyin.py ', 1)[1] for step in done['rebound_next']], ['kapi kur', 'yakala kur'])
        self.assertEqual(binding(self.state), str(self.new))
        self.assertEqual({str(self.old) in command for _, _, command in hook_commands(self.new)}, {False})
        self.assertIn('mercek.md', self.human('context', 'mercek'))
        # That backup leads back to the old path, so there is no way back to it.
        back = self.beyin('rollback', code=None)
        self.assertIn('rollback refused', back)
        self.assertIn(self.old.as_posix(), self.human('rollback', code=1).replace('\\', '/'))
        self.assertIn('mercek.md', self.human('context', 'mercek'))
        self.assertEqual(self.beyin('doctor')['hook_paths']['status'], 'ok')
        self.assertEqual(self.update()['status'], 'noop')

    def test_before_the_first_scan_a_copy_does_not_take_the_state_over(self):
        self.assertFalse((self.state / 'memory.sqlite3').exists())
        shutil.copytree(self.old, self.new, symlinks=True)
        self.vault = self.new
        before = self.watched()
        self.assertIn('Eski yol: ' + str(self.old), self.human('sync', code=1))
        self.assertIn('still exists', self.update('--rebind-state', code=None))
        self.assertEqual(self.watched(), before)
        self.beyin('sync', vault=self.old)
        self.assertIn('mercek.md', json.dumps(self.beyin('context', 'mercek', vault=self.old)))
        (self.state / 'memory.sqlite3').unlink()
        shutil.rmtree(self.old)
        self.assertIn('runtime belongs to another vault', self.update(code=None))
        self.assertEqual(self.update('--rebind-state')['rebound'], {'from': str(self.old), 'to': str(self.new)})

    def test_a_vault_renamed_during_a_stopped_update_is_sent_to_its_old_name(self):
        self.beyin('sync')
        self.rename()
        shutil.copyfile(self.state / 'last-update.json', self.state / 'update-journal.json')
        for command in ('sync', 'recover', 'rollback'):
            with self.subTest(command=command):
                shown = self.human(command, code=1)
                self.assertIn('Yarım kalan bir işlem var', shown)
                self.assertLess(shown.index(PY + ' beyin.py recover'), shown.index(self.REPAIR))
        self.rename_back()
        self.beyin('recover')
        self.beyin('sync')


class DefaultStateTest(Case):
    """The normal commands name no state folder: the default one is keyed by the vault's path."""

    def setUp(self):
        super().setUp()
        self.installer('--vault', self.old)
        self.state = Path(json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'])

    def test_the_install_command_names_the_move_and_the_way_out(self):
        self.rename()
        self.assert_told_about_the_move(self.old)
        self.rename_back()
        self.assertEqual(self.installer('--vault', self.old)['status'], 'installed')  # the old name alone repairs it
        earlier = self.state / 'memory-before-rebind.sqlite3'  # the copy an earlier rebind kept
        earlier.write_bytes(b'earlier')
        # Without an index that records the folder, then with one.
        for name, scanned in (('Yeni Ad', False), ('Üçüncü Ad', True)):
            with self.subTest(scanned=scanned):
                if scanned:
                    self.beyin('sync')
                old, self.vault = self.vault, self.base / name
                os.rename(old, self.vault)
                command = self.assert_told_about_the_move(old)
                if os.name != 'nt':
                    done = subprocess.run(command, shell=True, env=self.env, cwd=self.base, capture_output=True,
                                          timeout=300)
                    self.assertEqual(done.returncode, 0, done.stderr)
                else:
                    self.install('--rebind-state')
                runtime = json.loads((self.vault / '.beyin-runtime.json').read_text(encoding='utf-8'))
                self.assertEqual(runtime['state'], str(self.state))
        self.assertEqual(earlier.read_bytes(), b'earlier')
        self.assertTrue((self.state / 'memory-before-rebind.1.sqlite3').is_file())
        # The plain command works from now on.
        self.assertEqual(self.installer('--vault', self.vault)['status'], 'installed')

    def assert_told_about_the_move(self, old):
        before = self.watched()
        for extra in ([], ['--plan'], ['--state', self.state]):
            message = self.installer('--vault', self.vault, *extra, code=None)
            self.assertNotIn('conflict', message)
            for part in ('adı değişmiş', old.name, '--vault', '--state', '--rebind-state', str(self.vault),
                         str(self.state)):
                self.assertIn(part, message)
        self.assertEqual(self.watched(), before)
        return message.splitlines()[-1]

    def test_uninstall_finds_the_state_the_vault_names(self):
        vault = self.rename()
        done = self.installer('--vault', vault, '--uninstall', process=True)
        self.assertEqual(done['status'], 'uninstalled')
        self.assertGreater(done['restored'], 20)
        self.assertFalse((vault / 'beyin.py').exists())
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertEqual((vault / 'notlar/mercek.md').read_text(encoding='utf-8'), NOTE)
        # Without an installation it is an error that names the folder.
        folder = self.base / 'Beyinsiz'
        folder.mkdir()
        for args in ((vault,), (folder,), (folder, '--state', self.base / 'yok')):
            with self.subTest(args=args):
                message = self.installer('--vault', *args, '--uninstall', code=None)
                self.assertIn('bulunamadı', message)
                self.assertIn(str(args[0]), message)

    def test_uninstall_of_a_copy_or_without_its_record_changes_nothing(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = self.watched(self.old, self.new, self.state)
        self.assertIn(str(self.old), self.installer('--vault', self.new, '--uninstall', code=None))
        self.assertEqual(self.watched(self.old, self.new, self.state), before)
        shutil.rmtree(self.state)
        message = self.installer('--vault', self.old, '--uninstall', code=None)
        self.assertIn('kayıt bulunamadı', message)
        self.assertIn(str(self.state), message)
        self.assertEqual(self.watched(self.old, self.new), before[:2])


class UninstallTest(Case):
    def setUp(self):
        super().setUp()
        self.install()

    def test_kapi_goes_too_and_the_result_says_what_stays(self):
        self.beyin('sync')
        for name in ('.claude', '.codex'):
            (self.home / name).mkdir()
        settings = self.home / '.claude/settings.json'
        settings.write_text('{"model": "opus"}\n', encoding='utf-8')
        self.beyin('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex')
        project = self.base / 'proje'
        project.mkdir()
        self.beyin('bridge', '--harness', 'opencode', '--install', '--project-root', project)
        skills = [self.home / root / 'skills/beyin-bagla/SKILL.md' for root in ('.claude', '.agents')]
        self.assertTrue(all(path.is_file() for path in skills))
        with (self.old / 'AGENTS.md').open('a', encoding='utf-8') as out:
            out.write('\nKısa cevap ver.\n')
        gone = ['.claude/scripts/beyin_v3_web.py', 'CLAUDE.md', 'beyin.py']
        for name in gone:
            (self.old / name).unlink()  # deleted by hand: nothing is left to do for them
        done = self.install('--uninstall')
        self.assertEqual(sorted(done['already_gone']), gone)
        self.assertEqual((sorted(done['kapi']['hooks']), done['kapi']['kept']), (['claude', 'codex'], []))
        self.assertFalse(any(path.exists() for path in skills))
        self.assertEqual(json.loads(settings.read_text(encoding='utf-8')), {'model': 'opus'})
        self.assertFalse((self.home / '.codex/hooks.json').exists())  # only Kapı had written it
        said = '\n'.join(done['remaining'])
        for part in (str(self.old), str(self.state), 'kopyası var', 'AGENTS.md', '--harness opencode --uninstall'):
            self.assertIn(part, said)
        # Only the user's own things are left in the vault, no empty tool folder.
        self.assertEqual(sorted(path.name for path in self.old.iterdir()),
                         sorted(['AGENTS.md', 'notlar', '📋 Templates', '🔮 850-Companion']))
        self.assertEqual((self.old / 'AGENTS.md').read_text(encoding='utf-8').strip(), 'Kısa cevap ver.')

    def test_an_installed_yakala_stops_it_before_any_change(self):
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        before = self.watched()
        self.assertIn('beyin.py yakala kaldir', self.install('--uninstall', code=None))
        (self.old / 'beyin.py').unlink()
        self.assertIn('beyin_v3_yakala.py', self.install('--uninstall', code=None))
        before[0].pop('beyin.py')
        self.assertEqual(self.watched(), before)

    def test_a_folder_with_something_of_the_users_stays(self):
        kept = [self.old / '.codex/prompts/benim.md', self.old / '.beyin-note-write/backups/yedek.json']
        for path in kept:
            path.parent.mkdir(parents=True)
            path.write_text('benim', encoding='utf-8')
        said = '\n'.join(self.install('--uninstall')['remaining'])
        self.assertEqual([path.read_text(encoding='utf-8') for path in kept], ['benim', 'benim'])
        self.assertIn('.beyin-note-write', said)
        self.assertFalse((self.old / '.pi').exists())


class ChangedTextTest(Case):
    """One changed sentence inside Beyin's own text used to stop every way on."""

    CHANGED = ['.agents/skills/beyin/SKILL.md', 'AGENTS.md']

    def setUp(self):
        super().setUp()
        self.install()
        self.skill, self.router = (self.old / name for name in self.CHANGED)
        self.clean = [path.read_text(encoding='utf-8') for path in (self.skill, self.router)]
        inside = [self.clean[0].replace('\n\n', '\n\nKendi satırım.\n\n', 1),
                  self.clean[1].replace('Bilmediğin kullanıcı', 'Bilmediğin hiçbir kullanıcı')]
        for changed, clean in zip(inside, self.clean):
            self.assertNotEqual(changed, clean)
        self.edited = [inside[0], inside[1] + '\nBenim kuralım.\n']
        for path, text in zip((self.skill, self.router), self.edited):
            path.write_text(text, encoding='utf-8')

    def assert_copies(self, done):
        folder = Path(done['restored_changed']['folder'])
        self.assertTrue(folder.is_relative_to(self.state))
        self.assertEqual(done['restored_changed']['files'], self.CHANGED)
        self.assertEqual([(folder / name).read_text(encoding='utf-8') for name in self.CHANGED], self.edited)

    def test_install_stops_by_default_and_names_the_way_out(self):
        first_line = self.clean[1].split('<!-- beyin-v3:start -->\n', 1)[1].split('\n', 1)[0]
        self.assertIn('beyin-v3:end satırının altına', first_line)  # where own rules are safe
        before = self.watched()
        for extra in ([], ['--plan'], ['--uninstall']):
            message = self.install(*extra, code=None)
            self.assertIn('managed file changed', message)
            self.assertIn('--restore-changed', message)
        self.assertEqual(self.install('--plan', '--restore-changed')['restore_changed'], self.CHANGED)
        self.assertEqual(self.watched(), before)
        self.assert_copies(self.install('--restore-changed'))
        self.assertEqual([path.read_text(encoding='utf-8') for path in (self.skill, self.router)],
                         [self.clean[0], self.clean[1] + '\nBenim kuralım.\n'])
        self.assertNotIn('restored_changed', self.install())

    def test_uninstall_takes_the_changed_text_out_and_keeps_the_copy(self):
        self.assert_copies(self.install('--uninstall', '--restore-changed'))
        self.assertEqual(self.router.read_text(encoding='utf-8').strip(), 'Benim kuralım.')
        self.assertFalse(self.skill.exists())

    def test_uninstall_does_not_offer_a_flag_that_cannot_help(self):
        self.install('--restore-changed')
        settings = self.old / CLAUDE
        clean = settings.read_bytes()
        settings.write_text('{"env": {"A": "1",}}', encoding='utf-8')
        for extra in ([], ['--restore-changed']):
            message = self.install('--uninstall', *extra, code=None)
            self.assertNotIn('--restore-changed', message)
            self.assertIn('kaldırmayı yeniden çalıştır', message)
        settings.write_bytes(clean)
        self.install('--uninstall')

    def test_update_does_it_at_the_same_version_and_doctor_names_the_lines(self):
        rows = {row['path']: row for row in self.beyin('doctor')['katman']['degisen_yonetilen']}
        line = next(n for n, row in enumerate(self.edited[1].split('\n'), 1) if 'hiçbir kullan' in row)
        self.assertIn(f'değişen satırlar: {line}. ', rows['AGENTS.md']['hint'])
        self.assertIn('beyin-v3:end', rows['AGENTS.md']['hint'])
        update = ('update', '--package', build_package(self.base / 'ayni.zip', VERSION, self.env))
        lost = self.old / '.pi/extensions/beyin-v3.ts'
        lost.unlink()
        plan = self.beyin(*update, '--plan', '--restore-changed')
        self.assertEqual((plan['restore_changed'], plan['restored_deleted']),
                         (self.CHANGED, ['.pi/extensions/beyin-v3.ts']))
        self.assertEqual(self.beyin(*update)['status'], 'noop')
        done = self.beyin(*update, '--restore-changed')
        self.assert_copies(done)
        self.assertIn('hali duruyor: ' + done['restored_changed']['folder'], entry.human_result(done, 'update'))
        self.assertEqual(done['restored_changed']['put_back'], ['.pi/extensions/beyin-v3.ts'])
        self.assertTrue(lost.is_file())
        self.assertEqual(self.beyin('doctor')['katman']['degisen_yonetilen'], [])


class RollbackTest(Case):
    """Normal use between an install or update and the rollback: a permission, a rule, an own hook."""

    MINE = {'hooks': [{'type': 'command', 'command': 'benim-kancam'}]}
    USED = (CLAUDE, '.codex/config.toml', CODEX, 'AGENTS.md', 'CLAUDE.md')

    def use(self):
        for name in (CLAUDE, CODEX):
            path = self.old / name
            data = json.loads(path.read_text(encoding='utf-8'))
            data['permissions'] = {'allow': ['Bash(ls)']}
            data['hooks']['Stop'].append(self.MINE)
            data['hooks']['Notification'] = [self.MINE]
            path.write_text(json.dumps(data), encoding='utf-8')
        for name, text in (('AGENTS.md', '\nBenim kuralım.\n'), ('CLAUDE.md', '\nKısa yaz.\n'),
                           ('.codex/config.toml', '\n[tui]\ntheme = "dark"\n')):
            with (self.old / name).open('a', encoding='utf-8') as out:
                out.write(text)

    def test_a_first_install_goes_back_and_the_additions_stay(self):
        self.install()
        self.use()
        (self.home / '.claude').mkdir()
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        yakala = self.state / 'yakala.json'
        yakala.write_text('{"schema": 1}', encoding='utf-8')
        before = self.watched(self.old)
        self.assertIn('beyin.py yakala kaldir', self.beyin('rollback', code=None))
        self.assertEqual(self.watched(self.old), before)
        yakala.unlink()
        done = self.beyin('rollback', process=True)
        self.assertEqual((done['status'], done['kapi']['hooks']), ('uninstalled', ['claude']))
        self.assertFalse((self.home / '.claude/skills/beyin-bagla').exists())
        self.assertEqual(done['kept_user_text'], list(self.USED))
        for name in (CLAUDE, CODEX):
            self.assertEqual(json.loads((self.old / name).read_text(encoding='utf-8')),
                             {'permissions': {'allow': ['Bash(ls)']},
                              'hooks': {'Stop': [self.MINE], 'Notification': [self.MINE]}})
        for name, text in (('AGENTS.md', 'Benim kuralım.'), ('.codex/config.toml', '[tui]\ntheme = "dark"')):
            self.assertEqual((self.old / name).read_text(encoding='utf-8').strip(), text)
        self.assertFalse((self.old / 'beyin.py').exists())

    def test_an_update_replaces_older_hooks_and_goes_back_to_them(self):
        installer = load(INSTALLER, 'ilk_installer_old_form')
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'commands', unguarded(installer)):
            installer.install(self.old, self.state, version='3.0.0')
        older = hook_commands(self.old)
        self.assertFalse(any('test -f ' in command for _, _, command in older))
        router, older_block = self.old / 'AGENTS.md', '## V3 eski blok'
        text = router.read_text(encoding='utf-8').replace('## V3 companion', older_block)
        router.write_text(text, encoding='utf-8')
        record = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        record['files']['AGENTS.md'].update(installed_content=base64.b64encode(text.encode()).decode(),
                                            installed_hash=hashlib.sha256(text.encode()).hexdigest())
        (self.state / 'v3-install.json').write_text(json.dumps(record), encoding='utf-8')
        names = (CLAUDE, CODEX, KIRO, ANTIGRAVITY, 'AGENTS.md')
        before = [(self.old / name).read_bytes() for name in names]
        update = ('update', '--package', build_package(self.base / 'surum.zip', '9.9.9', self.env))

        updated = self.beyin(*update)
        # Codex and Antigravity keep their command, so they do not ask for a new approval.
        self.assertTrue(updated['trust_review_required'])
        self.assertEqual(set(updated['trust_review_files']), {CLAUDE, KIRO})
        commands = hook_commands(self.old)
        self.assertEqual(len(commands), 6 + 6 + 4 + 4)  # replaced in place, no second registration
        for name, event, command in commands:
            self.assertEqual(('if (-not [IO.File]::Exists(' if os.name == 'nt' else 'test -f ') in
                             (installer.encoded_script(command) or command), name in (CLAUDE, KIRO), (name, event))
        paths = self.beyin('doctor')['hook_paths']
        self.assertEqual(paths['status'], 'ok')
        if os.name != 'nt':
            self.assertEqual(paths['checked'], 6 + 12 + 4 + 4)
        self.assertNotIn(older_block, router.read_text(encoding='utf-8'))
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        self.assertEqual([(self.old / name).read_bytes() for name in names], before)

        self.beyin(*update)
        self.use()
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        back = hook_commands(self.old)
        self.assertEqual(sorted(row for row in back if row[2] != 'benim-kancam'), sorted(older))
        self.assertEqual(sum(row[2] == 'benim-kancam' for row in back), 4)
        self.assertEqual(router.read_text(encoding='utf-8'), text + '\nBenim kuralım.\n')
        self.assertIn('Bash(ls)', (self.old / CLAUDE).read_text(encoding='utf-8'))

    def test_a_repeated_install_goes_back_without_touching_the_additions(self):
        self.install()
        self.install()
        self.use()
        before = [(self.old / name).read_bytes() for name in self.USED]
        self.assertEqual(self.beyin('rollback')['status'], 'rolled_back')
        self.assertEqual([(self.old / name).read_bytes() for name in self.USED], before)

    def test_a_change_inside_beyins_own_part_still_stops_it(self):
        self.install()
        router = self.old / 'AGENTS.md'
        router.write_text(router.read_text(encoding='utf-8').replace('## V3 companion', '## Benim'), encoding='utf-8')
        before = self.watched()
        self.assertIn('rollback conflict: changed managed file AGENTS.md', self.beyin('rollback', code=None))
        self.assertEqual(self.watched(), before)


@unittest.skipIf(os.name == 'nt', 'the Windows command is an .exe stub; its lookup is tested in v3_user_launcher_test')
class UserCommandAfterRenameTest(Case):
    def setUp(self):
        super().setUp()
        self.command, self.config = self.home / '.local/bin/beyin', self.home / '.local/beyin-launcher.json'
        clients = self.base / 'istemciler'
        clients.mkdir()
        (clients / 'claude').write_text('#!/bin/sh\necho "$PWD"\n', encoding='utf-8')
        (clients / 'claude').chmod(0o700)
        self.env['PATH'] = str(clients) + os.pathsep + self.env['PATH']
        self.env['SHELL'] = '/bin/zsh'
        self.installer('--vault', self.old, '--state', self.state,
                       '--launcher-default', 'claude', '--launcher-add-path')

    def launcher(self, *args, vault=None, refused=False):
        """What `beyin.py launcher ...` prints, on stderr when it refuses."""
        vault = vault or self.vault
        done = as_text(run_here(vault / 'beyin.py', ['launcher', *args], vault, self.env))
        self.assertEqual(done.returncode != 0, refused, done.stderr)
        return done.stderr if refused else done.stdout

    def assert_opens(self, vault):
        done = subprocess.run([str(self.command)], env=self.env, cwd=self.base, capture_output=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.decode('utf-8').strip()), (0, str(vault)))

    def assert_no_command(self):
        self.assertFalse(self.command.exists() or self.config.exists())

    def test_repair_takes_over_a_vault_that_is_gone(self):
        self.assert_opens(self.old)
        profile, settings = (self.home / '.zshrc').read_bytes(), self.config.read_bytes()
        self.rename()
        status = json.loads(self.launcher('status'))
        self.assertIs(status['vault_missing'], True)
        self.assertIn('launcher repair', status['hint'])
        self.launcher('configure', '--default', 'claude', refused=True)
        done = run_python(self.vault / 'beyin.py', ['launcher', 'repair'], self.vault, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assert_opens(self.new)
        self.assertEqual((self.home / '.zshrc').read_bytes(), profile)
        status = json.loads(self.launcher('status'))
        self.assertEqual((status['vault'], 'vault_missing' in status), (str(self.new), False))

        self.config.write_bytes(settings)  # stopped after the command, before its settings
        self.launcher('repair')
        self.assert_opens(self.new)
        self.config.write_bytes(settings)
        self.command.write_bytes(b'#!/bin/sh\n# benim\n')
        self.launcher('repair', refused=True)
        self.assertEqual(self.command.read_bytes(), b'#!/bin/sh\n# benim\n')

    def test_uninstall_and_a_second_vault(self):
        other = self.base / 'Başka Kasa'
        other.mkdir()
        self.installer('--vault', other, '--state', self.base / 'baska-durum')
        install = ('install', '--default', 'claude')
        self.assertIn(str(self.old), self.launcher(*install, vault=other, refused=True))  # that vault is still there
        self.rename()
        self.launcher(*install, vault=other)
        self.assert_opens(other)
        self.launcher('uninstall', refused=True)
        os.rename(other, self.base / 'gitti')
        self.launcher('uninstall')
        self.assert_no_command()

    def test_rebind_and_uninstall_of_a_renamed_vault_take_the_command_along(self):
        self.beyin('sync')
        self.rename()
        self.assertEqual(self.install('--rebind-state')['launcher']['command'], str(self.command))
        self.assert_opens(self.new)
        self.rename_back()
        self.install('--uninstall')
        self.assert_no_command()

    def test_a_repeated_rebind_finishes_what_a_stopped_one_left(self):
        def records():
            """The files in HOME that name the old path, as text or as JSON."""
            spellings = str(self.old).encode(), json.dumps(str(self.old)).encode()[1:-1]
            found = {path: path.read_bytes() for path in self.home.rglob('*') if path.is_file()}
            return {path: data for path, data in found.items() if any(text in data for text in spellings)}

        def rebind():
            return entry.human_result(self.beyin('update', '--package', package, '--rebind-state'), 'update')

        self.beyin('sync')
        before = records()
        self.assertTrue(before)
        self.rename()
        package, gate = build_package(self.base / 'ayni.zip', VERSION, self.env), self.state / 'kapi-kur.json'
        rebind()
        self.assertFalse(records())
        for path, data in before.items():  # as if the first run had stopped right after the index moved
            path.write_bytes(data)
        gate.write_text(json.dumps({'vault': str(self.old)}), encoding='utf-8')
        self.assertIn('Kapı eski yolu gösteriyor', rebind())
        self.assertFalse(records())
        gate.write_text(json.dumps({'vault': str(self.new)}), encoding='utf-8')
        self.assertNotIn('Kapı eski yolu', rebind())

    def test_the_same_folder_under_another_spelling_is_not_another_vault(self):
        # A volume that ignores letter case still finds the recorded path; a link stands in for that here.
        vault = self.rename()
        os.symlink(vault, self.old)
        self.launcher('repair')
        text = self.config.read_text(encoding='utf-8')
        self.config.write_text(text.replace(json.dumps(str(vault)), json.dumps(str(self.old))), encoding='utf-8')
        self.installer('--vault', vault, '--uninstall')
        self.assert_no_command()

    def test_a_rollback_that_removes_beyin_takes_the_command_along(self):
        self.assertEqual(self.beyin('rollback')['status'], 'uninstalled')
        self.assert_no_command()

    def test_an_install_names_what_is_missing_from_path(self):
        self.launcher('uninstall')
        self.assertIn('Kullanıcı PATH değişkenine bu klasörü ekleyin: ' + str(self.command.parent),
                      self.launcher('install', '--default', 'claude'))
        self.launcher('uninstall')
        self.assertFalse((self.home / '.zshrc').exists())
        # A client that is not there is said before the profile changes: that step fails here.
        (self.home / '.zshrc').mkdir()
        said = self.launcher('install', '--default', 'codex', '--add-path', refused=True)
        self.assertIn('codex bu terminalin PATH', said.splitlines()[0])


class ShortcutTest(Case):
    @classmethod
    def setUpClass(cls):
        cls.launchers = load(SCRIPTS / 'beyin_v3_launchers.py', 'ilk_launchers')

    def test_the_shortcut_works_after_a_rename(self):
        for name, body in self.launchers.plan_launchers(self.old, self.state).items():
            (self.old / name).write_bytes(body)
        (self.old / 'beyin.py').write_text(
            'import json, sys\nfrom pathlib import Path\n'
            "Path(__file__).with_name('oldu.json').write_text(json.dumps(sys.argv[1:]))\n"
            'sys.exit(23)\n', encoding='utf-8')
        vault = self.rename()
        shortcut = next(vault / name for name in os.listdir(vault) if name.endswith(('.cmd', '.command', '.sh')))
        for cwd, target in ((self.base, shortcut), (vault, shortcut.name)):
            command = subprocess.list2cmdline([str(target)]) if os.name == 'nt' else ['/bin/sh', str(target)]
            done = subprocess.run(command, shell=os.name == 'nt', cwd=cwd, env=self.env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=60)
            self.assertEqual(done.returncode, 23, done.stderr)
            self.assertEqual(json.loads((vault / 'oldu.json').read_text(encoding='utf-8')), ['update'])
            (vault / 'oldu.json').unlink()

    def test_the_windows_file_keeps_its_byte_layout(self):
        # cmd.exe goes on reading at the old byte offset after the update it started rewrote the file.
        python, shell = r'C:\Python314\python.exe', r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
        tail = b'\r\nset "BEYIN_UPDATE_EXIT=%errorlevel%"\r\npause\r\nexit /b %BEYIN_UPDATE_EXIT%\r\n'
        for vault in (r'C:\Users\Ayşe\Documents\İkinci Beyin', r'C:\Users\ali\Kasa', r'D:\K'):
            with self.subTest(vault=vault):
                script = f"& '{python}' '{vault}\\beyin.py' 'update'; exit $LASTEXITCODE"
                old = (f'@echo off\r\nsetlocal DisableDelayedExpansion\r\n"{shell}" -NoProfile -NonInteractive '
                       f'-EncodedCommand {base64.b64encode(script.encode("utf-16le")).decode()}').encode()
                body = self.launchers.windows_shortcut(vault + r'\beyin.py', python, shell)
                self.assertEqual(body[len(old):], tail)
                if vault == r'D:\K':
                    self.assertEqual(body, old + tail)  # no room: the older form stays
                else:
                    self.assertIn(b'set "K=%~dp0"\r\n', body)
                    self.assertEqual(windows_script(body[:len(old)].decode()),
                                     f"& '{python}' ($env:K+'beyin.py') update; exit $LASTEXITCODE")

    @unittest.skipIf(os.name == 'nt', 'POSIX desktops only')
    def test_the_linux_desktop_entry_finds_the_script_beside_it(self):
        with mock.patch.object(self.launchers.sys, 'platform', 'linux'):
            plans = self.launchers.plan_launchers(self.old, self.state)
        rows = plans['Beyni Güncelle.desktop'].decode('utf-8').splitlines()
        value = next(row for row in rows if row.startswith('Exec='))[5:]
        value = value.replace('\\\\', '\\')  # the string escapes, then the quoted arguments
        words = [re.sub(r'\\(["`$\\])', r'\1', quoted) if quoted else plain for quoted, plain in
                 re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', value)]
        self.assertEqual((words[:2], words[-1]), (['/bin/sh', '-c'], '%k'))
        name = 'Beyni Güncelle.sh'
        (self.old / name).write_text('#!/bin/sh\necho "$0"\n', encoding='utf-8')
        for vault, location in ((self.old, ''), (self.old, self.old / 'x.desktop'), (self.new, self.new / 'x.desktop')):
            if vault == self.new:
                self.rename()
            done = subprocess.run([*words[:-1], str(location)], cwd=self.base, env=self.env, capture_output=True,
                                  timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(done.stdout.decode('utf-8').strip(), str(vault / name))


class FirstMessagesTest(Case):
    """What a new user reads: the wrong Python, a folder that is not there, the result, a wrong folder."""

    def test_an_old_python_is_named_before_anything_is_loaded(self):
        # The real 3.9 runs the file where there is one (macOS); elsewhere the version is only pretended.
        old = Path('/usr/bin/python3')
        code = ('import sys; sys.version_info = (3, 9, 6); sys.argv = sys.argv[1:]; '
                'source = open(sys.argv[0], encoding="utf-8").read(); '
                'exec(compile(source, sys.argv[0], "exec"), {"__name__": "__main__", "__file__": sys.argv[0]})')
        commands = [[sys.executable, '-c', code]]
        if sys.platform == 'darwin' and old.exists():
            found = subprocess.run([str(old), '-c', 'import sys; print(sys.version_info < (3, 11))'],
                                   capture_output=True, timeout=60)
            if found.stdout.strip() == b'True':
                commands.append([str(old)])
        for command in commands:
            done = subprocess.run([*command, str(INSTALLER), '--vault', str(self.old)], cwd=self.base, env=self.env,
                                  capture_output=True, timeout=60)
            said = done.stderr.decode('utf-8')
            self.assertEqual((done.returncode, done.stdout), (1, b''), said)
            self.assertIn('Beyin için Python 3.11+ gerekir', said)
            self.assertNotIn('Traceback', said)
            self.assertIn('install_v3.py', said)

    def test_a_missing_folder_is_named_and_a_quoted_home_is_expanded(self):
        note, missing = self.old / 'notlar/mercek.md', self.base / 'Yok'
        for args, parts in (((missing,), (str(missing), 'mkdir')), (('~/Kasam',), (str(self.home / 'Kasam'),)),
                            ((note,), (str(note),)), ((self.old, '--state', self.old / 'durum'), ('kasanın içinde',))):
            with self.subTest(args=args):
                message = self.installer('--vault', *args, code=None)
                for part in parts:
                    self.assertIn(part, message)
        self.assertFalse(missing.exists())
        (self.home / 'Kasam').mkdir()
        self.installer('--vault', '~/Kasam', '--state', '~/durum')
        self.assertTrue((self.home / 'Kasam/beyin.py').is_file() and (self.home / 'durum/v3-install.json').is_file())
        self.assertFalse((self.base / '~').exists())

    def test_the_result_names_folders_that_are_not_searched_and_the_companion(self):
        for name in ('Finans', 'Personal-Finance'):
            (self.old / name).mkdir()
        done = self.install()
        self.assertEqual(done['index_scope'], self.install('--plan')['index_scope'])
        self.assertEqual(done['index_scope']['skipped'], ['Finans'])
        self.assertEqual(done['companion']['directory'], '🔮 850-Companion')
        self.assertTrue((self.old / done['companion']['directory']).is_dir())
        self.assertNotIn('other_vaults', done)

    @unittest.skipIf(os.name == 'nt', 'a pseudo terminal is POSIX only')
    def test_a_terminal_gets_sentences_and_a_pipe_gets_json(self):
        import pty
        (self.old / 'Finans').mkdir()

        def terminal(*args):
            master, slave = pty.openpty()
            command = [sys.executable, str(INSTALLER), '--vault', str(self.old), '--state', str(self.state), *args]
            process = subprocess.Popen(command, cwd=self.base, env=self.env, stdin=subprocess.DEVNULL, stdout=slave,
                                       stderr=slave)
            os.close(slave)
            said = b''
            while True:
                try:
                    data = os.read(master, 65536)
                except OSError:  # Linux ends a pseudo terminal with EIO
                    break
                if not data:
                    break
                said += data
            os.close(master)
            return process.wait(timeout=300), said.decode('utf-8').replace('\r\n', '\n')

        code, said = terminal()
        self.assertEqual(code, 0, said)
        self.assertNotIn('{', said)
        for part in ('Beyin kuruldu: ' + str(self.old), 'Aranmayan klasörler: Finans', '/hooks', 'uygulamada aç'):
            self.assertIn(part, said)
        code, said = terminal('--uninstall')
        self.assertEqual(code, 0, said)
        self.assertIn(str(self.state), said)
        code, said = terminal('--uninstall')
        self.assertEqual(code, 1, said)
        self.assertTrue(said.startswith('Bu klasörde kaldırılacak'), said)

    def test_a_folder_inside_or_around_another_vault_is_named(self):
        self.install()
        inner = self.old / 'notlar/Alt Kasa'
        inner.mkdir()
        args = ('--vault', inner, '--state', self.base / 'ic')
        for found in (self.installer(*args, '--plan'), self.installer(*args)):
            self.assertEqual(found['other_vaults']['inside'], [str(self.old)])
            self.assertIn(str(self.old), found['other_vaults']['notice'])
        outer = self.base / 'Belgeler'
        outer.mkdir()
        moved = outer / self.old.name
        os.rename(self.old, moved)
        plan = self.installer('--vault', outer, '--state', self.base / 'dis', '--plan')
        self.assertEqual(plan['other_vaults']['contains'], [str(moved)])
        self.assertIn(str(moved), plan['other_vaults']['notice'])


if __name__ == '__main__':
    unittest.main()
