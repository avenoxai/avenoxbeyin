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

    def cli(self, *args, stdin=None):
        run = subprocess.run([sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
                              '--state', str(self.state), '--json', *args], input=stdin, capture_output=True,
                             text=True, encoding='utf-8', env=inherited_env(), timeout=600)
        self.assertEqual(run.returncode, 0, run.stdout[-800:] + run.stderr[-800:])
        return json.loads(run.stdout)

    def facts(self, path=None):
        return parse((path or self.bank).read_text(encoding='utf-8'))[0]['facts']

    def planted_cell(self, value, *, base='Ayse Yilmaz', field='facts.iban_sahibi', editable=True):
        binding = dict(source='notes/Banka.md', record_id=record_id('notes/Banka.md'), field=field, base=base,
                       editable=editable)
        return _cell(binding, base).replace('-->' + base + '<!--', '-->' + value + '<!--')

    def homepage_create(self, request):
        return self.cli('homepage-create', '--file', '-', stdin=json.dumps(request))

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
        # A page made before selections were recorded, or on another device sharing this vault.
        (self.state / 'homepage-selections.json').unlink(missing_ok=True)
        home = self.vault / 'notes/Ana.md'
        home.write_text(home.read_text(encoding='utf-8').replace('-->15<!--', '-->20<!--'), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(self.facts()['odeme_gunu'], '15')
        self.assertIn('notes/Ana.md', self.warned_pages(result), result)
        # The user's own replay of the same request records the selection without rewriting the page.
        page_before = home.read_bytes()
        self.assertEqual(self.homepage_create(request)['status'], 'unchanged')
        self.assertEqual(home.read_bytes(), page_before)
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
        old.unlink()
        new.rename(old)
        self.assertEqual(self.homepage_create(request)['status'], 'unchanged')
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
        (self.state / 'homepage-selections.json').unlink()
        home.write_text(home.read_text(encoding='utf-8').replace('-->20<!--', '-->25<!--'), encoding='utf-8')
        self.assertEqual(self.facts()['odeme_gunu'], '20')
        replayed = self.homepage_create(request)
        self.assertEqual((replayed['status'], replayed['source']), ('unchanged', 'notes/' + stored), replayed)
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
