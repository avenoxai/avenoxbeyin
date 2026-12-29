"""Installation, moving, repair and removal in a synthetic home."""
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
from v3_in_process import beyin_here, install_here, run_here
import unicodedata
from v3_package_helpers import INSTALLER, ROOT, ScratchDirectory, build_package, inherited_env, isolated_env, py_launcher, run_installer, run_python, snapshot
SCRIPTS = ROOT / 'template/.claude/scripts'
CLI = ROOT / 'scripts/beyin_v3.py'
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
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

def hook_commands(vault):
    """[(file, event, command)] for every handler Beyin registered in the vault."""
    found = []
    for name in (CLAUDE, CODEX, ANTIGRAVITY):
        data = json.loads((vault / name).read_text(encoding='utf-8'))
        for event, groups in data['beyin-v3' if name == ANTIGRAVITY else 'hooks'].items():
            for group in groups: found += [(name, event, handler['command']) for handler in group.get('hooks', [group])]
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
        self.base = Path(self.enterContext(ScratchDirectory())).resolve()
        self.home = self.base / 'ev'
        self.env = dict(isolated_env(self.home), BEYIN_UPDATES_OFF='1')
        self.old, self.new = self.base / 'Örnek Beyin', self.base / 'Yeni Ad'
        self.state = self.base / 'durum klasörü'
        (self.old / 'notlar').mkdir(parents=True)
        (self.old / 'notlar/mercek.md').write_text(NOTE, encoding='utf-8')
    def run_script(self, script, *args):
        if script.name == 'beyin.py': done = beyin_here(script.parent, self.env, *args)
        else: done = run_here(script, args, self.base, self.env)
        return done.returncode, done.stdout.decode('utf-8'), done.stderr.decode('utf-8')
    def ok(self, script, *args):
        code, out, err = self.run_script(script, *args)
        self.assertEqual(code, 0, err + out)
        return json.loads(out)
    def refused(self, script, *args):
        code, out, err = self.run_script(script, *args)
        self.assertNotEqual(code, 0, out)
        self.assertNotIn('"uninstalled"', out)
        return json.loads(err)['message']
    def install(self, vault=None, *args, state=True):
        if not state: return self.ok(INSTALLER, '--vault', vault or self.old, *args)
        done = install_here(vault or self.old, self.state, self.env, *args, cwd=self.base)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)
    def rename(self):
        os.rename(self.old, self.new)
        return self.new
    def update(self, vault, *args):
        return self.ok(vault / 'beyin.py', '--json', 'update', '--package', self.package, *args)

class FirstAnswerTest(Case):
    def hook(self, session, prompt=None):
        event = {'session_id': session, 'cwd': str(self.old), 'hook_event_name': 'SessionStart'}
        if prompt is not None: event.update(hook_event_name='UserPromptSubmit', prompt=prompt)
        done = run_here(self.old / '.claude/scripts/beyin_v3_hook.py',
                        ['--vault', self.old, '--state', self.state, '--harness', 'codex'],
                        self.old, dict(self.env, BEYIN_V3_NO_SPAWN='1'), event)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout).get('hookSpecificOutput', {}).get('additionalContext', '')
    def test_the_opening_shows_what_was_written_not_how_to_fill_in_the_files(self):
        last = self.old / self.install()['companion']['directory'] / 'Last-Session.md'
        self.ok(self.old / 'beyin.py', 'sync')
        opening = self.hook('ilk')
        for s in ('Henüz kişiselleştirilmedi', 'Boş şablon.'): self.assertIn(s, opening)
        with last.open('a', encoding='utf-8') as note: note.write('\nKalan iki kutuyu Sevim alacak.\n')
        with last.with_name('Threads.md').open('a', encoding='utf-8') as note:
            note.write('- Eski vitrin\n')  # below "Closed Threads"
        self.ok(self.old / 'beyin.py', 'sync')
        for text in (opening, self.hook('ikinci')): self.assertNotIn('Henüz bir çalışma sonucu kaydedilmedi', text)
        self.assertIn('Kalan iki kutuyu Sevim alacak.', text)
        self.assertNotIn('Eski vitrin', text)
    def test_the_first_lesson_of_the_page_brings_the_note_in_a_new_chat(self):
        page = (ROOT / 'README.md').read_text(encoding='utf-8').split('## İlk 5 dakika', 1)[1]
        save, ask = (re.search('“([^”]+)”', line)[1] for line in page.splitlines()
                     if line.startswith(('| **Kaydet**', '| **Geri bul**')))
        self.install()
        (self.old / 'notlar/karar.md').write_text(save.partition('. ')[0], encoding='utf-8')
        self.ok(self.old / 'beyin.py', 'sync')
        self.assertIn('notlar/karar.md', self.hook('yeni', ask))
    def test_the_commands_of_the_recipe_find_the_example_with_its_source(self):
        recipe = (ROOT / 'beyin.md').read_text(encoding='utf-8')
        commands = recipe[recipe.index('\n## 5.'):].split('```text\n', 1)[1].split('```', 1)[0].splitlines()
        self.install()
        self.assertFalse((self.old / 'notes').exists())
        request = self.base / 'istek.json'
        request.write_text(json.dumps({'source': 'notes/ornek-piknik.md', 'text': '# Örnek not (uydurma)\n\nPiknik '
                                       'için Çınar Parkı seçildi, çünkü '
                                       'gölgelik masaları var.'}, ensure_ascii=False), encoding='utf-8')
        for line in commands:
            python, entry, *args = shlex.split(line)
            self.assertEqual((python, entry), ('<python>', 'beyin.py'))
            found = self.ok(self.old / 'beyin.py', *(str(request) if arg == 'NOTE_JSON' else arg for arg in args))
        record = next(item for item in found['records'] if item['source'] == 'notes/ornek-piknik.md')
        self.assertIn('gölgelik masaları', record['text'])
    def test_only_a_new_identity_gets_the_first_message(self):
        installer = load(INSTALLER, 'ilk_mesaj_kurucu')
        def suggestions(vault, state):
            with installer.runtime_modules(): companion = installer._seed_companion(vault, state)
            lines = installer.install_lines({'companion': companion}, vault)
            return sum('Beni tanımak' in line for line in lines)
        self.assertEqual((suggestions(self.old, self.state), suggestions(self.old, self.state)), (1, 0))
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
        if os.name != 'nt': return
        path.parent.mkdir()
        path.write_text('import json, sys\nprint(json.dumps(sys.argv))\nsys.exit(7)\n', encoding='utf-8')
        for setup in ('function Test-Path { exit 91 }; ',
                      '$ExecutionContext.SessionState.LanguageMode = "ConstrainedLanguage"; '):
            code = base64.b64encode((setup + script).encode('utf-16le')).decode()
            # Without PATHEXT, which cmd.exe would add, PowerShell opens python.exe as a document and does not wait.
            done = subprocess.run(launcher + ' -EncodedCommand ' + code, capture_output=True, env=inherited_env(**self.env), timeout=120)
            self.assertEqual(done.returncode, 7, done.stderr)
            self.assertEqual(json.loads(done.stdout), argv[1:])

def binding(state):
    with closing(sqlite3.connect(Path(state) / 'memory.sqlite3')) as db:
        return db.execute("SELECT value FROM metadata WHERE key='vault_root'").fetchone()[0]

class UpdateAfterRenameTest(Case):
    def setUp(self):
        super().setUp()
        self.install()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        self.package = build_package(self.base / 'ayni.zip', VERSION, self.env)
    def test_the_same_version_does_not_hide_the_move(self):
        self.assertEqual(self.update(self.old)['status'], 'noop')
        vault = self.rename()
        before = snapshot(vault), snapshot(self.state)
        for extra in ([], ['--plan'], ['--package', self.package], ['--check', '--package', self.package]):
            with self.subTest(args=extra):
                message = self.refused(vault / 'beyin.py', '--json', 'update', *extra)
                self.assertIn('runtime belongs to another vault', message)
        self.assertEqual((snapshot(vault), snapshot(self.state)), before)
    def test_a_copy_before_and_after_the_first_scan_does_not_take_the_state(self):
        for indexed in (True, False):
            if not indexed: (self.state / 'memory.sqlite3').unlink()
            shutil.copytree(self.old, self.new, symlinks=True)
            before = snapshot(self.new), snapshot(self.state)
            error = self.refused(self.new / 'beyin.py', '--json', 'update', '--package', self.package, '--rebind-state')
            self.assertIn('still exists', error)
            self.assertEqual((snapshot(self.new), snapshot(self.state)), before)
            if indexed:
                self.assertEqual(self.update(self.old)['status'], 'noop')
                shutil.rmtree(self.new)
        shutil.rmtree(self.old)
        self.assertIn('runtime belongs to another vault',
                      self.refused(self.new / 'beyin.py', '--json', 'update', '--package', self.package))
        done = self.update(self.new, '--rebind-state')
        self.assertEqual(done['rebound'], {'from': str(self.old), 'to': str(self.new)})
    def test_repair_reports_external_references_and_refuses_rollback_to_old_path(self):
        (self.home / '.claude').mkdir()
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude')
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        vault = self.rename()
        plan = self.update(vault, '--plan', '--rebind-state')
        self.assertEqual((plan['status'], plan['rebind']), ('plan', {'from': str(self.old), 'to': str(vault)}))
        self.assertEqual(binding(self.state), str(self.old))
        done = self.update(vault, '--rebind-state')
        steps = done['rebound_next']
        self.assertEqual([step.rsplit(' beyin.py ', 1)[1] for step in steps], ['kapi kur', 'yakala kur'])
        self.assertIn('rollback refused', self.refused(vault / 'beyin.py', '--json', 'rollback'))
        self.assertEqual((done['status'], done['from_version'], done['version']), ('updated', VERSION, VERSION))
        self.assertEqual((done['rebound']['from'], done['rebound']['to']), (str(self.old), str(vault)))
        self.assertIn(CODEX, done['trust_review_files'])
        self.assertEqual(binding(self.state), str(vault))
        self.assertEqual({str(self.old) in command for _, _, command in hook_commands(vault)}, {False})
        self.assertEqual(self.update(vault)['status'], 'noop')
        found = self.ok(vault / 'beyin.py', '--json', 'doctor')
        self.assertEqual(found['hook_paths']['status'], 'ok')

class InstallerAfterRenameTest(Case):
    def setUp(self):
        super().setUp()
        self.install(state=False)
        self.state = Path(json.loads((self.old / '.beyin-runtime.json').read_text(encoding='utf-8'))['state'])
    def test_the_install_command_names_the_move_and_the_way_out(self):
        for scanned in (False, True):  # with and without an index that records the folder
            with self.subTest(scanned=scanned):
                if scanned: self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
                vault = self.rename()
                before = snapshot(vault), snapshot(self.state)
                for extra in ([], ['--plan'], ['--state', self.state]):
                    message = self.refused(INSTALLER, '--vault', vault, *extra)
                    self.assertNotIn('conflict', message)
                    for s in ('adı değişmiş', self.old.name): self.assertIn(s, message)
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
                else: os.rename(vault, self.old)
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
            for s in ('bulunamadı', str(folder)): self.assertIn(s, message)
    def test_uninstall_without_its_record_says_what_is_missing(self):
        shutil.rmtree(self.state)
        before = snapshot(self.old)
        message = self.refused(INSTALLER, '--vault', self.old, '--uninstall')
        for s in ('kayıt bulunamadı', str(self.state)): self.assertIn(s, message)
        self.assertEqual(snapshot(self.old), before)
    def test_uninstall_of_a_copy_leaves_the_original_its_record(self):
        shutil.copytree(self.old, self.new, symlinks=True)
        before = snapshot(self.old), snapshot(self.new), snapshot(self.state)
        self.assertIn(str(self.old), self.refused(INSTALLER, '--vault', self.new, '--uninstall'))
        self.assertEqual((snapshot(self.old), snapshot(self.new), snapshot(self.state)), before)

class UninstallTest(Case):
    def uninstall(self, *args): return self.install(None, '--uninstall', *args)
    def test_kapi_goes_too_and_the_result_says_what_stays(self):
        self.install()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'sync')
        (self.home / '.claude').mkdir()
        (self.home / '.codex').mkdir()
        (self.home / '.claude/settings.json').write_text('{"model": "opus"}\n', encoding='utf-8')
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex')
        project = self.base / 'proje'
        project.mkdir()
        self.ok(CLI, '--vault', self.old, '--state', self.state, 'bridge', '--harness', 'opencode', '--install',
                '--project-root', project)
        skills = [self.home / '.claude/skills/beyin-bagla/SKILL.md', self.home / '.agents/skills/beyin-bagla/SKILL.md']
        self.assertTrue(all(path.is_file() for path in skills))
        with (self.old / 'AGENTS.md').open('a', encoding='utf-8') as out: out.write('\nKısa cevap ver.\n')
        for name in ('beyin.py', '.claude/scripts/beyin_v3_web.py', 'CLAUDE.md'):
            (self.old / name).unlink()  # deleted by hand: nothing is left to do for them
        done = self.uninstall()
        self.assertEqual(sorted(done['already_gone']), ['.claude/scripts/beyin_v3_web.py', 'CLAUDE.md', 'beyin.py'])
        self.assertEqual((sorted(done['kapi']['hooks']), done['kapi']['kept']), (['claude', 'codex'], []))
        self.assertFalse(any(path.exists() for path in skills))
        self.assertEqual(json.loads((self.home / '.claude/settings.json').read_text(encoding='utf-8')), {'model': 'opus'})
        self.assertFalse((self.home / '.codex/hooks.json').exists())  # only Kapı had written it
        said = '\n'.join(done['remaining'])
        for part in (str(self.old), str(self.state), 'kopyası var', 'AGENTS.md', '--harness opencode --uninstall'):
            self.assertIn(part, said)
        # Only the user's own things are left in the vault, no empty tool folder.
        self.assertEqual(sorted(path.name for path in self.old.iterdir()),
                         sorted(['AGENTS.md', 'notlar', '📋 Templates', '🔮 850-Companion']))
        self.assertEqual((self.old / 'AGENTS.md').read_text(encoding='utf-8').strip(), 'Kısa cevap ver.')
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
    def setUp(self):
        super().setUp()
        self.install()
        self.router, self.skill = self.old / 'AGENTS.md', self.old / '.agents/skills/beyin/SKILL.md'
        self.clean = self.router.read_text(encoding='utf-8'), self.skill.read_text(encoding='utf-8')
        self.edited = (self.clean[0].replace('Bilmediğin geçmişi', 'Bilmediğin hiçbir geçmişi') +
                       '\nBenim kuralım.\n', self.clean[1].replace('\n\n', '\n\nKendi satırım.\n\n', 1))
        self.assertTrue(self.edited[0].replace('\nBenim kuralım.\n', '') != self.clean[0] and self.edited[1] != self.clean[1])
        self.router.write_text(self.edited[0], encoding='utf-8')
        self.skill.write_text(self.edited[1], encoding='utf-8')
    def copies(self, done):
        folder = Path(done['restored_changed']['folder'])
        self.assertTrue(folder.is_relative_to(self.state))
        self.assertEqual(done['restored_changed']['files'], ['.agents/skills/beyin/SKILL.md', 'AGENTS.md'])
        self.assertEqual((folder / 'AGENTS.md').read_text(encoding='utf-8'), self.edited[0])
        self.assertEqual((folder / '.agents/skills/beyin/SKILL.md').read_text(encoding='utf-8'), self.edited[1])
    def test_install_stops_by_default_and_names_the_way_out(self):
        self.assertIn('beyin-v3:end satırının altına', self.clean[0])
        before = snapshot(self.old), snapshot(self.state)
        for extra in ([], ['--plan'], ['--uninstall']):
            message = self.refused(INSTALLER, '--vault', self.old, '--state', self.state, *extra)
            for s in ('managed file changed', '--restore-changed'): self.assertIn(s, message)
        plan = self.install(None, '--plan', '--restore-changed')
        self.assertEqual(plan['restore_changed'], ['.agents/skills/beyin/SKILL.md', 'AGENTS.md'])
        self.assertEqual((snapshot(self.old), snapshot(self.state)), before)
        done = self.install(None, '--restore-changed')
        self.copies(done)
        self.assertEqual(self.skill.read_text(encoding='utf-8'), self.clean[1])
        self.assertEqual(self.router.read_text(encoding='utf-8'), self.clean[0] + '\nBenim kuralım.\n')
        self.assertNotIn('restored_changed', self.install())
    def test_uninstall_takes_the_changed_text_out_and_keeps_the_copy(self):
        self.copies(self.install(None, '--uninstall', '--restore-changed'))
        self.assertEqual(self.router.read_text(encoding='utf-8').strip(), 'Benim kuralım.')
        self.assertFalse(self.skill.exists())
    def test_uninstall_does_not_offer_a_flag_that_cannot_help(self):
        self.install(None, '--restore-changed')
        settings = self.old / '.claude/settings.local.json'
        clean = settings.read_bytes()
        settings.write_text('{"env": {"A": "1",}}', encoding='utf-8')
        for extra in ([], ['--restore-changed']):
            message = self.refused(INSTALLER, '--vault', self.old, '--state', self.state, '--uninstall', *extra)
            self.assertNotIn('--restore-changed', message)
            self.assertIn('kaldırmayı yeniden çalıştır', message)
        settings.write_bytes(clean)
        self.install(None, '--uninstall')
    def test_update_does_it_at_the_same_version_and_doctor_names_the_lines(self):
        rows = {row['path']: row for row in
                self.ok(self.old / 'beyin.py', '--json', 'doctor')['katman']['degisen_yonetilen']}
        line = self.edited[0].split('\n').index(next(row for row in self.edited[0].split('\n') if 'hiçbir geçmişi' in row)) + 1
        self.assertIn('değişen satırlar: ' + str(line) + '. ', rows['AGENTS.md']['hint'])
        self.assertIn('beyin-v3:end', rows['AGENTS.md']['hint'])
        self.package = build_package(self.base / 'ayni.zip', VERSION, self.env)
        self.assertEqual(self.update(self.old)['status'], 'noop')
        lost = self.old / '.pi/extensions/beyin-v3.ts'
        lost.unlink()
        plan = self.update(self.old, '--plan', '--restore-changed')
        self.assertEqual((plan['restore_changed'], plan['restored_deleted']),
                         (['.agents/skills/beyin/SKILL.md', 'AGENTS.md'], ['.pi/extensions/beyin-v3.ts']))
        done = self.update(self.old, '--restore-changed')
        self.copies(done)
        self.assertEqual(done['restored_changed']['put_back'], ['.pi/extensions/beyin-v3.ts'])
        self.assertTrue(lost.is_file())
        self.assertEqual(self.ok(self.old / 'beyin.py', '--json', 'doctor')['katman']['degisen_yonetilen'], [])

class RollbackTest(Case):
    MINE = {'hooks': [{'type': 'command', 'command': 'benim-kancam'}]}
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
            with (self.old / name).open('a', encoding='utf-8') as out: out.write(text)
    def rollback(self): return self.ok(self.old / 'beyin.py', '--json', 'rollback')
    def test_a_first_install_goes_back_and_the_additions_stay(self):
        self.install()
        self.use()
        (self.home / '.claude').mkdir()
        self.ok(self.old / 'beyin.py', '--json', 'kapi', 'kur', '--istemci', 'claude')
        (self.state / 'yakala.json').write_text('{"schema": 1}', encoding='utf-8')
        before = snapshot(self.old)
        self.assertIn('beyin.py yakala kaldir', self.refused(self.old / 'beyin.py', '--json', 'rollback'))
        self.assertEqual(snapshot(self.old), before)
        (self.state / 'yakala.json').unlink()
        done = self.rollback()
        self.assertEqual((done['status'], done['kapi']['hooks']), ('uninstalled', ['claude']))
        self.assertFalse((self.home / '.claude/skills/beyin-bagla').exists())
        self.assertEqual(done['kept_user_text'], ['.claude/settings.local.json', '.codex/config.toml', '.codex/hooks.json',
                                                  'AGENTS.md', 'CLAUDE.md'])
        for name in (CLAUDE, CODEX): self.assertEqual(json.loads((self.old / name).read_text(encoding='utf-8')),
                             {'permissions': {'allow': ['Bash(ls)']}, 'hooks': {'Stop': [self.MINE], 'Notification': [self.MINE]}})
        self.assertEqual((self.old / 'AGENTS.md').read_text(encoding='utf-8').strip(), 'Benim kuralım.')
        self.assertEqual((self.old / '.codex/config.toml').read_text(encoding='utf-8').strip(), '[tui]\ntheme = "dark"')
        self.assertFalse((self.old / 'beyin.py').exists())
    def test_an_update_goes_back_to_the_older_hooks_and_block(self):
        installer = load(INSTALLER, 'ilk_installer_rollback')
        older = '## V3 eski blok'
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(installer, 'commands', unguarded(installer)):
            installer.install(self.old, self.state, version='3.0.0')
        original = hook_commands(self.old)
        untouched = {name: (self.old / name).read_bytes() for name in (KIRO, ANTIGRAVITY)}
        self.assertFalse(any('test -f ' in command for _, _, command in original))
        router = self.old / 'AGENTS.md'
        text = router.read_text(encoding='utf-8').replace('## V3 companion', older)
        router.write_text(text, encoding='utf-8')
        record = json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))
        record['files']['AGENTS.md'].update(installed_content=base64.b64encode(text.encode()).decode(),
                                            installed_hash=hashlib.sha256(text.encode()).hexdigest())
        (self.state / 'v3-install.json').write_text(json.dumps(record), encoding='utf-8')
        self.package = build_package(self.base / 'surum.zip', '9.9.9', self.env)
        updated = self.update(self.old)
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
        self.assertNotIn(older, router.read_text(encoding='utf-8'))
        self.use()
        self.assertEqual(self.rollback()['status'], 'rolled_back')
        for name, raw in untouched.items(): self.assertEqual((self.old / name).read_bytes(), raw, name)
        back = hook_commands(self.old)
        self.assertEqual(sorted(row for row in back if row[2] != 'benim-kancam'), sorted(original))
        self.assertEqual(sum(row[2] == 'benim-kancam' for row in back), 4)
        self.assertEqual(router.read_text(encoding='utf-8'), text + '\nBenim kuralım.\n')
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
                      self.refused(self.old / 'beyin.py', '--json', 'rollback'))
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
    def launcher(self, vault, *args): return self.run_script(vault / 'beyin.py', 'launcher', *args)
    def opens(self):
        done = subprocess.run([str(self.command)], env=self.env, cwd=self.base, capture_output=True, timeout=120)
        return done.returncode, done.stdout.decode('utf-8').strip()
    def test_repair_takes_over_a_vault_that_is_gone(self):
        self.assertEqual(self.opens(), (0, str(self.old)))
        settings = self.config.read_bytes()
        profile = (self.home / '.zshrc').read_bytes()
        vault = self.rename()
        code, out, _ = self.launcher(vault, 'status')
        self.assertEqual((code, json.loads(out)['vault_missing']), (0, True))
        self.assertIn('launcher repair', json.loads(out)['hint'])
        self.assertNotEqual(self.launcher(vault, 'configure', '--default', 'claude')[0], 0)
        self.assertEqual(self.launcher(vault, 'repair')[0], 0)
        self.assertEqual((self.opens(), (self.home / '.zshrc').read_bytes()), ((0, str(vault)), profile))
        code, out, _ = self.launcher(vault, 'status')
        self.assertEqual((json.loads(out)['vault'], 'vault_missing' in json.loads(out)), (str(vault), False))
        self.config.write_bytes(settings)  # stopped after the command, before its settings
        self.assertEqual((self.launcher(vault, 'repair')[0], self.opens()), (0, (0, str(vault))))
        self.config.write_bytes(settings)
        self.command.write_bytes(b'#!/bin/sh\n# benim\n')
        self.assertNotEqual(self.launcher(vault, 'repair')[0], 0)
        self.assertEqual(self.command.read_bytes(), b'#!/bin/sh\n# benim\n')
    def test_uninstall_and_a_second_vault(self):
        other = self.base / 'Başka Kasa'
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
        self.assertEqual((done['launcher']['command'], self.opens()), (str(self.command), (0, str(vault))))
        os.rename(vault, self.old)
        self.install(None, '--uninstall')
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
        done = self.ok(self.old / 'beyin.py', '--json', 'rollback')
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
        for name, body in launchers.plan_launchers(self.old, self.state).items(): (self.old / name).write_bytes(body)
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
        for vault in ('C:\\Users\\Ayşe\\Documents\\\u0130kinci Beyin', 'C:\\Users\\ali\\Kasa', 'D:\\K'):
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
        row = next(row for row in plans['Beyni Güncelle.desktop'].decode('utf-8').splitlines() if row.startswith('Exec='))
        value = row[5:].replace('\\\\', '\\')  # the string escapes, then the quoted arguments
        words = [re.sub(r'\\(["`$\\])', r'\1', quoted) if quoted else plain for quoted, plain in
                 re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', value)]
        self.assertEqual((words[:2], words[-1]), (['/bin/sh', '-c'], '%k'))
        name = 'Beyni Güncelle.sh'
        (self.old / name).write_text('#!/bin/sh\necho "$0"\n', encoding='utf-8')
        for vault, location in ((self.old, ''), (self.old, str(self.old / 'x.desktop')), (self.new, str(self.new / 'x.desktop'))):
            if vault == self.new: self.rename()
            done = subprocess.run([*words[:-1], location], cwd=self.base, env=self.env, capture_output=True, timeout=60)
            self.assertEqual((done.returncode, done.stdout.decode('utf-8').strip()), (0, str(vault / name)), done.stderr)

class FirstMessagesTest(Case):
    def test_an_old_python_is_named_before_anything_is_loaded(self):
        # The real 3.9 runs the file where there is one (macOS); elsewhere the version is only pretended.
        old = Path('/usr/bin/python3')
        code = ('import sys; sys.version_info = (3, 9, 6); sys.argv = sys.argv[1:]; source = open(sys.argv[0], encoding="utf-8").read(); '
                'exec(compile(source, sys.argv[0], "exec"), {"__name__": "__main__", "__file__": sys.argv[0]})')
        commands = [[sys.executable, '-c', code]]
        if sys.platform == 'darwin' and old.exists():
            found = subprocess.run([str(old), '-c', 'import sys; print(sys.version_info < (3, 11))'], capture_output=True, timeout=60)
            if found.stdout.strip() == b'True': commands.append([str(old)])
        for command in commands:
            done = subprocess.run([*command, str(INSTALLER), '--vault', str(self.old)], cwd=self.base, env=self.env,
                                  capture_output=True, timeout=60)
            said = done.stderr.decode('utf-8')
            self.assertEqual((done.returncode, done.stdout), (1, b''), said)
            self.assertIn('Beyin için Python 3.11+ gerekir', said)
            self.assertNotIn('Traceback', said)
            self.assertIn('install_v3.py', said)
    def test_a_missing_folder_is_named_and_a_quoted_home_is_expanded(self):
        message = self.refused(INSTALLER, '--vault', self.base / 'Yok')
        for s in (str(self.base / 'Yok'), 'mkdir'): self.assertIn(s, message)
        self.assertFalse((self.base / 'Yok').exists())
        self.assertIn(str(self.home / 'Kasam'), self.refused(INSTALLER, '--vault', '~/Kasam'))
        self.assertIn(str(self.old / 'notlar/mercek.md'), self.refused(INSTALLER, '--vault', self.old / 'notlar/mercek.md'))
        self.assertIn('kasanın içinde', self.refused(INSTALLER, '--vault', self.old, '--state', self.old / 'durum'))
        (self.home / 'Kasam').mkdir()
        self.ok(INSTALLER, '--vault', '~/Kasam', '--state', '~/durum')
        self.assertTrue((self.home / 'Kasam/beyin.py').is_file() and (self.home / 'durum/v3-install.json').is_file())
        self.assertFalse((self.base / '~').exists())
    def test_the_result_names_folders_that_are_not_searched_and_the_companion(self):
        for name in ('Finans', 'Personal-Finance'): (self.old / name).mkdir()
        done = self.install()
        plan = self.install(None, '--plan')
        self.assertEqual(done['index_scope'], plan['index_scope'])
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
            process = subprocess.Popen([sys.executable, str(INSTALLER), '--vault', str(self.old), '--state', str(self.state), *args],
                                       cwd=self.base, env=self.env, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave)
            os.close(slave)
            said = b''
            while True:
                try:
                    data = os.read(master, 65536)
                except OSError:  # Linux ends a pseudo terminal with EIO
                    break
                if not data: break
                said += data
            os.close(master)
            return process.wait(timeout=300), said.decode('utf-8').replace('\r\n', '\n')
        code, said = terminal()
        self.assertEqual(code, 0, said)
        self.assertNotIn('{', said)
        for part in ('Beyin kuruldu: ' + str(self.old), 'Aranmayan klasörler: Finans', '/hooks', 'Settings > Hooks', 'uygulamada aç'):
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
PY = 'py -3' if sys.platform == 'win32' else 'python3'

class TogetherTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(ScratchDirectory())).resolve()
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'ev'), BEYIN_UPDATES_OFF='1')
        self.note('Notlar/kahve.md', 'Kahve tarifi on beş gram.\n')
        done = run_installer(self.vault, self.state, self.env, '--version', VERSION)
        self.assertEqual(done.returncode, 0, done.stderr)
    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
    def beyin(self, *args, code=0):
        done = run_here(self.vault / 'beyin.py', args, self.vault, self.env)
        self.assertEqual(done.returncode, code, (done.stdout + done.stderr).decode('utf-8', 'replace'))
        return (done.stdout if code == 0 else done.stderr).decode('utf-8').replace('\r\n', '\n')
    def test_the_command_a_renamed_vault_is_given_repairs_it(self):
        self.beyin('sync')
        old, self.vault = self.vault, self.root / 'Yeni Ad'
        old.rename(self.vault)
        shown = self.beyin('context', 'kahve', '--human', code=1)
        self.assertIn(PY + ' beyin.py update --rebind-state', shown)
        package = build_package(self.root / 'paket.zip', VERSION, self.env)
        stopped = self.beyin('update', '--package', package, '--human', code=1)  # same version, and still no "güncel"
        self.assertIn(PY + ' beyin.py update --rebind-state', stopped)
        plan = self.beyin('update', '--plan', '--package', package, '--rebind-state', '--human')
        self.assertIn(f'Kayıtlar bu klasöre bağlanacak: {old} -> {self.vault}', plan)
        done = self.beyin('update', '--package', package, '--rebind-state', '--human')
        self.assertIn(f'Kayıtlar bu klasöre bağlandı: {old} -> {self.vault}', done)
        self.assertIn('kahve.md', self.beyin('context', 'kahve', '--human'))
        back = self.beyin('rollback', '--human', code=1)  # that backup would lead back to the old folder
        self.assertIn(old.as_posix(), back.replace('\\', '/'))
        self.assertIn('kahve.md', self.beyin('context', 'kahve', '--human'))
    def test_restore_changed_names_the_copy_of_the_users_text(self):
        agents = self.vault / 'AGENTS.md'
        text = agents.read_text(encoding='utf-8')
        first = next(line for line in text.split('beyin-v3:start', 1)[1].splitlines()[1:] if len(line) > 40)
        agents.write_text(text.replace(first, first + ' Benim cümlem.'), encoding='utf-8', newline='\n')
        package = build_package(self.root / 'paket.zip', VERSION, self.env)
        done = self.beyin('update', '--package', package, '--restore-changed', '--human')
        self.assertIn('Kurulumdaki haline döndü: AGENTS.md', done)
        folder = Path(done.split('hali duruyor: ', 1)[1].splitlines()[0])
        self.assertIn('Benim cümlem.', (folder / 'AGENTS.md').read_text(encoding='utf-8'))
        self.assertNotIn('Benim cümlem.', agents.read_text(encoding='utf-8'))
    def test_sync_names_both_files_of_a_shared_id_and_search_goes_on(self):
        for name in ('Teklif', 'Teklif 1'): self.note(f'Notlar/{name}.md', '---\nid: ortak-1\n---\nTeklif metni.\n')
        lines = self.beyin('sync', '--human').splitlines()
        self.assertEqual(lines[0], '2 not okunamadı; aranmaz ve hatırlanmaz:')
        self.assertIn('Notlar/Teklif 1.md', lines[1])
        self.assertIn('Notlar/Teklif.md', lines[1])
        self.assertIn('aynı kimliği taşıyor (id: ortak-1)', lines[1])
        self.assertIn('kahve.md', self.beyin('context', 'kahve', '--human'))
        doctor = self.beyin('doctor', '--human')
        self.assertIn('Notlar/Teklif.md: başka bir notla aynı kimliği (id) taşıyor', doctor)
    def test_a_copy_made_before_the_first_scan_does_not_take_the_records(self):
        original, copy = self.vault, self.root / 'Kopya'
        shutil.copytree(original, copy)
        self.vault = copy
        stopped = self.beyin('sync', '--human', code=1)
        self.assertIn('Eski yol: ' + str(original), stopped)
        self.vault = original
        self.beyin('sync')
        self.assertIn('kahve.md', self.beyin('context', 'kahve', '--human'))
    @unittest.skipIf(sys.platform == 'win32', 'the Windows command is an .exe stub; its lookup is tested in v3_user_launcher_test')
    def test_a_repeated_rebind_finishes_what_a_stopped_one_left(self):
        self.beyin('sync')
        tools = self.root / 'araclar'
        tools.mkdir()
        client = tools / 'claude'
        client.write_text('#!/bin/sh\n', encoding='utf-8')
        client.chmod(0o755)
        self.env['PATH'] = str(tools) + os.pathsep + self.env.get('PATH', '')
        self.beyin('launcher', 'install', '--default', 'claude')
        home = self.root / 'ev'
        old, self.vault = self.vault, self.root / 'Yeni Ad'
        def records(): return {path: path.read_bytes() for path in home.rglob('*') if path.is_file() and
                    (str(old).encode() in path.read_bytes() or json.dumps(str(old)).encode()[1:-1] in path.read_bytes())}
        before = records()
        self.assertTrue(before)
        old.rename(self.vault)
        package = build_package(self.root / 'paket.zip', VERSION, self.env)
        self.beyin('update', '--package', package, '--rebind-state')
        self.assertFalse(records())
        for path, data in before.items():  # as if the first run had stopped right after the index moved
            path.write_bytes(data)
        (self.state / 'kapi-kur.json').write_text(json.dumps({'vault': str(old)}), encoding='utf-8')
        done = self.beyin('update', '--package', package, '--rebind-state', '--human')
        self.assertFalse(records())
        self.assertIn('Kapı eski yolu gösteriyor', done)
        (self.state / 'kapi-kur.json').write_text(json.dumps({'vault': str(self.vault)}), encoding='utf-8')
        self.assertNotIn('Kapı eski yolu', self.beyin('update', '--package', package, '--rebind-state', '--human'))
    def test_a_vault_renamed_during_a_stopped_update_is_sent_to_its_old_name(self):
        self.beyin('sync')
        old, self.vault = self.vault, self.root / 'Yeni Ad'
        old.rename(self.vault)
        journal = json.loads((self.state / 'last-update.json').read_text(encoding='utf-8'))
        (self.state / 'update-journal.json').write_text(json.dumps(journal), encoding='utf-8')
        for command in (('sync',), ('recover',), ('rollback',)):
            shown = self.beyin(*command, '--human', code=1)
            self.assertIn('Yarım kalan bir işlem var', shown, command)
            self.assertLess(shown.index(PY + ' beyin.py recover'), shown.index(PY + ' beyin.py update --rebind-state'))
        self.vault.rename(old)
        self.vault = old
        self.beyin('recover')
        self.beyin('sync')
    def test_every_open_note_that_asks_to_be_hidden_is_named(self):
        for number in range(6):
            self.note(f'Notlar/a{number}.md', '---\nprivate: true\n---\nmetin\n')
            self.note(f'Notlar/z{number}.md', '---\nvisibilty: private\n---\nmetin\n')
        shown = self.beyin('sync', '--human')
        for number in range(6): self.assertIn(f'(Notlar/z{number}.md)', shown)
        self.assertIn('+6 gizlilik uyarısı daha', shown)
    def test_a_copy_of_a_private_note_is_not_named_to_agents(self):
        hidden = '---\nvisibility: private\n---\nmetin\n'
        self.note('Notlar/Terapi (conflicted copy 2026-01-01).md', hidden)
        self.note('Notlar/Terapi B.md', hidden)
        self.note('Notlar/Terapi B 2.md', hidden)
        self.note('Notlar/Terapi C.md', '---\n{"visibility": "private", "title": "\\ud800"}\n---\nmetin\n')
        self.note('Notlar/Liste (conflicted copy 2026-01-01).md', 'açık\n')
        self.assertIn('Terapi', self.beyin('sync'))
        for command in (('context', 'kahve'), ('recap',)):
            shown = self.beyin(*command)
            self.assertNotIn('Terapi', shown)
        self.assertIn('Liste', self.beyin('context', 'kahve'))
    def test_a_card_that_cites_a_private_note_in_another_spelling_is_not_written(self):
        self.note('Notlar/öz.md', '---\nvisibility: private\n---\nmetin\n')
        self.beyin('sync')
        for ref in ('[[öz]]', '[[Notlar/öz|benim]]', 'Notlar/öz.md#baslik', unicodedata.normalize('NFD', 'Notlar/öz.md')):
            with self.subTest(ref=ref):
                self.note('istek.json', json.dumps({'receipt': {'event_id': 'e' + str(len(ref)), 'summary': 'Zirkon', 'refs': [ref]},
                                                    'card': {'title': 'Zirkon', 'body': 'Zirkon'}}))
                run_here(self.vault / 'beyin.py', ['checkpoint', '--file', self.vault / 'istek.json', '--harness', 'claude'],
                           self.vault, self.env)
                self.assertFalse([path for path in self.vault.rglob('Last-Session.md') if 'Zirkon' in path.read_text(encoding='utf-8')])
    def test_a_tasks_unreadable_due_date_is_told_in_turkish(self):
        self.note('tasks/fatura.md', '---\nid: fatura\nkind: task\nstatus: active\nowner: ben\ndue_at: yarin\n---\nÖde.\n')
        self.assertIn('Son tarihi okunamayan görev: tasks/fatura.md', self.beyin('sync', '--human'))
    def test_a_rollback_of_the_first_install_names_what_stays(self):
        self.beyin('sync')
        done = self.beyin('rollback', '--human')
        self.assertIn('içinde notlarınızın bir kopyası olabilir: ' + str(self.state), done)
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db:  # it does hold one
            self.assertIn('Kahve tarifi', str(db.execute('SELECT payload FROM records').fetchall()))
        self.assertTrue((self.vault / 'Notlar/kahve.md').is_file())

class SharedTextTest(unittest.TestCase):
    def test_every_fix_sync_asks_for_has_a_turkish_text(self):
        sys.path.append(str(SCRIPTS))  # beyin_v3_human, as beside an installed beyin.py
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        texts, sync = load(ROOT / 'scripts/beyin_entry.py', 'birlikte_giris')._human_texts(), load(SCRIPTS / 'beyin_v3_sync.py', 'birlikte_sync')
        fixes = [getattr(sync, name) for name in ('QUOTE_VALUE', 'QUOTE_ITEM', 'CLOSE_QUOTE', 'LIST_LINES', 'MAP_LINES', 'SAME_INDENT',
                                                  'PROPERTY_LINE', 'ONE_LINE')]
        for reason in [f'line 3; {fix}' for fix in fixes] + [f'line 3 {sync.MAY_HIDE}', f'a field {sync.MAY_HIDE_NAME}']:
            with self.subTest(reason=reason):
                self.assertNotIn('desteklenmeyen', texts.unreadable_note_reason('unsupported YAML metadata: ' + reason))
                self.assertIn('üst bilgide', texts.unreadable_note_reason('unsupported YAML metadata: ' + reason))
if __name__ == '__main__': unittest.main()
