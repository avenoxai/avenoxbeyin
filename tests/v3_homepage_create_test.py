"""Black-box acceptance for creating a homepage from ordinary indexed notes."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_homepages import create as create_homepage
from beyin_v3_homepages import CELL, CREATION
from beyin_v3_sync import SyncEngine, parse, render
from v3_package_helpers import install, isolated_env


class HomepageCreateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.env = isolated_env(root / 'home')
        (self.vault / 'notes').mkdir()
        self.note('aksam', 'Akşam başvurusu', '12 Kasım', 'Eski adres')
        self.note('gunduz', 'Gündüz başvurusu', '12 Kasım', 'Diğer adres')
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode(errors='replace'))
        self.run_cli('sync', ok=True)

    def note(self, name, heading, date, address, **metadata):
        path = self.vault / 'notes' / (name + '.md')
        front = {'id': name, 'kind': 'note', 'project': 'kariyer',
                 'facts': {'gorusme': date, 'adres': address}, **metadata}
        path.write_text('---\n' + json.dumps(front, ensure_ascii=False) +
                        '\n---\n# ' + heading + '\nÖzgün davet: [PDF](davet.pdf)\n', encoding='utf-8')
        return path

    def run_cli(self, *args, ok=False):
        run = subprocess.run([sys.executable, str(self.vault / 'beyin.py'),
                              '--vault', str(self.vault), '--state', str(self.state),
                              '--json', *args], env=self.env, capture_output=True,
                             text=True, encoding='utf-8', timeout=40)
        if ok:
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run

    def request(self, selections=None, **changes):
        request = {'source': 'notes/Ana Sayfa.md', 'expected_sha256': None,
                   'title': 'Başvurularım', 'project': 'kariyer',
                   'selections': selections if selections is not None else [
                       {'source': 'notes/aksam.md', 'fields': [
                           {'field': 'facts.gorusme', 'label': 'Görüşme tarihi', 'editable': True}]},
                       {'source': 'notes/gunduz.md', 'fields': [
                           {'field': 'facts.gorusme', 'label': 'Görüşme tarihi', 'editable': True}]}]}
        request.update(changes)
        return request

    def create(self, request, ok=True):
        path = Path(self.tmp.name) / 'request.json'
        path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
        run = self.run_cli('homepage-create', '--file', str(path), ok=ok)
        return json.loads(run.stdout) if ok else run

    def rejected(self, request, reason=None):
        run = self.create(request, ok=False)
        self.assertNotEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertNotIn("invalid choice: 'homepage-create'", run.stdout + run.stderr)
        if reason:
            self.assertIn(reason, run.stdout + run.stderr)
        return run

    def home(self):
        return self.vault / 'notes/Ana Sayfa.md'

    def linked_sources(self):
        text = self.home().read_text(encoding='utf-8')
        targets = re.findall(r'\]\(([^)\n]+)\)', text)
        return {(self.home().parent / unquote(target)).resolve() for target in targets}

    def snapshot(self):
        return {p.relative_to(self.vault).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.vault.rglob('*.md')}

    def field(self, name, field):
        raw = (self.vault / 'notes' / (name + '.md')).read_text(encoding='utf-8')
        return json.loads(raw.split('---\n', 2)[1])['facts'][field]

    def edit_source(self, name, old, new):
        path = self.vault / 'notes' / (name + '.md')
        raw_bytes = path.read_bytes()
        raw = raw_bytes.decode('utf-8')
        req = {'source': path.relative_to(self.vault).as_posix(),
               'expected_sha256': hashlib.sha256(raw_bytes).hexdigest(),
               'edits': [{'old': old, 'new': new}]}
        edit = Path(self.tmp.name) / 'edit.json'
        edit.write_text(json.dumps(req, ensure_ascii=False), encoding='utf-8')
        self.run_cli('note-edit', '--file', str(edit), ok=True)

    def external_source_edit(self, name, old, new):
        path = self.vault / 'notes' / (name + '.md')
        path.write_text(path.read_text(encoding='utf-8').replace(old, new, 1), encoding='utf-8')

    def test_missing_fact_name_is_a_clear_value_error(self):
        selection = [{'source': 'notes/aksam.md', 'fields': [
            {'field': 'facts.yok', 'label': 'Yok', 'editable': True}]}]
        req = Path(self.tmp.name) / 'missing.json'
        req.write_text(json.dumps(self.request(selection)), encoding='utf-8')
        run = self.run_cli('homepage-create', '--file', str(req))
        self.assertNotEqual(run.returncode, 0)
        error = json.loads(run.stdout)
        self.assertEqual(error['error'], 'ValueError')
        self.assertIn('select an existing facts.<name> field', error['message'])

    def test_new_page_two_similar_notes_forward_reverse_and_no_write_repeat(self):
        result = self.create(self.request())
        self.assertEqual(result['status'], 'written')
        text = self.home().read_text(encoding='utf-8')
        self.assertTrue(parse(text)[1].startswith('# Başvurularım\n\n## Seçilen bilgiler\n'))
        self.assertEqual(text.count('### [Akşam başvurusu](aksam.md)'), 1)
        self.assertEqual(text.count('### [Gündüz başvurusu](gunduz.md)'), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        self.assertIn('aksam', text)
        self.assertIn('gunduz', text)
        self.assertEqual(text.count('-->12 Kasım<!--'), 2)
        self.edit_source('aksam', '12 Kasım', '13 Kasım')
        text = self.home().read_text(encoding='utf-8')
        self.assertIn('13 Kasım', text)
        self.assertIn('12 Kasım', text)
        self.assertEqual(self.field('gunduz', 'gorusme'), '12 Kasım')
        self.home().write_text(text.replace('-->13 Kasım<!--', '-->15 Kasım<!--', 1), encoding='utf-8')
        self.run_cli('sync', ok=True)
        self.assertEqual(self.field('aksam', 'gorusme'), '15 Kasım')
        self.assertEqual(self.field('gunduz', 'gorusme'), '12 Kasım')
        before = self.snapshot()
        self.run_cli('sync', ok=True)
        self.assertEqual(before, self.snapshot())

    def test_attach_existing_text_exact_sha_and_idempotence_with_personal_edit(self):
        self.home().write_text('# Başvurularım\n\nKişisel not: yol süresini sor.\n', encoding='utf-8')
        original = self.home().read_bytes()
        request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
        self.assertEqual(self.create(request)['status'], 'written')
        attached = self.home().read_bytes()
        self.assertTrue(parse(attached.decode('utf-8'))[1].startswith(original.decode('utf-8')))
        self.assertLess(attached.index(b'# Ba'), attached.index(b'## Se'))
        self.home().write_text(self.home().read_text(encoding='utf-8').replace(
            'yol süresini sor', 'adresi ve giriş kapısını sor'), encoding='utf-8')
        self.edit_source('aksam', '12 Kasım', '13 Kasım')
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())
        changed = self.request(selections=[request['selections'][0]],
                               expected_sha256=request['expected_sha256'])
        self.rejected(changed)
        self.assertEqual(before, self.snapshot())

    def test_existing_frontmatter_crlf_bom_body_and_no_final_newline_stay_before_selection(self):
        body = '# Başvurularım\r\n\r\nGiriş: [belge](davet.pdf).\r\n\r\n## Benim bölümüm\r\nSon kullanıcı notu.'
        original = ('\ufeff---\r\nproject: kariyer\r\ntitle: Başvurularım\r\ncustom: sakla\r\n---\r\n' + body).encode('utf-8')
        self.home().write_bytes(original)
        request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
        self.create(request)
        attached = self.home().read_bytes()
        self.assertTrue(attached.startswith(b'\xef\xbb\xbf'))
        metadata, actual_body = parse(attached.decode('utf-8'))
        self.assertEqual(metadata['custom'], 'sakla')
        self.assertTrue(actual_body.startswith(body + '\r\n\r\n## Seçilen bilgiler\r\n'))
        self.assertEqual(actual_body.count('# Başvurularım'), 1)
        self.assertIn('Giriş: [belge](davet.pdf).\r\n', actual_body)
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())

    def test_empty_and_bom_only_existing_note_can_receive_selection(self):
        for original in (b'', b'\xef\xbb\xbf'):
            with self.subTest(original=original):
                self.home().write_bytes(original)
                request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
                self.create(request)
                attached = self.home().read_bytes()
                metadata, body = parse(attached.decode('utf-8'))
                self.assertTrue(metadata['workspace_homepage'])
                self.assertTrue(body.lstrip().startswith('## Seçilen bilgiler'))
                self.assertEqual(attached.count(b'\xef\xbb\xbf'), bool(original))

    def test_source_groups_multiple_fields_literal_titles_labels_and_readonly(self):
        self.note('aksam', 'Gövde başlığı', '12 Kasım', 'Eski adres',
                  title='Akşam [yeni] *özel* _seçim_ \\ iz # <b>')
        request = self.request(selections=[self.request()['selections'][0],
            self.request()['selections'][1], {'source': 'notes/aksam.md', 'fields': [
                {'field': 'facts.adres', 'label': 'Adres *etiket* _özel_ [x] <b> | posta', 'editable': False}]}])
        self.create(request)
        text = self.home().read_text(encoding='utf-8')
        self.assertEqual(text.count('](aksam.md)'), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        evening, daylight = text.split('### [Gündüz başvurusu]', 1)
        self.assertIn('12 Kasım<!-- /beyin-field --> _(düzenlenebilir)_', evening)
        self.assertIn('Eski adres<!-- /beyin-field --> _(salt okunur)_', evening)
        self.assertNotIn('Eski adres', daylight)
        self.assertIn('### [Akşam &#91;yeni&#93; &#42;özel&#42; &#95;seçim&#95; &#92; iz &#35; &lt;b&gt;](aksam.md)', text)
        self.assertIn('- **Adres &#42;etiket&#42; &#95;özel&#95; &#91;x&#93; &lt;b&gt; &#124; posta:** ', text)
        self.assertNotIn('Gövde başlığı', text)
        self.assertNotIn('<b>', text)

    def test_old_line_layout_is_not_reformatted_on_repeat(self):
        request = self.request()
        self.create(request)
        text = self.home().read_text(encoding='utf-8')
        metadata, _ = parse(text)
        cells = [match[0] for match in CELL.finditer(text)]
        legacy = render(metadata, '\n## Seçilen bilgiler\n\n' + CREATION.search(text)[0] + '\n' +
            '- [aksam](aksam.md) · Görüşme tarihi (düzenlenebilir): ' + cells[0] + ' · Kişisel notum: adresi sor\n' +
            '- [gunduz](gunduz.md) · Görüşme tarihi (düzenlenebilir): ' + cells[1] + '\n# Başvurularım\n')
        self.home().write_bytes(legacy.encode('utf-8'))
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())

    def test_same_basename_paths_and_implicit_source_id(self):
        for folder, date in [('aksam', '12 Kasım'), ('gunduz', '14 Kasım')]:
            directory = self.vault / 'notes' / folder
            directory.mkdir()
            metadata = {'kind': 'note', 'project': 'kariyer', 'facts': {'gorusme': date}}
            (directory / 'ilan.md').write_text('---\n' + json.dumps(metadata) +
                '\n---\n# İlan\n', encoding='utf-8')
        self.run_cli('sync', ok=True)
        req = self.request(selections=[{'source': 'notes/' + folder + '/ilan.md',
            'fields': [{'field': 'facts.gorusme', 'label': 'Tarih', 'editable': True}]}
            for folder in ('aksam', 'gunduz')])
        self.create(req)
        self.assertEqual(self.linked_sources(), {
            (self.vault / 'notes/aksam/ilan.md').resolve(),
            (self.vault / 'notes/gunduz/ilan.md').resolve()})
        text = self.home().read_text(encoding='utf-8')
        self.home().write_text(text.replace('-->12 Kasım<!--', '-->15 Kasım<!--', 1), encoding='utf-8')
        self.run_cli('sync', ok=True)
        evening = (self.vault / 'notes/aksam/ilan.md').read_text(encoding='utf-8')
        daylight = (self.vault / 'notes/gunduz/ilan.md').read_text(encoding='utf-8')
        self.assertEqual(json.loads(evening.split('---\n', 2)[1])['facts']['gorusme'], '15 Kasım')
        self.assertEqual(json.loads(daylight.split('---\n', 2)[1])['facts']['gorusme'], '14 Kasım')

    def test_special_source_filename_link_opens_exact_note(self):
        directory = self.vault / 'notes/Kariyer Başvuru'
        directory.mkdir()
        source = directory / 'source#fragment].md'
        source.write_text('---\n' + json.dumps({'kind': 'note', 'project': 'kariyer',
            'facts': {'gorusme': '12 Kasım'}}, ensure_ascii=False) +
            '\n---\n# Özel adlı başvuru\n', encoding='utf-8')
        self.run_cli('sync', ok=True)
        request = self.request(selections=[{'source': source.relative_to(self.vault).as_posix(),
            'fields': [{'field': 'facts.gorusme', 'label': 'Görüşme', 'editable': True}]}])
        self.create(request)
        self.assertEqual(self.linked_sources(), {source.resolve()})
        text = self.home().read_text(encoding='utf-8')
        self.assertIn('%23', text)
        self.assertIn('%5D', text)
        self.home().write_text(text.replace('-->12 Kasım<!--', '-->15 Kasım<!--'), encoding='utf-8')
        self.run_cli('sync', ok=True)
        self.assertEqual(json.loads(source.read_text(encoding='utf-8').split('---\n', 2)[1])
                         ['facts']['gorusme'], '15 Kasım')
        self.assertEqual(self.field('aksam', 'gorusme'), '12 Kasım')

    def test_repeat_rejects_rebound_cell_or_changed_source_scope(self):
        request = self.request()
        self.create(request)
        raw = self.home().read_text(encoding='utf-8')
        self.home().write_text(raw.replace('notes/aksam.md', 'notes/gunduz.md', 1), encoding='utf-8')
        before = self.snapshot()
        self.rejected(request)
        self.assertEqual(before, self.snapshot())
        self.home().write_text(raw, encoding='utf-8')
        path = self.vault / 'notes/aksam.md'
        path.write_text(path.read_text(encoding='utf-8').replace('"aksam"', '"other-id"', 1), encoding='utf-8')
        before = self.snapshot()
        self.rejected(request)
        self.assertEqual(before, self.snapshot())
        path.write_text(path.read_text(encoding='utf-8').replace('"other-id"', '"aksam"', 1)
                        .replace('"project": "kariyer"', '"project": "tarifler"', 1), encoding='utf-8')
        before = self.snapshot()
        self.rejected(request)
        self.assertEqual(before, self.snapshot())

    def test_repeat_rejects_private_or_untrusted_page(self):
        request = self.request()
        self.create(request)
        for needle, replacement in [('"visibility": "internal"', '"visibility": "private"'),
                                    ('"workspace_homepage": true', '"workspace_homepage": false'),
                                    ('"workspace_homepage": true', '"workspace_homepage": true, "trust": "untrusted"')]:
            raw = self.home().read_text(encoding='utf-8')
            self.assertIn(needle, raw)
            self.home().write_text(raw.replace(needle, replacement, 1), encoding='utf-8')
            before = self.snapshot()
            self.rejected(request)
            self.assertEqual(before, self.snapshot())
            self.home().write_text(raw, encoding='utf-8')

    def test_wrong_existing_sha_and_invalid_late_selection_write_nothing(self):
        self.home().write_text('# İnsan yazısı\n', encoding='utf-8')
        before = self.snapshot()
        self.rejected(self.request(expected_sha256='0' * 64), 'changed')
        self.assertEqual(before, self.snapshot())
        request = self.request(expected_sha256=hashlib.sha256(self.home().read_bytes()).hexdigest())
        request['selections'].append({'source': 'notes/missing.md', 'fields': [
            {'field': 'facts.gorusme', 'label': 'Tarih', 'editable': True}]})
        self.rejected(request)
        self.assertEqual(before, self.snapshot())

    def test_malformed_late_selection_is_rejected_before_sync_preflight(self):
        request = self.request()
        request['selections'][1]['fields'][0]['editable'] = 'yes'
        engine = SyncEngine(self.vault, self.state)
        before = self.snapshot()
        with patch.object(engine, 'sync', side_effect=AssertionError('sync ran before validation')) as sync:
            with self.assertRaises(ValueError):
                create_homepage(engine, request)
        sync.assert_not_called()
        self.assertEqual(before, self.snapshot())
        self.assertFalse(self.home().exists())

    def test_independent_fact_merge_same_value_and_field_local_conflict(self):
        request = self.request(selections=[{'source': 'notes/aksam.md', 'fields': [
            {'field': 'facts.gorusme', 'label': 'Tarih', 'editable': True},
            {'field': 'facts.adres', 'label': 'Adres', 'editable': True}]},
            self.request()['selections'][1]])
        self.create(request)
        home = self.home()
        self.edit_source('aksam', 'Eski adres', 'Yeni adres')
        home.write_text(home.read_text(encoding='utf-8').replace('-->12 Kasım<!--', '-->15 Kasım<!--', 1), encoding='utf-8')
        self.run_cli('sync', ok=True)
        self.assertEqual((self.field('aksam', 'gorusme'), self.field('aksam', 'adres')),
                         ('15 Kasım', 'Yeni adres'))
        # Equal edits on both sides settle without a question.
        self.external_source_edit('aksam', '15 Kasım', '16 Kasım')
        home.write_text(home.read_text(encoding='utf-8').replace('-->15 Kasım<!--', '-->16 Kasım<!--', 1), encoding='utf-8')
        result = json.loads(self.run_cli('sync', ok=True).stdout)
        self.assertFalse(result.get('workspace_homepages', {}).get('conflicts'))
        # Different values conflict in one field while the other row advances.
        self.external_source_edit('aksam', '16 Kasım', '17 Kasım')
        self.external_source_edit('gunduz', '12 Kasım', '14 Kasım')
        home.write_text(home.read_text(encoding='utf-8').replace('-->16 Kasım<!--', '-->18 Kasım<!--', 1), encoding='utf-8')
        result = json.loads(self.run_cli('sync', ok=True).stdout)
        conflicts = result['workspace_homepages']['conflicts']
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]['field'], 'facts.gorusme')
        self.assertEqual(self.field('aksam', 'gorusme'), '17 Kasım')
        self.assertIn('14 Kasım', home.read_text(encoding='utf-8'))

    def test_recipe_number_without_domain_catalog(self):
        recipe = self.vault / 'notes/tarif.md'
        recipe.write_text('---\n' + json.dumps({'id': 'tarif', 'kind': 'note',
            'project': 'tarifler', 'facts': {'porsiyon': 4}}, ensure_ascii=False) +
            '\n---\n# Aile tarifi\n', encoding='utf-8')
        self.run_cli('sync', ok=True)
        req = self.request(title='Tariflerim', project='tarifler', selections=[
            {'source': 'notes/tarif.md', 'fields': [
                {'field': 'facts.porsiyon', 'label': 'Porsiyon', 'editable': True}]}])
        self.create(req)
        self.home().write_text(self.home().read_text(encoding='utf-8').replace('-->4<!--', '-->6<!--'), encoding='utf-8')
        self.run_cli('sync', ok=True)
        self.assertEqual(json.loads(recipe.read_text(encoding='utf-8').split('---\n', 2)[1])['facts']['porsiyon'], 6)

    def test_reject_unsupported_private_untrusted_identity_and_symlink(self):
        bad = self.vault / 'notes/bad.md'
        cases = [
            {'id': 'bad', 'kind': 'task', 'project': 'kariyer', 'facts': {'gorusme': 'X'}},
            {'id': 'bad', 'kind': 'note', 'project': 'kariyer', 'visibility': 'private', 'facts': {'gorusme': 'X'}},
            {'id': 'bad', 'kind': 'note', 'project': 'kariyer', 'trust': 'untrusted', 'facts': {'gorusme': 'X'}},
            {'id': 'bad', 'kind': 'note', 'project': 'kariyer', 'generated': True, 'facts': {'gorusme': 'X'}},
            {'id': 'bad', 'kind': 'note', 'project': 'kariyer', 'facts': {'gorusme': ['X']}},
        ]
        for metadata in cases:
            with self.subTest(metadata=metadata):
                bad.write_text('---\n' + json.dumps(metadata) + '\n---\n# Bad\n', encoding='utf-8')
                self.run_cli('sync', ok=True)
                before = self.snapshot()
                req = self.request(selections=[self.request()['selections'][0],
                    {'source': 'notes/bad.md', 'fields': [
                        {'field': 'facts.gorusme', 'label': 'Tarih', 'editable': True}]}])
                self.rejected(req)
                self.assertEqual(before, self.snapshot())
        bad.unlink()
        link = self.vault / 'notes/link.md'
        try:
            link.symlink_to(self.vault / 'notes/aksam.md')
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest(f'symlink not permitted here: {error}')
        before = self.snapshot()
        req = self.request(selections=[{'source': 'notes/link.md', 'fields': [
            {'field': 'facts.gorusme', 'label': 'Tarih', 'editable': True}]}])
        self.rejected(req)
        self.assertEqual(before, self.snapshot())

    def test_existing_crlf_notes_preserve_crlf_in_frontmatter(self):
        body = '# Başvurularım\r\n\r\nGiriş: not.\r\n'
        original = ('\ufeff---\r\nproject: kariyer\r\ntitle: Başvurularım\r\ncustom: sakla\r\n---\r\n' + body).encode('utf-8')
        self.home().write_bytes(original)
        request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
        self.create(request)
        attached = self.home().read_bytes()
        self.assertTrue(attached.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'\r\n', attached)
        self.assertNotIn(b'\n', attached.replace(b'\r\n', b''))
        self.assertNotIn(b'\r\r\n', attached)

        plain_note = self.vault / 'notes/Duz CRLF.md'
        plain_bytes = '# Başvurularım\r\n\r\nYalnız gövde.\r\n'.encode('utf-8')
        plain_note.write_bytes(plain_bytes)
        plain_request = self.request(source='notes/Duz CRLF.md',
                                     expected_sha256=hashlib.sha256(plain_bytes).hexdigest())
        self.create(plain_request)
        attached_plain = plain_note.read_bytes()
        self.assertIn(b'\r\n', attached_plain)
        self.assertNotIn(b'\n', attached_plain.replace(b'\r\n', b''))
        self.assertNotIn(b'\r\r\n', attached_plain)


if __name__ == '__main__':
    unittest.main()
