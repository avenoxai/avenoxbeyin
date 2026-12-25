"""The first-use messages against the real installer, updater and sync, not against stand-ins.

What the CLI prints (a command, a file name, a reason) must fit what the other modules do.
"""
from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import sys
import tempfile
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
        back = self.beyin('rollback', '--human')  # the hooks of the old folder come back: say so
        self.assertIn(str(old), back)
        self.assertIn(PY + ' beyin.py hook-reconcile', back)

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
        self.assertIn('Notlar/Teklif.md: kimliği (id) başka bir notta da var', doctor)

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
            self.assertEqual(cli._hook_commands(argv), installer.commands(argv))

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
