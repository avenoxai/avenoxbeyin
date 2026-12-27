"""The pages a new user opens and the steps an agent reads: links lead somewhere, shown commands do what
the text says, the privacy table is measured, messages keep the Turkish letters."""
import ast
import importlib.util
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

from v3_in_process import beyin_here, run_here
from v3_package_helpers import ROOT, ScratchDirectory, inherited_env, isolated_env, run_installer

sys.path.insert(0, str(ROOT / 'scripts'))

PAGES = ('README.md', 'beyin.md', 'SETUP-V3.md', 'SETUP-WINDOWS.md', 'docs/SETUP-WINDOWS-V2.md', 'docs/v3/KOMUTLAR.md',
         'docs/v3/UPDATE.md', 'docs/v3/PREFERENCES.md', 'docs/v3/MULTI-MACHINE.md')
BLOB = 'https://github.com/avenoxai/avenoxbeyin/blob/main/'
# These open a window or a browser, install a hotkey, write to the clients' or the shell's settings or need the network.
NOT_RUN = ('beyin.py web ac', 'beyin.py yakala kur', 'beyin.py update', 'beyin.py güncelle', 'beyin.py kapi kur', 'beyin.py launcher')
COMMAND = r'[ \t]*(?:python3|py|shasum|mkdir) '
# Frequent words that are never spelled like this in Turkish, and are no command, key or file name here.
BARE = re.compile(r'(?<![\w/.-])(?:icin|degil|gecersiz|calistir\w*|bulunamadi|okunamadi|tamamlanamadi|olusturul\w*|'
                  r'degisti\w*|dosyasi\w*|klasoru\w*|surum\w*|guncelle(?:me|ndi|mek)\w*|baglam\w*|yalniz|hicbir|'
                  r'duzelt\w*|acik|kapali|sirada|bagli|varsayilan)(?![\w/-])')


def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


def split(text):
    """The text outside code fences, and every fence as (language, lines). Only a bare mark at least as long as
    the opening one closes a fence, so a closing mark is never read as the start of the next block."""
    outside, blocks, fence = [], [], None
    for line in text.splitlines():
        if fence is None:
            opening = re.match(r'[ \t]*(`{3,}|~{3,})[ \t]*([^\s`]*)', line)
            if opening:
                fence = opening[1]
                blocks.append((opening[2], []))
            else:
                outside.append(line)
        elif re.fullmatch(r'[ \t]*' + fence + fence[0] + r'*[ \t]*', line):
            fence = None
        else:
            blocks[-1][1].append(line)
    if fence is not None:
        raise ValueError('a code fence stays open')
    return '\n'.join(outside), blocks


def without_code(text):
    return split(text)[0]


def shown(page, *parts):
    """The first command line of the page that holds all parts."""
    return next(line.strip() for _language, lines in split(read(page))[1] for line in lines
                if all(part in line for part in parts))


def anchors(text):
    """GitHub's heading anchors, plus the explicit ones."""
    found = set(re.findall(r'<a id="([^"]+)"', text))
    for line in without_code(text).splitlines():
        if re.match(r'#{1,6} ', line):
            title = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', line.lstrip('#').strip()).lower()
            found.add(re.sub(r'[^\w\- \u0307]', '', title).replace(' ', '-'))
    return found


def spoken_strings(path):
    """(line, text) of every string with a blank in it, without the docstrings."""
    tree = ast.parse(path.read_text(encoding='utf-8'))
    silent = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and ' ' in node.value and id(node) not in silent]


def load(name):
    spec = importlib.util.spec_from_file_location('plain_words_' + name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UserPagesTest(unittest.TestCase):
    def test_links_and_anchors_lead_somewhere(self):
        missing = []
        for page in PAGES:
            text = without_code(read(page))
            links = [(ROOT / page).parent / target if target[:1] != '#' else str(ROOT / page) + target
                     for target in re.findall(r'\]\(([^)\s]+)\)', text) if not re.match(r'[a-z]+:', target)]
            links += [ROOT / target for target in re.findall(re.escape(BLOB) + r'([^\s)`]+)', text)]
            for link in links:
                path, _, anchor = str(link).partition('#')
                if not Path(path).exists() or anchor and anchor not in anchors(Path(path).read_text(encoding='utf-8')):
                    missing.append(f'{page}: {link}')
        self.assertEqual(missing, [])

    def test_shell_blocks_can_be_pasted_into_the_default_mac_terminal(self):
        # An interactive zsh passes "# text" on to the command, which then fails.
        for page in PAGES:
            text, checked = read(page), 0
            for language, lines in split(text)[1]:
                for line in lines:
                    command = re.match(COMMAND, line) is not None
                    checked += command
                    if language != 'powershell' and (command or language in ('sh', 'bash')):
                        self.assertNotRegex(line, r'(?:^|\s)#', page)
            self.assertEqual(checked, len(re.findall('(?m)^' + COMMAND, text)), page)  # none slipped past the fences

    def test_the_plan_is_shown_apart_from_the_install_and_after_whose_folder_it_takes(self):
        for page in PAGES:
            for _language, lines in split(read(page))[1]:
                runs = ['--plan' in line for line in lines if 'install_v3.py' in line]
                self.assertIn(sum(runs), (0, len(runs)), (page, lines))
        for page in ('README.md', 'SETUP-WINDOWS.md', 'docs/v3/UPDATE.md'):
            text = read(page)
            plan, scope = text.index(shown(page, 'install_v3.py', '--plan')), text.index('`index_scope`')
            install = next(match.start() for match in re.finditer(r'(?m)^ *py.*install_v3\.py --vault \S+$', text))
            own = re.search(r'kendi (?:not )?klasörünün yolunu yaz', text)
            self.assertTrue(own and own.start() < plan < scope < install, page)

    def test_the_agent_recipe_plans_and_asks_before_it_installs(self):
        text = read('beyin.md')
        step = text[text.index('## 3.'):text.index('## 4.')]
        commands = [line for line in step.splitlines() if 'scripts/install_v3.py' in line]
        self.assertTrue(commands[0].endswith('--plan'), commands)
        install = step.index('\n' + next(line for line in commands if not line.endswith('--plan')) + '\n')
        for asked in ('`skipped`', '`review`', '--index-exclude-dir'):
            self.assertLess(step.index(asked), install)
        self.assertLess(text.index('oturumlar arasi hafiza'), text.index('launcher install'))


class PlainWordsTest(unittest.TestCase):
    def test_messages_keep_the_turkish_letters(self):
        for name in ('beyin_entry.py', 'beyin_v3.py'):
            found = [(line, match.group()) for line, text in spoken_strings(ROOT / 'scripts' / name)
                     for match in BARE.finditer(text)]
            self.assertEqual(found, [], name)

    def test_windows_without_the_launcher_is_told_python(self):
        for name in ('beyin_entry', 'beyin_v3', 'install_v3'):
            module = load(name)
            for found, expected in (('C:/Windows/py.exe', 'py -3'), (None, 'python')):
                windows = (patch.object(module.sys, 'platform', 'win32') if name == 'beyin_entry'
                           else patch.object(module.os, 'name', 'nt'))
                with windows, patch('shutil.which', lambda _name, found=found: found):
                    command = (module.person_python if name == 'install_v3' else module.python_command)()
                self.assertEqual(command, expected, name)

    def test_the_person_template_leaves_its_dates_to_obsidian(self):
        text = (ROOT / 'template/📋 Templates/Kisi.md').read_text(encoding='utf-8')
        self.assertEqual(re.findall(r'^(?:created|modified): (.*)$', text, re.M), ['"{{date:YYYY-MM-DD}}"'] * 2)
        self.assertNotRegex(text, r'\{\{[A-Z]')


class ShownCommandsTest(unittest.TestCase):
    def setUp(self):
        temp = ScratchDirectory(prefix='beyin-belge-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault, self.state = self.base / 'Beynim', self.base / 'state'
        self.env = inherited_env(**isolated_env(self.base / 'ev'), BEYIN_UPDATES_OFF='1')
        self.vault.mkdir()

    def python(self, *arguments, **options):
        """A process of its own, as the reader of a page starts it; here() is the same without the process."""
        return subprocess.run([sys.executable, *map(str, arguments)], cwd=self.vault, env=self.env, timeout=120,
                              capture_output=True, **options)

    def here(self, *arguments):
        self.assertEqual(arguments[0], 'beyin.py')
        done = beyin_here(self.vault, self.env, *arguments[1:])
        self.assertEqual(done.returncode, 0, (arguments, done.stderr.decode('utf-8', errors='replace')))
        return done.stdout.decode('utf-8')

    def install(self, *options):
        done = run_installer(self.vault, self.state, self.env, *options)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_everyday_commands_run_in_a_fresh_vault(self):
        self.install()
        page = read('docs/v3/KOMUTLAR.md')
        commands = [command for command in dict.fromkeys(re.findall(r'`python3 (beyin\.py [^`]+)`', page))
                    if not command.startswith(NOT_RUN)]
        self.assertGreater(len(commands), 7)
        # Everything the short help lists, and the page's removal steps, have a line here.
        for name in ('doktor', 'eşitle', 'ara', 'bugün', 'web', 'yakala', 'kapi', 'launcher', 'ayarlar', 'güncelle',
                     'rollback', 'recover', 'kaldir', '--help --tum'):
            self.assertIn('`python3 beyin.py ' + name, page)
        options = self.here('beyin.py', 'update', '--help')
        for option in set(re.findall(r'beyin\.py update (--[a-z-]+)', ''.join(map(read, PAGES)))) - {'--help'}:
            self.assertIn(option, options)
        # Of a first install, rollback removes Beyin, as the page says.
        for command in sorted(commands, key=lambda text: text.endswith('rollback')):
            done = self.python(*shlex.split(command))
            self.assertEqual(done.returncode, 0, (command, done.stderr))
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_quickstart_checkpoint_after_forgetting_the_example_receipt(self):
        self.install()
        page = 'docs/v3/QUICKSTART.md'
        note = self.vault / 'knowledge/toplanti.md'
        note.parent.mkdir(exist_ok=True)
        note.write_text('# Toplantı\n', encoding='utf-8')

        def run(line):
            done = self.python(*shlex.split(line)[1:])
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)

        run(shown(page, 'receipt --event-id'))
        identifier = next((self.vault / 'receipts').glob('*.md')).stem
        run(shown(page, 'receipt-forget ', '--apply').replace('HASH', identifier))
        card = next(lines for lang, lines in split(read(page))[1] if lang == 'json' and '"receipt"' in '\n'.join(lines))
        (self.vault / 'kontrol.json').write_text('\n'.join(card), encoding='utf-8')
        done = run(shown(page, 'checkpoint ', '--json'))
        self.assertEqual(done['status'], 'succeeded', done['steps'])

    def test_yakala_is_ready_for_ctrl_enter_after_the_setup_block(self):
        self.install()
        steps = next(lines for _, lines in split(read('docs/v3/YAKALA.md'))[1]
                     if 'python3 beyin.py yakala ajan claude' in lines)
        for command in steps:
            self.here(*shlex.split(command)[1:])
        status = self.python('beyin.py', 'yakala', 'ajan', '--json')
        self.assertEqual(json.loads(status.stdout)['ajan'], 'claude')

    def test_doctor_fields_used_for_the_jev_switch_and_bridge_check_are_visible_in_a_terminal(self):
        self.install()
        self.env['CLAUDE_CONFIG_DIR'] = str(self.base / 'ev' / '.claude')
        projects = self.base / 'Projelerim'
        projects.mkdir()
        bridge = self.python('beyin.py', 'bridge', '--harness', 'claude', '--project-root', projects, '--install')
        self.assertEqual(bridge.returncode, 0, bridge.stderr)
        for page, field, key, expected in (
            ('JEV', 'state_location', 'effective_state', str(self.state)),
            ('GLOBAL-BRIDGE', 'global_bridge_paths', 'status', 'ok'),
        ):
            with self.subTest(page=page):
                line = next(line for line in read(f'docs/v3/{page}.md').splitlines()
                            if field in line and 'python3 beyin.py doctor' in line)
                script, *words = shlex.split(re.search(r'`python3 (beyin\.py doctor[^`]*)`', line)[1])
                # A pipe alone would silently switch doctor to JSON, hiding the missing field.
                done = run_here(self.vault / script, words, self.vault, self.env,
                                prepare=lambda: setattr(sys.stdout, 'isatty', lambda: True))
                self.assertIn(field.encode(), done.stdout)
                self.assertEqual(json.loads(done.stdout)[field][key], expected)

    def test_the_shown_plan_names_the_folders_as_the_pages_say(self):
        def plan():
            command, reader = shown('README.md', 'install_v3.py', '--plan').split(' | ')
            words = [{'~/Beynim': str(self.vault)}.get(word, word) for word in shlex.split(command)[1:]]
            raw = self.python(ROOT / words[0], *words[1:]).stdout
            return raw, self.python(*shlex.split(reader)[1:], input=raw).stdout.decode()

        (self.vault / 'Günlük').mkdir()
        self.assertNotIn('index_scope', plan()[1])
        for folder in ('Müşteriler', 'Cüzdan', 'Danışanlar', 'Sağlık', 'Aile'):
            (self.vault / folder).mkdir()
        raw, readable = plan()
        scope = readable[readable.index('"index_scope"'):]
        for folder, listed in (('Müşteriler', True), ('Cüzdan', True), ('Danışanlar', True),
                               ('Sağlık', True), ('Günlük', False), ('Aile', False)):
            self.assertEqual(folder in scope, listed, scope)
        self.assertIn(rb'M\u00fc\u015fteriler', raw)
        self.assertIn(r'`M\u00fc\u015fteriler`', read('SETUP-WINDOWS.md'))
        self.assertEqual({path.name for path in self.vault.iterdir()},
                         {'Günlük', 'Müşteriler', 'Cüzdan', 'Danışanlar', 'Sağlık', 'Aile'})
        for page in ('README.md', 'SETUP-WINDOWS.md'):  # the two the reader has to think of
            self.assertIn('`Aile`, `Günlük` gibi klasörlere kendin de bak', read(page))

    def test_the_removal_command_finds_an_install_with_its_own_state_folder(self):
        self.install()
        (self.vault / 'sera.md').write_text('# Sera\n', encoding='utf-8')
        self.assertIn('--uninstall', self.here('beyin.py', 'kaldir'))  # tells, removes nothing
        self.assertTrue((self.vault / 'beyin.py').exists())
        command = shlex.split(shown('docs/v3/UPDATE.md', 'install_v3.py', '--uninstall'))

        def remove(vault):
            words = [{'/tam/yol/Beynim': str(vault)}.get(word, word) for word in command]
            return self.python(ROOT / words[1], *words[2:])

        other = self.base / 'Baska'
        other.mkdir()
        self.assertNotEqual(remove(other).returncode, 0)
        done = remove(self.vault)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertGreater(json.loads(done.stdout)['restored'], 0)
        self.assertFalse((self.vault / 'beyin.py').exists())
        self.assertTrue((self.vault / 'sera.md').exists())

    def test_the_privacy_table_is_what_the_commands_do(self):
        notes = {'visibility: private': 'Projeler/gizli.md', '--index-exclude-dir': 'Danışanlar/ayla.md',
                 'Özel': 'Özel/gunluk.md', None: 'Projeler/sera.md'}
        for protection, source in notes.items():
            path = self.vault / source
            path.parent.mkdir(exist_ok=True)
            header = '---\nvisibility: private\n---\n\n' if protection == 'visibility: private' else ''
            path.write_text(header + '# Not\n\nManolya kararı ' + path.stem + '.\n', encoding='utf-8')
        self.install('--index-exclude-dir', 'Danışanlar')
        self.here('beyin.py', 'sync')
        event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'belge-oturumu', 'cwd': str(self.vault),
                 'prompt': 'Manolya kararı neydi?'}
        hook = self.python('.claude/scripts/beyin_v3_hook.py', '--vault', self.vault, '--state', self.state,
                           '--harness', 'claude', input=json.dumps(event).encode())
        given = json.loads(hook.stdout)['hookSpecificOutput']['additionalContext']
        listed = self.here('beyin.py', 'context', 'manolya kararı')
        found = {record['source'] for record in json.loads(listed)['records']}

        def answers(source):
            """Hidden from context, hidden from search, readable, writable."""
            read_back = beyin_here(self.vault, self.env, 'note-read', source)
            wrote = False
            if read_back.returncode == 0:
                note = json.loads(read_back.stdout)
                request = {'source': source, 'expected_sha256': note['sha256'],
                           'edits': [{'old': 'Manolya kararı', 'new': 'Manolya kararı:'}]}
                edit = run_here(self.vault / 'beyin.py', ['note-edit', '--file', '-'], self.vault, self.env, request)
                wrote = edit.returncode == 0
            return Path(source).stem not in given, source not in found, read_back.returncode == 0, wrote

        self.assertEqual(answers(notes.pop(None)), (False, False, True, True))
        rows = [line for line in read('docs/v3/PREFERENCES.md').splitlines()
                if line.startswith('|') and line.count('evet') + line.count('hayır') >= 4]
        self.assertEqual(len(rows), len(notes))
        for (protection, source), row in zip(notes.items(), rows):
            cells = [cell.strip() for cell in row.strip('|').split('|')]
            self.assertIn(protection, cells[0])
            self.assertEqual(answers(source), tuple(cell.startswith('evet') for cell in cells[1:]), row)
        # The exception the second row names.
        new = self.base / 'yeni.json'
        for command, folder in (('note-create', 'Danışanlar'), ('task-create', 'Danışanlar')):
            new.write_text(json.dumps({'source': folder + '/yeni.md', 'text': 'x', 'metadata': {
                'id': 'yeni', 'title': 'Yeni', 'kind': 'task' if command == 'task-create' else 'note', 'revision': 1,
                'status': 'active', 'owner': 'Deniz', 'visibility': 'internal'}}), encoding='utf-8')
            self.assertNotEqual(self.python('beyin.py', command, '--file', new).returncode, 0)
        self.assertFalse((self.vault / 'Danışanlar/yeni.md').exists())

    def test_the_agent_steps_name_what_the_commands_show(self):
        self.install()
        guide = json.loads(self.here('beyin.py', 'rehber', 'gorev', 'kapanis', '--json'))
        self.assertIn('nottan ya da aranmayan klasörden gelen bilgiyi Last-Session.md', guide['kapanis'])
        # An edit by hand leaves `revision` in the file behind; the command in the text shows the one that counts.
        request = self.base / 'gorev.json'
        request.write_text(json.dumps({'source': 'tasks/fide.md', 'text': 'Fide al.', 'metadata': {
            'id': 'fide', 'title': 'Fide siparişi', 'kind': 'task', 'revision': 1, 'status': 'active', 'owner': 'Deniz',
            'visibility': 'internal'}}), encoding='utf-8')
        self.here('beyin.py', 'task-create', '--file', request)
        task = self.vault / 'tasks/fide.md'
        task.write_text(task.read_text(encoding='utf-8').replace('Fide al.', 'Cuma günü fide al.'), encoding='utf-8')
        shown = re.search(r'`python3 (beyin\.py context "görev başlığı"[^`]*)`', guide['gorev'])[1]
        found = json.loads(self.here(*shlex.split(shown.replace('görev başlığı', 'Fide siparişi'))))['records'][0]
        self.assertGreater(found['revision'], 1)
        for revision, code in ((1, 1), (found['revision'], 0)):
            request.write_text(json.dumps({'id': 'fide', 'expected_revision': revision, 'changes': {'status': 'done'}}),
                               encoding='utf-8')
            self.assertEqual(self.python('beyin.py', 'task-update', '--file', request).returncode, code)
        # The doctor lists the folders search leaves out, and the edited skill that skill-sync would spread.
        (self.vault / 'Müşteriler').mkdir()
        self.assertEqual(self.python('beyin.py', 'skill-sync').returncode, 0)
        copies = [self.vault / root / 'skills/beyin/SKILL.md' for root in ('.claude', '.agents', '.kiro')]
        copies[0].write_bytes(copies[0].read_bytes() + 'Benim ekim.\n'.encode())
        doctor = self.here('beyin.py', 'doctor', '--human')
        self.assertIn('Müşteriler', doctor)
        self.assertIn('Yönetilen dosya değişmiş', doctor)
        self.here('beyin.py', 'skill-sync')
        self.assertEqual(['Benim ekim.' in copy.read_text(encoding='utf-8') for copy in copies], [True] * 3)



if __name__ == '__main__':
    unittest.main()
