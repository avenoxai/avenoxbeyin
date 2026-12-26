"""The first-use messages against the real installer, updater and sync, not against stand-ins.

What the CLI prints (a command, a file name, a reason) must fit what the other modules do.
"""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
import unittest

from v3_package_helpers import ROOT, build_package, inherited_env, isolated_env, run_python

SCRIPTS = ROOT / 'template/.claude/scripts'
VERSION = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
PY = 'py -3' if sys.platform == 'win32' else 'python3'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


class TogetherTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='v3-birlikte-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault, self.state = self.root / 'Örnek Beyin', self.root / 'state'
        self.vault.mkdir()
        self.env = inherited_env(**isolated_env(self.root / 'ev'), BEYIN_UPDATES_OFF='1')
        self.note('Notlar/kahve.md', 'Kahve tarifi on beş gram.\n')
        done = run_python(ROOT / 'scripts/install_v3.py', ['--vault', self.vault, '--state', self.state, '--version', VERSION],
                          ROOT, self.env)
        self.assertEqual(done.returncode, 0, done.stderr)

    def note(self, name, text):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')

    def beyin(self, *args, code=0):
        done = run_python(self.vault / 'beyin.py', args, self.vault, self.env)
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
        self.assertIn(f'Kayitlar bu klasore baglandi: {old} -> {self.vault}', done)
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
        self.assertIn('Kurulumdaki haline dondu: AGENTS.md', done)
        folder = Path(done.split('hali duruyor: ', 1)[1].splitlines()[0])
        self.assertIn('Benim cümlem.', (folder / 'AGENTS.md').read_text(encoding='utf-8'))
        self.assertNotIn('Benim cümlem.', agents.read_text(encoding='utf-8'))

    def test_sync_names_both_files_of_a_shared_id_and_search_goes_on(self):
        for name in ('Teklif', 'Teklif 1'):
            self.note(f'Notlar/{name}.md', '---\nid: ortak-1\n---\nTeklif metni.\n')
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
        client = tools / ('claude.exe' if sys.platform == 'win32' else 'claude')
        client.write_text('#!/bin/sh\n', encoding='utf-8')
        client.chmod(0o755)
        self.env['PATH'] = str(tools) + os.pathsep + self.env.get('PATH', '')
        self.beyin('launcher', 'install', '--default', 'claude')
        home = self.root / 'ev'
        old, self.vault = self.vault, self.root / 'Yeni Ad'
        def records():
            return {path: path.read_bytes() for path in home.rglob('*') if path.is_file() and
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
        for number in range(6):
            self.note(f'Notlar/z{number}.md', '---\nvisibilty: private\n---\nmetin\n')
        shown = self.beyin('sync', '--human')
        for number in range(6):
            self.assertIn(f'(Notlar/z{number}.md)', shown)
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
                run_python(self.vault / 'beyin.py', ['checkpoint', '--file', self.vault / 'istek.json', '--harness', 'claude'],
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
    def test_what_a_rebind_leaves_outside_the_vault_is_printed(self):
        entry = load('birlikte_giris_adim', ROOT / 'scripts/beyin_entry.py')
        shown = entry.human_result({'status': 'updated', 'version': '1', 'from_version': '1',
                                    'rebound': {'from': '/a', 'to': '/b'}, 'rebound_next': ['Kapı eski yolu gösteriyor.']}, 'update')
        self.assertIn('Kapı eski yolu gösteriyor.', shown)

    def test_hook_reconcile_and_the_installer_write_one_command(self):
        cli, installer = load('birlikte_cli', ROOT / 'scripts/beyin_v3.py'), load('birlikte_kurucu', ROOT / 'scripts/install_v3.py')
        for argv in (['/opt/py 3/python3', "/tmp/Ali'nin Kasası’/h.py", '--vault', "/tmp/ş 'x"], [r'C:\Py\python.exe', r'C:\Ali B\h.py']):
            for guard in (False, True):
                self.assertEqual(cli._hook_commands(argv, guard), installer.commands(argv, guard))
        # one text for both
        self.assertIs(installer.commands, installer.managed.hook_commands)

    def test_every_fix_sync_asks_for_has_a_turkish_text(self):
        entry, sync = load('birlikte_giris', ROOT / 'scripts/beyin_entry.py'), load('birlikte_sync', SCRIPTS / 'beyin_v3_sync.py')
        fixes = [getattr(sync, name) for name in ('QUOTE_VALUE', 'QUOTE_ITEM', 'CLOSE_QUOTE', 'LIST_LINES', 'MAP_LINES', 'SAME_INDENT',
                                                  'PROPERTY_LINE', 'ONE_LINE')]
        for reason in [f'line 3; {fix}' for fix in fixes] + [f'line 3 {sync.MAY_HIDE}', f'a field {sync.MAY_HIDE_NAME}']:
            with self.subTest(reason=reason):
                self.assertNotIn('desteklenmeyen', entry.unreadable_note_reason('unsupported YAML metadata: ' + reason))
                self.assertIn('üst bilgide', entry.unreadable_note_reason('unsupported YAML metadata: ' + reason))


if __name__ == '__main__':
    unittest.main()
