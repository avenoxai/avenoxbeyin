"""A homepage writes back to its source only for the selections homepage-create recorded.

The page and its cell markers are vault text that any writer can produce (a synced device, a
shared vault, an agent's note-create). The authority for a back-write lives in the runtime
state outside the vault, so a page or cell nobody selected stays a read-only projection.
Only synthetic vaults, through the ordinary CLI.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import parse, render
from beyin_v3_homepages import CELL, _cell
from v3_package_helpers import inherited_env


def record_id(source):
    return 'md-' + hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


class HomepageBindingAuthorityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-homepage-authority-')
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault, self.state = self.tmp / 'vault', self.tmp / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.bank = self.vault / 'notes/Banka.md'
        self.bank.write_text(render(dict(title='Banka', visibility='internal',
                                         facts=dict(iban_sahibi='Ayse Yilmaz', odeme_gunu='15')),
                                    '# Banka\nKira odemesi bu hesaba yapilir.\n'), encoding='utf-8')
        self.cli('sync')

    def cli(self, *args, stdin=None, refused=False):
        run = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                              '--state', str(self.state), '--json', *args], input=stdin, capture_output=True,
                             text=True, encoding='utf-8', env=inherited_env(), timeout=600)
        self.assertEqual(run.returncode, 2 if refused else 0, run.stdout[-800:] + run.stderr[-800:])
        return json.loads(run.stdout)

    def facts(self, path=None):
        return parse((path or self.bank).read_text(encoding='utf-8'))[0]['facts']

    def planted_cell(self, value, *, base='Ayse Yilmaz', field='facts.iban_sahibi', editable=True):
        binding = dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'), field=field, base=base,
                       editable=editable)
        return _cell(binding, base).replace('-->' + base + '<!--', '-->' + value + '<!--')

    def homepage_create(self, request, *, refused=False):
        return self.cli('homepage-create', '--file', '-', stdin=json.dumps(request), refused=refused)

    def forget_selections(self):
        """This state keeps no selection, as for a page made after it adopted its homepages
        (on another device that shares the vault, or under a rolled-back runtime)."""
        (self.state / 'homepage-selections.json').write_text('{"pages": {}, "version": 1}\n', encoding='utf-8')

    def warned_pages(self, result):
        return [w.get('homepage') for w in result.get('workspace_homepages', {}).get('warnings', [])]

    def test_hand_written_homepage_does_not_rewrite_another_note(self):
        before = self.bank.read_bytes()
        (self.vault / 'notes/Ozet.md').write_text(
            '---\n{"title": "Ozet", "visibility": "internal", "workspace_homepage": true}\n---\n# Ozet\n\n'
            '- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n', encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ozet.md', self.warned_pages(result), result)
        self.assertEqual(result['status'], 'degraded', result)
        # The refusal is stable: the next sync writes nothing either.
        self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)

    def test_note_create_page_with_a_forged_creation_marker_does_not_rewrite_another_note(self):
        before = self.bank.read_bytes()
        # The creation marker is a plain digest anyone can compute; it is not an authorization.
        marker = '<!-- beyin-homepage-create:' + hashlib.sha256(b'forged').hexdigest() + ' -->'
        created = self.cli('note-create', '--file', '-', stdin=json.dumps(dict(
            source='notes/Ajan.md', metadata=dict(title='Ajan', workspace_homepage=True),
            text='# Ajan\n\n' + marker + '\n\n- Gun: ' + self.planted_cell('1', base='15', field='facts.odeme_gunu') + '\n')))
        self.assertEqual(created['status'], 'succeeded', created)
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertIn('notes/Ajan.md', self.warned_pages(result), result)

    def test_created_page_writes_only_its_own_selection(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True),
                           dict(field='facts.iban_sahibi', label='Hesap sahibi', editable=False)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        home = self.vault / 'notes/Ana.md'
        text = home.read_text(encoding='utf-8')
        # Selected and editable: the ordinary two-way edit still reaches the source.
        home.write_text(text.replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        # Selected read-only: flipping the flag inside the page does not make it writable.
        text = home.read_text(encoding='utf-8')
        readonly = next(m for m in CELL.finditer(text) if 'iban' in m[1])
        binding = json.loads(readonly[1])
        binding['editable'] = True
        home.write_text(text.replace(readonly[0], _cell(binding, 'Ayse Yilmaz').replace(
            '-->Ayse Yilmaz<!--', '-->Baskasi<!--')), encoding='utf-8')
        self.cli('sync')
        self.assertEqual(self.facts()['iban_sahibi'], 'Ayse Yilmaz')
        # Not selected at all: a cell added to the created page stays a projection.
        other = self.vault / 'notes/Diger.md'
        other.write_text(render(dict(title='Diger', facts=dict(adres='Eski adres')), 'Diger not.\n'), encoding='utf-8')
        self.cli('sync')
        added = _cell(dict(source='notes/Diger.md', record_id=record_id('notes/Diger.md'), field='facts.adres',
                           base='Eski adres', editable=True), 'Eski adres').replace('-->Eski adres<!--', '-->Yeni adres<!--')
        home.write_text(home.read_text(encoding='utf-8') + '\n- Adres: ' + added + '\n', encoding='utf-8')
        other_before = other.read_bytes()
        result = self.cli('sync')
        self.assertEqual(other.read_bytes(), other_before)
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)

    def test_replaying_the_same_request_registers_an_existing_page(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        self.forget_selections()
        home = self.vault / 'notes/Ana.md'
        home.write_text(home.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        # A replay does not take over a value nobody confirmed: the page still shows an unwritten edit.
        refused = self.homepage_create(request, refused=True)
        self.assertIn('not written to their source', refused['message'])
        self.assertEqual(self.selected_pages(), [])
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        # Set back, the user's own replay records the selection without rewriting the page.
        home.write_text(home.read_text(encoding='utf-8').replace('-->20<!--', '-->15<!--'), encoding='utf-8')
        page_before = home.read_bytes()
        self.assertEqual(self.homepage_create(request)['status'], 'unchanged')
        self.assertEqual(home.read_bytes(), page_before)
        self.assertEqual(self.selected_pages(), ['notes/Ana.md'])
        home.write_text(home.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        self.assertIn('-->20<!--', home.read_text(encoding='utf-8'))

    def selected_pages(self):
        path = self.state / 'homepage-selections.json'
        return sorted(json.loads(path.read_text(encoding='utf-8'))['pages']) if path.exists() else []

    def plant_at(self, source, page_text):
        """A note-create-only writer copies a page's markers to `source` and edits one cell."""
        cell = next(CELL.finditer(page_text))[0]
        marker = next(line for line in page_text.splitlines() if 'beyin-homepage-create:' in line)
        return self.cli('note-create', '--file', '-', stdin=json.dumps(dict(
            source=source, metadata=dict(title='Taslak', workspace_homepage=True),
            text='# Taslak\n\n' + marker + '\n\n- Hesap: ' + cell.replace('-->15<!--', '-->1<!--') + '\n')))

    def test_a_renamed_page_leaves_no_write_authority_at_its_old_path(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        self.assertEqual(self.selected_pages(), ['notes/Ana.md'])
        old, new = self.vault / 'notes/Ana.md', self.vault / 'notes/Ozet.md'
        old.rename(new)
        self.cli('sync')
        before = self.bank.read_bytes()
        # Another writer recreates the old path from the renamed page's own markers.
        self.plant_at('notes/Ana.md', new.read_text(encoding='utf-8'))
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        # The sync after the rename forgot the old path's selection.
        self.assertEqual(self.selected_pages(), [])
        # The renamed page is read-only too, and its warning names the way back.
        new.write_text(new.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        reasons = {w.get('homepage'): w['reason'] for w in result['workspace_homepages']['warnings']}
        self.assertIn('move it back', reasons['notes/Ozet.md'])
        # Following it: the planted note goes, the page moves back, the same request is replayed.
        # The edit made while the page was read-only is set back first and made again after.
        old.unlink()
        new.rename(old)
        self.homepage_create(request, refused=True)
        old.write_text(old.read_text(encoding='utf-8').replace('-->20<!--', '-->15<!--'), encoding='utf-8')
        self.assertEqual(self.homepage_create(request)['status'], 'unchanged')
        old.write_text(old.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')

    def test_a_deleted_page_leaves_no_write_authority_at_its_path(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        home = self.vault / 'notes/Ana.md'
        text = home.read_text(encoding='utf-8')
        home.unlink()
        # The last homepage is gone: the sync that notices still forgets its selection.
        self.cli('sync')
        before = self.bank.read_bytes()
        self.plant_at('notes/Ana.md', text)
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        self.assertEqual(self.selected_pages(), [])

    def test_replaying_the_request_does_not_adopt_a_note_planted_at_a_deleted_page_path(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        home = self.vault / 'notes/Ana.md'
        text = home.read_text(encoding='utf-8')
        home.unlink()
        self.cli('sync')
        before = self.bank.read_bytes()
        # The plant copies the page's markers; the warning then names the old path.
        self.plant_at('notes/Ana.md', text)
        self.assertIn('notes/Ana.md', self.warned_pages(self.cli('sync')))
        # The user follows the warning and replays the same request: refused, nothing selected.
        self.homepage_create(request, refused=True)
        self.assertEqual(self.selected_pages(), [])
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertEqual(self.bank.read_bytes(), before)

    def test_replaying_the_request_does_not_adopt_a_note_planted_at_a_moved_page_path(self):
        request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.assertEqual(self.homepage_create(request)['status'], 'written')
        old, new = self.vault / 'notes/Ana.md', self.vault / 'notes/Ozet.md'
        old.rename(new)
        self.cli('sync')
        before = self.bank.read_bytes()
        self.plant_at('notes/Ana.md', new.read_text(encoding='utf-8'))
        new.write_text(new.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        self.cli('sync')
        # The old path is taken, so the user replays without moving the page back.
        self.homepage_create(request, refused=True)
        self.assertEqual(self.selected_pages(), [])
        self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)

    def three_homepages(self):
        """Three pages made by homepage-create, then the state an older runtime leaves: no selections."""
        for name in ('Diger', 'Ucuncu'):
            (self.vault / ('notes/' + name + '.md')).write_text(render(dict(
                title=name, visibility='internal', facts=dict(adres='Eski adres')), name + ' notu.\n'), encoding='utf-8')
        self.cli('sync')
        pages = {}
        for page, source, field, value in (('notes/Ana.md', 'notes/Banka.md', 'facts.odeme_gunu', '15'),
                                           ('notes/Ev.md', 'notes/Diger.md', 'facts.adres', 'Eski adres'),
                                           ('notes/Is.md', 'notes/Ucuncu.md', 'facts.adres', 'Eski adres')):
            request = dict(source=page, expected_sha256=None, title=page[6:-3], project=None, selections=[dict(
                source=source, fields=[dict(field=field, label='Bilgi', editable=True)])])
            self.assertEqual(self.homepage_create(request)['status'], 'written')
            pages[page] = (source, value)
        (self.state / 'homepage-selections.json').unlink()
        return pages

    def test_an_updated_vault_keeps_its_existing_homepages_once(self):
        pages = self.three_homepages()
        # The first sync of this runtime adopts the pages the index already holds: clean, no warning.
        result = self.cli('sync')
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertNotIn('workspace_homepages', result)
        self.assertEqual(self.selected_pages(), sorted(pages))
        # Each one still writes an edit back.
        for page, (source, value) in pages.items():
            path = self.vault / page
            path.write_text(path.read_text(encoding='utf-8').replace('-->' + value + '<!--', '-->Yeni<!--'),
                            encoding='utf-8')
            result = self.cli('sync')
            self.assertEqual(result['status'], 'succeeded', result)
            self.assertIn('Yeni', parse((self.vault / source).read_text(encoding='utf-8'))[0]['facts'].values())
        # A page that appears after that point gets no authority, now or after later syncs.
        before = self.bank.read_bytes()
        (self.vault / 'notes/Sonra.md').write_text(
            '---\n{"title": "Sonra", "visibility": "internal", "workspace_homepage": true}\n---\n# Sonra\n\n'
            '- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n', encoding='utf-8')
        for _ in range(2):
            result = self.cli('sync')
            self.assertEqual(self.bank.read_bytes(), before)
            self.assertIn('notes/Sonra.md', self.warned_pages(result), result)
        # Nothing selected is left once the adopted pages are gone; adoption does not run again.
        for page in pages:
            (self.vault / page).unlink()
        self.cli('sync')
        self.assertEqual(self.selected_pages(), [])
        result = self.cli('sync')
        self.assertEqual(self.selected_pages(), [])
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Sonra.md', self.warned_pages(result), result)

    def test_adoption_takes_only_pages_the_index_held_before_the_update(self):
        pages = self.three_homepages()
        # Written after the update and before its first sync: the index never held this page.
        before = self.bank.read_bytes()
        (self.vault / 'notes/Yeni.md').write_text(
            '---\n{"title": "Yeni", "visibility": "internal", "workspace_homepage": true}\n---\n# Yeni\n\n'
            '- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n', encoding='utf-8')
        # A cell added to an adopted page in the same window is not adopted either.
        ana = self.vault / 'notes/Ana.md'
        ana.write_text(ana.read_text(encoding='utf-8') + '\n- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n',
                       encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(self.selected_pages(), sorted(pages))
        self.assertEqual(sorted(self.warned_pages(result)), ['notes/Ana.md', 'notes/Yeni.md'], result)

    def test_adoption_precedes_an_index_only_first_scan(self):
        self.three_homepages()
        # An index-only scan is the first thing this runtime runs; adoption still precedes it.
        (self.vault / 'notes/Yeni.md').write_text(
            '---\n{"title": "Yeni", "visibility": "internal", "workspace_homepage": true}\n---\n# Yeni\n\n'
            '- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n', encoding='utf-8')
        run = subprocess.run([sys.executable, '-c', (
            'import sys; sys.path.insert(0, sys.argv[1]); from beyin_v3_sync import SyncEngine; '
            'SyncEngine(sys.argv[2], sys.argv[3]).sync(index_only=True)'),
            str(ROOT / 'template/.claude/scripts'), str(self.vault), str(self.state)],
            capture_output=True, text=True, env=inherited_env(), timeout=600)
        self.assertEqual(run.returncode, 0, run.stderr[-800:])
        self.assertEqual(self.selected_pages(), ['notes/Ana.md', 'notes/Ev.md', 'notes/Is.md'])
        before = self.bank.read_bytes()
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(self.warned_pages(result), ['notes/Yeni.md'], result)

    def test_adoption_skips_cells_it_cannot_store_and_never_blocks_the_scan(self):
        # Notes the user did not write, indexed before the update. "\ud800" is ASCII in the file
        # and decodes to a lone surrogate, which UTF-8 cannot store.
        hostile = {
            'notes/Kaynak.md': dict(source='notes/\\ud800.md', record_id='r', field='facts.x'),
            'notes/Alan.md': dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'), field='facts.\\udc80'),
        }
        for page, binding in hostile.items():
            text = ('{"base": "1", "editable": true, "field": "%(field)s", "record_id": "%(record_id)s", '
                    '"source": "%(source)s"}' % binding)
            (self.vault / page).write_text(
                '---\n{"title": "X", "visibility": "internal", "workspace_homepage": true}\n---\n# X\n\n'
                '- X: <!-- beyin-field:' + text + ' -->1<!-- /beyin-field -->\n', encoding='utf-8')
        pages = self.three_homepages()
        # The hook drain and the CLI both enter here; neither may raise, now or on the next run.
        run = subprocess.run([sys.executable, '-c', (
            'import sys; sys.path.insert(0, sys.argv[1]); from beyin_v3_sync import SyncEngine; '
            'print(SyncEngine(sys.argv[2], sys.argv[3]).sync()["status"])'),
            str(ROOT / 'template/.claude/scripts'), str(self.vault), str(self.state)],
            capture_output=True, text=True, env=inherited_env(), timeout=600)
        self.assertEqual(run.returncode, 0, run.stderr[-800:])
        self.assertEqual(self.selected_pages(), sorted(pages))
        result = self.cli('sync')
        self.assertEqual(sorted(self.warned_pages(result)), sorted(hostile), result)
        # The scan still runs: a cleaned note is reindexed and stops warning.
        for page in hostile:
            (self.vault / page).write_text(render(dict(title='X', visibility='internal'), '# X\n'), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.warned_pages(result), [], result)
        self.assertEqual(self.selected_pages(), sorted(pages))

    def test_adoption_takes_cells_only_from_a_markdown_page_record(self):
        # Before the update, a non-Markdown record claims an existing note as its homepage source.
        (self.vault / 'notes/Ozet.md').write_text(render(dict(title='Ozet', visibility='internal'), '# Ozet\n'),
                                                  encoding='utf-8')
        self.cli('sync')
        self.cli('ingest', '--file', '-', stdin=json.dumps(dict(
            id='kayit-1', source='notes/Ozet.md', title='Ozet', workspace_homepage=True,
            text='- Hesap: ' + self.planted_cell('Ayse Yilmaz'))))
        (self.state / 'homepage-selections.json').unlink()
        self.cli('sync')
        self.assertEqual(self.selected_pages(), [])
        # The note itself later gains the cell: it is still unselected.
        before = self.bank.read_bytes()
        (self.vault / 'notes/Ozet.md').write_text(
            '---\n{"title": "Ozet", "visibility": "internal", "workspace_homepage": true}\n---\n# Ozet\n\n'
            '- Hesap: ' + self.planted_cell('Saldirgan Hesap') + '\n', encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ozet.md', self.warned_pages(result), result)

    def aliases(self, stored, requested):
        """True when this volume opens `stored` under the `requested` spelling (case or Unicode form)."""
        probe = self.tmp / 'alias-probe'
        probe.mkdir()
        try:
            (probe / stored).write_bytes(b'')
            return (probe / requested).exists()
        finally:
            for child in probe.iterdir():
                child.unlink()
            probe.rmdir()

    def assert_alias_spelling_writes_back(self, stored, requested):
        """A page requested under another spelling of its stored name keeps its own selection."""
        if not self.aliases(stored, requested):
            self.skipTest('this volume keeps the two spellings as different files')
        home = self.vault / 'notes' / stored
        home.write_text(render(dict(title='Ana', visibility='internal'), '# Ana\n'), encoding='utf-8')
        self.cli('sync')
        sha = self.cli('note-read', 'notes/' + stored)['sha256']
        request = dict(source='notes/' + requested, expected_sha256=sha, title='Ana', project=None,
                       selections=[dict(source='notes/Banka.md', fields=[
                           dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        created = self.homepage_create(request)
        self.assertEqual((created['status'], created['source']), ('written', 'notes/' + stored), created)
        home.write_text(home.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20', result)
        self.assertNotIn('notes/' + stored, self.warned_pages(result), result)
        # The replay branch records the page under the same stored spelling.
        self.forget_selections()
        replayed = self.homepage_create(request)
        self.assertEqual((replayed['status'], replayed['source']), ('unchanged', 'notes/' + stored), replayed)
        home.write_text(home.read_text(encoding='utf-8').replace('-->20<!--', '-->25<!--'), encoding='utf-8')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '25', result)
        self.assertNotIn('notes/' + stored, self.warned_pages(result), result)
        pages = json.loads((self.state / 'homepage-selections.json').read_text(encoding='utf-8'))['pages']
        self.assertEqual(list(pages), ['notes/' + stored])

    def test_case_variant_request_records_the_stored_page_name(self):
        self.assert_alias_spelling_writes_back('Ana.md', 'ana.md')

    def test_composed_request_for_a_decomposed_page_name_records_the_stored_name(self):
        self.assert_alias_spelling_writes_back(unicodedata.normalize('NFD', 'Özet.md'),
                                               unicodedata.normalize('NFC', 'Özet.md'))


if __name__ == '__main__':
    unittest.main()
