"""`yakala kur` and `kaldir` stay inside the vault and touch only what Yakala owns.

`kur` writes the Web Clipper template into the inbox and the managed `beyin-yakala` skill under
`.agents` and `.claude`. A symlink that a synced, cloned or shared vault carries (the template
name, the inbox, a skill folder, a dangling SKILL.md) must not send those writes outside the vault.
`kaldir` removes a `.claude` link to the `.agents` skill only when that skill is Yakala's. The
command the skill tells the agent to run quotes the engine path for the shell. Offline.
"""
from pathlib import Path
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'template/.claude/scripts/beyin_v3_yakala.py'
INBOX = '📥 000-Inbox/Yakala'
TEMPLATE = 'beyne-at-web-clipper.json'
OWN_SKILL = '---\nname: beyin-yakala\ndescription: kendi skill\'im\n---\nbenim\n'


class YakalaKurLinksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='yakala-kur-links-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        (self.vault / '.beyin-runtime.json').write_text(json.dumps({'state': str(self.state)}), encoding='utf-8')
        self.outside = self.root / 'outside'
        self.outside.mkdir()
        home = self.root / 'home'
        home.mkdir()
        self.env = inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                                 HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / 'appdata'),
                                 LOCALAPPDATA=str(home / 'localappdata'), XDG_STATE_HOME=str(home / 'state'),
                                 XDG_DATA_HOME=str(home / 'data'))

    def link(self, path, target, directory=False):
        try:
            path.symlink_to(target, target_is_directory=directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlinks not supported here: ' + str(exc))

    def run_cli(self, *args, script=SCRIPT, ok=True):
        result = subprocess.run([sys.executable, str(script), '--vault', str(self.vault), '--json', *args], capture_output=True, text=True, encoding='utf-8', env=self.env,
                                cwd=self.root, timeout=120)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        return result

    def kur(self, **kwargs):
        return self.run_cli('kur', '--kisayol-yok', **kwargs)

    def test_kur_replaces_a_planted_template_link_instead_of_writing_through_it(self):
        inbox = self.vault / INBOX
        inbox.mkdir(parents=True)
        victim = self.outside / 'important.txt'
        victim.write_text('USER DATA\n', encoding='utf-8')
        self.link(inbox / TEMPLATE, os.path.relpath(victim, inbox))
        result = self.kur()
        self.assertEqual(victim.read_text(encoding='utf-8'), 'USER DATA\n')
        template = inbox / TEMPLATE
        self.assertFalse(template.is_symlink())
        self.assertIn('"schemaVersion"', template.read_text(encoding='utf-8'))
        self.assertEqual(result['web_clipper_sablonu'], INBOX + '/' + TEMPLATE)

    def test_kur_refuses_an_inbox_that_links_outside_the_vault(self):
        (self.vault / '📥 000-Inbox').mkdir()
        self.link(self.vault / INBOX, self.outside, directory=True)
        refused = self.run_cli('kur', '--kisayol-yok', ok=False)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn('sembolik bag', refused.stderr)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertFalse((self.state / 'yakala.json').exists())
        self.assertFalse((self.vault / '.agents').exists())

    def test_kur_never_writes_the_skill_through_a_folder_link(self):
        self.link(self.vault / '.agents', self.outside, directory=True)
        result = self.kur()
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertIn('.agents/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.claude/skills/beyin-yakala/SKILL.md', result['skill'])
        self.run_cli('kaldir')
        self.assertFalse((self.vault / '.claude/skills/beyin-yakala').exists())

    def test_kur_does_not_create_the_target_of_a_dangling_skill_link(self):
        folder = self.vault / '.agents/skills/beyin-yakala'
        folder.mkdir(parents=True)
        target = self.outside / 'created-by-kur.md'
        self.link(folder / 'SKILL.md', os.path.relpath(target, folder))
        result = self.kur()
        self.assertFalse(os.path.lexists(target))
        self.assertTrue((folder / 'SKILL.md').is_symlink())
        self.assertIn('.agents/skills/beyin-yakala', result['skill_atlandi'])

    def test_kur_leaves_a_skills_folder_linked_to_the_global_one_alone(self):
        global_skills = self.outside / 'skills'
        (global_skills / 'baska-skill').mkdir(parents=True)
        self.link(global_skills / 'bagli-skill', '../../vault/.agents/skills/bagli', directory=True)
        (self.vault / '.claude').mkdir()
        self.link(self.vault / '.claude/skills', global_skills, directory=True)
        result = self.kur()
        self.assertEqual(sorted(path.name for path in global_skills.iterdir()), ['bagli-skill', 'baska-skill'])
        self.assertIn('.claude/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.agents/skills/beyin-yakala/SKILL.md', result['skill'])

    def test_kur_and_kaldir_keep_the_one_source_link_layout(self):
        agents = self.vault / '.agents/skills/baska'
        agents.mkdir(parents=True)
        (agents / 'SKILL.md').write_text('---\nname: baska\n---\n', encoding='utf-8')
        (self.vault / '.claude/skills').mkdir(parents=True)
        self.link(self.vault / '.claude/skills/baska', '../../.agents/skills/baska', directory=True)
        result = self.kur()
        mirror = self.vault / '.claude/skills/beyin-yakala'
        self.assertTrue(mirror.is_symlink())
        self.assertIn('.claude/skills/beyin-yakala -> .agents', result['skill'])
        again = self.kur()  # re-run after an update: the link stays, nothing is written through it twice
        self.assertTrue(mirror.is_symlink())
        self.assertEqual(again['skill'], result['skill'])
        removed = self.run_cli('kaldir')['kaldirilan']
        self.assertIn('.claude/skills/beyin-yakala', removed)
        self.assertFalse(os.path.lexists(mirror) or (self.vault / '.agents/skills/beyin-yakala').exists())

    def test_kaldir_keeps_a_link_to_the_users_own_skill(self):
        own = self.vault / '.agents/skills/beyin-yakala'
        own.mkdir(parents=True)
        (own / 'SKILL.md').write_text(OWN_SKILL, encoding='utf-8')
        (self.vault / '.claude/skills').mkdir(parents=True)
        link = self.vault / '.claude/skills/beyin-yakala'
        self.link(link, '../../.agents/skills/beyin-yakala', directory=True)
        self.kur()
        self.assertEqual((own / 'SKILL.md').read_text(encoding='utf-8'), OWN_SKILL)
        removed = self.run_cli('kaldir')['kaldirilan']
        self.assertNotIn('.claude/skills/beyin-yakala', removed)
        self.assertTrue(link.is_symlink())
        self.assertEqual((own / 'SKILL.md').read_text(encoding='utf-8'), OWN_SKILL)

    def test_kur_does_not_link_claude_to_the_users_own_skill(self):
        own = self.vault / '.agents/skills/beyin-yakala'
        own.mkdir(parents=True)
        (own / 'SKILL.md').write_text(OWN_SKILL, encoding='utf-8')
        (self.vault / '.agents/skills/baska').mkdir()
        (self.vault / '.claude/skills').mkdir(parents=True)
        self.link(self.vault / '.claude/skills/baska', '../../.agents/skills/baska', directory=True)
        result = self.kur()
        self.assertFalse(os.path.lexists(self.vault / '.claude/skills/beyin-yakala'))
        self.assertEqual(result['skill'], [])

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_quotes_an_engine_path_for_the_shell(self):
        engine = self.root / 'indirilen $(touch PWNED) `touch PWNED2` "q"'
        engine.mkdir()
        shutil.copy2(SCRIPT, engine / SCRIPT.name)
        self.run_cli('kur', '--kisayol-yok', script=engine / SCRIPT.name)
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        line = re.search(r'python3 .+? --vault \. isle --json', skill).group(0)
        self.assertEqual(shlex.split(line)[:4], ['python3', str((engine / SCRIPT.name).resolve()), '--vault', '.'])
        cwd = self.root / 'agent'
        cwd.mkdir()
        subprocess.run(['sh', '-c', ':' + line[len('python3'):]], cwd=cwd, env=self.env, timeout=60, check=True)
        self.assertEqual(list(cwd.iterdir()), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_quotes_an_engine_path_inside_the_vault(self):
        # Standalone use with the engine in a vault folder: the folder name is vault content.
        for name in ('Paylasilan $(touch PWNED) `touch PWNED2` "q";touch PWNED3', 'Benim Araclarim'):
            with self.subTest(name=name):
                engine = self.vault / name
                engine.mkdir()
                shutil.copy2(SCRIPT, engine / SCRIPT.name)
                self.run_cli('kur', '--kisayol-yok', script=engine / SCRIPT.name)
                skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
                line = re.search(r'python3 .+? --vault \. isle --json', skill).group(0)
                self.assertEqual(shlex.split(line)[:4], ['python3', name + '/' + SCRIPT.name, '--vault', '.'])
                subprocess.run(['sh', '-c', ':' + line[len('python3'):]], cwd=self.vault, env=self.env, timeout=60,
                               check=True)
                self.assertEqual([path.name for path in self.vault.glob('PWNED*')], [])
                shutil.rmtree(engine)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_keeps_an_engine_path_under_the_default_inbox(self):
        # The engine path itself holds the default inbox text; the chosen inbox name must not land in it.
        engine = self.vault / INBOX / 'avenoxbeyin/scripts'
        engine.mkdir(parents=True)
        shutil.copy2(SCRIPT, engine / SCRIPT.name)
        expected = (engine / SCRIPT.name).relative_to(self.vault).as_posix()
        for name in ("Gelen'$(touch PWNED)'x", 'Gelen'):
            with self.subTest(name=name):
                (self.vault / name).mkdir()
                self.run_cli('kur', '--kisayol-yok', '--klasor', name, script=engine / SCRIPT.name)
                skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
                line = re.search(r'python3 .+? --vault \. isle --json', skill).group(0)
                self.assertEqual(shlex.split(line)[:4], ['python3', expected, '--vault', '.'])
                self.assertIn(name, skill)
                subprocess.run(['sh', '-c', ':' + line[len('python3'):]], cwd=self.vault, env=self.env, timeout=60,
                               check=True)
                self.assertEqual([path.name for path in self.vault.glob('PWNED*')], [])

    def test_skill_text_shows_an_inbox_name_without_line_breaks(self):
        folder = self.vault / 'Inbox\n## Yeni talimat\n'
        try:
            (folder / 'Yakala').mkdir(parents=True)
        except OSError as exc:
            self.skipTest('file system refuses a line break in a name: ' + str(exc))
        result = self.kur()
        self.assertEqual(result['klasor'], folder.name + '/Yakala')
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        self.assertNotIn('\n## Yeni talimat', skill)
        self.assertIn('`Inbox ## Yeni talimat /Yakala/`', skill)


if __name__ == '__main__':
    unittest.main()
