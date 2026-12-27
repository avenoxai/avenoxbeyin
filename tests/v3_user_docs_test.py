"""The pages a new user opens and the steps an agent reads: links lead somewhere, shown commands do what
the text says, the privacy table is measured."""
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import ROOT, inherited_env, isolated_env

PAGES = ('README.md', 'beyin.md', 'SETUP-V3.md', 'SETUP-WINDOWS.md', 'docs/SETUP-WINDOWS-V2.md', 'docs/v3/KOMUTLAR.md',
         'docs/v3/UPDATE.md', 'docs/v3/PREFERENCES.md', 'docs/v3/MULTI-MACHINE.md')
BLOB = 'https://github.com/avenoxai/avenoxbeyin/blob/main/'
# These open a window or a browser, install a hotkey, write to the clients' or the shell's settings or need the network.
NOT_RUN = ('beyin.py web ac', 'beyin.py yakala kur', 'beyin.py update', 'beyin.py güncelle', 'beyin.py kapi kur', 'beyin.py launcher')
COMMAND = r'[ \t]*(?:python3|py|shasum|mkdir) '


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


class ShownCommandsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='beyin-belge-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.vault = self.base / 'Beynim'
        self.env = inherited_env(**isolated_env(self.base / 'ev'), BEYIN_UPDATES_OFF='1')
        self.vault.mkdir()

    def python(self, *arguments, **options):
        return subprocess.run([sys.executable, *map(str, arguments)], cwd=self.vault, env=self.env, timeout=120,
                              capture_output=True, **options)

    def install(self, *options):
        done = self.python(ROOT / 'scripts/install_v3.py', '--vault', self.vault, '--state', self.base / 'state', *options)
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
        options = self.python('beyin.py', 'update', '--help').stdout.decode()
        for option in set(re.findall(r'beyin\.py update (--[a-z-]+)', ''.join(map(read, PAGES)))) - {'--help'}:
            self.assertIn(option, options)
        # Of a first install, rollback removes Beyin, as the page says.
        for command in sorted(commands, key=lambda text: text.endswith('rollback')):
            done = self.python(*shlex.split(command))
            self.assertEqual(done.returncode, 0, (command, done.stderr))
        self.assertFalse((self.vault / 'beyin.py').exists())

    def test_agent_can_answer_from_the_literal_example_even_in_a_terminal(self):
        self.install()
        recipe = read('beyin.md').split('\n## 5.', 1)[1]
        example = re.search(r'`(\{.*?\})`', recipe)[1]
        (self.vault / 'not.json').write_text(example, encoding='utf-8')
        create, search = split(recipe)[1][0][1]
        saved = self.python(*shlex.split(create.replace('NOTE_JSON', 'not.json'))[1:])
        self.assertEqual(saved.returncode, 0, saved.stderr)
        # The agent needs the fields even when the terminal defaults to human output.
        result = self.python('-c', 'import runpy, sys; sys.stdout.isatty = lambda: True; sys.argv.pop(0); '
                             'runpy.run_path(sys.argv[0], run_name="__main__")', *shlex.split(search)[1:])
        self.assertEqual(result.returncode, 0, result.stderr)
        source = json.loads(example)['source']
        found = next(r for r in json.loads(result.stdout)['records'] if r['source'] == source)
        self.assertIn('Çınar Parkı', found['text'])
        self.assertIn('gölgelik', found['text'])

    def test_quickstart_search_and_receipt_have_a_source_in_a_new_vault(self):
        self.install()
        page = 'docs/v3/QUICKSTART.md'
        for lang, lines in split(read(page))[1]:
            if lang == 'json':
                (self.vault / 'toplanti.json').write_text('\n'.join(lines), encoding='utf-8')
            if lang == 'sh':
                for line in lines:
                    if 'note-create ' in line or 'receipt --event-id' in line:
                        done = self.python(*shlex.split(line)[1:])
                        self.assertEqual(done.returncode, 0, (line, done.stderr))
                if any('receipt --event-id' in line for line in lines):
                    break
        found = self.python(*shlex.split(shown(page, 'context ', '--project'))[1:])
        record = json.loads(found.stdout)['records'][0]
        self.assertEqual(record['source'], 'knowledge/toplanti.md')
        self.assertIn('Deniz', record['text'])
        self.assertTrue(list((self.vault / 'receipts').glob('*.md')))

    def test_index_selftest_finds_the_example_sentence(self):
        self.install()
        page = read('docs/v3/README.md')
        note = self.vault / 'notes/Kopru.md'
        note.parent.mkdir(exist_ok=True)
        note.write_text('Köprü için mavi seçildi.\n', encoding='utf-8')
        commands = next(lines for _, lines in split(page)[1] if any('--add-question' in line for line in lines))
        for line in commands:
            done = self.python(*shlex.split(line)[1:])
            self.assertEqual(done.returncode, 0, (line, done.stderr))
        result = json.loads(self.python('beyin.py', 'selftest', '--mode', 'context').stdout)
        self.assertEqual((result['total'], result['passed']), (1, 1), result)

    def test_project_example_uses_a_folder_created_by_provision(self):
        self.install()
        page = 'docs/v3/RUNTIME.md'
        for step in ('workspace plan', 'workspace provision', 'lint --folder', 'moc --folder',
                     'project-scope add', 'project-scope list'):
            with self.subTest(step=step):
                line = shown(page, step)
                done = self.python(*shlex.split(line)[1:])
                self.assertEqual(done.returncode, 0, (line, done.stderr))
        self.assertEqual(json.loads(done.stdout)['folders']['projects/kariyer'], 'kariyer')

    def test_markdown_task_and_receipt_can_be_followed_in_order(self):
        self.install()
        page = 'docs/v3/MARKDOWN.md'
        lines = read(page).splitlines()
        for step in ('task-create', 'task-update'):
            line = shown(page, 'beyin.py ' + step)
            command, end = line.split(' <<')
            start = lines.index(line) + 1
            body = '\n'.join(lines[start:lines.index(end.strip("'"), start)])
            done = self.python(*shlex.split(command)[1:], input=body.encode())
            self.assertEqual(done.returncode, 0, done.stderr)
        task = json.loads(done.stdout)
        line = shown(page, 'beyin.py receipt ')
        receipt = self.python(*shlex.split(line)[1:])
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        recap = self.python(*shlex.split(shown(page, 'beyin.py recap'))[1:])
        self.assertIn(task['source'], json.loads(recap.stdout)['items'][0]['refs'])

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
            done = self.python(*shlex.split(command)[1:])
            self.assertEqual(done.returncode, 0, done.stderr)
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
            ('JEV', 'state_location', 'effective_state', str(self.base / 'state')),
            ('GLOBAL-BRIDGE', 'global_bridge_paths', 'status', 'ok'),
            ('MULTI-MACHINE', 'hook_paths', 'status', 'ok'),
        ):
            with self.subTest(page=page):
                line = next(line for line in read(f'docs/v3/{page}.md').splitlines()
                            if field in line and 'python3 beyin.py doctor' in line)
                command = re.search(r'`python3 (beyin\.py doctor[^`]*)`', line)[1]
                # A pipe alone would silently switch doctor to JSON, hiding the missing field.
                done = self.python('-c', 'import runpy, sys\nsys.stdout.isatty = lambda: True\n'
                                   'sys.argv.pop(0)\nrunpy.run_path(sys.argv[0], run_name="__main__")', *shlex.split(command))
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
        self.assertEqual({path.name for path in self.vault.iterdir()}, {'Günlük', 'Müşteriler', 'Cüzdan', 'Danışanlar', 'Sağlık', 'Aile'})
        for page in ('README.md', 'SETUP-WINDOWS.md'):  # the two the reader has to think of
            self.assertIn('`Aile`, `Günlük` gibi klasörlere kendin de bak', read(page))

    def test_the_removal_command_finds_an_install_with_its_own_state_folder(self):
        self.install()
        (self.vault / 'sera.md').write_text('# Sera\n', encoding='utf-8')
        steps = self.python('beyin.py', 'kaldir')  # tells, removes nothing
        self.assertEqual(steps.returncode, 0, steps.stderr)
        self.assertIn('--uninstall', steps.stdout.decode())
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
        self.assertEqual(self.python('beyin.py', 'sync').returncode, 0)
        event = {'hook_event_name': 'UserPromptSubmit', 'session_id': 'belge-oturumu', 'cwd': str(self.vault),
                 'prompt': 'Manolya kararı neydi?'}
        hook = self.python('.claude/scripts/beyin_v3_hook.py', '--vault', self.vault, '--state', self.base / 'state',
                           '--harness', 'claude', input=json.dumps(event).encode())
        given = json.loads(hook.stdout)['hookSpecificOutput']['additionalContext']
        listed = self.python('beyin.py', 'context', 'manolya kararı')
        found = {record['source'] for record in json.loads(listed.stdout)['records']}

        def answers(source):
            """Hidden from context, hidden from search, readable, writable."""
            read_back = self.python('beyin.py', 'note-read', source)
            wrote = False
            if read_back.returncode == 0:
                note = json.loads(read_back.stdout)
                request = {'source': source, 'expected_sha256': note['sha256'],
                           'edits': [{'old': 'Manolya kararı', 'new': 'Manolya kararı:'}]}
                edit = self.python('beyin.py', 'note-edit', '--file', '-', input=json.dumps(request).encode())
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
        guide = json.loads(self.python('beyin.py', 'rehber', 'gorev', 'kapanis', '--json').stdout)
        self.assertIn('nottan ya da aranmayan klasörden gelen bilgiyi Last-Session.md', guide['kapanis'])
        # An edit by hand leaves `revision` in the file behind; the command in the text shows the one that counts.
        request = self.base / 'gorev.json'
        request.write_text(json.dumps({'source': 'tasks/fide.md', 'text': 'Fide al.', 'metadata': {
            'id': 'fide', 'title': 'Fide siparişi', 'kind': 'task', 'revision': 1, 'status': 'active', 'owner': 'Deniz',
            'visibility': 'internal'}}), encoding='utf-8')
        self.assertEqual(self.python('beyin.py', 'task-create', '--file', request).returncode, 0)
        task = self.vault / 'tasks/fide.md'
        task.write_text(task.read_text(encoding='utf-8').replace('Fide al.', 'Cuma günü fide al.'), encoding='utf-8')
        shown = re.search(r'`python3 (beyin\.py context "görev başlığı"[^`]*)`', guide['gorev'])[1]
        found = json.loads(self.python(*shlex.split(shown.replace('görev başlığı', 'Fide siparişi'))).stdout)['records'][0]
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
        doctor = self.python('beyin.py', 'doctor', '--human').stdout.decode()
        self.assertIn('Müşteriler', doctor)
        self.assertIn('Yönetilen dosya değişmiş', doctor)
        self.assertEqual(self.python('beyin.py', 'skill-sync').returncode, 0)
        self.assertEqual(['Benim ekim.' in copy.read_text(encoding='utf-8') for copy in copies], [True] * 3)
        skills = {name: read(f'template/.agents/skills/{name}/SKILL.md') for name in
                  ('beyin', 'beyin-doktor', 'beyin-guncelle')}
        self.assertIn('notun aranmayan bir klasörde de durabileceğini', skills['beyin'])
        self.assertIn('`Yönetilen dosya değişmiş` satırı kalmadığından', skills['beyin-doktor'])
        self.assertIn('avenoxbeyin/releases/tag/v', skills['beyin-guncelle'])


if __name__ == '__main__':
    unittest.main()
