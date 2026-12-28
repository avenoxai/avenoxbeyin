from pathlib import Path
import os
import re
import shlex
import unittest
import subprocess
from unittest.mock import patch

from v3_package_helpers import isolated_env
from v3_yakala_helpers import YakalaCase, yakala

SCRIPT = Path(yakala.__file__)
INBOX = '📥 000-Inbox/Yakala'
TEMPLATE = 'beyne-at-web-clipper.json'
OWN_SKILL = '---\nname: beyin-yakala\ndescription: kendi skill\'im\n---\nbenim\n'

class InstallCase(YakalaCase):
    def setUp(self):
        super().setUp()
        self.env = isolated_env(self.root / 'home')
        self.env['XDG_DATA_HOME'] = str(self.root / 'data')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

    def kur(self, folder=None):
        return yakala.install(self.vault, self.state, hotkey=False, folder_spec=folder)

class YakalaKurLinksTest(InstallCase):
    def setUp(self):
        super().setUp()
        self.outside = self.root / 'outside'
        self.outside.mkdir()

    def kur_from(self, engine, folder=None):
        with patch.object(yakala, '__file__', str(engine / SCRIPT.name)):
            self.kur(folder)
        skill = (self.vault / '.agents/skills/beyin-yakala/SKILL.md').read_text(encoding='utf-8')
        return skill, re.search(r'python3 .+? --vault \. isle --json', skill).group(0)

    def assert_quoted(self, line, engine, cwd):
        self.assertEqual(shlex.split(line)[:4], ['python3', engine, '--vault', '.'])
        subprocess.run(['sh', '-c', ':' + line[len('python3'):]], cwd=cwd, env=self.env, timeout=60, check=True)
        self.assertEqual([path.name for path in cwd.glob('PWNED*')], [])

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
        self.link(self.vault / INBOX, self.outside, folder=True)
        self.assertRaisesRegex(ValueError, 'sembolik bag', self.kur)
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertFalse((self.state / 'yakala.json').exists())
        self.assertFalse((self.vault / '.agents').exists())

    def test_kur_never_writes_the_skill_through_a_folder_link(self):
        self.link(self.vault / '.agents', self.outside, folder=True)
        result = self.kur()
        self.assertEqual(list(self.outside.iterdir()), [])
        self.assertIn('.agents/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.claude/skills/beyin-yakala/SKILL.md', result['skill'])
        yakala.uninstall(self.vault, self.state)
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
        self.link(global_skills / 'bagli-skill', f'../../{self.vault.name}/.agents/skills/bagli', folder=True)
        (self.vault / '.claude').mkdir()
        self.link(self.vault / '.claude/skills', global_skills, folder=True)
        result = self.kur()
        self.assertEqual(sorted(path.name for path in global_skills.iterdir()), ['bagli-skill', 'baska-skill'])
        self.assertIn('.claude/skills/beyin-yakala', result['skill_atlandi'])
        self.assertIn('.agents/skills/beyin-yakala/SKILL.md', result['skill'])

    def test_kur_and_kaldir_keep_the_one_source_link_layout(self):
        agents = self.vault / '.agents/skills/baska'
        agents.mkdir(parents=True)
        (agents / 'SKILL.md').write_text('---\nname: baska\n---\n', encoding='utf-8')
        (self.vault / '.claude/skills').mkdir(parents=True)
        self.link(self.vault / '.claude/skills/baska', '../../.agents/skills/baska', folder=True)
        result = self.kur()
        mirror = self.vault / '.claude/skills/beyin-yakala'
        self.assertTrue(mirror.is_symlink())
        self.assertIn('.claude/skills/beyin-yakala -> .agents', result['skill'])
        again = self.kur()  # re-run after an update: the link stays, nothing is written through it twice
        self.assertTrue(mirror.is_symlink())
        self.assertEqual(again['skill'], result['skill'])
        removed = yakala.uninstall(self.vault, self.state)['kaldirilan']
        self.assertIn('.claude/skills/beyin-yakala', removed)
        self.assertFalse(os.path.lexists(mirror) or (self.vault / '.agents/skills/beyin-yakala').exists())

    def test_users_own_skill_is_neither_mirrored_nor_uninstalled(self):
        own = self.vault / '.agents/skills/beyin-yakala'
        own.mkdir(parents=True)
        (own / 'SKILL.md').write_text(OWN_SKILL, encoding='utf-8')
        (own.parent / 'baska').mkdir()
        link = self.vault / '.claude/skills/beyin-yakala'
        link.parent.mkdir(parents=True)
        self.link(link.parent / 'baska', '../../.agents/skills/baska', folder=True)
        self.assertEqual(self.kur()['skill'], [])
        self.assertFalse(os.path.lexists(link))
        self.link(link, '../../.agents/skills/beyin-yakala', folder=True)
        self.kur()
        self.assertNotIn('.claude/skills/beyin-yakala', yakala.uninstall(self.vault, self.state)['kaldirilan'])
        self.assertTrue(link.is_symlink())
        self.assertEqual((own / 'SKILL.md').read_text(encoding='utf-8'), OWN_SKILL)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_quotes_an_engine_path_for_the_shell(self):
        engine = self.root / 'indirilen $(touch PWNED) `touch PWNED2` "q"'
        cwd = self.root / 'agent'
        cwd.mkdir()
        _skill, line = self.kur_from(engine)
        self.assert_quoted(line, str((engine / SCRIPT.name).resolve()), cwd)
        self.assertEqual(list(cwd.iterdir()), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_quotes_an_engine_path_inside_the_vault(self):
        for name in ('Paylasilan $(touch PWNED) `touch PWNED2` "q";touch PWNED3', 'Benim Araclarim'):
            with self.subTest(name=name):
                engine = self.vault / name
                _skill, line = self.kur_from(engine)
                self.assert_quoted(line, name + '/' + SCRIPT.name, self.vault)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell expansion; Windows gets PowerShell quoting from _shell_arg')
    def test_skill_command_keeps_an_engine_path_under_the_default_inbox(self):
        engine = self.vault / INBOX / 'avenoxbeyin/scripts'
        expected = (engine / SCRIPT.name).relative_to(self.vault).as_posix()
        for name in ("Gelen'$(touch PWNED)'x", 'Gelen'):
            with self.subTest(name=name):
                (self.vault / name).mkdir()
                skill, line = self.kur_from(engine, name)
                self.assertIn(name, skill)
                self.assert_quoted(line, expected, self.vault)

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
