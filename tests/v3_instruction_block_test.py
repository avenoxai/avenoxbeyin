"""The block Beyin keeps in AGENTS.md and CLAUDE.md: what it tells an agent, and the user's text around it."""
import base64
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import textwrap
import unittest

from v3_line_endings_test import remember_conversions
from v3_in_process import as_text, beyin_here, install_here
from v3_package_helpers import ScratchDirectory, build_package, inherited_env, run_installer, run_python

ROOT = Path(os.environ.get('BEYIN_TEST_REPO', Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_companion as companion

START, END = '<!-- beyin-v3:start -->', '<!-- beyin-v3:end -->'
ROUTERS = ('AGENTS.md', 'CLAUDE.md')
ENGLISH = ('What the user states directly (a preference, decision or fact) is not an inference: record it promptly '
           'without waiting to be asked, and never record your own inference as fact.')
# #375: "record it promptly" is about timing; the target of a correction is chosen first.
SCOPE_ENGLISH = ('Choose the place first: a rule for every job goes to Kurallar.md, a rule of one project to `Kurallar.md` in its existing folder '
                 '(`🏰 300-Projects/<project>/` or `projects/<project>/`) with a one-line pointer in the main file.')
CLAUSES = (ENGLISH, SCOPE_ENGLISH)
NOTE = '\nKullanıcının kendi notu: bu paragraf blok dışında ve korunmalı.\n'
RULES = '# Kurallarım\nUSER_RULE_SENTINEL: yalnız AGENTS.md içinde yaşar.\n'
CLAUDE = '# Claude kuralları\nBu dosya kendi talimatlarını taşır.\n'
IMPORT = b'@AGENTS.md\n'

def hard_wrapped_lines(text):
    """Lines that continue the paragraph or list item above them (#361); fences and tables are skipped."""
    if text.startswith('---\n'):
        text = text.split('\n---\n', 1)[1]
    text = re.sub(r'^```.*?^```[^\n]*', '\n', text, flags=re.M | re.S)
    item = re.compile(r'(?:[-*] |\d+\. |\*\*)')
    found = []
    for paragraph in re.split(r'\n\s*\n', text.strip()):
        if paragraph.startswith(('#', '|')):
            continue
        first, *rest = paragraph.splitlines()
        found.extend(line for line in rest if not (item.match(first) and item.match(line)))
    return found

def block_env():
    return inherited_env(BEYIN_V3_NO_SPAWN='1', PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8',
                         BEYIN_UPDATES_OFF='1')

def inside(text):
    _, block = text.split(START)
    block, _ = block.split(END)
    return block

class InstalledCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        remember_conversions(cls.addClassCleanup)

    def beyin(self, *args, process=False, text=False):
        if process:
            result = as_text(run_python(self.vault / 'beyin.py', args, self.vault, self.env))
        else:
            result = as_text(beyin_here(self.vault, self.env, *args))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout if text else json.loads(result.stdout)

class BlockTextTest(InstalledCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        root = Path(cls.enterClassContext(ScratchDirectory()))
        cls.vault, cls.state, cls.env = root / 'Örnek Beyin', root / 'state', block_env()
        cls.vault.mkdir()
        (cls.vault / 'CLAUDE.md').write_bytes(CLAUDE.encode())
        result = run_installer(cls.vault, cls.state, cls.env, '--version', '3.0.0', cwd=cls.vault, bytecode=False,
                               text=True)
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.blocks = {name: inside((cls.vault / name).read_text(encoding='utf-8')) for name in ROUTERS}

    def test_generated_block_gives_each_rule_once(self):
        for name, block in self.blocks.items():
            with self.subTest(file=name):
                for rule in (*CLAUSES, 'existing notes change only through `note-read` and `note-edit`',
                             'Only when the user asks: `beyin-kontrol`'):  # #465
                    self.assertIn(rule, block)
                self.assertEqual(block.count('`note-edit`'), 1)
                self.assertNotIn('istenmesini beklemeden', block)  # the same rule a second time, in Turkish
                self.assertLess(len(block.encode('utf-8')), 3700)  # every session pays for it
                self.assertNotIn("kural olarak Kurallar'a", block)  # the target of a correction is chosen first (#375)
                for paragraph in block.strip().split('\n\n'):
                    if not paragraph.strip().startswith('##'):
                        self.assertNotIn('\n', paragraph.strip())
                closing = next(line for line in block.split('\n') if 'rehber kapanis' in line)
                self.assertLess(closing.index('Threads.md'), closing.index('`rehber bilgi`'))
                self.assertTrue(closing.endswith('and the source-linked receipt last.'), closing)
        router = (ROOT / 'template/CLAUDE.md').read_text(encoding='utf-8')
        for term in ('note-read', 'note-edit', 'knowledge/index.md', 'knowledge/connections/', 'receipt en son'):
            self.assertIn(term, router)
        steps = self.beyin('rehber', 'bilgi', text=True)  # the block names the steps, `rehber` holds them
        for term in ('knowledge/index.md kaydını tek satır olacak biçimde güncelle', '`knowledge/connections/`'):
            self.assertIn(term, steps)

    def test_the_skill_names_a_correction_target_the_hook_really_scopes(self):
        skill = ' '.join((ROOT / 'template/.claude/scripts/beyin_v3_rehber.py').read_text(encoding='utf-8').split())
        for target in ('mevcut-proje-klasörü', '🏰 300-Projects/<proje>', 'projects/<proje>'):
            self.assertIn(target + '/Kurallar.md', skill)
        # Every folder the product looks for projects in is named (#456, #475).
        for folder in ('projects', 'Projeler', 'projeler'):
            self.assertIn('`' + folder + '/' + '`', skill)
        pointer = re.search(r'`(- \[kapsam: <proje>\][^`]*)`', skill)[1].replace('<proje>', 'alpha')
        self.assertIn('mevcut-proje-klasörü/Kurallar.md', pointer)
        for project in ('alpha', None):
            self.assertEqual(companion.filter_scoped_rules(pointer, project), pointer)
        self.assertNotIn('alpha', companion.filter_scoped_rules(pointer, 'beta'))
        texts = [skill, companion.STARTERS['Kurallar.md'], *((ROOT / name).read_text(encoding='utf-8') for name in (
            'template/CLAUDE.md', 'template/🔮 850-Companion/Kurallar.md'))]
        for text in texts:
            self.assertIn('projects/<proje>/Kurallar.md', ' '.join(text.split()))
        self.assertNotRegex(''.join(texts) + self.blocks['AGENTS.md'], r'[\u2013\u2014\u00e2]')

    def test_router_and_starter_skills(self):
        # #361: a paragraph wrapped by hand near 80 columns splits a sentence in agent context.
        skills = list((ROOT / 'template/.agents/skills').glob('*/SKILL.md'))
        for path in [ROOT / 'template/CLAUDE.md', *skills]:
            self.assertFalse(hard_wrapped_lines(path.read_text(encoding='utf-8')), path)
        installed = {p.name for p in (self.vault / '.agents/skills').iterdir()}
        self.assertIn('veri-cek', installed)
        named = self.blocks['AGENTS.md'].partition('Skills are in `.agents/skills/<name>/SKILL.md`. ')[2].partition('\n')[0]
        self.assertEqual(set(re.findall(r'`(beyin[a-z-]*|veri-cek)`', named)), installed)
        asked = named.partition('Only when the user asks: ')[2]
        self.assertIn('`beyin-kontrol` checks whether', asked)
        self.assertIn('`veri-cek` brings over', asked)
        self.assertIn('`beyin-neler` shows what', asked)

    def test_block_carries_no_machine_path(self):
        # #112: AGENTS.md may be synced between machines; the block must read the same on each.
        with ScratchDirectory(prefix='beyin-instruction-block-') as folder:
            vault, state = Path(folder) / 'İkinci Makine' / 'Beyin', Path(folder) / 'other-state'
            vault.mkdir(parents=True)
            (vault / 'CLAUDE.md').write_bytes(CLAUDE.encode())
            result = install_here(vault, state, self.env, cwd=vault, text=True, repeated=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            for name, block in self.blocks.items():
                with self.subTest(file=name):
                    self.assertEqual(block, inside((vault / name).read_text(encoding='utf-8')))
                    for machine in (self.vault, self.state, vault, sys.executable, self.vault.as_posix(),
                                    '.claude/scripts/beyin_v3_cli.py'):
                        self.assertNotIn(str(machine), block)
                    self.assertIn('beyin.py sync', block)

    def test_block_answers_period_and_open_work_questions_with_a_command_that_does(self):
        (self.vault / 'tasks').mkdir(exist_ok=True)
        (self.vault / 'tasks/kasko.md').write_text(
            '---\n' + json.dumps({'kind': 'task', 'id': 'kasko', 'title': 'Kasko', 'status': 'active',
                                  'due_at': '2026-01-05'}) + '\n---\n# Kasko\n', encoding='utf-8')
        self.beyin('sync')
        self.beyin('receipt', '--harness', 'claude', '--event-id', 'zirkon', '--ref', 'tasks/kasko.md',
                   '--summary', 'Zirkon teklifi hazır.')
        weekly, dated = re.findall(r'`(?:python3 beyin\.py )?(recap [^`]*)`', self.blocks['AGENTS.md'])
        shown = self.beyin(*weekly.split(), text=True)
        self.assertIn('Zirkon teklifi hazır.', shown)
        self.assertIn('Kasko', shown)
        shown = self.beyin(*dated.replace('YYYY-MM-DD', date.today().isoformat()).split(), text=True)
        self.assertIn('Zirkon teklifi hazır.', shown)

class RouterFilesTest(InstalledCase):
    def setUp(self):
        self.base = Path(self.enterContext(ScratchDirectory()))
        self.vault, self.state, self.env = self.base / 'Örnek Beyin', self.base / 'state', block_env()
        self.vault.mkdir()

    def install(self, *extra):
        result = install_here(self.vault, self.state, self.env, '--version', '3.0.0', *extra, cwd=self.vault, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def update(self):
        package = self.base / 'upgrade.zip'
        build_package(package, '3.0.3', self.env)
        self.assertEqual(self.beyin('update', '--package', package)['version'], '3.0.3')

    def install_conflict(self):
        result = install_here(self.vault, self.state, self.env, cwd=self.vault, text=True)
        self.assertEqual(result.returncode, 1, result.stdout)
        return json.loads(result.stderr)['message']

    def seed(self, name, text):
        (self.vault / name).write_bytes(text.encode())
        return text.encode()

    def read(self, name):
        return (self.vault / name).read_text(encoding='utf-8')

    def block(self, name='AGENTS.md'):
        return inside(self.read(name))

    def manifest(self):
        return json.loads((self.state / 'v3-install.json').read_text(encoding='utf-8'))

    def record(self, installed):
        manifest = self.manifest()
        for name, data in installed.items():
            manifest['files'].setdefault(name, {'original': None}).update(
                installed_hash=hashlib.sha256(data).hexdigest(), installed_content=base64.b64encode(data).decode())
        (self.state / 'v3-install.json').write_text(json.dumps(manifest), encoding='utf-8')

    def as_previous_install(self, original):
        """Leave CLAUDE.md and its manifest entry exactly as the pre-#84 installer did."""
        data = self.seed('CLAUDE.md', (original or '').rstrip() + '\n\n' + START + self.block() + END + '\n')
        self.record({'CLAUDE.md': data})
        manifest = self.manifest()
        manifest['files']['CLAUDE.md']['original'] = base64.b64encode(original.encode()).decode() if original else None
        (self.state / 'v3-install.json').write_text(json.dumps(manifest), encoding='utf-8')
        return data

    def older_routers(self, wrap=False):
        """Both routers as a release before these clauses wrote them; `wrap` as up to 3.10.0, near 80 columns."""
        found = {}
        for name in ROUTERS:
            text = self.read(name)
            for sentence in CLAUSES:
                text, count = re.subn(r'\s*' + re.escape(sentence), '', text, count=1)
                self.assertEqual(count, 1, 'clause missing from generated ' + name)
            before, rest = text.split(START)
            block, after = rest.split(END)
            if wrap:
                block = '\n' + '\n\n'.join(part if part.startswith('##') else
                                           textwrap.fill(part, 80, break_long_words=False, break_on_hyphens=False)
                                           for part in block.strip().split('\n\n')) + '\n'
            found[name] = (before + START + block + END + after).encode()
        return found

    def downgrade(self, wrap=False):
        older = self.older_routers(wrap)
        self.record(older)
        for name, data in older.items():
            (self.vault / name).write_bytes(data + (NOTE.encode() if name == 'AGENTS.md' else b''))

    def assert_current(self, fresh):
        self.assertEqual({name: self.block(name) for name in ROUTERS}, fresh)
        self.assertIn(NOTE.strip(), self.read('AGENTS.md'))

    def installed_routers(self):
        self.seed('CLAUDE.md', CLAUDE)
        self.install()
        return {name: self.block(name) for name in ROUTERS}

    def test_update_and_rollback_over_previous_block_keep_working(self):
        # An update finds the block by its markers and swaps its text; it must not add a second block (#361).
        fresh = self.installed_routers()
        self.downgrade(wrap=True)
        before = {name: (self.vault / name).read_bytes() for name in ROUTERS}
        self.update()
        self.assert_current(fresh)
        self.assertEqual(self.beyin('rollback', process=True)['status'], 'rolled_back')
        self.assertEqual({name: (self.vault / name).read_bytes() for name in ROUTERS}, before)

    def test_reinstall_over_previous_block_adopts_the_clause_and_keeps_user_text(self):
        claude = CLAUDE.encode()
        fresh = self.installed_routers()
        self.assertTrue(self.read('CLAUDE.md').startswith(CLAUDE))
        for eol in (b'\n', b'\r\n'):
            with self.subTest(eol=eol):
                self.downgrade()
                path = self.vault / 'AGENTS.md'
                path.write_bytes(path.read_bytes().replace(b'\n', eol))
                self.install()
                self.assert_current(fresh)
        self.install('--uninstall')
        self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), claude)

    def test_router_synced_from_a_machine_already_updated_does_not_conflict(self):
        # Machine A updated and pushed its routers; machine B pulled them before its own update.
        fresh = self.installed_routers()
        claude = (self.vault / 'CLAUDE.md').read_bytes()
        self.record(self.older_routers())  # B's own install record is the older block
        self.seed('AGENTS.md', self.read('AGENTS.md') + NOTE)
        self.install()
        self.assert_current(fresh)
        self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), claude)
        # An edit inside the block is still the user's and still stops the installer.
        self.record(self.older_routers())
        self.seed('AGENTS.md', self.read('AGENTS.md').replace('beyin.py sync', 'beyin.py sync # benim'))
        self.assertIn('managed file changed', self.install_conflict())

    def test_missing_claude_md_is_created_as_an_agents_md_import(self):
        rules = self.seed('AGENTS.md', RULES.replace('\n', '  \n'))  # two spaces: a Markdown line break
        self.install()
        for step in ('install', 'reinstall', 'update'):
            with self.subTest(step):
                if step == 'reinstall':
                    self.install()
                elif step == 'update':  # from a release that gave CLAUDE.md the block and nothing else
                    self.as_previous_install(None)
                    self.update()
                self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), IMPORT)
                self.assertIsNone(self.manifest()['files']['CLAUDE.md']['original'])
                self.assertTrue((self.vault / 'AGENTS.md').read_bytes().startswith(rules))
                self.block()
        self.install('--uninstall')
        self.assertFalse((self.vault / 'CLAUDE.md').exists())
        self.assertEqual((self.vault / 'AGENTS.md').read_bytes(), rules)

    def test_claude_md_that_imports_agents_md_is_not_given_a_second_block(self):
        original = CLAUDE + '\n@AGENTS.md\n'
        rules, claude = self.seed('AGENTS.md', RULES), self.seed('CLAUDE.md', original)
        self.install()
        self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), claude)
        self.assertNotIn('CLAUDE.md', self.manifest()['files'])
        self.block()
        # An earlier release did add one. Taken out by hand it is no conflict; an update takes it out itself.
        self.as_previous_install(original)
        edited = self.seed('CLAUDE.md', original + '\nKullanıcı bloğu elle kaldırdı.\n')
        self.install()
        self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), edited)
        original = CLAUDE + '\n@./AGENTS.md\n'  # the other spelling of the import
        claude = original.encode()
        self.as_previous_install(original)
        self.update()
        self.assertEqual((self.vault / 'CLAUDE.md').read_bytes(), claude)
        self.block()
        self.install('--uninstall')
        self.assertEqual([(self.vault / name).read_bytes() for name in ROUTERS], [rules, claude])

    def test_symlinked_router_is_written_once(self):
        for link, target in (ROUTERS[::-1], ROUTERS):
            with self.subTest(link=link):
                self.vault, self.state = self.base / ('vault-' + link), self.base / ('state-' + link)
                self.vault.mkdir()
                rules = self.seed(target, RULES)
                try:
                    (self.vault / link).symlink_to(target)
                except OSError:
                    self.skipTest('symlink unavailable on host')
                for _ in range(2):
                    self.install()
                self.assertTrue((self.vault / link).is_symlink())
                self.assertIn(target, self.manifest()['files'])
                self.assertNotIn(link, self.manifest()['files'])
                self.block(target)
                self.install('--uninstall')
                self.assertTrue((self.vault / link).is_symlink())
                self.assertEqual((self.vault / target).read_bytes(), rules)

    def test_user_edits_to_claude_md_still_conflict_or_survive(self):
        self.install()
        path = self.vault / 'CLAUDE.md'

        def assert_conflict(text):
            edited = self.seed('CLAUDE.md', text)
            self.assertIn('Reinstall conflict: managed file changed CLAUDE.md', self.install_conflict())
            self.assertEqual(path.read_bytes(), edited)

        assert_conflict('# Kendi Claude dosyam, import yok\n')
        created = self.as_previous_install(None).decode()
        assert_conflict(created.replace('## V3 companion', '## Edited companion'))
        # Text the user added around the block is theirs: the block is refreshed, the file is not replaced.
        self.seed('CLAUDE.md', created + NOTE)
        self.install()
        self.assertIn(NOTE.strip(), self.read('CLAUDE.md'))
        self.block('CLAUDE.md')
        assert_conflict(CLAUDE + '\n@AGENTS.md\n\n' + START + '\nkullanıcı düzenlemesi\n' + END + '\n')

    def test_managed_file_matching_planned_content_survives_reinstall(self):
        """#189: a managed file another machine already moved to this release is not a conflict.

        The record still names the older release this machine installed, so neither the hash nor
        the stored content matches the disk; only the planned bytes do. A CRLF checkout of those
        bytes is the same file. An edit on top of them, or of the older bytes, still conflicts.
        """
        names = ('.claude/scripts/beyin_v3_hook.py', '.agents/skills/beyin/SKILL.md', 'beyin.py')
        self.install()
        planned = {name: (self.vault / name).read_bytes() for name in names}
        older = {name: data + b'\n# older release\n' for name, data in planned.items()}
        self.record(older)
        (self.vault / 'beyin.py').write_bytes(planned['beyin.py'].replace(b'\n', b'\r\n'))
        self.install()
        for name in names:
            self.assertEqual((self.vault / name).read_bytes(), planned[name])
            self.assertEqual(self.manifest()['files'][name]['installed_hash'],
                             hashlib.sha256(planned[name]).hexdigest())
        name = names[0]
        self.record({name: older[name]})
        for edited in (planned[name] + b'\n# custom user edit\n', older[name] + b'# custom user edit\n'):
            (self.vault / name).write_bytes(edited)
            self.assertIn('Reinstall conflict: managed file changed ' + name, self.install_conflict())
            self.assertEqual((self.vault / name).read_bytes(), edited)

if __name__ == '__main__':
    unittest.main()
