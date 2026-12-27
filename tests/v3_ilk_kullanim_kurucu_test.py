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
import tempfile
import unittest
from unittest import mock

from v3_package_helpers import ROOT, build_package, inherited_env, isolated_env, run_python, snapshot

INSTALLER = ROOT / 'scripts/install_v3.py'
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
NOTE = '---\nid: deneme-notu\nkind: fact\nstatus: active\n---\nMercek kalibrasyonu sal\u0131 g\u00fcn\u00fc yap\u0131l\u0131r.\n'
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


def unguarded(installer):
    """installer.commands as every release up to 3.33.0 wrote it, without the missing-script guard."""
    def commands(argv, current=installer.commands, guard=False):
        posix, windows = current(argv, guard=True)
        head, script = windows.split(' -EncodedCommand ')
        script = re.sub(r'^if \(.*?\) \{ exit 0 \}; ', '', base64.b64decode(script).decode('utf-16le'))
        old = head + ' -EncodedCommand ' + base64.b64encode(script.encode('utf-16le')).decode()
        return posix.split(' && exec ', 1)[1].removesuffix(' ; exit 0'), old
    return commands


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-ilk-kullanim-')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / 'ev'
        self.env = inherited_env(**isolated_env(self.home), BEYIN_UPDATES_OFF='1')
        for name in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME'):
            self.env.pop(name, None)
        self.old, self.new = self.base / '\u00d6rnek Beyin', self.base / 'Yeni Ad'
        self.state = self.base / 'durum klas\u00f6r\u00fc'
        (self.old / 'notlar').mkdir(parents=True)
        (self.old / 'notlar/mercek.md').write_text(NOTE, encoding='utf-8')

    def run_script(self, script, *args, cwd=None):
        done = run_python(script, args, cwd or self.base, self.env)
        return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')

    def ok(self, script, *args, **options):
        code, out, err = self.run_script(script, *args, **options)
        self.assertEqual(code, 0, err + out)
        return json.loads(out)

    def refused(self, script, *args, **options):
        code, out, err = self.run_script(script, *args, **options)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn('"uninstalled"', out)
        return json.loads(err)['message']

    def install(self, vault=None, *args, state=True):
        return self.ok(INSTALLER, '--vault', vault or self.old, *(('--state', self.state) if state else ()), *args)

    def rename(self):
        os.rename(self.old, self.new)
        return self.new

    def call_update(self, vault, package, **options):
        """update() of the installed runtime, as beyin.py calls it, with options its command line may not have yet."""
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_update as updater\n'
                'try: print(json.dumps(updater.update(sys.argv[2], sys.argv[3], sys.argv[4], **json.loads(sys.argv[5]))))\n'
                'except ValueError as exc: sys.exit("ValueError: " + str(exc))\n')
        done = subprocess.run([sys.executable, '-c', code, str(vault / '.claude/scripts'), str(vault), str(self.state),
                               str(package), json.dumps(options)], cwd=self.base, env=self.env, capture_output=True, timeout=300)
        if done.returncode:
            raise ValueError(done.stderr.decode('utf-8', 'replace'))
        return json.loads(done.stdout)


def plain(text):
    """Turkish text as beyin.md spells it: ASCII letters, no line breaks, no quote marks of Markdown."""
    text = text.translate(str.maketrans('\u0131\u0130\u015f\u015e\u011f\u011e\u00fc\u00dc\u00f6\u00d6\u00e7\u00c7',
                                        'iIsSgGuUoOcC'))
    return ' '.join(text.replace('\n>', ' ').split())


class FirstAnswerTest(Case):
    """The first answer comes from a saved note, in the chat that installed Beyin."""

    def hook(self, session, prompt=None):
        event = {'session_id': session, 'cwd': str(self.old), 'hook_event_name': 'SessionStart'}
        if prompt is not None:
            event.update(hook_event_name='UserPromptSubmit', prompt=prompt)
        done = run_python(self.old / '.claude/scripts/beyin_v3_hook.py',
                          ['--vault', self.old, '--state', self.state, '--harness', 'codex'],
                          self.old, dict(self.env, BEYIN_V3_NO_SPAWN='1'), event)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')

    def test_the_opening_shows_what_was_written_not_how_to_fill_in_the_files(self):
        last = self.old / self.install()['companion']['directory'] / 'Last-Session.md'
        self.ok(self.old / 'beyin.py', 'sync', cwd=self.old)
        opening = self.hook('ilk')
        self.assertIn('Henüz kişiselleştirilmedi', opening)
        self.assertIn('Boş şablon.', opening)
        with last.open('a', encoding='utf-8') as note:
            note.write('\nKalan iki kutuyu Sevim alacak.\n')
        with last.with_name('Threads.md').open('a', encoding='utf-8') as note:
            note.write('- Eski vitrin\n')  # below "Closed Threads"
        self.ok(self.old / 'beyin.py', 'sync', cwd=self.old)
        for text in (opening, self.hook('ikinci')):
            self.assertNotIn('Henüz bir çalışma sonucu kaydedilmedi', text)
        self.assertIn('Kalan iki kutuyu Sevim alacak.', text)
        self.assertNotIn('Eski vitrin', text)

    def test_the_first_lesson_of_the_page_brings_the_note_in_a_new_chat(self):
        page = (ROOT / 'README.md').read_text(encoding='utf-8').split('## İlk 5 dakika', 1)[1]
        save, ask = (re.search('“([^”]+)”', line)[1] for line in page.splitlines()
                     if line.startswith(('| **Kaydet**', '| **Geri bul**')))
        self.install()
        (self.old / 'notlar/karar.md').write_text(save.partition('. ')[0], encoding='utf-8')
        self.ok(self.old / 'beyin.py', 'sync', cwd=self.old)
        self.assertIn('notlar/karar.md', self.hook('yeni', ask))

    def test_the_page_and_the_recipe_ask_for_the_same_thing(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        message = plain(readme.split('```text\n', 1)[1].split('```', 1)[0])
        request = message[message.index('Bu klasore'):]
        self.assertIn(request, plain((ROOT / 'beyin.md').read_text(encoding='utf-8')))
        self.assertIn('ayni sohbette', request)
        before = (ROOT / 'beyin.md').read_text(encoding='utf-8').split('\n## 5.', 1)[0]
        self.assertNotIn('Ardindan yeni bir istemci oturumu', before)  # it would come before the first answer

    def test_the_commands_of_the_recipe_find_the_example_with_its_source(self):
        recipe = (ROOT / 'beyin.md').read_text(encoding='utf-8')
        commands = [line for line in recipe[recipe.index('\n## 5.'):].split('```text\n', 1)[1].split('```', 1)[0].splitlines()]
        self.install()
        self.assertFalse((self.old / 'notes').exists())
        request = self.base / 'istek.json'
        request.write_text(json.dumps({'source': 'notes/ornek-piknik.md', 'text': '# \u00d6rnek not (uydurma)\n\nPiknik '
                                       'i\u00e7in \u00c7\u0131nar Park\u0131 se\u00e7ildi, \u00e7\u00fcnk\u00fc '
                                       'g\u00f6lgelik masalar\u0131 var.'}, ensure_ascii=False), encoding='utf-8')
        for line in commands:
            python, entry, *args = shlex.split(line)
            self.assertEqual((python, entry), ('<python>', 'beyin.py'))
            found = self.ok(self.old / 'beyin.py', *(str(request) if arg == 'NOTE_JSON' else arg for arg in args), cwd=self.old)
        record = next(item for item in found['records'] if item['source'] == 'notes/ornek-piknik.md')
        self.assertIn('g\u00f6lgelik masalar\u0131', record['text'])

    def test_only_a_new_identity_gets_the_first_message(self):
        installer = load(INSTALLER, 'ilk_mesaj_kurucu')

        def suggestions(vault, state):
            with installer.runtime_modules():
                companion = installer._seed_companion(vault, state)
            lines = installer.install_lines({'companion': companion}, vault)
            return sum('Beni tan\u0131mak' in line for line in lines)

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


class HookAfterRenameTest(Case):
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
                payload = json.dumps({'hook_event_name': event, 'session_id': 's', 'cwd': str(vault), 'prompt': 'merhaba'})
                done = subprocess.run(command, shell=True, input=payload.encode(), cwd=vault, env=self.env,
                                      capture_output=True, timeout=120)
                if name in (CODEX, ANTIGRAVITY):  # their command stays as it was: Codex would ask for /hooks again
                    self.assertNotEqual(done.returncode, 0)
                    continue
                self.assertEqual((done.returncode, done.stdout), (0, b''))
                if os.name != 'nt':  # PowerShell may write progress records there
                    self.assertEqual(done.stderr, b'')

    def test_a_present_hook_still_runs_and_its_exit_code_comes_back(self):
        self.install()
        (self.old / '.claude/scripts/beyin_v3_hook.py').write_text('import sys\nsys.exit(2)\n', encoding='utf-8')
        command = next(command for name, event, command in hook_commands(self.old) if (name, event) == (CLAUDE, 'Stop'))
        done = subprocess.run(command, shell=True, input=b'{}', cwd=self.old, env=self.env, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 2, done.stderr)

    def test_the_shape_is_the_global_bridges(self):
        installer, bridge = load(INSTALLER, 'ilk_installer'), load(SCRIPTS / 'beyin_v3_bridge.py', 'ilk_bridge')
        argv = [sys.executable, self.old / "o'nun kancas\u0131.py", '--vault', self.old]
        posix, windows = installer.commands(argv, guard=True)
        script = base64.b64decode(windows.split(' -EncodedCommand ')[1]).decode('utf-16le')
        name = bridge._powershell_literal(argv[1])
        own = f'if (-not [IO.File]::Exists({name})) {{ exit 0 }}; '
        self.assertTrue(script.startswith(own + '& '), script)
        if os.name == 'nt':  # same launcher and arguments, different missing-file checks
            other = bridge.shell_command(argv)
            self.assertEqual(windows.split(' -EncodedCommand ')[0], other.split(' -EncodedCommand ')[0])
            self.assertEqual(bridge.hook_arguments(other), bridge.hook_arguments(windows))
        else:
            self.assertEqual(posix, bridge.shell_command(argv))
        self.assertEqual(bridge.hook_arguments(posix), [str(value).replace('\\', '/') if os.name == 'nt' else str(value)
                                                        for value in argv])
        self.assertEqual(bridge.hook_arguments(windows), [str(value) for value in argv])

    def test_windows_bridge_runs_without_the_management_module_in_full_language(self):
        bridge = load(SCRIPTS / 'beyin_v3_bridge.py', 'windows_bridge')
        path = self.old / "Çağrı'nın [iş] klasörü" / 'beyin_v3_bridge.py'
        argv = [sys.executable, str(path), '--vault', str(self.old), '--state', str(self.state)]
        with mock.patch.object(bridge, 'os') as windows:
            windows.name, windows.environ = 'nt', os.environ
            command = bridge.shell_command(argv)
        launcher, encoded = command.split(' -EncodedCommand ')
        script = base64.b64decode(encoded).decode('utf-16le')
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

    def test_an_older_registration_is_recognised_replaced_and_rolled_back(self):
        installer = load(INSTALLER, 'ilk_installer_old_form')
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'commands', unguarded(installer)):
            installer.install(self.old, self.state, version='3.0.0')
        before = {name: (self.old / name).read_bytes() for name in (CLAUDE, CODEX, KIRO, ANTIGRAVITY)}
        self.assertFalse(any('test -f ' in command for _, _, command in hook_commands(self.old)))
        package = build_package(self.base / 'surum.zip', '9.9.9', self.env)
        updated = self.ok(self.old / 'beyin.py', '--json', 'update', '--package', package, cwd=self.old)
        # Codex and Antigravity keep their command, so they do not ask for a new approval.
        self.assertTrue(updated['trust_review_required'])
        self.assertEqual(set(updated['trust_review_files']), {CLAUDE, KIRO})
        commands = hook_commands(self.old)
        self.assertEqual(len(commands), 6 + 6 + 4 + 4)  # replaced in place, no second registration
        for name, event, command in commands:
            self.assertEqual(('if (-not [IO.File]::Exists(' if os.name == 'nt' else 'test -f ') in
                             (installer.encoded_script(command) or command), name in (CLAUDE, KIRO), (name, event))
        paths = self.ok(CLI, '--vault', self.old, '--state', self.state, '--json', 'doctor')['hook_paths']
        self.assertEqual((paths['status'], paths['checked']), ('ok', 6 + 12 + 4 + 4 if os.name != 'nt' else paths['checked']))
        self.ok(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old)
        self.assertEqual({name: (self.old / name).read_bytes() for name in before}, before)


def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]


class UpdateAfterRenameTest(Case):
    def setUp(self):
        super().setUp()
        self.install()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        self.package = build_package(self.base / 'ayni.zip', VERSION, self.env)
        self.ok(self.old / 'beyin.py', '--json', 'update', '--package', self.package, cwd=self.old)

    def update(self, vault, **options):
        return self.call_update(vault, self.package, **options)

    def test_the_same_version_does_not_hide_the_move(self):
        self.assertEqual(self.update(self.old)['status'], 'noop')
        vault = self.rename()
        before = snapshot(vault), snapshot(self.state)
        for options in ({}, {'preview': True}, {'check': True}):
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
                self.update(vault, **options)
        for args in (['update'], ['update', '--plan'], ['update', '--package', self.package]):
            with self.subTest(args=args):  # stops before it would need the network
                self.assertIn('runtime belongs to another vault', self.refused(vault / 'beyin.py', '--json', *args, cwd=vault))
        self.assertEqual((snapshot(vault), snapshot(self.state)), before)

    def test_a_rename_before_the_first_scan_is_seen_too(self):
        (self.state / 'memory.sqlite3').unlink()
        vault = self.rename()
        with self.assertRaisesRegex(ValueError, 'runtime belongs to another vault'):
            self.update(vault)

    def test_a_copy_before_the_first_scan_does_not_take_the_state_over(self):
        (self.state / 'memory.sqlite3').unlink()
        shutil.copytree(self.old, self.new, symlinks=True)
        before = snapshot(self.new), snapshot(self.state)
        with self.assertRaisesRegex(ValueError, 'still exists'):
            self.update(self.new, rebind_state=True)
        self.assertEqual((snapshot(self.new), snapshot(self.state)), before)
        shutil.rmtree(self.old)
        done = self.update(self.new, rebind_state=True)
        self.assertEqual(done['rebound'], {'from': str(self.old), 'to': str(self.new)})

    def test_what_still_names_the_old_path_is_said(self):
        (self.home / '.claude').mkdir()
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude', cwd=self.old)
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        vault = self.rename()
        steps = self.update(vault, rebind_state=True)['rebound_next']
        self.assertEqual([step.rsplit(' beyin.py ', 1)[1] for step in steps], ['kapi kur', 'yakala kur'])
        # That backup leads back to the old path, so there is no way back to it.
        with self.assertRaisesRegex(AssertionError, 'rollback refused'):
            self.ok(vault / 'beyin.py', '--json', 'rollback', cwd=vault)
        self.assertEqual(self.ok(vault / 'beyin.py', '--json', 'doctor', cwd=vault)['hook_paths']['status'], 'ok')

    def test_one_option_repairs_it_at_the_same_version(self):
        vault = self.rename()
        plan = self.update(vault, preview=True, rebind_state=True)
        self.assertEqual((plan['status'], plan['rebind']), ('plan', {'from': str(self.old), 'to': str(vault)}))
        self.assertEqual(binding(self.state), str(self.old))
        done = self.update(vault, rebind_state=True)
        self.assertEqual((done['status'], done['from_version'], done['version']), ('updated', VERSION, VERSION))
        self.assertEqual((done['rebound']['from'], done['rebound']['to']), (str(self.old), str(vault)))
        self.assertIn(CODEX, done['trust_review_files'])
        self.assertEqual(binding(self.state), str(vault))
        self.assertEqual({str(self.old) in command for _, _, command in hook_commands(vault)}, {False})
        self.assertEqual(self.update(vault)['status'], 'noop')
        found = self.ok(vault / 'beyin.py', '--json', 'doctor', cwd=vault)
        self.assertEqual(found['hook_paths']['status'], 'ok')

    def test_a_copy_is_still_refused(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = snapshot(self.new), snapshot(self.state)
        with self.assertRaisesRegex(ValueError, 'still exists'):
            self.update(self.new, rebind_state=True)
        self.assertEqual((snapshot(self.new), snapshot(self.state)), before)
        self.assertEqual(self.update(self.old)['status'], 'noop')


class InstallerAfterRenameTest(Case):
    """The normal commands name no state folder: the default one is keyed by the vault's path."""

    def setUp(self):
        super().setUp()
        self.install(state=False)
        self.state = Path(json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'])

    def test_the_install_command_names_the_move_and_the_way_out(self):
        for scanned in (False, True):  # with and without an index that records the folder
            with self.subTest(scanned=scanned):
                if scanned:
                    self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
                vault = self.rename()
                before = snapshot(vault), snapshot(self.state)
                for extra in ([], ['--plan'], ['--state', self.state]):
                    message = self.refused(INSTALLER, '--vault', vault, *extra)
                    self.assertNotIn('conflict', message)
                    self.assertIn('adı değişmiş', message)
                    self.assertIn(self.old.name, message)
                    for part in ('--vault', '--state', '--rebind-state', str(vault), str(self.state)):
                        self.assertIn(part, message)
                self.assertEqual((snapshot(vault), snapshot(self.state)), before)
                if os.name != 'nt':
                    done = subprocess.run(message.splitlines()[-1], shell=True, env=self.env, cwd=self.base,
                                          capture_output=True, timeout=300)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    again = self.install(vault, state=False)  # the plain command works from now on
                    self.assertEqual(again['status'], 'installed')
                    self.assertEqual(json.loads((vault / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'],
                                     str(self.state))
                    os.rename(vault, self.old)
                    self.install(self.old, '--state', self.state, '--rebind-state', state=False)
                else:
                    os.rename(vault, self.old)

    def test_the_old_name_alone_repairs_everything(self):
        vault = self.rename()
        os.rename(vault, self.old)
        self.assertEqual(self.install(state=False)['status'], 'installed')

    def test_uninstall_finds_the_state_the_vault_names(self):
        vault = self.rename()
        done = self.ok(INSTALLER, '--vault', vault, '--uninstall')
        self.assertEqual(done['status'], 'uninstalled')
        self.assertGreater(done['restored'], 20)
        self.assertFalse((vault / 'beyin.py').exists())
        self.assertFalse((self.state / 'v3-install.json').exists())
        self.assertEqual((vault / 'notlar/mercek.md').read_text(encoding='utf-8'), NOTE)
        self.assertIn('bulunamadı', self.refused(INSTALLER, '--vault', vault, '--uninstall'))

    def test_uninstall_without_an_installation_is_an_error(self):
        folder = self.base / 'Beyinsiz'
        folder.mkdir()
        for extra in ([], ['--state', self.base / 'yok']):
            message = self.refused(INSTALLER, '--vault', folder, *extra, '--uninstall')
            self.assertIn('bulunamadı', message)
            self.assertIn(str(folder), message)

    def test_uninstall_without_its_record_says_what_is_missing(self):
        shutil.rmtree(self.state)
        before = snapshot(self.old)
        message = self.refused(INSTALLER, '--vault', self.old, '--uninstall')
        self.assertIn('kay\u0131t bulunamad\u0131', message)
        self.assertIn(str(self.state), message)
        self.assertEqual(snapshot(self.old), before)

    def test_uninstall_of_a_copy_leaves_the_original_its_record(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = snapshot(self.old), snapshot(self.new), snapshot(self.state)
        self.assertIn(str(self.old), self.refused(INSTALLER, '--vault', self.new, '--uninstall'))
        self.assertEqual((snapshot(self.old), snapshot(self.new), snapshot(self.state)), before)


class UninstallTest(Case):
    def uninstall(self, *args):
        return self.ok(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall', *args)

    def test_kapi_goes_too_and_the_result_says_what_stays(self):
        self.install()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        (self.home / '.claude').mkdir()
        (self.home / '.codex').mkdir()
        (self.home / '.claude/settings.json').write_text('{"model": "opus"}\n', encoding='utf-8')
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex', cwd=self.old)
        project = self.base / 'proje'
        project.mkdir()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'bridge', '--harness', 'opencode', '--install',
                '--project-root', project)
        skills = [self.home / '.claude/skills/beyin-bagla/SKILL.md', self.home / '.agents/skills/beyin-bagla/SKILL.md']
        self.assertTrue(all(path.is_file() for path in skills))
        with (self.old / 'AGENTS.md').open('a', encoding='utf-8') as out:
            out.write('\nK\u0131sa cevap ver.\n')
        for name in ('beyin.py', '.claude/scripts/beyin_v3_web.py', 'CLAUDE.md'):
            (self.old / name).unlink()  # deleted by hand: nothing is left to do for them
        done = self.uninstall()
        self.assertEqual(sorted(done['already_gone']), ['.claude/scripts/beyin_v3_web.py', 'CLAUDE.md', 'beyin.py'])
        self.assertEqual((sorted(done['kapi']['hooks']), done['kapi']['kept']), (['claude', 'codex'], []))
        self.assertFalse(any(path.exists() for path in skills))
        self.assertEqual(json.loads((self.home / '.claude/settings.json').read_text(encoding='utf-8')), {'model': 'opus'})
        self.assertFalse((self.home / '.codex/hooks.json').exists())  # only Kap\u0131 had written it
        said = '\n'.join(done['remaining'])
        for part in (str(self.old), str(self.state), 'kopyas\u0131 var', 'AGENTS.md', '--harness opencode --uninstall'):
            self.assertIn(part, said)
        # Only the user's own things are left in the vault, no empty tool folder.
        self.assertEqual(sorted(path.name for path in self.old.iterdir()),
                         sorted(['AGENTS.md', 'notlar', '\U0001f4cb Templates', '\U0001f52e 850-Companion']))
        self.assertEqual((self.old / 'AGENTS.md').read_text(encoding='utf-8').strip(), 'K\u0131sa cevap ver.')

    def test_an_installed_yakala_stops_it_before_any_change(self):
        self.install()
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        before = snapshot(self.old), snapshot(self.state)
        self.assertIn('beyin.py yakala kaldir', self.refused(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall'))
        (self.old / 'beyin.py').unlink()
        message = self.refused(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall')
        self.assertIn('beyin_v3_yakala.py', message)
        after = snapshot(self.old), snapshot(self.state)
        before[0].pop('beyin.py')
        self.assertEqual(after, before)

    def test_a_folder_with_something_of_the_users_stays(self):
        self.install()
        kept = [self.old / '.codex/prompts/benim.md', self.old / '.beyin-note-write/backups/yedek.json']
        for path in kept:
            path.parent.mkdir(parents=True)
            path.write_text('benim', encoding='utf-8')
        said = '\n'.join(self.uninstall()['remaining'])
        self.assertTrue(all(path.read_text(encoding='utf-8') == 'benim' for path in kept))
        self.assertIn('.beyin-note-write', said)
        self.assertFalse((self.old / '.pi').exists())


class ChangedTextTest(Case):
    """One changed sentence inside Beyin's own text used to stop every way on."""

    def setUp(self):
        super().setUp()
        self.install()
        self.router, self.skill = self.old / 'AGENTS.md', self.old / '.agents/skills/beyin/SKILL.md'
        self.clean = self.router.read_text(encoding='utf-8'), self.skill.read_text(encoding='utf-8')
        self.edited = (self.clean[0].replace('Bilmedi\u011fin ge\u00e7mi\u015fi', 'Bilmedi\u011fin hi\u00e7bir ge\u00e7mi\u015fi') +
                       '\nBenim kural\u0131m.\n', self.clean[1].replace('\n\n', '\n\nKendi sat\u0131r\u0131m.\n\n', 1))
        self.assertTrue(self.edited[0].replace('\nBenim kural\u0131m.\n', '') != self.clean[0] and self.edited[1] != self.clean[1])
        self.router.write_text(self.edited[0], encoding='utf-8')
        self.skill.write_text(self.edited[1], encoding='utf-8')

    def copies(self, done):
        folder = Path(done['restored_changed']['folder'])
        self.assertTrue(folder.is_relative_to(self.state))
        self.assertEqual(done['restored_changed']['files'], ['.agents/skills/beyin/SKILL.md', 'AGENTS.md'])
        self.assertEqual((folder / 'AGENTS.md').read_text(encoding='utf-8'), self.edited[0])
        self.assertEqual((folder / '.agents/skills/beyin/SKILL.md').read_text(encoding='utf-8'), self.edited[1])

    def test_install_stops_by_default_and_names_the_way_out(self):
        before = snapshot(self.old), snapshot(self.state)
        for extra in ([], ['--plan'], ['--uninstall']):
            message = self.refused(INSTALLER, '--vault', self.old, '--state', self.state, *extra)
            self.assertIn('managed file changed', message)
            self.assertIn('--restore-changed', message)
        plan = self.install(None, '--plan', '--restore-changed')
        self.assertEqual(plan['restore_changed'], ['.agents/skills/beyin/SKILL.md', 'AGENTS.md'])
        self.assertEqual((snapshot(self.old), snapshot(self.state)), before)
        done = self.install(None, '--restore-changed')
        self.copies(done)
        self.assertEqual(self.skill.read_text(encoding='utf-8'), self.clean[1])
        self.assertEqual(self.router.read_text(encoding='utf-8'), self.clean[0] + '\nBenim kural\u0131m.\n')
        self.assertNotIn('restored_changed', self.install())

    def test_uninstall_takes_the_changed_text_out_and_keeps_the_copy(self):
        self.copies(self.ok(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall', '--restore-changed'))
        self.assertEqual(self.router.read_text(encoding='utf-8').strip(), 'Benim kural\u0131m.')
        self.assertFalse(self.skill.exists())

    def test_uninstall_does_not_offer_a_flag_that_cannot_help(self):
        self.ok(INSTALLER, '--vault', self.old, '--state', self.state, '--restore-changed')
        settings = self.old / '.claude/settings.local.json'
        clean = settings.read_bytes()
        settings.write_text('{"env": {"A": "1",}}', encoding='utf-8')
        for extra in ([], ['--restore-changed']):
            message = self.refused(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall', *extra)
            self.assertNotIn('--restore-changed', message)
            self.assertIn('kaldırmayı yeniden çalıştır', message)
        settings.write_bytes(clean)
        self.ok(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall')

    def test_update_does_it_at_the_same_version_and_doctor_names_the_lines(self):
        rows = {row['path']: row for row in
                self.ok(self.old / 'beyin.py', '--json', 'doctor', cwd=self.old)['katman']['degisen_yonetilen']}
        line = self.edited[0].split('\n').index(next(row for row in self.edited[0].split('\n') if 'hi\u00e7bir ge\u00e7mi\u015fi' in row)) + 1
        self.assertIn('de\u011fi\u015fen sat\u0131rlar: ' + str(line) + '. ', rows['AGENTS.md']['hint'])
        self.assertIn('beyin-v3:end', rows['AGENTS.md']['hint'])
        package = build_package(self.base / 'ayni.zip', VERSION, self.env)
        self.assertEqual(self.call_update(self.old, package)['status'], 'noop')
        lost = self.old / '.pi/extensions/beyin-v3.ts'
        lost.unlink()
        plan = self.call_update(self.old, package, preview=True, restore_changed=True)
        self.assertEqual((plan['restore_changed'], plan['restored_deleted']),
                         (['.agents/skills/beyin/SKILL.md', 'AGENTS.md'], ['.pi/extensions/beyin-v3.ts']))
        done = self.call_update(self.old, package, restore_changed=True)
        self.copies(done)
        self.assertEqual(done['restored_changed']['put_back'], ['.pi/extensions/beyin-v3.ts'])
        self.assertTrue(lost.is_file())
        self.assertEqual(self.ok(self.old / 'beyin.py', '--json', 'doctor', cwd=self.old)['katman']['degisen_yonetilen'], [])

    def test_the_block_says_where_own_rules_go(self):
        block = self.clean[0].split('<!-- beyin-v3:start -->\n', 1)[1]
        self.assertRegex(block.split('\n', 1)[0], 'beyin-v3:end sat\u0131r\u0131n\u0131n alt\u0131na')


class RollbackTest(Case):
    """Normal use between an install or update and the rollback: a permission, a rule, an own hook."""

    MINE = {'hooks': [{'type': 'command', 'command': 'benim-kancam'}]}

    def use(self):
        for name in (CLAUDE, CODEX):
            path = self.old / name
            data = json.loads(path.read_text(encoding='utf-8'))
            data['permissions'] = {'allow': ['Bash(ls)']}
            data['hooks']['Stop'].append(self.MINE)
            data['hooks']['Notification'] = [self.MINE]
            path.write_text(json.dumps(data), encoding='utf-8')
        for name, text in (('AGENTS.md', '\nBenim kural\u0131m.\n'), ('CLAUDE.md', '\nK\u0131sa yaz.\n'),
                           ('.codex/config.toml', '\n[tui]\ntheme = "dark"\n')):
            with (self.old / name).open('a', encoding='utf-8') as out:
                out.write(text)

    def rollback(self):
        return self.ok(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old)

    def test_a_first_install_goes_back_and_the_additions_stay(self):
        self.install()
        self.use()
        (self.home / '.claude').mkdir()
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude', cwd=self.old)
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        before = snapshot(self.old)
        self.assertIn('beyin.py yakala kaldir', self.refused(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old))
        self.assertEqual(snapshot(self.old), before)
        (self.state / 'yakala.json').unlink()
        done = self.rollback()
        self.assertEqual((done['status'], done['kapi']['hooks']), ('uninstalled', ['claude']))
        self.assertFalse((self.home / '.claude/skills/beyin-bagla').exists())
        self.assertEqual(done['kept_user_text'], ['.claude/settings.local.json', '.codex/config.toml', '.codex/hooks.json',
                                                  'AGENTS.md', 'CLAUDE.md'])
        for name in (CLAUDE, CODEX):
            self.assertEqual(json.loads((self.old / name).read_text(encoding='utf-8')),
                             {'permissions': {'allow': ['Bash(ls)']}, 'hooks': {'Stop': [self.MINE], 'Notification': [self.MINE]}})
        self.assertEqual((self.old / 'AGENTS.md').read_text(encoding='utf-8').strip(), 'Benim kural\u0131m.')
        self.assertEqual((self.old / '.codex/config.toml').read_text(encoding='utf-8').strip(), '[tui]\ntheme = "dark"')
        self.assertFalse((self.old / 'beyin.py').exists())

    def test_an_update_goes_back_to_the_older_hooks_and_block(self):
        installer = load(INSTALLER, 'ilk_installer_rollback')
        older = '## V3 eski blok'
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'commands', unguarded(installer)):
            installer.install(self.old, self.state, version='3.0.0')
        commands = hook_commands(self.old)
        router = self.old / 'AGENTS.md'
        text = router.read_text(encoding='utf-8').replace('## V3 companion', older)
        router.write_text(text, encoding='utf-8')
        record = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        record['files']['AGENTS.md'].update(installed_content=base64.b64encode(text.encode()).decode(),
                                            installed_hash=hashlib.sha256(text.encode()).hexdigest())
        (self.state / 'v3-install.json').write_text(json.dumps(record), encoding='utf-8')
        package = build_package(self.base / 'surum.zip', '9.9.9', self.env)
        self.ok(self.old / 'beyin.py', '--json', 'update', '--package', package, cwd=self.old)
        self.assertNotIn(older, router.read_text(encoding='utf-8'))
        self.use()
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        back = hook_commands(self.old)
        self.assertEqual(sorted(row for row in back if row[2] != 'benim-kancam'), sorted(commands))
        self.assertEqual(sum(row[2] == 'benim-kancam' for row in back), 4)
        self.assertEqual(router.read_text(encoding='utf-8'), text + '\nBenim kural\u0131m.\n')
        self.assertIn('Bash(ls)', (self.old / CLAUDE).read_text(encoding='utf-8'))

    def test_a_repeated_install_goes_back_without_touching_the_additions(self):
        self.install()
        self.install()
        self.use()
        names = (CLAUDE, CODEX, 'AGENTS.md', 'CLAUDE.md', '.codex/config.toml')
        before = [(self.old / name).read_bytes() for name in names]
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        self.assertEqual([(self.old / name).read_bytes() for name in names], before)

    def test_a_change_inside_beyins_own_part_still_stops_it(self):
        self.install()
        router = self.old / 'AGENTS.md'
        router.write_text(router.read_text(encoding='utf-8').replace('## V3 companion', '## Benim'), encoding='utf-8')
        before = snapshot(self.old), snapshot(self.state)
        self.assertIn('rollback conflict: changed managed file AGENTS.md',
                      self.refused(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old))
        self.assertEqual((snapshot(self.old), snapshot(self.state)), before)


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
        self.install(None, '--launcher-default', 'claude', '--launcher-add-path')

    def launcher(self, vault, *args):
        return self.run_script(vault / 'beyin.py', 'launcher', *args, cwd=vault)

    def opens(self):
        done = subprocess.run([str(self.command)], env=self.env, cwd=self.base, capture_output=True, timeout=120)
        return done.returncode, done.stdout.decode('utf-8').strip()

    def test_repair_takes_over_a_vault_that_is_gone(self):
        self.assertEqual(self.opens(), (0, str(self.old)))
        profile = (self.home / '.zshrc').read_bytes()
        vault = self.rename()
        code, out, _ = self.launcher(vault, 'status')
        self.assertEqual((code, json.loads(out)['vault_missing']), (0, True))
        self.assertIn('launcher repair', json.loads(out)['hint'])
        self.assertNotEqual(self.launcher(vault, 'configure', '--default', 'claude')[0], 0)
        self.assertEqual(self.launcher(vault, 'repair')[0], 0)
        self.assertEqual(self.opens(), (0, str(vault)))
        self.assertEqual((self.home / '.zshrc').read_bytes(), profile)
        code, out, _ = self.launcher(vault, 'status')
        self.assertEqual((json.loads(out)['vault'], 'vault_missing' in json.loads(out)), (str(vault), False))

    def test_an_interrupted_takeover_can_be_repeated(self):
        vault = self.rename()
        settings = self.config.read_bytes()
        self.assertEqual(self.launcher(vault, 'repair')[0], 0)
        self.config.write_bytes(settings)  # stopped after the command, before its settings
        self.assertEqual(self.launcher(vault, 'repair')[0], 0)
        self.assertEqual(self.opens(), (0, str(vault)))
        self.config.write_bytes(settings)
        self.command.write_bytes(b'#!/bin/sh\n# benim\n')
        self.assertNotEqual(self.launcher(vault, 'repair')[0], 0)
        self.assertEqual(self.command.read_bytes(), b'#!/bin/sh\n# benim\n')

    def test_uninstall_and_a_second_vault(self):
        other = self.base / 'Ba\u015fka Kasa'
        other.mkdir()
        self.ok(INSTALLER, '--vault', other, '--state', self.base / 'baska-durum')
        code, _, err = self.launcher(other, 'install', '--default', 'claude')
        self.assertNotEqual(code, 0)  # the recorded vault is still there
        self.assertIn(str(self.old), err)
        vault = self.rename()
        self.assertEqual(self.launcher(other, 'install', '--default', 'claude')[0], 0)
        self.assertEqual(self.opens(), (0, str(other)))
        self.assertNotEqual(self.launcher(vault, 'uninstall')[0], 0)
        os.rename(other, self.base / 'gitti')
        self.assertEqual(self.launcher(vault, 'uninstall')[0], 0)
        self.assertFalse(self.command.exists() or self.config.exists())

    def test_rebind_and_uninstall_of_a_renamed_vault_take_the_command_along(self):
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        vault = self.rename()
        done = self.install(vault, '--rebind-state')
        self.assertEqual(done['launcher']['command'], str(self.command))
        self.assertEqual(self.opens(), (0, str(vault)))
        os.rename(vault, self.old)
        self.ok(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall')
        self.assertFalse(self.command.exists() or self.config.exists())

    def test_the_same_folder_under_another_spelling_is_not_another_vault(self):
        # A volume that ignores letter case still finds the recorded path; a link stands in for that here.
        vault = self.rename()
        os.symlink(vault, self.old)
        code, _, err = self.launcher(vault, 'repair')
        self.assertEqual(code, 0, err)
        self.config.write_text(self.config.read_text(encoding='utf-8').replace(json.dumps(str(vault)), json.dumps(str(self.old))),
                               encoding='utf-8')
        self.ok(INSTALLER, '--vault', vault, '--uninstall')
        self.assertFalse(self.command.exists() or self.config.exists())

    def test_a_rollback_that_removes_beyin_takes_the_command_along(self):
        done = self.ok(self.old / 'beyin.py', '--json', 'rollback', cwd=self.old)
        self.assertEqual(done['status'], 'uninstalled')
        self.assertFalse(self.command.exists() or self.config.exists())

    def test_a_client_that_is_not_there_is_said_before_the_profile_changes(self):
        self.assertEqual(self.launcher(self.old, 'uninstall')[0], 0)
        self.assertFalse((self.home / '.zshrc').exists())
        (self.home / '.zshrc').mkdir()  # the profile step fails, so what was said came first
        code, _, err = self.launcher(self.old, 'install', '--default', 'codex', '--add-path')
        self.assertNotEqual(code, 0)
        self.assertIn('codex bu terminalin PATH', err.splitlines()[0])


class ShortcutTest(Case):
    def test_the_shortcut_works_after_a_rename(self):
        launchers = load(SCRIPTS / 'beyin_v3_launchers.py', 'ilk_launchers')
        entry = "import json, sys\nfrom pathlib import Path\nPath(__file__).with_name('oldu.json').write_text(json.dumps(sys.argv[1:]))\nsys.exit(23)\n"
        for name, body in launchers.plan_launchers(self.old, self.state).items():
            (self.old / name).write_bytes(body)
        (self.old / 'beyin.py').write_text(entry, encoding='utf-8')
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
        launchers = load(SCRIPTS / 'beyin_v3_launchers.py', 'ilk_launchers_windows')
        python, shell = 'C:\\Python314\\python.exe', 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
        tail = b'\r\nset "BEYIN_UPDATE_EXIT=%errorlevel%"\r\npause\r\nexit /b %BEYIN_UPDATE_EXIT%\r\n'
        for vault in ('C:\\Users\\Ay\u015fe\\Documents\\\u0130kinci Beyin', 'C:\\Users\\ali\\Kasa', 'D:\\K'):
            with self.subTest(vault=vault):
                entry = vault + '\\beyin.py'
                script = "& '" + python + "' '" + entry + "' 'update'; exit $LASTEXITCODE"
                old = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n"' + shell + '" -NoProfile -NonInteractive -EncodedCommand ' +
                       base64.b64encode(script.encode('utf-16le')).decode()).encode()
                body = launchers.windows_shortcut(entry, python, shell)
                self.assertEqual(body[len(old):], tail)
                found = base64.b64decode(body[:len(old)].split(b'-EncodedCommand ')[1].strip()).decode('utf-16le')
                if vault == 'D:\\K':
                    self.assertEqual(body, old + tail)  # no room: the older form stays
                else:
                    self.assertIn(b'set "K=%~dp0"\r\n', body)
                    self.assertEqual(found, "& '" + python + "' ($env:K+'beyin.py') update; exit $LASTEXITCODE")

    @unittest.skipIf(os.name == 'nt', 'POSIX desktops only')
    def test_the_linux_desktop_entry_finds_the_script_beside_it(self):
        launchers = load(SCRIPTS / 'beyin_v3_launchers.py', 'ilk_launchers_linux')
        with mock.patch.object(launchers.sys, 'platform', 'linux'):
            plans = launchers.plan_launchers(self.old, self.state)
        row = next(row for row in plans['Beyni G\u00fcncelle.desktop'].decode('utf-8').splitlines() if row.startswith('Exec='))
        value = row[5:].replace('\\\\', '\\')  # the string escapes, then the quoted arguments
        words = [re.sub(r'\\(["`$\\])', r'\1', quoted) if quoted else plain for quoted, plain in
                 re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', value)]
        self.assertEqual((words[:2], words[-1]), (['/bin/sh', '-c'], '%k'))
        name = 'Beyni G\u00fcncelle.sh'
        (self.old / name).write_text('#!/bin/sh\necho "$0"\n', encoding='utf-8')
        for vault, location in ((self.old, ''), (self.old, str(self.old / 'x.desktop')), (self.new, str(self.new / 'x.desktop'))):
            if vault == self.new:
                self.rename()
            done = subprocess.run([*words[:-1], location], cwd=self.base, env=self.env, capture_output=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.decode('utf-8').strip()), (0, str(vault / name)), done.stderr)


class FirstMessagesTest(Case):
    """What a new user reads: the wrong Python, a folder that is not there, the result, a wrong folder."""

    def test_an_old_python_is_named_before_anything_is_loaded(self):
        # The real 3.9 runs the file where there is one (macOS); elsewhere the version is only pretended.
        old = Path('/usr/bin/python3')
        code = ('import sys; sys.version_info = (3, 9, 6); sys.argv = sys.argv[1:]; source = open(sys.argv[0], encoding="utf-8").read(); '
                'exec(compile(source, sys.argv[0], "exec"), {"__name__": "__main__", "__file__": sys.argv[0]})')
        commands = [[sys.executable, '-c', code]]
        if sys.platform == 'darwin' and old.exists():
            found = subprocess.run([str(old), '-c', 'import sys; print(sys.version_info < (3, 11))'], capture_output=True, timeout=60)
            if found.stdout.strip() == b'True':
                commands.append([str(old)])
        for command in commands:
            done = subprocess.run([*command, str(INSTALLER), '--vault', str(self.old)], cwd=self.base, env=self.env,
                                  capture_output=True, timeout=60)
            said = done.stderr.decode('utf-8')
            self.assertEqual((done.returncode, done.stdout), (1, b''), said)
            self.assertIn('Beyin i\u00e7in Python 3.11+ gerekir', said)
            self.assertNotIn('Traceback', said)
            self.assertIn('install_v3.py', said)

    def test_a_missing_folder_is_named_and_a_quoted_home_is_expanded(self):
        message = self.refused(INSTALLER, '--vault', self.base / 'Yok')
        self.assertIn(str(self.base / 'Yok'), message)
        self.assertIn('mkdir', message)
        self.assertFalse((self.base / 'Yok').exists())
        self.assertIn(str(self.home / 'Kasam'), self.refused(INSTALLER, '--vault', '~/Kasam'))
        self.assertIn(str(self.old / 'notlar/mercek.md'), self.refused(INSTALLER, '--vault', self.old / 'notlar/mercek.md'))
        self.assertIn('kasan\u0131n i\u00e7inde', self.refused(INSTALLER, '--vault', self.old, '--state', self.old / 'durum'))
        (self.home / 'Kasam').mkdir()
        self.ok(INSTALLER, '--vault', '~/Kasam', '--state', '~/durum')
        self.assertTrue((self.home / 'Kasam/beyin.py').is_file() and (self.home / 'durum/v3-install.json').is_file())
        self.assertFalse((self.base / '~').exists())

    def test_the_result_names_folders_that_are_not_searched_and_the_companion(self):
        for name in ('Finans', 'Personal-Finance'):
            (self.old / name).mkdir()
        done = self.install()
        plan = self.install(None, '--plan')
        self.assertEqual(done['index_scope'], plan['index_scope'])
        self.assertEqual(done['index_scope']['skipped'], ['Finans'])
        self.assertEqual(done['companion']['directory'], '\U0001f52e 850-Companion')
        self.assertTrue((self.old / done['companion']['directory']).is_dir())
        self.assertNotIn('other_vaults', done)

    @unittest.skipIf(os.name == 'nt', 'a pseudo terminal is POSIX only')
    def test_a_terminal_gets_sentences_and_a_pipe_gets_json(self):
        import pty
        (self.old / 'Finans').mkdir()
        def terminal(*args):
            master, slave = pty.openpty()
            process = subprocess.Popen([sys.executable, str(INSTALLER), '--vault', str(self.old), '--state', str(self.state), *args],
                                       cwd=self.base, env=self.env, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave)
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
        for part in ('Beyin kuruldu: ' + str(self.old), 'Aranmayan klas\u00f6rler: Finans', '/hooks', 'Settings > Hooks', 'uygulamada a\u00e7'):
            self.assertIn(part, said)
        code, said = terminal('--uninstall')
        self.assertEqual(code, 0, said)
        self.assertIn(str(self.state), said)
        code, said = terminal('--uninstall')
        self.assertEqual(code, 1, said)
        self.assertTrue(said.startswith('Bu klas\u00f6rde kald\u0131r\u0131lacak'), said)

    def test_a_folder_inside_or_around_another_vault_is_named(self):
        self.install()
        inner = self.old / 'notlar/Alt Kasa'
        inner.mkdir()
        plan = self.ok(INSTALLER, '--vault', inner, '--state', self.base / 'ic', '--plan')
        self.assertEqual(plan['other_vaults']['inside'], [str(self.old)])
        self.assertIn(str(self.old), plan['other_vaults']['notice'])
        self.assertEqual(self.ok(INSTALLER, '--vault', inner, '--state', self.base / 'ic')['other_vaults']['inside'], [str(self.old)])
        outer = self.base / 'Belgeler'
        outer.mkdir()
        moved = outer / self.old.name
        os.rename(self.old, moved)
        plan = self.ok(INSTALLER, '--vault', outer, '--state', self.base / 'dis', '--plan')
        self.assertEqual(plan['other_vaults']['contains'], [str(moved)])
        self.assertIn(str(moved), plan['other_vaults']['notice'])


if __name__ == '__main__':
    unittest.main()
