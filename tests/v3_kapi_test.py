"""Kapı: link a project folder from inside it. Isolated homes and scratch vaults only; no real window
(the window test runs only with BEYIN_TEST_PENCERE=1) and never the user's client settings."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from v3_package_helpers import clean_environ, install, snapshot

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_bridge as bridge
import beyin_v3_kapi as kapi

# Client locations a developer's or agent's shell may carry; a test must never follow them.
CLIENT_ENV = ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME')
# Every flag a bridge from before Kapı parses: a Kapı command line must stay inside this set.
PRE_KAPI_FLAGS = {'--vault', '--state', '--harness', '--context-chars', '--event', '--native-event'}


def no_window(text):
    raise AssertionError('the window must not open here')


def git_init(folder):
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(['git', 'init', '-q', str(folder)], check=True, capture_output=True)
    return folder


def case_insensitive(folder):
    probe = folder / 'KapiCaseProbe'
    probe.mkdir()
    try:
        return (folder / 'kapicaseprobe').exists()
    finally:
        probe.rmdir()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'home'
        self.home.mkdir()
        # In this process (Path.home(), the client settings paths) and in every child.
        environ = clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1')
        environ.start()
        self.addCleanup(environ.stop)
        for key in CLIENT_ENV:
            os.environ.pop(key, None)
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')

    def entry(self, folder, project):
        return {'root': os.path.realpath(folder), 'project': project, 'fs_id': kapi.fs_id(folder),
                'id': 'prj_' + hashlib.sha256(project.encode()).hexdigest()[:24], 'summary': False}


class ResolverTest(Base):
    """match() and linked_root(): the rules the bridge applies on every event, on plain folders."""

    def setUp(self):
        super().setUp()
        self.vault = self.root / 'Kasa'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.code = self.root / 'kod'
        self.app = git_init(self.code / 'Örnek app')
        (self.app / 'src' / 'iç').mkdir(parents=True)

    def test_root_and_subfolders_resolve_to_the_link(self):
        links = [self.entry(self.app, 'Örnek app')]
        for folder in (self.app, self.app / 'src', self.app / 'src' / 'iç'):
            link, reason = kapi.match(folder, links)
            self.assertEqual((link['project'] if link else None, reason), ('Örnek app', 'linked'), folder)
        self.assertEqual(kapi.match(self.code, links), (None, 'none'))
        self.assertEqual(kapi.match(self.app, []), (None, 'none'))

    def test_a_checkout_of_its_own_inside_the_project_is_not_linked(self):
        # A submodule or a clone inside the project is another project: it inherits nothing.
        vendor = git_init(self.app / 'vendor' / 'lib')
        (vendor / 'src').mkdir()
        worktree = self.app / 'wt'
        worktree.mkdir()
        (worktree / '.git').write_text('gitdir: /elsewhere/.git/worktrees/wt\n', encoding='utf-8')
        links = [self.entry(self.app, 'app')]
        for folder in (vendor, vendor / 'src', worktree):
            self.assertEqual(kapi.match(folder, links), (None, 'nested_git'), folder)
        self.assertEqual(kapi.match(self.app / 'vendor', links)[1], 'linked')

    def test_a_replaced_folder_is_stale_and_never_falls_back_to_a_linked_parent(self):
        # A2: a restore or a reused path must not inherit the old link, nor the parent's project.
        parent = self.code
        links = [self.entry(parent, 'parent'), self.entry(self.app, 'app')]
        self.app.rename(self.code / 'eski')
        git_init(self.app)
        (self.app / 'src').mkdir()
        self.assertNotEqual(kapi.fs_id(self.app), links[1]['fs_id'])
        for folder in (self.app, self.app / 'src'):
            self.assertEqual(kapi.match(folder, links), (None, 'stale'), folder)
        # The old checkout keeps its own git: not the parent's project either. A plain folder is.
        self.assertEqual(kapi.match(self.code / 'eski', links), (None, 'nested_git'))
        (self.code / 'düz').mkdir()
        self.assertEqual(kapi.match(self.code / 'düz', links)[0]['project'], 'parent')

    def test_a_moved_folder_is_not_linked_at_its_new_place(self):
        links = [self.entry(self.app, 'app')]
        moved = self.root / 'tasindi'
        self.app.rename(moved)
        self.assertEqual(kapi.match(moved, links), (None, 'none'))
        self.assertEqual(kapi.match(moved / 'src', links), (None, 'none'))

    def test_an_unknown_identity_never_counts_as_the_same_folder(self):
        links = [self.entry(self.app, 'app')]
        with patch.object(kapi, 'fs_id', return_value=None):
            self.assertEqual(kapi.match(self.app / 'src', links), (None, 'stale'))
        with patch.object(kapi, 'fs_id', return_value=None):
            with self.assertRaises(kapi.KapiError):
                kapi.link(self.vault, self.state, self.app, confirm=no_window)

    def test_case_spellings_follow_the_file_system(self):
        links = [self.entry(self.app, 'app')]
        alias = self.code / 'örnek APP'
        if case_insensitive(self.root):
            # One folder reached through another spelling is the same link.
            self.assertEqual(kapi.match(alias / 'src', links)[1], 'linked')
        else:
            # A sibling that differs only in case is another folder: the parent decides, not the link.
            alias.mkdir()
            parent = [self.entry(self.code, 'parent')] + links
            self.assertEqual(kapi.match(alias, parent)[0]['project'], 'parent')
            self.assertEqual(kapi.match(alias, links), (None, 'none'))

    def test_linked_root_needs_one_answer_for_every_workspace_and_skips_vaults(self):
        other = git_init(self.code / 'other')
        links = [self.entry(self.app, 'app'), self.entry(other, 'other')]
        self.assertEqual(kapi.linked_root([self.app / 'src'], self.vault, links)['project'], 'app')
        self.assertEqual(kapi.linked_root([self.app, self.app / 'src'], self.vault, links)['project'], 'app')
        self.assertIsNone(kapi.linked_root([self.app, other], self.vault, links))
        self.assertIsNone(kapi.linked_root([self.app, self.code], self.vault, links))
        self.assertIsNone(kapi.linked_root([None], self.vault, links))
        # A vault inside the project (its own hooks serve it), and a link that names the vault.
        inner = self.app / 'notlar'
        inner.mkdir()
        (inner / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        self.assertIsNone(kapi.linked_root([inner], self.vault, links))
        self.assertIsNone(kapi.linked_root([self.vault], self.vault, links + [self.entry(self.vault, 'kasa')]))

    def test_a_hand_edited_link_to_home_or_above_the_vault_serves_nothing(self):
        for folder in (self.home, self.root):
            links = [self.entry(folder, 'genis')]
            target = folder / 'alt'
            target.mkdir(exist_ok=True)
            with self.subTest(folder=folder):
                self.assertEqual(kapi.match(target, links)[1], 'linked')  # the walk itself finds it
                self.assertIsNone(kapi.linked_root([target], self.vault, links))

    def test_registry_problems_read_as_no_links(self):
        self.state.mkdir()
        path = self.state / kapi.REGISTRY
        for text in ('not json', '[]', '{"schema": 2, "links": []}', '{"schema": 1, "links": {}}',
                     json.dumps({'schema': 1, 'links': [{'root': 'relative', 'project': 'x', 'fs_id': [1, 2]},
                                                        {'root': str(self.app), 'project': 'x', 'fs_id': [1, 0]},
                                                        {'root': str(self.app), 'project': '', 'fs_id': [1, 2]}]})):
            with self.subTest(text=text[:30]):
                path.write_text(text, encoding='utf-8')
                self.assertEqual(kapi.read_links(self.state), [])
        path.write_text('{"schema": 2, "links": []}', encoding='utf-8')
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.unlink(self.state, self.app)
        self.assertEqual(caught.exception.code, 'too_new')
        self.assertEqual(path.read_text(encoding='utf-8'), '{"schema": 2, "links": []}')

    def test_concurrent_writers_lose_no_link(self):
        folders = [git_init(self.code / ('p' + str(i))) for i in range(8)]
        errors = []

        def add(folder):
            try:
                entry = self.entry(folder, folder.name)
                kapi._change_links(self.state, lambda links: (links + [entry], None))
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(exc)
        threads = [threading.Thread(target=add, args=(folder,)) for folder in folders]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(link['project'] for link in kapi.read_links(self.state)), sorted(f.name for f in folders))


class LinkTest(Base):
    """bagla and ayir in an installed scratch vault, with the window replaced by a recorded answer."""

    def setUp(self):
        super().setUp()
        self.vault = self.root / 'Beyin Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state'
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.app = git_init(self.root / 'kod' / 'Örnek app')
        (self.app / 'src').mkdir()
        self.shown = []

    def answer(self, value):
        def confirm(text):
            self.shown.append(text)
            return value
        return confirm

    def test_the_window_shows_folder_and_sharing_and_only_yes_links(self):
        before = snapshot(self.app)
        result = kapi.link(self.vault, self.state, self.app / 'src', confirm=self.answer('no'))
        self.assertEqual(result['status'], 'declined')
        self.assertEqual(kapi.read_links(self.state), [])
        text = self.shown[0]
        for expected in (str(self.app), 'Örnek app', 'hiçbir dosya yazılmaz', 'oturum özetleri', 'ayir',
                         'Proje özeti gelmez', 'bütün Beyin'):
            self.assertIn(expected, text)
        result = kapi.link(self.vault, self.state, self.app / 'src', confirm=self.answer('yes'))
        self.assertEqual((result['status'], result['root'], result['project']), ('linked', str(self.app), 'Örnek app'))
        self.assertEqual([link['root'] for link in kapi.read_links(self.state)], [str(self.app)])
        self.assertEqual(kapi.link(self.vault, self.state, self.app, confirm=no_window)['status'], 'already')
        self.assertEqual(snapshot(self.app), before)  # nothing in the project, .git included

    def test_folders_that_cannot_be_a_project_are_refused_before_any_window(self):
        other_vault = self.root / 'Başka Kasa'
        (other_vault / 'iç').mkdir(parents=True)
        (other_vault / '.beyin-runtime.json').write_text('{}', encoding='utf-8')
        (self.vault / 'notes' / 'alt').mkdir(parents=True, exist_ok=True)
        for folder in (self.vault, self.vault / 'notes' / 'alt', self.root, self.home,
                       Path(self.root.anchor), other_vault / 'iç'):
            with self.subTest(folder=folder):
                with self.assertRaises(kapi.KapiError) as caught:
                    kapi.link(self.vault, self.state, folder, confirm=no_window)
                self.assertEqual(caught.exception.code, 'refused')
        self.assertFalse((self.state / kapi.REGISTRY).exists())

    def test_a_dotfiles_checkout_in_home_never_widens_the_link(self):
        git_init(self.home)
        job = self.home / 'iş'
        job.mkdir()
        result = kapi.link(self.vault, self.state, job, confirm=self.answer('yes'))
        self.assertEqual(result['root'], str(job))

    def test_no_window_or_no_state_write_tells_the_person_what_to_type(self):
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, self.app, confirm=self.answer('unavailable'))
        self.assertEqual(caught.exception.code, 'unavailable')
        self.assertIn('Kendi terminalinde', str(caught.exception))
        self.assertIn(str(self.vault / 'beyin.py'), str(caught.exception))
        with patch.object(kapi, '_state_writable', return_value=False):
            with self.assertRaises(kapi.KapiError) as caught:
                kapi.link(self.vault, self.state, self.app, confirm=no_window)
        self.assertEqual(caught.exception.code, 'unavailable')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_a_folder_replaced_while_the_window_is_open_is_not_linked(self):
        def swap(text):
            self.app.rename(self.app.with_name('eski'))
            self.app.mkdir()
            return 'yes'
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, self.app, confirm=swap)
        self.assertEqual(caught.exception.code, 'changed')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_two_folders_with_one_name_become_two_projects(self):
        twin = git_init(self.root / 'müşteri b' / 'Örnek app')
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        result = kapi.link(self.vault, self.state, twin, confirm=self.answer('yes'))
        self.assertEqual(result['project'], 'Örnek app 2')
        other = self.root / 'diğer'
        other.mkdir()
        self.assertEqual(kapi.link(self.vault, self.state, other, name='Müşteri: işleri!',
                                   confirm=self.answer('yes'))['project'], 'Müşteri işleri')
        # Turkish dotted and dotless i fold together, so İZMİR and izmir are one name (KR1 #12).
        for folder, name in ((self.root / 'a1', 'İZMİR'), (self.root / 'a2', 'izmir')):
            folder.mkdir()
            last = kapi.link(self.vault, self.state, folder, name=name, confirm=self.answer('yes'))
        self.assertEqual(last['project'], 'izmir 2')
        self.assertEqual(len({link['id'] for link in kapi.read_links(self.state)}), 5)

    def test_links_never_nest_so_ayir_ends_what_it_names(self):
        # KR1 #2: with a linked parent and child, ayir on the child left it served by the parent.
        parent = self.root / 'işler'
        child = parent / 'müşteri'
        child.mkdir(parents=True)
        kapi.link(self.vault, self.state, parent, confirm=self.answer('yes'))
        for folder in (child, child / 'alt'):
            folder.mkdir(exist_ok=True)
            with self.assertRaises(kapi.KapiError) as caught:
                kapi.link(self.vault, self.state, folder, confirm=no_window)
            self.assertEqual(caught.exception.code, 'nested')
        kapi.unlink(self.state, parent)
        kapi.link(self.vault, self.state, child, confirm=self.answer('yes'))
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(self.vault, self.state, parent, confirm=no_window)
        self.assertEqual(caught.exception.code, 'nested')
        self.assertEqual(kapi.unlink(self.state, child / 'alt')['status'], 'unlinked')
        self.assertEqual(kapi.match(child, kapi.read_links(self.state)), (None, 'none'))

    def test_a_checkout_holding_the_vault_is_refused_from_any_subfolder(self):
        # KR1 #8: the checkout root was refused, then its src was linked instead.
        repo = git_init(self.root / 'repo')
        (repo / 'src').mkdir()
        inner = repo / 'Beyin'
        inner.mkdir()
        inner_state = self.root / 'state-inner'
        self.assertEqual(install(inner, inner_state, self.env).returncode, 0)
        with self.assertRaises(kapi.KapiError) as caught:
            kapi.link(inner, inner_state, repo / 'src', confirm=no_window)
        self.assertEqual(caught.exception.code, 'refused')
        self.assertFalse((inner_state / kapi.REGISTRY).exists())

    def test_a_relinked_path_starts_a_new_project_identity(self):
        # KR1 #6: the next project at the same path must not inherit the previous one's history.
        first = kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        old_id = kapi.read_links(self.state)[0]['id']
        kapi.unlink(self.state, self.app)
        self.app.rename(self.app.with_name('eski'))
        git_init(self.app)
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(first['status'], 'linked')
        self.assertNotEqual(kapi.read_links(self.state)[0]['id'], old_id)

    def test_same_place_does_not_merge_unicode_forms_on_its_own(self):
        # KR1 #12: some file systems keep an NFC and an NFD name as two folders; only the disk decides.
        import unicodedata
        nfc, nfd = (str(self.root / unicodedata.normalize(form, 'çalışma')) for form in ('NFC', 'NFD'))
        self.assertFalse(kapi._same_place(nfc, nfd))  # neither exists
        Path(nfc).mkdir()
        self.assertEqual(kapi._same_place(nfc, nfd), os.path.exists(nfd))

    def test_relinking_a_replaced_path_says_so_and_replaces_the_old_link(self):
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.app.rename(self.app.with_name('eski'))
        git_init(self.app)
        result = kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(result['status'], 'linked')
        self.assertIn('daha önce başka bir klasöre bağlıydı', self.shown[-1])
        links = kapi.read_links(self.state)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]['fs_id'], kapi.fs_id(self.app))

    def test_the_window_previews_the_project_block_when_project_context_is_on(self):
        bridge.save_project_context(self.state, True)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        for name, project in (('Fatura gönder', 'Örnek app'), ('Başka müşteri işi', 'Başka')):
            (tasks / (name + '.md')).write_text(
                '---\n' + '\n'.join(k + ': ' + json.dumps(v, ensure_ascii=False) for k, v in dict(
                    kind='task', id=name, title=name, status='active', due_at='2026-01-01', project=project,
                    owner='user').items()) + '\n---\nGövde\n', encoding='utf-8', newline='\n')
        sync = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'sync', '--json'], env=self.env,
                              capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('no'))
        self.assertIn('Fatura gönder', self.shown[0])
        self.assertNotIn('Başka müşteri', self.shown[0])
        self.assertNotIn('disinda', self.shown[0])  # no count of other projects' tasks either

    def test_unlink_from_a_subfolder_or_by_the_path_of_a_folder_that_is_gone(self):
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        self.assertEqual(kapi.unlink(self.state, self.root / 'kod')['status'], 'not_linked')
        self.assertEqual(kapi.unlink(self.state, self.app / 'src')['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])
        kapi.link(self.vault, self.state, self.app, confirm=self.answer('yes'))
        shutil.rmtree(self.app)
        self.assertEqual(kapi.unlink(self.state, self.app)['status'], 'unlinked')
        self.assertEqual(kapi.read_links(self.state), [])

    def test_cli_bagla_refusal_and_json_stay_ascii(self):
        # The CLI entry, without a window: a refused folder stops before it.
        with patch.object(kapi, 'ask_window', side_effect=AssertionError('no window')), \
                patch('sys.stdout') as out, patch('sys.stderr'):
            code = kapi.main(['bagla', str(self.vault), '--json'], self.vault, self.state)
        self.assertEqual(code, 1)
        printed = ''.join(call.args[0] for call in out.write.call_args_list)
        self.assertTrue(printed.isascii())
        self.assertEqual(json.loads(printed)['error'], 'refused')


class BridgeKapiTest(Base):
    """kapi kur in an isolated home, then the installed hook commands, as a client runs them."""

    def setUp(self):
        super().setUp()
        for folder in ('.claude', '.codex', '.gemini'):
            (self.home / folder).mkdir()
        self.vault = self.root / 'Beyin Kasası'
        self.vault.mkdir()
        self.state = self.root / 'state'
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.app = git_init(self.root / 'kod' / 'Örnek app')
        (self.app / 'src').mkdir()
        (self.app / 'README.md').write_text('# app\n', encoding='utf-8', newline='\n')
        subprocess.run(['git', '-C', str(self.app), 'add', '-A'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(self.app), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                        'commit', '-qm', 'ilk'], check=True, capture_output=True)
        self.other = self.root / 'kod' / 'bağsız'
        self.other.mkdir()

    def cli(self, *arguments, cwd=None):
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *arguments], env=self.env,
                                capture_output=True, text=True, encoding='utf-8', cwd=cwd or self.app, timeout=120,
                                stdin=subprocess.DEVNULL)
        return result

    def hook_command(self, event='SessionStart', harness='claude'):
        settings = json.loads(bridge.global_hook_path(harness).read_text(encoding='utf-8'))
        groups = settings['hooks'][event]
        return [h['command'] for g in groups for h in g['hooks'] if 'beyin_v3_bridge.py' in h['command']][0]

    def run_hook(self, command, payload, cwd):
        arguments = bridge.hook_arguments(command)
        result = subprocess.run(arguments, input=json.dumps(payload), env=self.env, capture_output=True,
                                text=True, encoding='utf-8', cwd=cwd, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def queued(self):
        return [json.loads(p.read_text(encoding='utf-8')) for p in (self.state / 'hook-queue').glob('*.json')]

    def test_kur_installs_registry_only_hooks_and_a_skill_whose_description_names_no_path(self):
        result = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex')
        self.assertEqual(result.returncode, 0, result.stderr)
        for harness in ('claude', 'codex'):
            for event in ('SessionStart', 'Stop', 'PreCompact', 'SessionEnd', 'PostToolUse'):
                arguments = bridge.hook_arguments(self.hook_command(event, harness))
                flags = {value for value in arguments if value.startswith('--')}
                self.assertLessEqual(flags, PRE_KAPI_FLAGS, (harness, event))
                self.assertNotIn('--project-root', arguments)
            text = kapi.skill_path(harness).read_text(encoding='utf-8')
            description = text.split('---')[1]
            self.assertNotIn(str(self.vault), description)
            self.assertNotIn(str(self.home), description)
            self.assertIn('hafızamı burada kullan', description)
            self.assertIn(str(self.vault / 'beyin.py'), text)
            self.assertIn(kapi.SKILL_MARKER, text)
        self.assertFalse(kapi.skill_path('antigravity').exists())
        again = self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex', '--json')
        self.assertEqual([(row['hooks'], row['skill']) for row in json.loads(again.stdout)['clients']],
                         [('kept', 'kept'), ('kept', 'kept')])

    def test_a_linked_folder_gets_its_project_and_the_project_stays_untouched(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        start = self.hook_command('SessionStart')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1',
                       cwd=str(self.app / 'src'), source='startup')
        self.assertEqual(self.run_hook(start, payload, self.app), {})  # not linked yet
        self.assertEqual(self.queued(), [])
        kapi.link(self.vault, self.state, self.app / 'src', confirm=lambda text: 'yes')
        before = snapshot(self.app)
        text = self.run_hook(start, payload, self.app / 'src')['hookSpecificOutput']['additionalContext']
        self.assertIn('Linked folder', text)
        self.assertIn(json.dumps('Örnek app'), text)
        self.assertIn('ayir', text)
        self.assertIn(str(self.vault / 'beyin.py'), text)
        self.assertLessEqual(len(text), 1500)
        edit = dict(payload, hook_event_name='PostToolUse', event_id='e-2', tool_name='Edit',
                    tool_input={'file_path': str(self.app / 'README.md')}, cwd=str(self.app))
        self.assertEqual(self.run_hook(self.hook_command('PostToolUse'), edit, self.app), {})
        stop = dict(payload, hook_event_name='Stop', event_id='e-3', cwd=str(self.app),
                    stop_hook_active=False)
        self.run_hook(self.hook_command('Stop'), stop, self.app)
        self.assertEqual(snapshot(self.app), before)
        status = subprocess.run(['git', '-C', str(self.app), 'status', '--porcelain', '--ignored'],
                                capture_output=True, text=True, check=True)
        self.assertEqual(status.stdout, '')
        events = self.queued()
        self.assertEqual(sorted(e['event'] for e in events), ['SessionStart', 'Stop'])
        wanted = kapi.read_links(self.state)[0]['id']
        self.assertRegex(wanted, r'^prj_[0-9a-f]{24}$')
        self.assertEqual({(e['project'], e['project_id']) for e in events}, {('Örnek app', wanted)})
        # The checkpoint session is the project's, whether the event came from the root or src.
        self.assertEqual(len({e['session'] for e in events}), 1)
        self.assertNotIn(str(self.app), json.dumps(events, ensure_ascii=False))
        # A folder that is not linked, and a session that asked for no memory, get nothing.
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-2', cwd=str(self.other)), self.other), {})
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-3', no_memory=True), self.app), {})
        forged = dict(payload, session_id='s-4', cwd=str(self.other), beyin_kapi={'root': str(self.app), 'project': 'x'})
        self.assertEqual(self.run_hook(start, forged, self.other), {})
        self.assertEqual(len(self.queued()), 2)
        # ayir, run where the person is, ends it for new sessions.
        result = self.cli('ayir', cwd=self.app / 'src')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Bağ kaldırıldı', result.stdout)
        self.assertEqual(self.run_hook(start, dict(payload, session_id='s-5'), self.app), {})

    def test_the_next_session_gets_this_projects_receipt_and_no_other_projects_count(self):
        # The user story end to end: link, work, leave a receipt from a subfolder, open a new session.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        bridge.save_project_context(self.state, True)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        (tasks / 'baska.md').write_text('---\nkind: task\nid: baska\ntitle: "Başka müşteri işi"\nstatus: active\n'
                                        'due_at: 2026-01-01\nproject: "Başka"\nowner: user\n---\nGövde\n',
                                        encoding='utf-8', newline='\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', event_id='e-1', cwd=str(self.app / 'src'),
                       source='startup')
        text = self.run_hook(self.hook_command(), payload, self.app)['hookSpecificOutput']['additionalContext']
        session = text.split('Receipt session=')[1][:24]
        note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'], env=self.env,
                              input=json.dumps({'source': 'knowledge/concepts/app-karar.md',
                                                'text': '# App kararı\nSQLite seçildi.\n'}),
                              capture_output=True, text=True, encoding='utf-8', cwd=self.app / 'src', timeout=120)
        self.assertEqual(note.returncode, 0, note.stderr)
        receipt = self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', 'r-1',
                           '--summary', 'SQLite seçildi, şema yazıldı', '--ref', 'knowledge/concepts/app-karar.md',
                           '--json', cwd=self.app / 'src')
        self.assertEqual(receipt.returncode, 0, receipt.stderr)
        self.run_hook(self.hook_command('Stop'), dict(payload, hook_event_name='Stop', event_id='e-2', cwd=str(self.app)),
                      self.app)
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                str(self.vault), '--state', str(self.state), '--harness', 'claude', '--drain-queue'],
                               env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(drain.returncode, 0, drain.stderr)
        text = self.run_hook(self.hook_command(), dict(payload, session_id='s-2', event_id='e-3', cwd=str(self.app)),
                             self.app)['hookSpecificOutput']['additionalContext']
        self.assertIn('Son kayit: SQLite seçildi, şema yazıldı', text)
        self.assertNotIn('Başka müşteri', text)
        self.assertNotIn('disinda', text)  # another project's due count stays out of a linked folder
        self.assertEqual(subprocess.run(['git', '-C', str(self.app), 'status', '--porcelain', '--ignored'],
                                        capture_output=True, text=True, check=True).stdout, '')

    def test_durum_lists_links_this_folder_and_clients(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        result = self.cli('durum', cwd=self.app / 'src')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Örnek app: ' + str(self.app) + ' (yerinde)', result.stdout)
        self.assertIn('Bu klasör: bağlı', result.stdout)
        self.assertIn('Köprü kurulu istemciler: Claude Code', result.stdout)
        data = json.loads(self.cli('durum', '--json', cwd=self.other).stdout)
        self.assertEqual(data['here']['state'], 'none')
        self.assertEqual(data['clients']['claude'], 'mine')
        self.assertEqual(data['delivery'], 'unknown')
        self.assertTrue(self.cli('durum', '--json').stdout.isascii())

    def test_kaldir_removes_exactly_what_kur_wrote(self):
        settings = bridge.global_hook_path('claude')
        settings.write_text(json.dumps({'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo baska'}]}]},
                                        'theme': 'dark'}), encoding='utf-8')
        foreign = kapi.skill_path('codex')
        foreign.parent.mkdir(parents=True)
        foreign.write_text('kullanıcının kendi skill dosyası\n', encoding='utf-8')
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex', '--json').stdout)
        self.assertEqual([row.get('skill') for row in result['clients']], ['written', 'foreign'])
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        # Asking for help or mistyping an option removes nothing.
        self.assertEqual(self.cli('kapi', 'kaldir', '--help').returncode, 0)
        self.assertEqual(self.cli('kapi', 'kaldir', '--bilinmeyen').returncode, 2)
        self.assertEqual(len(kapi.read_links(self.state)), 1)
        self.assertTrue(kapi.skill_path('claude').exists())
        result = self.cli('kapi', 'kaldir')
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(settings.read_text(encoding='utf-8'))
        self.assertEqual(data, {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo baska'}]}]},
                                'theme': 'dark'})
        self.assertNotIn('beyin_v3_bridge', json.dumps(json.loads(bridge.global_hook_path('codex').read_text())))
        self.assertFalse(kapi.skill_path('claude').exists())
        self.assertEqual(foreign.read_text(encoding='utf-8'), 'kullanıcının kendi skill dosyası\n')
        self.assertFalse((self.state / kapi.REGISTRY).exists())
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_an_edited_skill_and_a_bridge_with_its_own_roots_stay(self):
        roots = self.root / 'Projelerim'
        roots.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', [roots])
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'claude', '--json').stdout)
        self.assertEqual(result['clients'][0]['hooks'], 'kept')
        # The bridge installed with roots now also serves a folder linked outside them.
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        payload = dict(hook_event_name='SessionStart', session_id='s-1', cwd=str(self.app), source='startup')
        self.assertIn('Linked folder', self.run_hook(self.hook_command(), payload, self.app)
                      ['hookSpecificOutput']['additionalContext'])
        skill = kapi.skill_path('claude')
        skill.write_text(skill.read_text(encoding='utf-8') + '\nbenim notum\n', encoding='utf-8')
        self.assertEqual(self.cli('kapi', 'kaldir').returncode, 0)
        self.assertIn('--project-root', bridge._decoded_command(self.hook_command()))
        self.assertIn('benim notum', skill.read_text(encoding='utf-8'))

    def test_another_vaults_bridge_is_left_alone(self):
        second = self.root / 'İkinci Kasa'
        second.mkdir()
        second_state = self.root / 'state-2'
        self.assertEqual(install(second, second_state, self.env).returncode, 0)
        roots = self.root / 'Projelerim'
        roots.mkdir()
        bridge.install_bridge(second, second_state, 'codex', [roots])
        before = bridge.global_hook_path('codex').read_bytes()
        result = json.loads(self.cli('kapi', 'kur', '--istemci', 'codex', '--json').stdout)
        self.assertEqual(result['clients'], [{'harness': 'codex', 'hooks': 'other'}])
        self.assertEqual(bridge.global_hook_path('codex').read_bytes(), before)
        self.assertFalse(kapi.skill_path('codex').exists())

    def test_antigravity_serves_a_linked_folder_only_when_every_workspace_agrees(self):
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'antigravity').returncode, 0)
        self.assertFalse(bridge.global_gemini_md_path().exists())  # no pointer, no vault path in it
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        config = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))['beyin-v3-bridge']
        start = config['SessionStart'][0]['command']
        self.assertNotIn('--project-root', bridge.hook_arguments(start))
        base = dict(conversationId='agy-1', workspacePaths=[str(self.app / 'src')], lastUserInput='ilk',
                    hookEventName='SessionStart')
        self.assertIn('Linked folder', self.run_hook(start, base, self.home)['injectSteps'][0]['ephemeralMessage'])
        mixed = dict(base, conversationId='agy-2', workspacePaths=[str(self.app), str(self.other)])
        self.assertEqual(self.run_hook(start, mixed, self.home), {})
        # KR1 #7: a legacy root must cover every workspace too, not only the first one.
        roots = self.root / 'Projelerim'
        (roots / 'a').mkdir(parents=True)
        bridge.install_bridge(self.vault, self.state, 'antigravity', [roots])
        start = json.loads(bridge.global_hook_path('antigravity').read_text(encoding='utf-8'))[
            'beyin-v3-bridge']['SessionStart'][0]['command']
        legacy = dict(base, conversationId='agy-3', workspacePaths=[str(roots / 'a'), str(self.other)])
        self.assertEqual(self.run_hook(start, legacy, self.home), {})
        alone = dict(base, conversationId='agy-4', workspacePaths=[str(roots / 'a')])
        self.assertIn('injectSteps', self.run_hook(start, alone, self.home))

    def receipt_in(self, folder, session_text, summary):
        session = session_text.split('Receipt session=')[1][:24]
        note = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'note-create', '--json'], env=self.env,
                              input=json.dumps({'source': 'knowledge/concepts/' + summary[:6] + '.md',
                                                'text': '# Not\n' + summary + '\n'}),
                              capture_output=True, text=True, encoding='utf-8', cwd=folder, timeout=120)
        self.assertEqual(note.returncode, 0, note.stderr)
        result = self.cli('receipt', '--harness', 'claude', '--session', session, '--event-id', summary[:6],
                          '--summary', summary, '--ref', 'knowledge/concepts/' + summary[:6] + '.md', '--json', cwd=folder)
        self.assertEqual(result.returncode, 0, result.stderr)
        drain = subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault',
                                str(self.vault), '--state', str(self.state), '--harness', 'claude', '--drain-queue'],
                               env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120)
        self.assertEqual(drain.returncode, 0, drain.stderr)

    def start_text(self, folder, session):
        payload = dict(hook_event_name='SessionStart', session_id=session, event_id=session, cwd=str(folder),
                       source='startup')
        result = self.run_hook(self.hook_command(), payload, folder)
        return result['hookSpecificOutput']['additionalContext'] if result else ''

    def test_the_grant_fixes_what_is_shared_until_the_person_links_again(self):
        # KR1 #3: a link approved without the project block must not start receiving it when the
        # machine setting is turned on later; one approved with it gets exactly what the window showed.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        tasks = self.vault / 'tasks'
        tasks.mkdir(exist_ok=True)
        for number in range(12):
            (tasks / ('t%d.md' % number)).write_text(
                '---\nkind: task\nid: t%d\ntitle: "Görev %d %s"\nstatus: active\ndue_at: 2026-01-0%d\n'
                'project: "Örnek app"\nowner: user\n---\nGövde\n' % (number, number, 'uzun ' * 12, 1 + number % 9),
                encoding='utf-8', newline='\n')
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertFalse(kapi.read_links(self.state)[0]['summary'])
        self.receipt_in(self.app, self.start_text(self.app, 's-1'), 'Eski karar burada')
        bridge.save_project_context(self.state, True)
        text = self.start_text(self.app, 's-2')
        self.assertNotIn('Project context', text)
        self.assertNotIn('Görev', text)
        self.assertNotIn('Eski karar', text)
        # Linked again with the setting on: the window shows the block, and delivery is that block.
        kapi.unlink(self.state, self.app)
        shown = []
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: (shown.append(text), 'yes')[1])
        self.assertTrue(kapi.read_links(self.state)[0]['summary'])
        after = shown[0].split('şu an en çok şu metin gider:\n')[1].splitlines()
        preview = [line[4:] for line in after[:next(i for i, line in enumerate(after) if not line.startswith('    '))]]
        delivered = self.start_text(self.app, 's-3').split('\n\n', 1)[1].splitlines()
        # Never more than the window showed: the same lines, fewer when the startup note is long.
        self.assertEqual(delivered[:3], preview[:3])
        self.assertTrue(all(line in preview for line in delivered if 'sigmadi' not in line), (delivered, preview))
        self.assertLessEqual(len('\n'.join(delivered)), kapi.SUMMARY_CHARS)
        self.assertNotIn('Eski karar', '\n'.join(delivered))  # a new grant, a new identity (KR1 #6)

    def test_ayir_and_durum_say_when_a_bridge_root_still_serves_the_folder(self):
        # KR1 #2, the other half: an existing --project-root keeps serving the folder after ayir.
        roots = self.root / 'kod'
        bridge.install_bridge(self.vault, self.state, 'claude', [roots])
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        result = self.cli('ayir', cwd=self.app / 'src')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('köprünün kendi proje kökü altında', result.stdout)
        self.assertIn(str(roots), result.stdout)
        self.assertEqual(json.loads(self.cli('durum', '--json').stdout)['here']['still_served_by'], [str(roots)])
        self.assertIn('Beyin bridge active', self.start_text(self.app, 's-1'))  # what ayir said is true

    def test_a_deleted_bridge_root_does_not_silence_linked_folders(self):
        # KR1 #11
        gone = self.root / 'silinecek'
        gone.mkdir()
        bridge.install_bridge(self.vault, self.state, 'claude', [gone])
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        shutil.rmtree(gone)
        self.assertIn('Linked folder', self.start_text(self.app, 's-1'))

    def test_kaldir_takes_no_client_option_and_removes_nothing_when_asked_wrong(self):
        # KR1 #9: `kapi kaldir --istemci claude` parsed and removed every client and every link.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude', '--istemci', 'codex').returncode, 0)
        kapi.link(self.vault, self.state, self.app, confirm=lambda text: 'yes')
        self.assertEqual(self.cli('kapi', 'kaldir', '--istemci', 'claude').returncode, 2)
        self.assertEqual(len(kapi.read_links(self.state)), 1)
        self.assertIn('beyin_v3_bridge', bridge.global_hook_path('codex').read_text(encoding='utf-8'))

    def test_kaldir_never_guesses_another_client_config_folder(self):
        # KR1 #10: kur with CLAUDE_CONFIG_DIR, kaldir without it must keep the record and say so.
        custom = self.root / 'özel claude'
        custom.mkdir()
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(custom)):
            env = dict(self.env, CLAUDE_CONFIG_DIR=str(custom))
            result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                    env=env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                    stdin=subprocess.DEVNULL)
            self.assertEqual(result.returncode, 0, result.stderr)
        settings = custom / 'settings.json'
        self.assertIn('beyin_v3_bridge', settings.read_text(encoding='utf-8'))
        result = self.cli('kapi', 'kaldir')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('başka bir ayar klasörüyle', result.stdout)
        self.assertIn('beyin_v3_bridge', settings.read_text(encoding='utf-8'))
        self.assertTrue((self.state / kapi.RECORD).exists())
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), 'kapi', 'kaldir'],
                                env=dict(self.env, CLAUDE_CONFIG_DIR=str(custom)), capture_output=True, text=True,
                                encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('beyin_v3_bridge', settings.read_text(encoding='utf-8'))
        self.assertFalse((self.state / kapi.RECORD).exists())

    def test_a_copied_vault_cannot_take_over_the_originals_kapi(self):
        # KR1 #5: a copy that keeps the original's state pin must not repoint its hooks and skill.
        self.assertEqual(self.cli('kapi', 'kur', '--istemci', 'claude').returncode, 0)
        before = bridge.global_hook_path('claude').read_bytes()
        copy = self.root / 'Kopya Kasa'
        shutil.copytree(self.vault, copy, symlinks=True)
        result = subprocess.run([sys.executable, str(copy / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 1)
        self.assertIn('başka bir kasaya ait', result.stderr)
        self.assertEqual(bridge.global_hook_path('claude').read_bytes(), before)
        self.assertNotIn(str(copy), kapi.skill_path('claude').read_text(encoding='utf-8'))
        # A move (the original folder is gone) refreshes the hooks and the skill.
        shutil.rmtree(self.vault)
        result = subprocess.run([sys.executable, str(copy / 'beyin.py'), 'kapi', 'kur', '--istemci', 'claude'],
                                env=self.env, capture_output=True, text=True, encoding='utf-8', timeout=120,
                                stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(copy / 'beyin.py'), kapi.skill_path('claude').read_text(encoding='utf-8'))
        self.assertIn(str(copy), bridge.global_hook_path('claude').read_text(encoding='utf-8'))


class WindowProviderTest(unittest.TestCase):
    def test_linux_uses_only_the_system_dialog_helpers(self):
        # KR1 #4: a zenity found through the caller's PATH (a project's bin folder) could answer
        # without showing anything. Nothing is run for real here.
        calls = []

        def fake_run(argv, **options):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 3 if len(calls) == 1 else 0, b'', b'')
        with tempfile.TemporaryDirectory() as folder:
            fake = Path(folder) / 'zenity'
            fake.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
            fake.chmod(0o755)
            with patch.object(kapi, '_run', side_effect=fake_run), patch.object(kapi.sys, 'platform', 'linux'), \
                    patch.object(kapi.os, 'name', 'posix'), \
                    patch.dict(os.environ, DISPLAY=':0', PATH=folder + os.pathsep + os.environ.get('PATH', '')), \
                    patch.object(kapi.os.path, 'isfile', side_effect=lambda path: False):
                self.assertEqual(kapi.ask_window('metin'), 'unavailable')
        self.assertEqual(len(calls), 1)  # only the Tk child; the PATH zenity never ran


class UpdateNoticeTest(unittest.TestCase):
    """KR1 #13 in the offline update style: a notice condition that cannot be evaluated after the
    journal is applied must not turn the finished update into an error."""

    def test_an_unevaluable_bridge_condition_leaves_the_update_successful(self):
        import importlib.util
        from v3_package_helpers import build_package, isolated_env, rewrite_zip
        spec = importlib.util.spec_from_file_location('beyin_v3_update_kapi_subject', SCRIPTS / 'beyin_v3_update.py')
        updater = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(updater)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            base = Path(folder).resolve()
            vault, state = base / 'Vault', base / 'state'
            vault.mkdir()
            env = isolated_env(base / 'home')
            self.assertEqual(install(vault, state, env).returncode, 0)
            package = build_package(base / 'release.zip', '3.0.1', env)
            steps = [{'id': 'kopru', 'text': 'Köprü notu', 'condition': 'bridge_installed'},
                     {'id': 'hep', 'text': 'Her zaman', 'condition': 'always'}]

            def add_steps(files):
                files['after-update.json'] = json.dumps(steps).encode()
                manifest = json.loads(files['manifest.json'])
                manifest['files']['after-update.json'] = hashlib.sha256(files['after-update.json']).hexdigest()
                files['manifest.json'] = json.dumps(manifest).encode()
            package = rewrite_zip(package, base / 'steps.zip', add_steps)
            with patch.dict(sys.modules, {'beyin_v3_bridge': None}):  # the import fails, as for a bare loader
                result = updater.update(vault, state, package)
            self.assertEqual(result['status'], 'updated')
            self.assertEqual([step['id'] for step in result['after_update_steps']], ['hep'])
            self.assertEqual((vault / '.beyin-version').read_text(encoding='utf-8').strip(), '3.0.1')


@unittest.skipUnless(os.environ.get('BEYIN_TEST_PENCERE') == '1', 'opens a real window; set BEYIN_TEST_PENCERE=1')
class RealWindowTest(unittest.TestCase):
    def test_the_real_window_answers(self):
        # Click "Vazgeç": the answer must be "no". Nothing is linked by this test.
        self.assertEqual(kapi.ask_window('Test penceresi: lütfen Vazgeç düğmesine bas.\nHiçbir şey bağlanmaz.'), 'no')


if __name__ == '__main__':
    unittest.main()
