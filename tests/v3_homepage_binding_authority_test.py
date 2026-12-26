"""A homepage writes back to its source only for the selections homepage-create recorded.

The page and its cell markers are vault text that any writer can produce (a synced device, a
shared vault, an agent's note-create). The authority for a back-write lives in the runtime
state outside the vault, so a page or cell nobody selected stays a read-only projection.
Only synthetic vaults.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata
import unittest
from unittest.mock import patch

from v3_package_helpers import ROOT, isolated_env, run_python

sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_homepages import CELL, _cell
from beyin_v3_sync import SyncEngine, parse, render

SPEC = importlib.util.spec_from_file_location('beyin_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


def record_id(source):
    return 'md-' + hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


def planted_cell(value, *, source='notes/Banka.md', base='Ayse Yilmaz', field='facts.iban_sahibi'):
    """An editable cell that anyone could write, with `value` typed over its base."""
    binding = dict(source=source, record_id=record_id(source), field=field, base=base, editable=True)
    return _cell(binding, base).replace('-->' + base + '<!--', '-->' + value + '<!--')


class HomepageBindingAuthorityTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='beyin-homepage-authority-')
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.vault, self.state = self.tmp / 'vault', self.tmp / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.env = isolated_env(self.tmp / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.bank = self.vault / 'notes/Banka.md'
        self.bank.write_text(render(dict(title='Banka', visibility='internal',
                                         facts=dict(iban_sahibi='Ayse Yilmaz', odeme_gunu='15')),
                                    '# Banka\nKira odemesi bu hesaba yapilir.\n'), encoding='utf-8')
        self.home = self.vault / 'notes/Ana.md'
        self.selections = self.state / 'homepage-selections.json'
        self.request = dict(source='notes/Ana.md', expected_sha256=None, title='Ana', project=None,
                            selections=[dict(source='notes/Banka.md', fields=[
                                dict(field='facts.odeme_gunu', label='Odeme gunu', editable=True)])])
        self.sync()

    def cli(self, *args, refused=False):
        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                return_result=True)
        self.assertEqual(code, 2 if refused else 0, result)
        return json.loads(json.dumps(result))

    def send(self, command, request, *, refused=False):
        path = self.tmp / 'request.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        return self.cli(command, '--file', str(path), refused=refused)

    def sync(self):
        return self.cli('sync')

    def homepage_create(self, request=None, *, refused=False):
        return self.send('homepage-create', request or self.request, refused=refused)

    def create_page(self):
        self.assertEqual(self.homepage_create()['status'], 'written')

    def facts(self):
        return parse(self.bank.read_text(encoding='utf-8'))[0]['facts']

    def show(self, old, new, page=None):
        """Type `new` over the value `old` that the page shows."""
        page = page or self.home
        text = page.read_text(encoding='utf-8')
        self.assertIn(f'-->{old}<!--', text)
        page.write_text(text.replace(f'-->{old}<!--', f'-->{new}<!--'), encoding='utf-8')

    def plant_page(self, name, cell=None):
        """A homepage nobody created, with one cell that would change the bank note."""
        (self.vault / f'notes/{name}.md').write_text(
            f'---\n{{"title": "{name}", "visibility": "internal", "workspace_homepage": true}}\n---\n# {name}\n\n'
            f'- Hesap: {cell or planted_cell("Saldirgan Hesap")}\n', encoding='utf-8')

    def plant_at(self, source, page_text):
        """A note-create-only writer copies a page's markers to `source` and edits one cell."""
        cell = next(CELL.finditer(page_text))[0].replace('-->15<!--', '-->1<!--')
        marker = next(line for line in page_text.splitlines() if 'beyin-homepage-create:' in line)
        return self.send('note-create', dict(source=source, metadata=dict(title='Taslak', workspace_homepage=True),
                                             text=f'# Taslak\n\n{marker}\n\n- Hesap: {cell}\n'))

    def warned_pages(self, result):
        return [w.get('homepage') for w in result.get('workspace_homepages', {}).get('warnings', [])]

    def assert_only_warned(self, *pages, before):
        """A sync leaves the bank note alone and names the pages without authority."""
        result = self.sync()
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(sorted(self.warned_pages(result)), sorted(pages), result)
        return result

    def selected_pages(self):
        if not self.selections.exists():
            return []
        return sorted(json.loads(self.selections.read_text(encoding='utf-8'))['pages'])

    def forget_selections(self):
        """This state keeps no selection, as for a page made after it adopted its homepages
        (on another device that shares the vault, or under a rolled-back runtime)."""
        self.selections.write_text('{"pages": {}, "version": 1}\n', encoding='utf-8')

    def test_hand_written_homepage_does_not_rewrite_another_note(self):
        before = self.bank.read_bytes()
        self.plant_page('Ozet')
        self.assertEqual(self.assert_only_warned('notes/Ozet.md', before=before)['status'], 'degraded')
        self.assert_only_warned('notes/Ozet.md', before=before)  # the refusal is stable

    def test_real_commands_refuse_a_forged_creation_marker_and_a_conflicting_request(self):
        def run(*args, request=None):
            options = ['--vault', self.vault, '--state', self.state, '--json']
            done = run_python(ROOT / 'scripts/beyin_v3.py', [*options, *args], self.vault, self.env, payload=request)
            return json.loads(done.stdout), done.returncode

        before = self.bank.read_bytes()
        # The creation marker is a plain digest anyone can compute; it is not an authorization.
        marker = '<!-- beyin-homepage-create:' + hashlib.sha256(b'forged').hexdigest() + ' -->'
        cell = planted_cell('1', base='15', field='facts.odeme_gunu')
        created, code = run('note-create', '--file', '-', request=dict(
            source='notes/Ana.md', metadata=dict(title='Ajan', workspace_homepage=True),
            text=f'# Ajan\n\n{marker}\n\n- Gun: {cell}\n'))
        self.assertEqual((created['status'], code), ('succeeded', 0), created)
        result, code = run('sync')
        self.assertEqual((code, self.warned_pages(result)), (0, ['notes/Ana.md']), result)
        self.assertEqual(run('homepage-create', '--file', '-', request=self.request)[1], 2)
        self.assertEqual(self.bank.read_bytes(), before)

    def test_created_page_writes_only_its_own_selection(self):
        self.request['selections'][0]['fields'].append(
            dict(field='facts.iban_sahibi', label='Hesap sahibi', editable=False))
        self.create_page()
        # Selected and editable: the ordinary two-way edit still reaches the source.
        self.show('15', '20')
        self.sync()
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        # Selected read-only: flipping the flag inside the page does not make it writable.
        text = self.home.read_text(encoding='utf-8')
        readonly = next(m for m in CELL.finditer(text) if 'iban' in m[1])
        self.home.write_text(text.replace(readonly[0], planted_cell('Baskasi')), encoding='utf-8')
        self.sync()
        self.assertEqual(self.facts()['iban_sahibi'], 'Ayse Yilmaz')
        # Not selected at all: a cell added to the created page stays a projection.
        other = self.vault / 'notes/Diger.md'
        other.write_text(render(dict(title='Diger', facts=dict(adres='Eski adres')), 'Diger not.\n'), encoding='utf-8')
        self.sync()
        added = planted_cell('Yeni adres', source='notes/Diger.md', field='facts.adres', base='Eski adres')
        self.home.write_text(self.home.read_text(encoding='utf-8') + '\n- Adres: ' + added + '\n', encoding='utf-8')
        other_before = other.read_bytes()
        result = self.sync()
        self.assertEqual(other.read_bytes(), other_before)
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)

    def test_replaying_the_same_request_registers_an_existing_page(self):
        self.create_page()
        self.forget_selections()
        self.show('15', '20')
        before = self.bank.read_bytes()
        self.assert_only_warned('notes/Ana.md', before=before)
        # A replay does not take over a value nobody confirmed: the page still shows an unwritten edit.
        refused = self.homepage_create(refused=True)
        self.assertIn('not written to their source', refused['message'])
        self.assertEqual(self.selected_pages(), [])
        self.assert_only_warned('notes/Ana.md', before=before)
        # Set back, the user's own replay records the selection without rewriting the page.
        self.show('20', '15')
        page_before = self.home.read_bytes()
        self.assertEqual(self.homepage_create()['status'], 'unchanged')
        self.assertEqual(self.home.read_bytes(), page_before)
        self.assertEqual(self.selected_pages(), ['notes/Ana.md'])
        self.show('15', '20')
        self.sync()
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        self.assertIn('-->20<!--', self.home.read_text(encoding='utf-8'))

    def test_a_renamed_page_leaves_no_write_authority_at_its_old_path(self):
        self.create_page()
        self.assertEqual(self.selected_pages(), ['notes/Ana.md'])
        new = self.vault / 'notes/Ozet.md'
        self.home.rename(new)
        self.sync()
        before = self.bank.read_bytes()
        # Another writer recreates the old path from the renamed page's own markers.
        self.plant_at('notes/Ana.md', new.read_text(encoding='utf-8'))
        self.assertIn('notes/Ana.md', self.warned_pages(self.sync()))
        self.assertEqual(self.bank.read_bytes(), before)
        # The sync after the rename forgot the old path's selection.
        self.assertEqual(self.selected_pages(), [])
        # The renamed page is read-only too, and its warning names the way back.
        self.show('15', '20', new)
        result = self.sync()
        self.assertEqual(self.bank.read_bytes(), before)
        reasons = {w.get('homepage'): w['reason'] for w in result['workspace_homepages']['warnings']}
        self.assertIn('move it back', reasons['notes/Ozet.md'])
        # The old path is taken, so the user first replays without moving the page back.
        self.homepage_create(refused=True)
        self.assertEqual(self.selected_pages(), [])
        self.sync()
        self.assertEqual(self.bank.read_bytes(), before)
        # Following the warning: the planted note goes, the page moves back, the same request is replayed.
        # The edit made while the page was read-only is set back first and made again after.
        self.home.unlink()
        new.rename(self.home)
        self.homepage_create(refused=True)
        self.show('20', '15')
        self.assertEqual(self.homepage_create()['status'], 'unchanged')
        self.show('15', '20')
        self.sync()
        self.assertEqual(self.facts()['odeme_gunu'], '20')

    def test_a_deleted_page_leaves_no_write_authority_at_its_path(self):
        self.create_page()
        text = self.home.read_text(encoding='utf-8')
        self.home.unlink()
        # The last homepage is gone: the sync that notices still forgets its selection.
        self.sync()
        before = self.bank.read_bytes()
        # The plant copies the page's markers; the warning then names the old path.
        self.plant_at('notes/Ana.md', text)
        self.assert_only_warned('notes/Ana.md', before=before)
        self.assertEqual(self.selected_pages(), [])
        # The user follows the warning and replays the same request: refused, nothing selected.
        self.homepage_create(refused=True)
        self.assertEqual(self.selected_pages(), [])
        self.assert_only_warned('notes/Ana.md', before=before)

    def three_homepages(self):
        """Three pages made by homepage-create, then the state an older runtime leaves: no selections."""
        for name in ('Diger', 'Ucuncu'):
            (self.vault / f'notes/{name}.md').write_text(render(dict(
                title=name, visibility='internal', facts=dict(adres='Eski adres')), name + ' notu.\n'),
                encoding='utf-8')
        self.sync()
        pages = {}
        for page, source, field, value in (('notes/Ana.md', 'notes/Banka.md', 'facts.odeme_gunu', '15'),
                                           ('notes/Ev.md', 'notes/Diger.md', 'facts.adres', 'Eski adres'),
                                           ('notes/Is.md', 'notes/Ucuncu.md', 'facts.adres', 'Eski adres')):
            request = dict(self.request, source=page, selections=[dict(
                source=source, fields=[dict(field=field, label='Bilgi', editable=True)])])
            self.assertEqual(self.homepage_create(request)['status'], 'written')
            pages[page] = (source, value)
        self.selections.unlink()
        return pages

    def test_an_updated_vault_keeps_its_existing_homepages_once(self):
        pages = self.three_homepages()
        # The first sync of this runtime adopts the pages the index already holds: clean, no warning.
        result = self.sync()
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertNotIn('workspace_homepages', result)
        self.assertEqual(self.selected_pages(), sorted(pages))
        # Each one still writes an edit back.
        for page, (source, value) in pages.items():
            self.show(value, 'Yeni', self.vault / page)
            result = self.sync()
            self.assertEqual(result['status'], 'succeeded', result)
            self.assertIn('Yeni', parse((self.vault / source).read_text(encoding='utf-8'))[0]['facts'].values())
        # A page that appears after that point gets no authority, now or after later syncs.
        before = self.bank.read_bytes()
        self.plant_page('Sonra')
        for _ in range(2):
            self.assert_only_warned('notes/Sonra.md', before=before)
        # Nothing selected is left once the adopted pages are gone; adoption does not run again.
        for page in pages:
            (self.vault / page).unlink()
        for _ in range(2):
            self.assert_only_warned('notes/Sonra.md', before=before)
            self.assertEqual(self.selected_pages(), [])

    def test_adoption_takes_only_pages_the_index_held_before_the_update(self):
        pages = self.three_homepages()
        # Written after the update and before its first sync: the index never held this page.
        before = self.bank.read_bytes()
        self.plant_page('Yeni')
        # A cell added to an adopted page in the same window is not adopted either.
        text = self.home.read_text(encoding='utf-8')
        self.home.write_text(f'{text}\n- Hesap: {planted_cell("Saldirgan Hesap")}\n', encoding='utf-8')
        self.assert_only_warned('notes/Ana.md', 'notes/Yeni.md', before=before)
        self.assertEqual(self.selected_pages(), sorted(pages))

    def test_adoption_precedes_an_index_only_first_scan(self):
        pages = self.three_homepages()
        self.plant_page('Yeni')
        SyncEngine(self.vault, self.state).sync(index_only=True)
        self.assertEqual(self.selected_pages(), sorted(pages))
        self.assert_only_warned('notes/Yeni.md', before=self.bank.read_bytes())

    def test_adoption_skips_cells_it_cannot_store_and_never_blocks_the_scan(self):
        # Notes the user did not write, indexed before the update. "\ud800" is ASCII in the file
        # and decodes to a lone surrogate, which UTF-8 cannot store.
        hostile = {
            'notes/Kaynak.md': dict(source='notes/\\ud800.md', record_id='r', field='facts.x'),
            'notes/Alan.md': dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'),
                                  field='facts.\\udc80'),
        }
        for page, binding in hostile.items():
            text = ('{"base": "1", "editable": true, "field": "%(field)s", "record_id": "%(record_id)s", '
                    '"source": "%(source)s"}' % binding)
            self.plant_page(page[6:-3], f'<!-- beyin-field:{text} -->1<!-- /beyin-field -->')
        pages = self.three_homepages()
        # Neither the first sync nor the next one may raise.
        self.sync()
        self.assertEqual(self.selected_pages(), sorted(pages))
        self.assert_only_warned(*hostile, before=self.bank.read_bytes())
        # The scan still runs: a cleaned note is reindexed and stops warning.
        for page in hostile:
            (self.vault / page).write_text(render(dict(title='X', visibility='internal'), '# X\n'), encoding='utf-8')
        self.assert_only_warned(before=self.bank.read_bytes())
        self.assertEqual(self.selected_pages(), sorted(pages))

    def test_adoption_takes_cells_only_from_a_markdown_page_record(self):
        # Before the update, a non-Markdown record claims an existing note as its homepage source.
        (self.vault / 'notes/Ozet.md').write_text(render(dict(title='Ozet', visibility='internal'), '# Ozet\n'),
                                                  encoding='utf-8')
        self.sync()
        self.send('ingest', dict(id='kayit-1', source='notes/Ozet.md', title='Ozet', workspace_homepage=True,
                                 text='- Hesap: ' + planted_cell('Ayse Yilmaz')))
        self.selections.unlink()
        self.sync()
        self.assertEqual(self.selected_pages(), [])
        # The note itself later gains the cell: it is still unselected.
        before = self.bank.read_bytes()
        self.plant_page('Ozet')
        result = self.sync()
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ozet.md', self.warned_pages(result), result)

    def aliases(self, stored, requested):
        """True when this volume opens `stored` under the `requested` spelling (case or Unicode form)."""
        with tempfile.TemporaryDirectory(dir=self.tmp) as probe:
            (Path(probe) / stored).write_bytes(b'')
            return (Path(probe) / requested).exists()

    def assert_alias_spelling_writes_back(self, stored, requested):
        """A page requested under another spelling of its stored name keeps its own selection."""
        if not self.aliases(stored, requested):
            self.skipTest('this volume keeps the two spellings as different files')
        self.home = self.vault / 'notes' / stored
        self.home.write_text(render(dict(title='Ana', visibility='internal'), '# Ana\n'), encoding='utf-8')
        self.sync()
        sha = self.cli('note-read', 'notes/' + stored)['sha256']
        self.request.update(source='notes/' + requested, expected_sha256=sha)
        created = self.homepage_create()
        self.assertEqual((created['status'], created['source']), ('written', 'notes/' + stored), created)
        self.show('15', '20')
        result = self.sync()
        self.assertEqual(self.facts()['odeme_gunu'], '20', result)
        self.assertNotIn('notes/' + stored, self.warned_pages(result), result)
        # The replay branch records the page under the same stored spelling.
        self.forget_selections()
        replayed = self.homepage_create()
        self.assertEqual((replayed['status'], replayed['source']), ('unchanged', 'notes/' + stored), replayed)
        self.show('20', '25')
        result = self.sync()
        self.assertEqual(self.facts()['odeme_gunu'], '25', result)
        self.assertNotIn('notes/' + stored, self.warned_pages(result), result)
        self.assertEqual(self.selected_pages(), ['notes/' + stored])

    def test_case_variant_request_records_the_stored_page_name(self):
        self.assert_alias_spelling_writes_back('Ana.md', 'ana.md')

    def test_composed_request_for_a_decomposed_page_name_records_the_stored_name(self):
        self.assert_alias_spelling_writes_back(unicodedata.normalize('NFD', 'Özet.md'),
                                               unicodedata.normalize('NFC', 'Özet.md'))


if __name__ == '__main__':
    unittest.main()
