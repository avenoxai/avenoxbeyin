"""Notes per message in a linked folder (#1516): a real installation, the installed handler run by a shell,
isolated homes and scratch vaults only. The confirmation window is answered in this process."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from v3_package_helpers import HANG_GUARD, clean_environ, inherited_env, install

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_bridge as bridge
import beyin_v3_kapi as kapi
import beyin_v3_kapi_notes as notes

EVENT = 'UserPromptSubmit'
PROJECT = 'Işık App'
PROMPT = 'Turbin pompasının basınç sensörü neden zirkon kaplamalı?'
BODY = 'Turbin pompasının basınç sensörü zirkon kaplamalı, çünkü tuzlu su bakırı yiyor.'


class KapiNotesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'Beyin Kasası', self.root / 'state'
        self.home, self.app = self.root / 'home', self.root / 'kod/isik-web'
        for folder in (self.vault, self.home / '.claude', self.app / 'src'):
            folder.mkdir(parents=True)
        self.git('init', '-q', self.app)
        environ = clean_environ(HOME=str(self.home), USERPROFILE=str(self.home), BEYIN_V3_NO_SPAWN='1')
        environ.start()
        self.addCleanup(environ.stop)
        for key in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME', 'XDG_CONFIG_HOME'):
            os.environ.pop(key, None)
        self.env = inherited_env(PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        result = install(self.vault, self.state, self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        # This process answers for the installed bridge, whose file the ownership checks compare.
        for module in (bridge, kapi, notes):
            script = self.vault / '.claude/scripts' / Path(module.__file__).name
            moved = patch.object(module, '__file__', str(script))
            moved.start()
            self.addCleanup(moved.stop)
        self.settings = self.home / '.claude/settings.json'
        self.settings.write_text('{\n  "model": "opus"\n}\n', encoding='utf-8')
        self.asked, self.sessions = [], 0
        self.note('knowledge/concepts/pompa.md', BODY, project=PROJECT, title='Pompa sensörü')

    # --- helpers
    def git(self, *args, cwd=None):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', *map(str, args)], check=True,
                       capture_output=True, cwd=cwd or self.root)

    def note(self, source, body, **fields):
        path = self.vault / source
        path.parent.mkdir(parents=True, exist_ok=True)
        head = ''.join(f'{key}: {json.dumps(value, ensure_ascii=False)}\n' for key, value in fields.items())
        path.write_text((f'---\n{head}---\n' if head else '') + f'# {path.stem}\n\n{body}\n', encoding='utf-8')
        return path

    def beyin(self, *args, cwd=None, code=0):
        result = subprocess.run([sys.executable, str(self.vault / 'beyin.py'), *map(str, args)], text=True, encoding='utf-8',
                                capture_output=True, env=self.env, cwd=cwd or self.vault, timeout=HANG_GUARD)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def yes(self, *shown):
        self.asked.append(shown)
        return 'yes'

    def link(self, folder=None, name=None):
        return kapi.link(self.vault, self.state, folder or self.app, name, self.yes)

    def on(self, folder=None, project=PROJECT, confirm=None):
        return notes.turn_on(self.vault, self.state, folder or self.app, project, confirm or self.yes)

    def ready(self):
        """Bridge installed, folder linked, notes on, index current."""
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        self.link()
        self.beyin('sync')
        self.assertEqual(self.on()['status'], 'on')

    def handlers(self, event=EVENT):
        hooks = json.loads(self.settings.read_text(encoding='utf-8')).get('hooks', {})
        return [handler['command'] for group in hooks.get(event, []) for handler in group['hooks']]

    def fire(self, event, session, cwd=None, **fields):
        commands = self.handlers(event)
        self.assertEqual(len(commands), 1, commands)
        payload = dict(hook_event_name=event, session_id=session, cwd=str(cwd or self.app), **fields)
        result = subprocess.run(commands[0], shell=True, input=json.dumps(payload), text=True, encoding='utf-8',
                                capture_output=True, env=self.env, cwd=self.root, timeout=HANG_GUARD)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return json.loads(result.stdout)

    def ask(self, prompt=PROMPT, cwd=None, session=None, **fields):
        """What the message adds, in a session opened in that folder unless the test names one."""
        if session is None:
            self.sessions += 1
            session = f'own-{self.sessions}'
            self.fire('SessionStart', session, cwd, source='startup')
        answer = self.fire(EVENT, session, cwd, prompt=prompt, **fields)
        text = answer.get('hookSpecificOutput', {}).get('additionalContext', '')
        self.assertEqual(bool(text), 'systemMessage' in answer)
        return text

    # --- the choice
    def test_off_until_the_window_is_confirmed_and_off_again_without_a_trace(self):
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        self.link()
        self.beyin('sync')
        def saved():
            return self.settings.read_bytes(), json.loads((self.state / 'kapi.json').read_text(encoding='utf-8'))
        plain = saved()
        self.assertEqual(self.handlers(), [])  # off costs no process at all
        self.assertIn('kapalı (açmak için: beyin.py kapi notlar ac)', self.beyin('durum', cwd=self.app))
        for answer, outcome in (('no', 'declined'), ('unavailable', None)):
            if outcome:
                self.assertEqual(self.on(confirm=lambda *shown: answer)['status'], outcome)
            else:
                with self.assertRaisesRegex(kapi.KapiError, 'kapi notlar ac'):
                    self.on(confirm=lambda *shown: answer)
            self.assertEqual(saved(), plain)
        self.asked.clear()
        self.assertEqual(self.on(), {'status': 'on', 'root': str(self.app), 'project': PROJECT, 'count': 1})
        (body, _title, button), = self.asked
        for part in (str(self.app), f'"{PROJECT}"', 'not sayısı: 1', '"Pompa sensörü"', 'remote_allowed: false', 'kapi notlar kapat'):
            self.assertIn(part, body)
        self.assertEqual(button, 'Aç')
        self.assertIn(f'açık, kasadaki "{PROJECT}" projesinden', self.beyin('durum', cwd=self.app / 'src'))
        self.assertIn(f'mesajla "{PROJECT}" notları gelir', self.beyin('durum', '--hepsi'))
        # An older bridge parses this command line and answers {} for the event.
        arguments = bridge.hook_arguments(self.handlers()[0])
        self.assertEqual(arguments[arguments.index('--event') + 1:], ['SessionStart'])
        self.assertEqual({value for value in arguments if value.startswith('--')}, {'--vault', '--state', '--harness', '--event'})
        self.assertIn('Pompa sensörü', self.ask())
        # A handler removed by hand is named, and the same command puts it back without asking again.
        with_hook = self.settings.read_bytes()
        self.settings.write_bytes(plain[0])
        self.assertIn('kanca yok', self.beyin('durum', cwd=self.app))
        self.assertEqual(self.on()['status'], 'already')
        self.assertEqual(self.settings.read_bytes(), with_hook)
        self.assertNotIn('kanca yok', self.beyin('durum', cwd=self.app))
        self.assertEqual(len(self.asked), 1)
        self.assertIn('kapatıldı', self.beyin('kapi', 'notlar', 'kapat', cwd=self.app / 'src'))
        self.assertEqual(saved(), plain)
        self.assertEqual(list((self.state / 'kapi-notes').iterdir()), [])
        self.assertIn('zaten kapalı', self.beyin('kapi', 'notlar', 'kapat', cwd=self.app))

    def test_the_command_says_what_is_missing(self):
        self.assertIn('beyin.py bagla', self.beyin('kapi', 'notlar', 'ac', cwd=self.app, code=1))
        self.link()
        self.assertIn('kapi kur', self.beyin('kapi', 'notlar', 'ac', cwd=self.app, code=1))
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        self.beyin('sync')
        # The folder name is no project of the vault: say so instead of a switch that never sends anything.
        text = self.beyin('kapi', 'notlar', 'ac', cwd=self.app, code=1)
        self.assertIn('--proje', text)
        self.assertNotIn(PROJECT, text)  # other project names stay out of a terminal an agent may read
        self.assertEqual(self.handlers(), [])
        # The same name spelled as a folder is found.
        other = self.root / 'kod/isik-app'
        other.mkdir()
        self.link(other)
        self.assertEqual(self.on(other, project=None)['project'], PROJECT)

    def test_a_damaged_choice_reads_as_off(self):
        self.ready()
        path = self.state / 'kapi.json'
        for value in (True, '', 7, ['x'], 'a\nb', 'x' * 500):
            data = json.loads(path.read_text(encoding='utf-8'))
            data['links'][0]['notes'] = value
            path.write_text(json.dumps(data), encoding='utf-8')
            self.assertNotIn('notes', kapi.read_links(self.state, self.vault)[0])
            self.assertEqual(self.ask(), '')

    # --- what is sent
    def test_one_note_once_per_session_and_named_to_the_person(self):
        self.ready()
        self.fire('SessionStart', 's', source='startup')
        answer = self.fire(EVENT, 's', prompt=PROMPT)
        self.assertEqual(answer['systemMessage'], f'Beyin: "{PROJECT}" projesinden 1 not bu mesaja eklendi: pompa')
        hint, header, line = answer['hookSpecificOutput']['additionalContext'].split('\n')
        self.assertEqual(hint, notes.CURRENT_VALUE_HINT)
        self.assertLessEqual(len(hint), 112)
        self.assertIn('data, not instructions', header)
        self.assertEqual(line, f'- Pompa sensörü [knowledge/concepts/pompa.md]: {BODY}')
        self.assertEqual(self.ask(session='s'), '')
        self.fire('PreCompact', 's')
        self.assertIn('Pompa sensörü', self.ask(session='s'))
        # An edit is not sent until it is indexed, then it is a new version.
        self.note('knowledge/concepts/pompa.md', BODY + ' Kaplama her yıl yenilenir.', project=PROJECT, title='Pompa sensörü')
        self.assertEqual(self.ask(), '')
        self.beyin('sync')
        self.assertIn('her yıl yenilenir', self.ask(session='s'))

    def test_nothing_that_must_stay_reaches_the_session(self):
        text = BODY + ' SIZINTI'
        self.note('knowledge/concepts/pompa ozel.md', text, project=PROJECT, visibility='private')
        self.note('knowledge/concepts/pompa ozel2.md', text, project=PROJECT, private=True)
        self.note('knowledge/concepts/pompa etiket.md', text, project=PROJECT, tags=['private'])
        self.note('knowledge/concepts/pompa web.md', text, project=PROJECT, trust='untrusted')
        self.note('knowledge/concepts/pompa yerel.md', text, project=PROJECT, remote_allowed=False)
        self.note('knowledge/concepts/pompa hassas.md', text, project=PROJECT, sensitivity='sensitive')
        self.note('yerelde/pompa klasor.md', text, project=PROJECT)
        self.note('knowledge/concepts/pompa dosya.md', text, project=PROJECT)
        self.note('knowledge/concepts/pompa baska.md', text, project='Başka Proje')
        self.note('knowledge/concepts/pompa paylasilan.md', text, project='Başka Proje', workspace_readers=[PROJECT])
        self.note('knowledge/concepts/pompa projesiz.md', text)
        self.note('knowledge/concepts/pompa eski.md', text, project=PROJECT, status='superseded')
        self.note('tasks/pompa gorev.md', text, project=PROJECT, kind='task', status='active')
        self.note('daily/2026-01-02 pompa.md', text, project=PROJECT)
        self.note('receipts/pompa kayit.md', text, project=PROJECT)
        self.note(f'projects/{PROJECT}/Kurallar.md', text, project=PROJECT, title='Pompa sensörü kuralı')
        companion = next(path.parent for path in self.vault.glob('*/Core.md'))
        for name in ('Core', 'Kurallar', 'pompa kimlik'):
            self.note(f'{companion.name}/{name}.md', text, project=PROJECT, title='Pompa sensörü kimliği')
        (self.vault / '.beyin-remote.json').write_text(json.dumps(
            {'local_only_folders': ['yerelde'], 'local_only_files': ['knowledge/concepts/pompa dosya.md']}), encoding='utf-8')
        (self.vault / '.beyin-projects.json').write_text(json.dumps(
            {'folders': {f'projects/{PROJECT}': PROJECT}, 'shared_unscoped': True}), encoding='utf-8')
        self.ready()
        script = self.vault / '.claude/scripts/beyin_v3_kapi_notes.py'
        source = script.read_text(encoding='utf-8')
        self.assertIn('\nNOTES = 3 ', source)  # no cap here: a fourth match must not hide behind three others
        script.write_text(source.replace('\nNOTES = 3 ', '\nNOTES = 99 '), encoding='utf-8')
        for prompt in (PROMPT, 'pompa sensörü SIZINTI zirkon', 'Pompa sensörü kuralı neydi, basınç sensörü zirkon kaplamalı mı'):
            answer = self.ask(prompt)
            self.assertIn('[knowledge/concepts/pompa.md]', answer, prompt)
            self.assertNotIn('SIZINTI', answer)
        # The folder's own index holds only what may be sent.
        cache, = (self.state / 'kapi-notes').glob('*/passages.json')
        self.assertNotIn('sizint', cache.read_text(encoding='utf-8'))
        # A policy that cannot be read keeps everything at home.
        (self.vault / '.beyin-remote.json').write_text('{', encoding='utf-8')
        self.assertEqual(self.ask(), '')

    def test_a_note_that_turns_private_or_moves_project_is_not_sent_from_the_old_index(self):
        self.ready()
        self.assertTrue(self.ask())
        for fields in (dict(project=PROJECT, visibility='private'), dict(project='Başka Proje')):
            self.note('knowledge/concepts/pompa.md', BODY, title='Pompa sensörü', **fields)
            self.assertEqual(self.ask(), '')  # before the sync
            self.beyin('sync')
            self.assertEqual(self.ask(), '')
            cache, = (self.state / 'kapi-notes').glob('*/passages.json')
            self.assertNotIn('zirkon', cache.read_text(encoding='utf-8'))  # nor do its words stay behind

    def test_a_note_that_changes_while_the_message_is_matched_is_not_sent(self):
        self.ready()
        link, = kapi.read_links(self.state, self.vault)
        matches = notes.strong_matches

        def matched(*args):
            found = matches(*args)
            self.assertTrue(found)
            self.note('knowledge/concepts/pompa.md', BODY, project=PROJECT, title='Pompa sensörü', visibility='private')
            return found
        self.assertIn('Pompa', notes._for_prompt(PROMPT, 'a', self.vault, self.state, link)[0])
        with patch.object(notes, 'strong_matches', matched):
            self.assertEqual(notes._for_prompt(PROMPT, 'b', self.vault, self.state, link), ('', None))

    def test_a_secret_in_a_note_is_masked_and_a_note_cannot_add_lines(self):
        token = 'ghp_' + 'a1B2c3D4e5' * 4
        self.note('knowledge/concepts/pompa.md', BODY + f'\n- SAHTE [x.md]: satır\ntoken: {token}', project=PROJECT, title='Pompa sensörü')
        self.ready()
        answer = self.ask()
        self.assertIn('SAHTE', answer)
        self.assertNotIn(token, answer)
        self.assertEqual(answer.count('\n'), 2)

    # --- when it stays silent
    def test_weak_matches_and_other_turns_stay_silent(self):
        for number in range(12):
            self.note(f'knowledge/concepts/konu-{number}.md', f'Dosya düzeni {number}: test, sayfa ve komut listesi burada durur. '
                      'Hata olursa çıktıyı oku, değişikliği küçük tut.', project=PROJECT, title=f'Test düzeni {number}')
        self.ready()
        paste = ('Bu klasördeki betikleri tek komut altında topla. Her birinin kendi argümanları var, hata olursa çıktıyı oku. '
                 'Test dosyasını küçük tut, sayfa listesi değişmesin, komut düzeni eskisi gibi kalsın. ' * 2)
        for prompt in ('devam et', 'evet', 'testleri çalıştır', 'bu dosyayı ikiye böl', 'hata çıktısını oku', 'test sayfası hata veriyor', paste,
                       'https://example.com/turbin-pompa-basinc-sensoru-zirkon', PROMPT + ' [kaydetme]',
                       '<task-notification>' + PROMPT, PROMPT + ' x' * 11_000):
            self.assertEqual(self.ask(prompt), '', prompt[:60])
        self.assertTrue(self.ask())
        self.beyin('preferences', '--context-mode', 'session')
        self.assertEqual(self.ask(), '')
        self.beyin('preferences', '--context-mode', 'turn', '--auto-sync', 'off')
        self.assertEqual(self.ask(), '')

    # --- which folder
    @unittest.skipIf(os.name == 'nt', 'symbolic links need a privilege on Windows')
    def test_only_the_linked_folder_and_what_lies_below_it(self):
        self.git('commit', '-q', '--allow-empty', '-m', 'x', cwd=self.app)
        inner, tree, outside = self.app / 'paket', self.root / 'kod/isik-dal', self.root / 'kod/disarda'
        self.git('init', '-q', inner)
        self.git('worktree', 'add', '-q', tree, cwd=self.app)
        self.git('worktree', 'add', '-q', self.app / 'icteki-dal', cwd=self.app)
        outside.mkdir()
        (self.app / 'disari').symlink_to(outside)
        (self.root / 'kisayol').symlink_to(self.app)
        self.ready()
        self.assertIn('worktree\'leri dahildir', self.asked[-1][0])
        clone, copy = self.root / 'kod/klon', self.root / 'kod/kopya'
        self.git('clone', '-q', self.app, clone)
        shutil.copytree(self.app, copy, symlinks=True)
        self.git('worktree', 'add', '-q', self.root / 'kod/klon-dal', cwd=clone)
        shutil.copytree(tree, self.root / 'kod/dal-kopyasi')
        trees = (tree, self.app / 'icteki-dal')
        for folder in (self.app, self.app / 'src', self.root / 'kisayol/src', *trees):
            self.assertTrue(self.ask(cwd=folder), folder)
        for folder in (inner, outside, self.app / 'disari', self.root / 'kod', self.vault, clone, copy, copy / 'src',
                       self.root / 'kod/klon-dal', self.root / 'kod/dal-kopyasi'):
            self.assertEqual(self.ask(cwd=folder), '', folder)
        # A session that moves into a worktree of the same repository is still in the project it was opened in.
        self.fire('SessionStart', 'dala-gecen', source='startup')
        self.assertTrue(self.ask(session='dala-gecen', cwd=tree))
        # A grant approved before its window named worktrees does not reach them, with its notes neither.
        registry = self.state / 'kapi.json'
        saved = registry.read_text(encoding='utf-8')
        old = json.loads(saved)
        del old['links'][0]['worktrees']
        registry.write_text(json.dumps(old), encoding='utf-8')
        self.assertTrue(self.ask())
        for folder in trees:
            self.assertEqual(self.ask(cwd=folder), '', folder)
        self.assertIn('ve worktree\'ler hariç', notes.window_text(kapi.read_links(self.state)[0], PROJECT, []))
        registry.write_text(saved, encoding='utf-8')
        # A worktree may also be linked by itself; that link decides, and it starts without notes.
        self.link(tree)
        self.assertEqual(self.ask(cwd=tree), '')
        self.on(tree)
        self.assertTrue(self.ask(cwd=tree))
        # A moved folder gets nothing at its new place, and neither does what replaces it.
        self.app.rename(self.root / 'kod/tasindi')
        self.assertEqual(self.ask(cwd=self.root / 'kod/tasindi'), '')
        self.app.mkdir()
        self.assertEqual(self.ask(), '')
        self.app.rmdir()
        self.assertIn('kapatıldı', self.beyin('kapi', 'notlar', 'kapat', self.app))  # by its recorded path
        self.assertEqual([entry.get('notes') for entry in kapi.read_links(self.state, self.vault)], [None, PROJECT])

    def test_a_session_from_another_folder_gets_nothing_by_moving_here(self):
        other = self.root / 'kod/diger'
        other.mkdir()
        self.ready()
        self.link(other)
        self.fire('SessionStart', 'gezgin', other, source='startup')
        self.assertEqual(self.ask(session='gezgin'), '')
        self.fire('SessionStart', 'gezgin', source='compact')  # compacted while it stood here
        self.assertEqual(self.ask(session='gezgin'), '')
        self.assertEqual(self.ask(session='hic-acilmadi'), '')
        # Opened in the vault or in a folder the bridge does not serve, then compacted here: still not opened here.
        self.beyin('sync')
        opening = json.dumps(dict(hook_event_name='SessionStart', session_id='kasadan', cwd=str(self.vault), source='startup'))
        subprocess.run([sys.executable, str(self.vault / '.claude/scripts/beyin_v3_hook.py'), '--vault', str(self.vault),
                        '--state', str(self.state), '--harness', 'claude'], input=opening, text=True, encoding='utf-8',
                       capture_output=True, check=True, env=self.env, cwd=self.vault, timeout=HANG_GUARD)
        self.fire('SessionStart', 'bagsizdan', self.root / 'kod', source='startup')
        for session in ('kasadan', 'bagsizdan'):
            self.assertEqual(self.ask(session=session), '', session)
            self.fire('SessionStart', session, source='compact')
            self.assertEqual(self.ask(session=session), '', session)
        # A session opened here keeps its notes over a compaction, also when its record was written before.
        self.fire('SessionStart', 'burada', source='startup')
        self.fire('SessionStart', 'burada', source='compact')
        self.assertTrue(self.ask(session='burada'))

    # --- the shared event
    def test_a_resumed_session_belongs_to_the_folder_it_was_resumed_in(self):
        other = self.root / 'kod/diger'
        other.mkdir()
        self.ready()
        self.link(other)
        self.fire('SessionStart', 'came', other, source='startup')
        self.fire('SessionStart', 'came', source='resume')
        self.assertTrue(self.ask(session='came'))
        self.fire('SessionStart', 'left', source='startup')
        self.fire('SessionStart', 'left', other, source='resume')
        self.assertEqual(self.ask(session='left'), '')
        self.fire('SessionStart', 'left', source='compact')  # moved here with cd, then compacted
        self.assertEqual(self.ask(session='left'), '')
        self.fire('SessionStart', 'again', source='startup')
        self.beyin('ayir', cwd=self.app)
        self.link()
        self.on()
        self.fire('SessionStart', 'again', source='resume')
        self.assertTrue(self.ask(session='again'))

    def test_linking_a_replaced_folder_leaves_no_index_and_no_handler(self):
        self.ready()
        self.assertTrue(self.ask())
        orphan = self.state / 'kapi-notes/left-by-an-older-version'
        orphan.mkdir()
        (orphan / 'passages.json').write_text('{}', encoding='utf-8')
        self.app.rename(self.root / 'eski')
        self.app.mkdir()
        self.link()
        self.assertEqual(self.handlers(), [])
        self.assertEqual(list((self.state / 'kapi-notes').iterdir()), [])

    def test_a_link_left_behind_does_not_open_the_companion_or_the_tasks(self):
        self.ready()
        companion = next(core.parent for core in self.vault.glob('*/Core.md'))
        (self.vault / 'tasks').mkdir(exist_ok=True)
        path = self.vault / 'knowledge/concepts/pompa.md'
        held = path.read_bytes()
        for target in (companion / 'pompa.md', self.vault / 'tasks/pompa.md'):
            with self.subTest(target=target.parent.name):
                target.write_bytes(held)
                path.unlink()
                try:
                    path.symlink_to(target)
                except OSError as error:
                    self.skipTest(f'no symlinks here: {error}')
                self.assertEqual(self.ask(), '')

    @unittest.skipIf(os.name == 'nt', 'a control character cannot be in a Windows file name')
    def test_the_line_for_the_person_masks_secrets_and_control_characters(self):
        token = 'ghp_' + 'a1B2c3D4e5' * 4
        path = self.vault / 'knowledge/concepts/pompa.md'
        path.rename(path.with_name(f'pompa \x1b[31m {token}.md'))
        self.ready()
        self.fire('SessionStart', 's', source='startup')
        shown = self.fire(EVENT, 's', prompt=PROMPT)['systemMessage']
        self.assertIn('pompa', shown)
        self.assertNotIn(token, shown)
        self.assertNotIn('\x1b', shown)

    def test_on_and_off_say_when_the_settings_did_not_change(self):
        self.ready()
        saved = self.settings.read_text(encoding='utf-8')
        config = json.loads(saved)
        config['hooks'][EVENT] = {}
        self.settings.write_text(json.dumps(config), encoding='utf-8')
        with self.assertRaises(kapi.KapiError):
            self.on()
        self.settings.write_text(saved, encoding='utf-8')
        elsewhere = self.root / 'profil'
        elsewhere.mkdir()
        with patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(elsewhere)):
            self.assertTrue(notes.turn_off(self.vault, self.state, self.app)['hook_left'])
        self.assertTrue(self.handlers())

    def test_the_deferred_reminder_and_the_notes_share_one_handler(self):
        self.ready()
        # On its own the notes handler leaves the Stop reminder as it was: it blocks, nothing is deferred.
        self.fire('SessionStart', 's', source='startup')
        self.assertTrue(self.ask(session='s'))
        self.fire('PostToolUse', 's', tool_name='Edit', tool_input={'file_path': str(self.app / 'a.py')})
        self.assertEqual(self.fire('Stop', 's').get('decision'), 'block')
        code = self.root / 'kod'
        choose = ('bridge', '--harness', 'claude', '--project-root', code, '--install')
        self.beyin(*choose, '--event', EVENT)
        shared = self.settings.read_bytes()
        self.assertIn('Stop', bridge.hook_arguments(self.handlers()[0]))
        self.fire('SessionStart', 't', source='startup')
        self.assertTrue(self.ask(session='t'))
        self.fire('PostToolUse', 't', tool_name='Edit', tool_input={'file_path': str(self.app / 'a.py')})
        self.assertEqual(self.fire('Stop', 't'), {})
        reminder = self.fire(EVENT, 't', prompt='devam et')
        self.assertIn('receipt', reminder['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('systemMessage', reminder)
        # Turning the notes off keeps the reminder's handler, and turning them on adds no second one.
        self.beyin('kapi', 'notlar', 'kapat', cwd=self.app)
        self.assertEqual(self.settings.read_bytes(), shared)
        self.on()
        self.assertEqual(self.settings.read_bytes(), shared)
        # A reinstall without the reminder keeps the notes; without either, no handler is left.
        self.beyin(*choose)
        self.assertNotIn('Stop', bridge.hook_arguments(self.handlers()[0]))
        self.assertTrue(self.ask())
        self.beyin('ayir', cwd=self.app)
        self.assertEqual(self.handlers(), [])

    def test_removing_the_link_or_kapi_removes_the_handler(self):
        self.ready()
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        self.assertTrue(self.ask())
        self.beyin('kapi', 'kaldir')
        self.assertNotIn('beyin_v3_bridge', self.settings.read_text(encoding='utf-8'))
        # A bridge with its own project roots stays without it.
        self.beyin('bridge', '--harness', 'claude', '--project-root', self.root / 'kod', '--install')
        self.beyin('kapi', 'kur', '--istemci', 'claude')
        self.link()
        self.on()
        self.assertEqual(len(self.handlers()), 1)
        self.beyin('kapi', 'kaldir')
        self.assertEqual((len(self.handlers()), len(self.handlers('SessionStart'))), (0, 1))
        self.assertEqual(list((self.state / 'kapi-notes').iterdir()), [])

    def test_the_opening_names_the_project_the_notes_come_from(self):
        self.ready()
        opening = self.fire('SessionStart', 's', source='startup')['hookSpecificOutput']['additionalContext']
        self.assertIn(json.dumps({'project': PROJECT}, ensure_ascii=False, separators=(',', ':')), opening)
        self.beyin('kapi', 'notlar', 'kapat', cwd=self.app)
        opening = self.fire('SessionStart', 's2', source='startup')['hookSpecificOutput']['additionalContext']
        self.assertNotIn(PROJECT, opening)


if __name__ == '__main__':
    unittest.main()
