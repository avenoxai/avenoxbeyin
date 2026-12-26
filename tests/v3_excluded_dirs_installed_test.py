#!/usr/bin/env python3
"""The lists of excluded directories in a real installation: the commands that set, apply and show them,
what receipts may say about files below them, and an update with a rollback. Synthetic fixtures only.

Most commands run in this process; each command and the hook also runs once as a client starts it.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import unittest

from v3_in_process import beyin_here, run_here
from v3_package_helpers import (ROOT, ScratchDirectory, changed_runtime_release, install, isolated_env, patient_hook,
                                run_python)

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_index as index_settings  # noqa: E402
from beyin_v3_projections import WITHHELD_SUMMARY, latest_receipts, recent_receipts  # noqa: E402

BROKEN = b'{not json'
WITHHELD = {'private': 1, 'missing': 0}


class InstalledVault(unittest.TestCase):
    FILES = {}

    def setUp(self):
        tmp = ScratchDirectory(prefix='beyin-excluded-installed-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.env = dict(isolated_env(self.root / 'home'), BEYIN_UPDATES_OFF='1')
        for relative, text in self.FILES.items():
            path = self.vault / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode('utf-8'))
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def output(self, *arguments, code=0, process=False):
        done = (run_python(self.vault / 'beyin.py', arguments, self.vault, self.env) if process else
                beyin_here(self.vault, self.env, *arguments))
        self.assertEqual(done.returncode, code, done.stderr.decode('utf-8', errors='replace'))
        self.assertTrue(code or not done.stderr, done.stderr)
        return (done.stderr if code else done.stdout).decode('utf-8')

    def beyin(self, *arguments, **options):
        return json.loads(self.output(*arguments, '--json', **options))

    def human(self, command, **options):
        return self.output(command, '--human', **options)

    def doctor(self, **options):
        return self.beyin('doctor', **options)['index_exclusions']

    def sql(self, query, parameters=()):
        with closing(sqlite3.connect(self.state / 'memory.sqlite3')) as db, db:
            return db.execute(query, parameters).fetchall()

    def indexed(self, prefix=''):
        rows = self.sql('SELECT source FROM markdown_sources')
        return sorted(source for source, in rows if source.startswith(prefix))

    def read_only_receipts(self):
        """The latest receipt and the recap, read the way SessionStart reads them: without a sync first."""
        uri = (self.state / 'memory.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            latest = next((event['summary'] for _, event in latest_receipts(db, self.vault)), None)
            return latest, recent_receipts(db, vault=self.vault)['items']

    def session_start(self, process=False):
        payload = {'hook_event_name': 'SessionStart', 'session_id': 'synthetic-refs', 'prompt': 'Kuvars kayitlari'}
        hook = self.vault / '.claude/scripts/beyin_v3_hook.py'
        run = run_python if process else run_here
        done = run(hook if process else patient_hook(self.root, hook),
                   ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, self.env, payload)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode('utf-8')


class CommandsTest(InstalledVault):
    """preferences sets a list, sync applies and shows it, doctor reads it."""

    FILES = {relative: 'Nebula calibration ' + relative + '\n' for relative in (
        'notlar/gercek.md', 'Vendor/Acme Tedarik.md', 'tmp/kopya.md', 'proje/tmp/derin.md',
        'proje/3rdparty/SDL2/README.md', 'proje/3rdparty/SDL2/SECURITY.md', 'proje/3rdparty/SPIRV/docs/guide.md')}

    def test_a_list_for_every_depth(self):
        settings = self.state / 'index.json'
        self.assertNotIn('index_exclusions', self.beyin('sync', process=True))
        self.assertNotIn('index_exclusions', self.beyin('preferences'))
        self.assertEqual(len(self.indexed('proje/3rdparty/')), 3)
        # A notes folder without upstream documents (Vendor) is not pointed at.
        self.assertEqual(self.doctor(process=True), {
            'file': 'index.json', 'excluded_dirs': [], 'status': 'none',
            'always_excluded': ['__pycache__', 'node_modules', 'receipts'],
            'vendored_hint': {'notes': 3, 'dirs': [{'dir': 'proje/3rdparty', 'notes': 3}],
                              'names': ['3rdparty'], 'truncated': False}})
        human = self.human('doctor')
        self.assertIn('3 not indeksli (proje/3rdparty: 3).', human)
        self.assertIn('beyin.py preferences --index-exclude-dir=3rdparty', human)
        self.assertFalse(settings.exists(), 'doctor only reads')

        # A refused name changes nothing and says why.
        refused = self.beyin('preferences', '--index-exclude-dir', '3rdparty', '--index-exclude-dir', 'notes', code=1)
        self.assertIn('read back through the index', refused['message'])
        self.assertFalse(settings.exists())

        saved = self.beyin('preferences', '--index-exclude-dir', '3rdparty', process=True)
        self.assertEqual((saved['status'], saved['index_exclusions']), ('saved', {'excluded_dirs': ['3rdparty']}))
        line = 'İndeks dışı klasör adları (sizin listeniz, her derinlikte): 3rdparty'
        self.assertIn(line + '.', self.human('preferences'))
        synced = self.beyin('sync')
        self.assertEqual((synced['status'], synced['deleted']), ('succeeded', 3))
        self.assertEqual(synced['index_exclusions'],
                         {'excluded_dirs': ['3rdparty'], 'pruned': 1, 'pruned_dirs': ['proje/3rdparty']})
        self.assertIn(line + ' (bu taramada 1 klasör atlandı).', self.human('sync'))
        self.assertEqual(self.indexed('proje/3rdparty/'), [])
        self.assertIn('Vendor/Acme Tedarik.md', self.indexed())
        report = self.doctor()
        self.assertEqual((report['status'], report['excluded_dirs']), ('active', ['3rdparty']))
        self.assertNotIn('vendored_hint', report)
        self.assertIn(line + '.', self.human('doctor'))

        # A damaged file is shown by all three commands and refused by the next change; what the
        # last sync kept out stays out meanwhile.
        settings.write_bytes(BROKEN)
        report = self.beyin('sync')['index_exclusions']
        self.assertEqual((report['error'], report['kept']), ('not valid JSON', ['3rdparty']))
        self.assertEqual(self.indexed('proje/3rdparty/'), [])
        report = self.doctor()
        self.assertEqual((report['status'], report['error']), ('invalid', 'not valid JSON'))
        self.assertEqual(report['kept'], ['3rdparty'])
        human = self.human('doctor')
        self.assertIn('index.json geçersiz (not valid JSON)', human)
        self.assertIn('klasörler (3rdparty) indeks dışında kalmaya devam ediyor.', human)
        self.assertIn('index.json geçersiz', self.human('preferences'))
        self.assertEqual(self.beyin('preferences')['index_exclusions']['kept'], ['3rdparty'])
        refused = self.beyin('preferences', '--index-exclude-dir', 'target', code=1)
        self.assertIn('fix or remove it first', refused['message'])
        self.assertEqual(settings.read_bytes(), BROKEN)

        settings.unlink()
        saved = self.beyin('preferences', '--index-exclude-dir', '3rdparty', '--index-exclude-dir', 'target')
        self.assertEqual(saved['index_exclusions'], {'excluded_dirs': ['3rdparty', 'target']})
        saved = self.beyin('preferences', '--index-include-dir', '3RDPARTY')
        self.assertEqual(saved['index_exclusions'], {'excluded_dirs': ['target']})

    def test_a_list_for_the_top_level(self):
        settings = self.state / 'index-root.json'
        saved = self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        self.assertEqual((saved['status'], saved['index_exclusions']),
                         ('saved', {'excluded_dirs': [], 'root_excluded_dirs': ['tmp']}))
        line = 'İndeks dışı kök klasör adları (yalnız vault kökünde): tmp'
        self.assertIn(line + '.', self.human('preferences'))
        self.assertEqual(self.beyin('sync')['index_exclusions']['pruned_dirs'], ['tmp'])
        self.assertIn(line + ' (bu taramada 1 klasör atlandı).', self.human('sync'))
        self.assertEqual(self.doctor()['status'], 'active')
        self.assertIn(line + '.', self.human('doctor'))

        settings.write_bytes(BROKEN)
        report = self.doctor()
        self.assertEqual((report['status'], report['root_kept']), ('invalid', ['tmp']))
        human = self.human('doctor')
        self.assertIn('index-root.json geçersiz (not valid JSON)', human)
        self.assertIn('(tmp)', human)
        self.assertEqual(self.beyin('preferences')['index_exclusions']['root_kept'], ['tmp'])
        self.assertIn('index-root.json geçersiz', self.human('preferences'))
        # Saving the other list still reports the damaged file.
        saved = self.beyin('preferences', '--index-exclude-dir', 'foo')
        self.assertEqual(saved['index_exclusions'], {
            'excluded_dirs': ['foo'], 'root_error': 'not valid JSON', 'root_kept': ['tmp'],
            'error': 'index-root.json: not valid JSON'})

        settings.unlink()
        self.beyin('preferences', '--index-include-dir', 'foo')
        self.beyin('preferences', '--index-exclude-root-dir', 'tmp')
        removed = self.beyin('preferences', '--index-include-root-dir', 'tmp')
        self.assertEqual(removed['index_exclusions'], {'excluded_dirs': []})


class DoctorOnADamagedIndexTest(InstalledVault):
    """Doctor tells a report it could not make from an empty index (#587), and repairs nothing."""

    SOURCE = 'project/3rdparty/README.md'
    FILES = {SOURCE: 'Synthetic upstream note.\n'}
    UNAVAILABLE = 'İndeks kapsamı denetlenemedi'

    def test_corrupt_record_is_unavailable_without_leaking_content_or_rewriting_data(self):
        self.beyin('sync')
        self.assertEqual(self.doctor()['vendored_hint']['notes'], 1)
        # A valid settings file must not be blamed for an unreadable database payload.
        settings = self.state / 'index.json'
        settings.write_bytes(b'{"excluded_dirs": ["target"]}\n')
        canary = '{SYNTHETIC_PRIVATE_RECORD_CANARY'
        record = ' WHERE id=(SELECT id FROM markdown_sources WHERE source=?)'
        self.sql('UPDATE records SET payload=?' + record, (canary, self.SOURCE))
        before = (self.vault / self.SOURCE).read_bytes(), settings.read_bytes()
        text = self.output('doctor')
        result = json.loads(text)
        self.assertEqual(result['index_exclusions'], {'status': 'unavailable', 'error': 'JSONDecodeError'})
        self.assertIn('state_storage', result, 'the rest of doctor still runs')
        human = self.human('doctor')
        self.assertIn(self.UNAVAILABLE + ' (JSONDecodeError)', human)
        self.assertNotIn('index.json geçersiz', human)
        self.assertNotIn('her şey indeksleniyor', human)
        self.assertNotIn(canary, text + human)
        self.assertEqual(((self.vault / self.SOURCE).read_bytes(), settings.read_bytes()), before)
        self.assertEqual(self.sql('SELECT payload FROM records' + record, (self.SOURCE,)), [(canary,)])

    def test_broken_index_schema_is_not_treated_as_missing_table(self):
        self.beyin('sync')
        self.sql('ALTER TABLE markdown_sources RENAME COLUMN source TO broken_source')
        result = self.beyin('doctor')
        self.assertEqual(result['index_exclusions'], {'status': 'unavailable', 'error': 'OperationalError'})
        self.assertIn('state_storage', result)
        self.assertIn(self.UNAVAILABLE + ' (OperationalError)', self.human('doctor'))
        columns = [row[1] for row in self.sql('PRAGMA table_info(markdown_sources)')]
        self.assertIn('broken_source', columns, 'doctor must not attempt to repair the index')
        self.assertNotIn('source', columns)

    def test_missing_markdown_table_keeps_the_empty_index_report(self):
        # A database from before the first sync has no such table; the installer may already have synced.
        self.sql('DROP TABLE IF EXISTS markdown_sources')
        self.assertEqual(self.doctor(), {'file': 'index.json', 'excluded_dirs': [], 'status': 'none',
                                         'always_excluded': ['__pycache__', 'node_modules', 'receipts']})
        self.assertNotIn(self.UNAVAILABLE, self.human('doctor'))
        self.assertEqual(self.sql("SELECT name FROM sqlite_master WHERE name='markdown_sources'"), [])

    def test_invalid_settings_keep_their_own_message_and_the_hint(self):
        self.beyin('sync')
        settings = self.state / 'index.json'
        settings.write_bytes(BROKEN)
        report = self.doctor()
        self.assertEqual((report['status'], report['error']), ('invalid', 'not valid JSON'))
        self.assertEqual(report['vendored_hint']['notes'], 1)
        human = self.human('doctor')
        self.assertIn('index.json geçersiz (not valid JSON)', human)
        self.assertNotIn(self.UNAVAILABLE, human)
        self.assertEqual(settings.read_bytes(), BROKEN)


class ReceiptRefTest(InstalledVault):
    """Excluding a directory must not weaken the gate that withholds private refs.

    A ref under an excluded directory has no record, so its visibility is unknown: every reader
    withholds it like a private one, whatever its file type.
    """

    FILES = {'notlar/genel.md': 'Genel not.\n', 'notlar/arac.py': 'print(2)\n', 'Çalışma/acik.md': 'Acik not.\n',
             'Çalışma/gizli.md': '---\nvisibility: private\n---\nGizli not.\n', 'Çalışma/arac.py': 'print(1)\n',
             'proje/Çalışma/derin.md': 'Derin not.\n'}
    # In the order of submission: a receipt that leaks would be the latest one.
    RECEIPTS = {'Kuvars genel karar kaydi.': ['notlar/genel.md'], 'Kuvars dis betik kaydi.': ['notlar/arac.py'],
                'Kuvars derin not kaydi.': ['proje/Çalışma/derin.md'], 'Kuvars betik kaydi.': ['Çalışma/arac.py'],
                'Kuvars gizli not kaydi.': ['Çalışma/gizli.md', 'notlar/genel.md'],
                'Kuvars acik not kaydi.': ['Çalışma/acik.md']}
    GENERAL, OUTSIDE, NESTED, SCRIPT, PRIVATE, OPEN = RECEIPTS

    def by_summary(self, items):
        """What a reader shows of each receipt, by the summary the receipt was written with."""
        written = {'receipts/' + hashlib.sha256(f'event-{number}'.encode()).hexdigest() + '.md': summary
                   for number, summary in enumerate(self.RECEIPTS)}
        shown = {}
        for item in items:
            summary, withheld = written[item['source']], item.get('refs_withheld')
            self.assertEqual(item['summary'], WITHHELD_SUMMARY if withheld and withheld['private'] else summary)
            shown[summary] = item['refs'], withheld
        return shown

    def recap(self, **options):
        return self.by_summary(self.beyin('recap', **options)['items'])

    def unsynced(self):
        latest, items = self.read_only_receipts()
        return latest, self.by_summary(items)

    def assertShows(self, text, shown, hidden):
        for summary in shown:
            self.assertIn(summary, text)
        for summary in hidden:
            self.assertNotIn(summary, text)
            for ref in self.RECEIPTS[summary]:
                if ref != 'notlar/genel.md':
                    self.assertNotIn(ref, text)

    def check(self, kind, latest, below):
        """Exclude, include again without and with a sync. below: what is shown of the ref in proje/Çalışma."""
        name = 'index_root_excluded_dirs' if kind else 'index_excluded_dirs'
        row = f"SELECT value FROM metadata WHERE key='{name}'"
        self.beyin('sync')
        for number, (summary, refs) in enumerate(self.RECEIPTS.items()):
            self.beyin('receipt', '--event-id', f'event-{number}', '--summary', summary,
                       *[part for ref in refs for part in ('--ref', ref)], process=not number)
        self.beyin('sync')
        open_scope = {summary: (refs, None) for summary, refs in self.RECEIPTS.items()}
        open_scope[self.PRIVATE] = ['notlar/genel.md'], WITHHELD
        excluded = dict(open_scope, **{self.SCRIPT: ([], WITHHELD), self.OPEN: ([], WITHHELD), self.NESTED: below})
        hidden = [summary for summary, (_refs, withheld) in excluded.items() if withheld]
        shown = [summary for summary in self.RECEIPTS if summary not in hidden]

        # Indexed: the private record itself withholds its ref, and its receipt never opens a session.
        self.assertEqual(self.recap(process=True), open_scope)
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))
        opening = self.session_start(process=not kind)
        self.assertIn(self.OPEN, opening)
        self.assertNotIn(self.PRIVATE, opening)

        # Excluded: the records are gone, the gate holds, and it now covers every path below.
        self.beyin('preferences', f'--index-exclude-{kind}dir', 'ÇALIŞMA')  # typed in capitals
        self.assertIn('Çalışma', self.beyin('sync')['index_exclusions']['pruned_dirs'])
        self.assertEqual(self.indexed('Çalışma/'), [])
        self.assertEqual(self.indexed('proje/'), below[0])
        # The folded name is stored with the index, in the transaction that removed the records.
        folded = json.dumps([index_settings.dir_key('Çalışma')], ensure_ascii=False)
        self.assertEqual(self.sql(row), [(folded,)])
        self.assertEqual(self.recap(), excluded)
        self.assertEqual(self.unsynced(), (latest, excluded))
        self.assertShows(self.session_start(), [latest], hidden)
        daily = '\n'.join(path.read_text(encoding='utf-8') for path in (self.vault / 'daily').rglob('*.md'))
        outcomes = (self.vault / 'knowledge/v3/outcomes.md').read_text(encoding='utf-8')
        for view in (daily, outcomes):
            self.assertShows(view, shown, hidden)

        # The name leaves the settings but no sync has run: the records are still missing, so the
        # stored list must keep withholding. The settings file alone would not.
        self.beyin('preferences', f'--index-include-{kind}dir', 'çalışma')
        settings = json.loads((self.state / f'index{"-root" if kind else ""}.json').read_text(encoding='utf-8'))
        self.assertEqual(settings['root_excluded_dirs' if kind else 'excluded_dirs'], [])
        self.assertEqual(self.indexed('Çalışma/'), [])
        self.assertEqual(self.unsynced(), (latest, excluded))

        # Included again: the records are back and decide for themselves.
        self.beyin('sync')
        self.assertEqual(self.indexed('Çalışma/'), ['Çalışma/acik.md', 'Çalışma/gizli.md'])
        self.assertEqual(self.sql(row), [])
        self.assertEqual(self.recap(), open_scope)
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))

        # Names the walk skips anyway do nothing here too: listing receipts must not hide every receipt.
        self.beyin('preferences', f'--index-exclude-{kind}dir', 'receipts', f'--index-exclude-{kind}dir', '.claude')
        self.beyin('sync')
        self.assertEqual(self.sql(row), [])
        self.assertEqual(self.unsynced(), (self.OPEN, open_scope))
        return open_scope

    def test_refs_under_a_top_level_folder_are_withheld(self):
        self.check('root-', self.NESTED, (['proje/Çalışma/derin.md'], None))

    def test_refs_under_a_folder_of_any_depth_are_withheld(self):
        open_scope = self.check('', self.OUTSIDE, ([], WITHHELD))
        # The stored names follow the list from one name to another, not only to and from empty.
        self.beyin('preferences', '--index-exclude-dir', 'Çalışma')
        self.beyin('sync')
        self.beyin('preferences', '--index-include-dir', 'Çalışma', '--index-exclude-dir', 'notlar')
        self.beyin('sync')
        self.assertEqual(self.sql("SELECT value FROM metadata WHERE key='index_excluded_dirs'"), [('["notlar"]',)])
        self.assertEqual(self.recap(), dict(open_scope, **{
            self.GENERAL: ([], WITHHELD), self.OUTSIDE: ([], WITHHELD),
            self.PRIVATE: ([], {'private': 2, 'missing': 0})}))


class RollbackTest(InstalledVault):
    FILES = {'tmp/kopya.md': 'Nebula kopya.\n', 'notlar/gercek.md': 'Nebula gercek.\n'}

    def test_a_rollback_finds_an_index_json_it_can_read(self):
        """The older release knows no root list, so index.json must stay as it was: absent, then with a name."""
        package, settings = self.root / 'candidate-3.0.1.zip', self.state / 'index.json'
        package.write_bytes(changed_runtime_release())

        def content():
            return settings.read_bytes() if settings.exists() else None

        def version():
            return (self.vault / '.beyin-version').read_text(encoding='utf-8').strip()

        self.assertEqual(version(), '3.0.0')
        for name, listed in (('foo', ['foo']), ('Wallet', ['foo', 'Wallet'])):
            with self.subTest(before=content()):
                before = content()
                self.assertEqual(self.beyin('update', '--package', str(package))['status'], 'updated')
                self.assertEqual(version(), '3.0.1')
                self.assertEqual(self.beyin('preferences', '--index-exclude-root-dir', 'tmp')['status'], 'saved')
                self.assertTrue((self.state / 'index-root.json').is_file())
                self.assertEqual(self.beyin('sync')['index_exclusions']['pruned_dirs'], ['tmp'])
                self.assertEqual(content(), before)

                rolled = self.beyin('rollback', process=before is None)
                self.assertEqual((rolled['status'], version(), content()), ('rolled_back', '3.0.0', before))
                report = self.doctor()
                self.assertNotEqual(report['status'], 'invalid')
                self.assertNotIn('error', report)
                self.assertEqual(self.beyin('preferences', '--index-exclude-dir', name)['status'], 'saved')
                document = json.loads(settings.read_text(encoding='utf-8'))
                self.assertEqual(document, {'schema': 1, 'excluded_dirs': listed})
                self.assertEqual(index_settings._parse(document, self.vault), (listed, []))


if __name__ == '__main__':
    unittest.main()
