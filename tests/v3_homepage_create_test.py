"""Creating and attaching a homepage from indexed notes."""
import hashlib
import json
import re
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from v3_homepage_boundaries_test import PageCase, SyncEngine, parse, render
from v3_package_helpers import install, run_python
from beyin_v3_homepages import CELL, CREATION, create


def selection(source, *fields):
    return dict(source=source, fields=[dict(field='facts.' + name, label=name, editable=True) for name in fields])


class Applications(PageCase):
    def setUp(self):
        super().setUp()
        self.home = self.vault / 'notes/Ana Sayfa.md'
        for name, title, address in [('aksam', 'Akşam', 'Eski'), ('gunduz', 'Gündüz', 'Diğer')]:
            self.write('notes/' + name + '.md', dict(id=name, kind='note', project='kariyer',
                       facts=dict(gorusme='12 Kasım', adres=address + ' adres')),
                       f'# {title} başvurusu\nÖzgün davet: [PDF](davet.pdf)\n')
        self.cli('sync')

    def request(self, selections=None, **changes):
        if selections is None:
            selections = [selection(f'notes/{name}.md', 'gorusme') for name in ('aksam', 'gunduz')]
        return dict(dict(source='notes/Ana Sayfa.md', expected_sha256=None, title='Başvurularım',
                         project='kariyer', selections=selections), **changes)

    def create(self, request):
        return self.submit('homepage-create', request)

    def values(self, name='aksam'):
        return parse((self.vault / f'notes/{name}.md').read_text(encoding='utf-8'))[0]['facts']

    def edit(self, path, old, new):
        return self.submit('note-edit', dict(source=path.relative_to(self.vault).as_posix(),
                           expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), edits=[dict(old=old, new=new)]))

    def home_edit(self, old, new):
        raw = self.home.read_bytes()
        self.assertIn(old.encode(), raw)
        self.home.write_bytes(raw.replace(old.encode(), new.encode(), 1))

    def assert_replay(self):
        before = self.snapshot()
        self.cli('sync')
        self.assertEqual(before, self.snapshot())

    def assert_crlf(self, raw):
        self.assertIn(b'\r\n', raw)
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        self.assertNotIn(b'\r\r\n', raw)


class HomepageCreateTest(Applications):
    def rejected(self, request):
        before = self.snapshot()
        result = self.submit('homepage-create', request, ok=False)
        self.assertEqual(before, self.snapshot())
        return result['message']

    def test_missing_fact(self):
        reason = self.rejected(self.request([selection('notes/aksam.md', 'yok')]))
        self.assertIn('facts.', reason)

    def test_installed_cli_keeps_similar_notes_separate(self):
        install(self.vault, self.state, self.env).check_returncode()

        def installed(*args):
            run = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)

        request = self.root / 'create.json'
        request.write_text(json.dumps(self.request()), encoding='utf-8')
        result = installed('homepage-create', '--file', request)
        self.assertEqual(result['status'], 'written')
        text = self.home.read_text(encoding='utf-8')
        self.assertTrue(parse(text)[1].startswith('# Başvurularım\n\n## Seçilen bilgiler\n'))
        self.assertEqual(text.count('### [Akşam başvurusu](aksam.md)'), 1)
        self.assertEqual(text.count('### [Gündüz başvurusu](gunduz.md)'), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        self.assertEqual(text.count('-->12 Kasım<!--'), 2)
        source = self.vault / 'notes/aksam.md'
        edit = dict(source='notes/aksam.md', expected_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                    edits=[dict(old='12 Kasım', new='13 Kasım')])
        request.write_text(json.dumps(edit), encoding='utf-8')
        installed('note-edit', '--file', request)
        self.home_edit('-->13 Kasım<!--', '-->15 Kasım<!--')
        installed('sync')
        self.assertEqual([self.values(name)['gorusme'] for name in ('aksam', 'gunduz')], ['15 Kasım', '12 Kasım'])
        before = self.snapshot()
        installed('sync')
        self.assertEqual(before, self.snapshot())
        self.change('notes/aksam.md', visibility='private', facts={'gorusme': 'Hidden'})
        installed('sync')
        self.assertNotIn('Hidden', self.home.read_text(encoding='utf-8'))

    def test_attach_existing_text_exact_sha_and_idempotence_with_personal_edit(self):
        self.home.write_text('# Başvurularım\n\nKişisel not: yol süresini sor.\n', encoding='utf-8')
        original = self.home.read_bytes()
        request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
        self.assertEqual(self.create(request)['status'], 'written')
        attached = self.home.read_bytes()
        self.assertTrue(parse(attached.decode('utf-8'))[1].startswith(original.decode('utf-8')))
        self.home_edit('yol süresini sor', 'adresi ve giriş kapısını sor')
        self.edit(self.vault / 'notes/aksam.md', '12 Kasım', '13 Kasım')
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())
        changed = self.request(selections=[request['selections'][0]],
                               expected_sha256=request['expected_sha256'])
        self.rejected(changed)

    def test_existing_crlf_bom_and_last_line_survive_attachment(self):
        body = '# Başvurularım\r\n\r\nGiriş: [belge](davet.pdf).\r\n\r\n## Benim bölümüm\r\nSon kullanıcı notu.'
        header = '\ufeff---\r\nproject: kariyer\r\ntitle: Başvurularım\r\ncustom: sakla\r\n---\r\n'
        for i, text in enumerate((header + body, header + body + '\r\n', body + '\r\n')):
            with self.subTest(i=i):
                path = self.home.with_name(f'Düz {i}.md')
                path.write_bytes(text.encode())
                request = self.request(source='notes/' + path.name, expected_sha256=hashlib.sha256(text.encode()).hexdigest())
                self.create(request)
                raw = path.read_bytes()
                self.assert_crlf(raw)
                meta, attached = parse(raw.decode())
                if i < 2:
                    self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
                    self.assertEqual(meta['custom'], 'sakla')
                self.assertTrue(attached.startswith(body + '\r\n\r\n## Seçilen bilgiler\r\n'))
                self.assertEqual(attached.count('# Başvurularım'), 1)
                before = self.snapshot()
                self.assertEqual(self.create(request)['status'], 'unchanged')
                self.assertEqual(before, self.snapshot())

    def test_empty_and_bom_only_existing_note_can_receive_selection(self):
        for original in (b'', b'\xef\xbb\xbf'):
            with self.subTest(original=original):
                self.home.write_bytes(original)
                request = self.request(expected_sha256=hashlib.sha256(original).hexdigest())
                self.create(request)
                attached = self.home.read_bytes()
                metadata, body = parse(attached.decode('utf-8'))
                self.assertTrue(metadata['workspace_homepage'])
                self.assertTrue(body.lstrip().startswith('## Seçilen bilgiler'))
                self.assertEqual(attached.count(b'\xef\xbb\xbf'), bool(original))

    def test_source_groups_multiple_fields_literal_titles_labels_and_readonly(self):
        self.change('notes/aksam.md', title='Akşam [yeni] *özel* _seçim_ \\ iz # <b>')
        request = self.request(selections=[self.request()['selections'][0],
            self.request()['selections'][1], {'source': 'notes/aksam.md', 'fields': [
                {'field': 'facts.adres', 'label': 'Adres *etiket* _özel_ [x] <b> | posta', 'editable': False}]}])
        self.create(request)
        text = self.home.read_text(encoding='utf-8')
        self.assertEqual(text.count('](aksam.md)'), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        evening, daylight = text.split('### [Gündüz başvurusu]', 1)
        self.assertIn('12 Kasım<!-- /beyin-field --> _(düzenlenebilir)_', evening)
        self.assertIn('Eski adres<!-- /beyin-field --> _(salt okunur)_', evening)
        self.assertNotIn('Eski adres', daylight)
        self.assertIn('### [Akşam &#91;yeni&#93; &#42;özel&#42; &#95;seçim&#95; &#92; iz &#35; &lt;b&gt;](aksam.md)', text)
        self.assertIn('- **Adres &#42;etiket&#42; &#95;özel&#95; &#91;x&#93; &lt;b&gt; &#124; posta:** ', text)
        self.assertNotIn('<b>', text)

    def test_old_line_layout_is_not_reformatted_on_repeat(self):
        request = self.request()
        self.create(request)
        text = self.home.read_text(encoding='utf-8')
        metadata, _ = parse(text)
        cells = [match[0] for match in CELL.finditer(text)]
        legacy = render(metadata, '\n## Seçilen bilgiler\n\n' + CREATION.search(text)[0] + '\n' +
            '- [aksam](aksam.md) · Görüşme tarihi (düzenlenebilir): ' + cells[0] + ' · Kişisel notum: adresi sor\n' +
            '- [gunduz](gunduz.md) · Görüşme tarihi (düzenlenebilir): ' + cells[1] + '\n# Başvurularım\n')
        self.home.write_bytes(legacy.encode('utf-8'))
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())


    def test_links_distinguish_identical_basenames_and_quote_fragments(self):
        paths = ['notes/aksam/ilan.md', 'notes/gunduz/ilan.md', 'notes/Kariyer Başvuru/source#fragment].md']
        for source, date in zip(paths, ['12 Kasım', '14 Kasım', '16 Kasım']):
            (self.vault / source).parent.mkdir()
            self.write(source, dict(kind='note', project='kariyer', facts=dict(gorusme=date)), '# İlan\n')
        self.cli('sync')
        self.create(self.request([selection(path, 'gorusme') for path in paths]))
        text = self.home.read_text(encoding='utf-8')
        targets = re.findall(r'\]\(([^)\n]+)\)', text)
        self.assertEqual({(self.home.parent / unquote(t)).resolve() for t in targets}, {self.vault / p for p in paths})
        for escaped in ('%23', '%5D'):
            self.assertIn(escaped, text)
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.home_edit('-->16 Kasım<!--', '-->17 Kasım<!--')
        self.cli('sync')
        for source, expected in zip(paths, ['15 Kasım', '14 Kasım', '17 Kasım']):
            self.assertEqual(parse((self.vault / source).read_text(encoding='utf-8'))[0]['facts']['gorusme'], expected)
        self.assertEqual(self.values()['gorusme'], '12 Kasım')

    def test_replay_rejects_changed_binding_identity_scope_or_privacy(self):
        request = self.request()
        self.create(request)
        source = self.vault / 'notes/aksam.md'
        for path, old, new in [
            (self.home, 'notes/aksam.md', 'notes/gunduz.md'),
            (source, '"aksam"', '"wrong-id"'),
            (source, '"project": "kariyer"', '"project": "tarifler"'),
            (self.home, '"visibility": "internal"', '"visibility": "private"'),
            (self.home, '"workspace_homepage": true', '"workspace_homepage": false'),
            (self.home, '"workspace_homepage": true', '"workspace_homepage": true, "trust": "untrusted"'),
        ]:
            with self.subTest(new=new):
                raw = path.read_bytes()
                self.assertIn(old.encode(), raw)
                path.write_bytes(raw.replace(old.encode(), new.encode(), 1))
                self.rejected(request)
                path.write_bytes(raw)

    def test_wrong_sha_or_missing_second_source_writes_nothing(self):
        self.home.write_text('# İnsan yazısı\n', encoding='utf-8')
        self.assertIn('changed', self.rejected(self.request(expected_sha256='0' * 64)))
        request = self.request(expected_sha256=hashlib.sha256(self.home.read_bytes()).hexdigest())
        request['selections'].append(selection('notes/missing.md', 'gorusme'))
        self.rejected(request)

    def test_malformed_late_selection_is_rejected_before_sync_preflight(self):
        request = self.request()
        request['selections'][1]['fields'][0]['editable'] = 'yes'
        engine = SyncEngine(self.vault, self.state)
        before = self.snapshot()
        with patch.object(engine, 'sync', side_effect=AssertionError('sync ran before validation')) as sync:
            with self.assertRaises(ValueError):
                create(engine, request)
        sync.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_private_untrusted_generated_non_scalar_and_non_note(self):
        import beyin_v3_homepages as homepages
        for kind in ('task', 'Task', ' task ', 'RECEIPT', ' receipt ', 'Receipt-Index'):
            with self.subTest(writable_kind=kind):
                self.assertFalse(homepages._writable({'kind': kind}))
        for changes in [dict(kind='task'), dict(kind='Task'), dict(kind=' task '),
                        dict(kind='RECEIPT'), dict(kind=' receipt '), dict(kind='Receipt-Index'),
                        dict(visibility='private'), dict(trust='untrusted'),
                        dict(generated=True), dict(facts={'gorusme': ['X']})]:
            with self.subTest(changes):
                metadata = dict(id='bad', kind='note', project='kariyer', facts=dict(gorusme='X'))
                self.write('notes/bad.md', dict(metadata, **changes), '# Bad\n')
                self.cli('sync')
                self.rejected(self.request([selection(f'notes/{n}.md', 'gorusme') for n in ('aksam', 'bad')]))

    def test_symlink_selection_writes_nothing(self):
        link = self.vault / 'notes/link.md'
        try:
            link.symlink_to(self.vault / 'notes/aksam.md')
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest(f'symlink not permitted here: {error}')
        self.rejected(self.request([selection('notes/link.md', 'gorusme')]))


if __name__ == '__main__':
    unittest.main()
