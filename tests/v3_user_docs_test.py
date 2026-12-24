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
# These open a window or a browser, install a hotkey or need the network.
NOT_RUN = ('beyin.py web ac', 'beyin.py yakala kur', 'beyin.py update')


def read(name):
    return (ROOT / name).read_text(encoding='utf-8')


def without_code(text):
    return re.sub(r'(?ms)^[ \t]*```.*?^[ \t]*```', '', text)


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
            for block in re.findall(r'(?ms)^[ \t]*```(?:sh|bash)?\n(.*?)^[ \t]*```', read(page)):
                for line in block.splitlines():
                    if re.match(r'\s*(?:python3|py|shasum|mkdir) ', line):
                        self.assertNotIn(' #', line, page)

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
        # Of a first install, rollback removes Beyin, as the page says.
        for command in sorted(commands, key=lambda text: text.endswith('rollback')):
            done = self.python(*shlex.split(command))
            self.assertEqual(done.returncode, 0, (command, done.stderr))
        self.assertFalse((self.vault / 'beyin.py').exists())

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
