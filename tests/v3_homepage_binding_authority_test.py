"""Only a selection kept outside the vault grants permission to update another note."""
import hashlib
import json
import unittest
import unicodedata

from v3_homepage_boundaries_test import PageCase, SyncEngine, parse
from v3_homepage_create_test import selection
from beyin_v3_homepages import _cell


def record_id(source):
    return 'md-' + hashlib.sha256(source.encode('utf-8')).hexdigest()[:24]


class HomepageBindingAuthorityTest(PageCase):
    errors = (2,)

    def setUp(self):
        super().setUp()
        self.bank = self.vault / 'notes/Banka.md'
        self.home = self.vault / 'notes/Ana.md'
        self.registry = self.state / 'homepage-selections.json'
        facts = dict(iban_sahibi='Ayse Yilmaz', odeme_gunu='15')
        self.write('notes/Banka.md', dict(title='Banka', visibility='internal', facts=facts), '# Banka\n')
        self.cli('sync')

    def facts(self):
        return parse(self.bank.read_text(encoding='utf-8'))[0]['facts']

    def cell(self, value='Baskasi', source='notes/Banka.md', field='iban_sahibi', base='Ayse Yilmaz'):
        binding = dict(source=source, record_id=record_id(source), field='facts.'+field, base=base, editable=True)
        return _cell(binding, base).replace(f'-->{base}<!--', f'-->{value}<!--')

    def plant(self, name):
        self.write(f'notes/{name}.md', dict(title=name, visibility='internal', workspace_homepage=True),
                   f'# {name}\n\n- Hesap: {self.cell()}\n')

    def payment(self, source='notes/Ana.md', sha=None):
        return dict(source=source, expected_sha256=sha, title='Ana', project=None,
                    selections=[selection('notes/Banka.md', 'odeme_gunu')])

    def create(self, request, status='written'):
        result = self.submit('homepage-create', request, ok=bool(status))
        if status:
            self.assertEqual(result['status'], status)
        return result

    def edit(self, old='15', new='20', path=None):
        path = path or self.home
        raw = path.read_bytes()
        target = f'-->{old}<!--'.encode()
        self.assertIn(target, raw)
        path.write_bytes(raw.replace(target, f'-->{new}<!--'.encode()))

    def warned_pages(self, result):
        return [w.get('homepage') for w in result.get('workspace_homepages', {}).get('warnings', [])]

    def test_forged_homepages_cannot_write_even_with_a_creation_marker(self):
        before = self.bank.read_bytes()
        self.plant('Ozet')
        marker = '<!-- beyin-homepage-create:' + hashlib.sha256(b'forged').hexdigest() + ' -->'
        self.submit('note-create', dict(source='notes/Ajan.md', metadata=dict(title='Ajan', workspace_homepage=True),
                                        text=marker + '\n- Gun: ' + self.cell('1', field='odeme_gunu', base='15')))
        for _ in range(2):
            result = self.cli('sync')
            self.assertEqual(result['status'], 'degraded')
            self.assertEqual(self.bank.read_bytes(), before)
            self.assertEqual(set(self.warned_pages(result)), {'notes/Ajan.md', 'notes/Ozet.md'})

    def test_created_page_writes_only_its_own_selection(self):
        request = self.payment()
        request['selections'][0]['fields'].append(dict(field='facts.iban_sahibi', label='Ad', editable=False))
        self.create(request)
        self.edit()
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        # Neither a read-only field with the flag flipped nor an unselected field gains authority.
        self.edit('Ayse Yilmaz', 'Baskasi')
        self.write('notes/Diger.md', dict(title='Diger', facts=dict(adres='Eski')), 'Diger not.\n')
        other = self.vault / 'notes/Diger.md'
        before = other.read_bytes()
        raw = self.home.read_bytes()
        self.assertIn(b'"editable": false', raw)
        added = self.cell('Yeni', 'notes/Diger.md', 'adres', 'Eski')
        self.home.write_bytes(raw.replace(b'"editable": false', b'"editable": true') + ('\n- Adres: '+added).encode())
        self.assertIn('notes/Ana.md', self.warned_pages(self.cli('sync')))
        self.assertEqual(other.read_bytes(), before)
        self.assertEqual(self.facts()['iban_sahibi'], 'Ayse Yilmaz')

    def test_replaying_the_same_request_registers_an_existing_page(self):
        request = self.payment()
        self.create(request)
        self.registry.write_bytes(b'{"pages": {}, "version": 1}')
        self.edit()
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        refused = self.create(request, None)
        self.assertIn('not written to their source', refused['message'])
        self.assertEqual(self.selected_pages(), [])
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.restore_authority(request)

    def restore_authority(self, request):
        self.edit('20', '15')
        before = self.home.read_bytes()
        self.create(request, 'unchanged')
        self.assertEqual(self.home.read_bytes(), before)
        self.assertEqual(self.selected_pages(), ['notes/Ana.md'])
        self.edit()
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')

    def selected_pages(self):
        return sorted(json.loads(self.registry.read_bytes())['pages']) if self.registry.exists() else []

    def check_old_path(self, moved):
        request, old = self.payment(), self.home
        self.create(request)
        text = old.read_text(encoding='utf-8')
        new = self.vault / 'notes/Ozet.md'
        if moved:
            old.rename(new)
        else:
            old.unlink()
        self.cli('sync')
        before = self.bank.read_bytes()
        self.submit('note-create', dict(source='notes/Ana.md', metadata=dict(title='Taslak', workspace_homepage=True),
                                        text=parse(text)[1].replace('-->15<!--', '-->1<!--')))
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        self.assertEqual(self.selected_pages(), [])
        if moved:
            self.edit(path=new)
            result = self.cli('sync')
            self.assertEqual(self.bank.read_bytes(), before)
            self.assertIn('notes/Ozet.md', self.warned_pages(result))
        self.create(request, None)
        self.assertEqual(self.selected_pages(), [])
        self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        return request, old, new

    def test_deleted_page_loses_write_authority_even_on_replay(self):
        self.check_old_path(False)

    def test_only_returning_the_page_and_replaying_restores_authority(self):
        request, old, new = self.check_old_path(True)
        old.unlink()
        new.rename(old)
        self.create(request, None)
        self.restore_authority(request)

    def three_homepages(self):
        """Three pages made by homepage-create, then the state an older runtime leaves: no selections."""
        for name in ('Diger', 'Ucuncu'):
            self.write(f'notes/{name}.md', dict(title=name, facts=dict(adres='Eski adres')), name+' notu.\n')
        self.cli('sync')
        pages = {}
        for page, source, field, value in (('notes/Ana.md', 'notes/Banka.md', 'facts.odeme_gunu', '15'),
                                           ('notes/Ev.md', 'notes/Diger.md', 'facts.adres', 'Eski adres'),
                                           ('notes/Is.md', 'notes/Ucuncu.md', 'facts.adres', 'Eski adres')):
            self.create(dict(source=page, expected_sha256=None, title=page[6:-3], project=None,
                             selections=[selection(source, field.split('.')[1])]))
            pages[page] = (source, value)
        self.registry.unlink()
        return pages

    def test_an_updated_vault_keeps_its_existing_homepages_once(self):
        pages = self.three_homepages()
        result = self.cli('sync')
        self.assertEqual(result['status'], 'succeeded', result)
        self.assertNotIn('workspace_homepages', result)
        self.assertEqual(self.selected_pages(), sorted(pages))
        for page, (source, value) in pages.items():
            self.edit(value, 'Yeni', self.vault / page)
            self.assertEqual(self.cli('sync')['status'], 'succeeded')
            self.assertIn('Yeni', parse((self.vault / source).read_text(encoding='utf-8'))[0]['facts'].values())
        before = self.bank.read_bytes()
        self.plant('Sonra')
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
        before = self.bank.read_bytes()
        self.plant('Yeni')
        with self.home.open('a', encoding='utf-8') as f:
            f.write('\n- Hesap: ' + self.cell() + '\n')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(self.selected_pages(), sorted(pages))
        self.assertEqual(sorted(self.warned_pages(result)), ['notes/Ana.md', 'notes/Yeni.md'], result)

    def test_adoption_precedes_an_index_only_first_scan(self):
        self.three_homepages()
        self.plant('Yeni')
        self.sync_engine(index_only=True)
        self.assertEqual(self.selected_pages(), ['notes/Ana.md', 'notes/Ev.md', 'notes/Is.md'])
        before = self.bank.read_bytes()
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertEqual(self.warned_pages(result), ['notes/Yeni.md'], result)

    def sync_engine(self, **options):
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        engine.sync(**options)

    def test_adoption_skips_cells_it_cannot_store_and_never_blocks_the_scan(self):
        hostile = {
            'notes/Kaynak.md': dict(source='notes/\\ud800.md', record_id='r', field='facts.x'),
            'notes/Alan.md': dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'), field='facts.\\udc80'),
        }
        for page, binding in hostile.items():
            raw = json.dumps(dict(binding, base='1', editable=True)).replace('\\\\u', '\\u')
            self.write(page, dict(title='X', workspace_homepage=True), f'<!-- beyin-field:{raw} -->1<!-- /beyin-field -->')
        pages = self.three_homepages()
        self.sync_engine()
        self.assertEqual(self.selected_pages(), sorted(pages))
        result = self.cli('sync')
        self.assertEqual(sorted(self.warned_pages(result)), sorted(hostile), result)
        for page in hostile:
            self.write(page, dict(title='X', visibility='internal'), '# X\n')
        result = self.cli('sync')
        self.assertEqual(self.warned_pages(result), [], result)
        self.assertEqual(self.selected_pages(), sorted(pages))

    def test_adoption_takes_cells_only_from_a_markdown_page_record(self):
        self.write('notes/Ozet.md', dict(title='Ozet', visibility='internal'), '# Ozet\n')
        self.cli('sync')
        self.submit('ingest', dict(
            id='kayit-1', source='notes/Ozet.md', title='Ozet', workspace_homepage=True,
            text='- Hesap: ' + self.cell('Ayse Yilmaz')))
        self.registry.unlink()
        self.cli('sync')
        self.assertEqual(self.selected_pages(), [])
        before = self.bank.read_bytes()
        self.plant('Ozet')
        result = self.cli('sync')
        self.assertEqual(self.bank.read_bytes(), before)
        self.assertIn('notes/Ozet.md', self.warned_pages(result), result)

    def assert_alias_spelling_writes_back(self, stored, requested):
        home = self.vault / 'notes' / stored
        self.write(home, dict(title='Ana', visibility='internal'), '# Ana\n')
        if not (home.parent / requested).exists():
            self.skipTest('this volume keeps the two spellings as different files')
        self.cli('sync')
        sha = self.cli('note-read', 'notes/' + stored)['sha256']
        request = self.payment('notes/' + requested, sha)
        for status, old, new in [('written', '15', '20'), ('unchanged', '20', '25')]:
            if status == 'unchanged':
                self.registry.write_bytes(b'{"pages": {}, "version": 1}')
            self.assertEqual(self.create(request, status)['source'], 'notes/' + stored)
            self.edit(old, new, home)
            self.assertNotIn('notes/' + stored, self.warned_pages(self.cli('sync')))
            self.assertEqual(self.facts()['odeme_gunu'], new)
            self.assertEqual(self.selected_pages(), ['notes/' + stored])

    def test_case_variant_request_records_the_stored_page_name(self):
        self.assert_alias_spelling_writes_back('Ana.md', 'ana.md')

    def test_composed_request_for_a_decomposed_page_name_records_the_stored_name(self):
        self.assert_alias_spelling_writes_back(unicodedata.normalize('NFD', 'Özet.md'),
                                               unicodedata.normalize('NFC', 'Özet.md'))

    def test_case_variant_selection_source_records_the_stored_name(self):
        if not (self.vault / 'notes/banka.md').exists():
            self.skipTest('this volume keeps the two spellings as different files')
        request = self.payment()
        request['selections'] = [selection('notes/banka.md', 'odeme_gunu')]
        self.create(request, 'written')
        self.assertEqual(json.loads(self.registry.read_bytes())['pages']['notes/Ana.md'],
                         [dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'),
                               field='facts.odeme_gunu', editable=True)])
        self.edit('15', '20')
        self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        before = self.home.read_bytes()
        self.assertEqual(self.create(request, 'unchanged')['source'], 'notes/Ana.md')
        self.assertEqual(self.home.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
