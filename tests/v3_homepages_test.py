"""Workspace homepages: creation, two-way sync, conflicts, rollback safety. Only synthetic vaults."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import unquote

from v3_package_helpers import ROOT, ScratchDirectory, clean_environ, install, isolated_env, run_python

sys.path[:0] = [str(ROOT / 'template/.claude/scripts'), str(ROOT / 'scripts')]
import beyin_entry
import beyin_v3_homepages as homepages
import beyin_v3_notes as notes
import example_workspace_homepages
from beyin_v3_homepages import CELL, CREATION, _cell
from beyin_v3_sync import SyncEngine, parse, render
from beyin_v3_web import Core, WebError
from v3_update_test import load_updater

SPEC = importlib.util.spec_from_file_location('beyin_cli', ROOT / 'scripts/beyin_v3.py')
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


def field(name, label='Bilgi', editable=True):
    return dict(field='facts.' + name, label=label, editable=editable)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class HomepageCase(unittest.TestCase):
    """Two similar notes in an indexed vault. Commands run in this process."""

    def setUp(self):
        temporary = ScratchDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        self.env = isolated_env(self.root / 'home')
        self.enterContext(patch.dict(os.environ, self.env, clear=True))
        self.home = self.vault / 'notes/Ana Sayfa.md'
        self.note('aksam', 'Akşam başvurusu', gorusme='12 Kasım', adres='Eski adres')
        self.note('gunduz', 'Gündüz başvurusu', gorusme='12 Kasım', adres='Diğer adres')
        self.prepare()

    def prepare(self):
        self.cli('sync')

    def note(self, name, heading, metadata=None, **facts):
        front = dict(dict(id=name, kind='note', project='kariyer', facts=facts), **metadata or {})
        (self.vault / f'notes/{name}.md').write_text(
            render(front, f'# {heading}\nÖzgün davet: [PDF](davet.pdf)\n'), encoding='utf-8')

    def run_cli(self, *args):
        result, code = cli.main(['--vault', str(self.vault), '--state', str(self.state), '--json', *args],
                                return_result=True)
        return json.loads(json.dumps(result)), code

    def cli(self, *args):
        result, code = self.run_cli(*args)
        self.assertEqual(code, 0, result)
        return result

    def request(self, *selections, **changes):
        """A creation request; each selection is a source and its fields."""
        if not selections:
            selections = [(f'notes/{name}.md', field('gorusme', 'Görüşme tarihi')) for name in ('aksam', 'gunduz')]
        return dict(dict(source='notes/Ana Sayfa.md', expected_sha256=None, title='Başvurularım', project='kariyer',
                         selections=[dict(source=source, fields=list(fields)) for source, *fields in selections]),
                    **changes)

    def request_file(self, request):
        path = self.root / 'request.json'
        path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
        return str(path)

    def create(self, request):
        return self.cli('homepage-create', '--file', self.request_file(request))

    def assert_rejected(self, request, reason=''):
        before = self.snapshot()
        result, code = self.run_cli('homepage-create', '--file', self.request_file(request))
        self.assertNotEqual(code, 0, result)
        self.assertIn(reason, result['message'])
        self.assertEqual(before, self.snapshot())
        return result

    def snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.vault.rglob('*.md')}

    def assert_replay(self):
        before = self.snapshot()
        self.cli('sync')
        self.assertEqual(before, self.snapshot())

    def source_edit(self, name, value, *, note='aksam'):
        path = self.vault / f'notes/{note}.md'
        metadata, body = parse(path.read_bytes().decode('utf-8'))
        metadata['facts'][name] = value
        path.write_text(render(metadata, body), encoding='utf-8')

    def home_edit(self, old, new):
        """Type `new` over the first cell that shows `old`."""
        raw, cell = self.home.read_bytes(), f'-->{old}<!--'.encode()
        self.assertIn(cell, raw)
        self.home.write_bytes(raw.replace(cell, f'-->{new}<!--'.encode(), 1))

    def text(self):
        return self.home.read_text(encoding='utf-8')

    def facts(self, note='aksam'):
        return parse((self.vault / f'notes/{note}.md').read_text(encoding='utf-8'))[0]['facts']

    def open_rows(self):
        """What a sync leaves to the person: (conflicts, warnings)."""
        result = self.cli('sync').get('workspace_homepages', {})
        return result.get('conflicts', []), result.get('warnings', [])


class HomepageCreateTest(HomepageCase):
    def test_new_page_groups_its_sources_and_edits_flow_both_ways(self):
        self.assertEqual(self.create(self.request())['status'], 'written')
        text = self.text()
        self.assertTrue(parse(text)[1].startswith('# Başvurularım\n\n## Seçilen bilgiler\n'))
        for heading in ('### [Akşam başvurusu](aksam.md)', '### [Gündüz başvurusu](gunduz.md)'):
            self.assertEqual(text.count(heading), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        self.assertEqual(text.count('-->12 Kasım<!--'), 2)
        source = self.vault / 'notes/aksam.md'
        self.cli('note-edit', '--file', self.request_file(dict(
            source='notes/aksam.md', expected_sha256=sha(source.read_bytes()),
            edits=[dict(old='12 Kasım', new='13 Kasım')])))
        self.assertIn('-->13 Kasım<!--', self.text())
        self.assertIn('-->12 Kasım<!--', self.text())
        self.home_edit('13 Kasım', '15 Kasım')
        self.cli('sync')
        self.assertEqual((self.facts()['gorusme'], self.facts('gunduz')['gorusme']), ('15 Kasım', '12 Kasım'))
        self.assert_replay()

    def test_attach_to_existing_text_needs_its_hash_and_is_idempotent(self):
        self.home.write_text('# Başvurularım\n\nKişisel not: yol süresini sor.\n', encoding='utf-8')
        original = self.home.read_bytes()
        self.assert_rejected(self.request(expected_sha256='0' * 64), 'changed')
        request = self.request(expected_sha256=sha(original))
        late = dict(source='notes/missing.md', fields=[field('gorusme')])
        self.assert_rejected(dict(request, selections=request['selections'] + [late]))
        self.assertEqual(self.create(request)['status'], 'written')
        attached = self.text()
        self.assertTrue(parse(self.home.read_bytes().decode('utf-8'))[1].startswith(original.decode('utf-8')))
        self.assertLess(attached.index('# Ba'), attached.index('## Se'))
        self.home.write_text(attached.replace('yol süresini sor', 'adresi ve giriş kapısını sor'), encoding='utf-8')
        self.source_edit('gorusme', '13 Kasım')
        self.cli('sync')
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())
        self.assert_rejected(dict(request, selections=request['selections'][:1]))

    def test_existing_page_keeps_its_header_bytes_and_newlines(self):
        header = ('\ufeff---\nproject: kariyer  # iş arama\n# elle tutuyorum\ntitle: Planım\ncustom: sakla\n'
                  'aliases:\n  - plan\n')
        body = '# Planım\n\nGiriş: [belge](davet.pdf).\n\n## Benim bölümüm\nSon notum.'
        for number, (head, tail, newline) in enumerate(((header, body, '\r\n'), (header, body + '\n', '\r\n'),
                                                        ('', body + '\n', '\r\n'), (header, body + '\n', '\n'))):
            with self.subTest(number):
                page = self.vault / f'notes/Plan {number}.md'
                original = (head + '---\n' * bool(head) + tail).replace('\n', newline).encode('utf-8')
                page.write_bytes(original)
                request = self.request(source=f'notes/Plan {number}.md', expected_sha256=sha(original),
                                       title='Planım')
                if newline == '\n':  # the page itself says both
                    del request['title'], request['project']
                self.create(request)
                attached = page.read_bytes().decode('utf-8')
                if head:
                    self.assertTrue(attached.startswith((head + 'workspace_homepage: true\n').replace('\n', newline)))
                self.assertTrue(parse(attached)[1].startswith(tail.replace('\n', newline)))
                self.assertIn(f'{newline}{newline}## Seçilen bilgiler{newline}', attached)
                self.assertEqual(attached.count('# Planım'), 1)
                self.assertNotIn('\r\r\n', attached)
                self.assertNotIn('\r' if newline == '\n' else '\n', attached.replace('\r\n', ''))
                before = self.snapshot()
                self.assertEqual(self.create(request)['status'], 'unchanged')
                self.assertEqual(before, self.snapshot())

    def test_empty_and_bom_only_existing_note_can_receive_selection(self):
        for original in (b'', b'\xef\xbb\xbf'):
            with self.subTest(original=original):
                self.home.write_bytes(original)
                self.create(self.request(expected_sha256=sha(original)))
                attached = self.home.read_bytes()
                metadata, body = parse(attached.decode('utf-8'))
                self.assertTrue(metadata['workspace_homepage'])
                self.assertTrue(body.lstrip().startswith('## Seçilen bilgiler'))
                self.assertEqual(attached.count(b'\xef\xbb\xbf'), bool(original))

    def test_fields_of_one_source_share_a_group_and_markup_is_literal(self):
        self.note('aksam', 'Gövde başlığı', dict(title='Akşam [yeni] *özel* _seçim_ \\ iz # <b>'),
                  gorusme='12 Kasım', adres='Eski adres')
        self.create(self.request(('notes/aksam.md', field('gorusme')), ('notes/gunduz.md', field('gorusme')),
                                 ('notes/aksam.md', field('adres', 'Adres *etiket* _özel_ [x] <b> | posta', False))))
        text = self.text()
        self.assertEqual(text.count('](aksam.md)'), 1)
        self.assertEqual(text.count('**Kişisel notum:**'), 2)
        evening, daylight = text.split('### [Gündüz başvurusu]', 1)
        self.assertIn('12 Kasım<!-- /beyin-field --> _(düzenlenebilir)_', evening)
        self.assertIn('Eski adres<!-- /beyin-field --> _(salt okunur)_', evening)
        self.assertNotIn('Eski adres', daylight)
        self.assertIn('### [Akşam &#91;yeni&#93; &#42;özel&#42; &#95;seçim&#95; &#92; iz &#35; &lt;b&gt;](aksam.md)',
                      text)
        self.assertIn('- **Adres &#42;etiket&#42; &#95;özel&#95; &#91;x&#93; &lt;b&gt; &#124; posta:** ', text)
        self.assertNotIn('Gövde başlığı', text)
        self.assertNotIn('<b>', text)

    def test_old_line_layout_is_not_reformatted_on_repeat(self):
        request = self.request()
        self.create(request)
        text = self.text()
        first, second = [match[0] for match in CELL.finditer(text)]
        self.home.write_bytes(render(parse(text)[0], (
            f'\n## Seçilen bilgiler\n\n{CREATION.search(text)[0]}\n'
            f'- [aksam](aksam.md) · Görüşme tarihi (düzenlenebilir): {first} · Kişisel notum: adresi sor\n'
            f'- [gunduz](gunduz.md) · Görüşme tarihi (düzenlenebilir): {second}\n# Başvurularım\n')).encode('utf-8'))
        before = self.snapshot()
        self.assertEqual(self.create(request)['status'], 'unchanged')
        self.assertEqual(before, self.snapshot())

    def test_links_open_the_exact_note_for_equal_and_special_names(self):
        sources = ['notes/aksam/ilan.md', 'notes/gunduz/ilan.md', 'notes/Kariyer Başvuru/source#fragment].md']
        for source, date in zip(sources, ('12 Kasım', '14 Kasım', '20 Kasım')):
            path = self.vault / source
            path.parent.mkdir()
            path.write_text(render(dict(kind='note', project='kariyer', facts=dict(gorusme=date)), '# İlan\n'),
                            encoding='utf-8')
        self.cli('sync')
        self.create(self.request(*((source, field('gorusme')) for source in sources)))
        targets = re.findall(r'\]\(([^)\n]+)\)', self.text())
        self.assertEqual({(self.home.parent / unquote(target)).resolve() for target in targets},
                         {(self.vault / source).resolve() for source in sources})
        self.assertIn('%23', self.text())
        self.assertIn('%5D', self.text())
        self.home_edit('12 Kasım', '15 Kasım')
        self.home_edit('20 Kasım', '21 Kasım')
        self.cli('sync')
        self.assertEqual([self.facts(source[6:-3])['gorusme'] for source in sources],
                         ['15 Kasım', '14 Kasım', '21 Kasım'])
        self.assertEqual(self.facts()['gorusme'], '12 Kasım')

    def test_repeat_rejects_a_changed_binding_scope_or_page_policy(self):
        request = self.request()
        self.create(request)
        source = self.vault / 'notes/aksam.md'
        for path, old, new in ((self.home, 'notes/aksam.md', 'notes/gunduz.md'),
                               (source, '"aksam"', '"other-id"'),
                               (source, '"project": "kariyer"', '"project": "tarifler"'),
                               (self.home, '"visibility": "internal"', '"visibility": "private"'),
                               (self.home, '"workspace_homepage": true', '"workspace_homepage": false'),
                               (self.home, '"workspace_homepage": true',
                                '"workspace_homepage": true, "trust": "untrusted"')):
            with self.subTest(path=path.name, new=new):
                raw = path.read_bytes()
                self.assertIn(old.encode(), raw)
                path.write_bytes(raw.replace(old.encode(), new.encode(), 1))
                self.assert_rejected(request)
                path.write_bytes(raw)

    def test_malformed_late_selection_is_rejected_before_sync(self):
        request = self.request()
        request['selections'][1]['fields'][0]['editable'] = 'yes'
        engine = SyncEngine(self.vault, self.state)
        before = self.snapshot()
        with patch.object(engine, 'sync') as sync, self.assertRaises(ValueError):
            homepages.create(engine, request)
        sync.assert_not_called()
        self.assertEqual(before, self.snapshot())

    def test_unsupported_private_untrusted_and_linked_sources_are_rejected(self):
        good = ('notes/aksam.md', field('gorusme'))
        for change in (dict(kind='task'), dict(visibility='private'), dict(trust='untrusted'), dict(generated=True),
                       dict(facts=dict(gorusme=['X']))):
            with self.subTest(change=change):
                self.note('bad', 'Bad', change, gorusme='X')
                self.cli('sync')
                self.assert_rejected(self.request(good, ('notes/bad.md', field('gorusme'))))
        (self.vault / 'notes/bad.md').unlink()
        try:
            (self.vault / 'notes/link.md').symlink_to(self.vault / 'notes/aksam.md')
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            self.skipTest(f'symlink not permitted here: {error}')
        self.assert_rejected(self.request(('notes/link.md', field('gorusme'))))

    def test_failure_after_the_page_is_written_keeps_its_selection(self):
        engine = SyncEngine(self.vault, self.state)
        apply = notes._apply

        def fail_after_replace(engine, request, committed, finalize=None):
            result = apply(engine, request, committed, finalize)
            committed.update(source=result['source'], written_sha256=result['sha256'])
            raise RuntimeError('simulated failure after the replace')

        with patch.object(notes, '_apply', fail_after_replace), self.assertRaises(notes.NotePartialWrite) as caught:
            homepages.create(engine, self.request())
        self.assertTrue(caught.exception.write_occurred)
        selected = homepages._selections(engine)['notes/Ana Sayfa.md']
        self.assertIs(selected['notes/aksam.md', 'aksam', 'facts.gorusme'], True)
        self.home_edit('12 Kasım', '15 Kasım')
        self.assertEqual(self.open_rows(), ([], []))
        self.assertEqual(self.facts()['gorusme'], '15 Kasım')

    def test_failure_before_the_write_takes_the_selection_back(self):
        engine = SyncEngine(self.vault, self.state)
        with patch.object(engine, 'note_edit', side_effect=notes.NoteConflict('conflict')), \
                self.assertRaises(notes.NoteConflict):
            homepages.create(engine, self.request())
        self.assertEqual(homepages._selections(engine), {})


class HomepageSyncTest(HomepageCase):
    def prepare(self):
        super().prepare()
        self.creation = self.request(('notes/aksam.md', field('gorusme')), ('notes/gunduz.md', field('gorusme')),
                                     ('notes/aksam.md', field('adres')))
        self.create(self.creation)
        self.home.write_text(self.text() + '\nKişisel not: yol süresini sor\n', encoding='utf-8')

    def test_a_typed_address_reaches_the_source_as_typed(self):
        # `&region`, `&currency`, `&section` and `&copy` start with old entity names without a semicolon.
        address = 'https://ornek.com/ilan?id=5&region=tr&currency=TRY&section=2&copy=2'
        self.home_edit('Eski adres', address)
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertEqual(self.facts()['adres'], address)
        shown = address.replace('&', '&amp;')
        self.assertIn('-->' + shown + '<!--', self.text())
        self.assertNotIn('workspace_homepages', self.cli('sync'), 'the next sync finds nothing to write')
        # A closed reference still stands for its character, as the page itself writes them.
        self.home_edit(shown, 'a &lt; b &#124; Ar&Ge &region; &amp; harita')
        self.cli('sync')
        self.assertEqual(self.facts()['adres'], 'a < b | Ar&Ge &region; & harita')
        self.assert_replay()

    def test_replaying_the_request_reads_a_typed_address_as_sync_does(self):
        address = 'https://ornek.com/ilan?id=5&region=tr'
        self.home_edit('Eski adres', address)
        self.source_edit('adres', address)
        self.assertEqual(self.create(self.creation)['status'], 'unchanged')

    def test_a_write_back_keeps_the_comments_order_and_newlines_of_a_hand_written_header(self):
        header = ('---\nid: NAME\n# önce Ayşe\'ye sor\nproject: kariyer  # iş arama\ntags: [iş, "a b"]\nfacts:\n'
                  "  adres: 'Eski adres'  # taşınacaklar\n  gorusme: 12 Kasım  # saati sor\n---\n")
        # The body shows the same front matter as an example, so the header is no unique anchor.
        text = header + 'Özgün davet.\n\n```\n' + header + '```\n'
        cases = (('aksam', '\ufeff', '\r\n', '15 Kasım: 10\'da "ofis" # 2', '"15 Kasım: 10\'da \\"ofis\\" # 2"'),
                 ('gunduz', '', '\n', '22 Kasım', '"22 Kasım"'))
        for name, bom, newline, _, _ in cases:
            raw = (bom + text.replace('NAME', name)).replace('\n', newline).encode('utf-8')
            (self.vault / f'notes/{name}.md').write_bytes(raw)
        self.cli('sync')
        for _, _, _, typed, _ in cases:
            self.home_edit('12 Kasım', typed)
        self.assertEqual(self.open_rows(), ([], []))
        for name, bom, newline, typed, stored in cases:
            with self.subTest(name):
                expected = text.replace('NAME', name).replace('gorusme: 12 Kasım ', f'gorusme: {stored} ', 1)
                self.assertEqual((self.vault / f'notes/{name}.md').read_bytes().decode('utf-8'),
                                 (bom + expected).replace('\n', newline))
                self.assertEqual(self.facts(name)['gorusme'], typed)
        self.assert_replay()

    def test_a_write_back_keeps_crlf_with_and_without_a_body(self):
        for name, body in (('aksam', ''), ('gunduz', 'Özgün davet.\n')):
            text = '\ufeff' + render(dict(id=name, kind='note', project='kariyer', facts=self.facts(name)), body)
            (self.vault / f'notes/{name}.md').write_bytes(text.replace('\n', '\r\n').encode('utf-8'))
        self.cli('sync')
        self.home_edit('12 Kasım', '19 Kasım')
        self.home_edit('12 Kasım', '22 Kasım')
        self.cli('sync')
        for name, value, end in (('aksam', '19 Kasım', '---\r\n'), ('gunduz', '22 Kasım', '---\r\nÖzgün davet.\r\n')):
            with self.subTest(name):
                self.assertEqual(self.facts(name)['gorusme'], value)
                raw = (self.vault / f'notes/{name}.md').read_bytes()
                self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
                self.assertTrue(raw.endswith(end.encode('utf-8')))
                self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
                self.assertNotIn(b'\r\r\n', raw)
        self.assert_replay()

    def test_a_source_that_became_a_link_is_judged_where_it_ends(self):
        probe = self.root / 'link-probe'
        try:
            probe.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:  # Skip the whole test: a skip inside subTest continues with moved files.
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        probe.unlink()
        store = SyncEngine(self.vault, self.state).store

        def page():
            return [record for record in store._eligible()[0] if record['source'] == 'notes/Ana Sayfa.md']

        self.cli('sync')
        self.assertIn('12 Kasım', page()[0]['text'])
        source = self.vault / 'notes/aksam.md'
        for folder, delivered in (('arsiv', 1), ('private', 0)):
            with self.subTest(folder):
                moved = self.vault / folder / 'aksam.md'
                moved.parent.mkdir()
                os.replace(source, moved)
                source.symlink_to(moved)
                self.assertEqual(len(page()), delivered)
                source.unlink()
                os.replace(moved, source)

    def test_independent_edits_of_both_sides_merge(self):
        self.source_edit('adres', 'Yeni adres')
        self.home_edit('12 Kasım', '15 Kasım')
        self.cli('sync')
        self.assertEqual(self.facts(), dict(gorusme='15 Kasım', adres='Yeni adres'))
        self.assertEqual(self.facts('gunduz')['gorusme'], '12 Kasım')
        self.assertIn('yol süresini sor', self.text())
        self.assert_replay()

    def test_a_changed_source_updates_the_cell_and_keeps_the_latest_personal_note(self):
        self.source_edit('gorusme', '13 Kasım')
        self.home.write_text(self.text().replace('yol süresini', 'giriş kapısını'), encoding='utf-8')
        source = (self.vault / 'notes/aksam.md').read_bytes()
        self.cli('sync')
        self.assertIn('-->13 Kasım<!--', self.text())
        self.assertIn('giriş kapısını sor', self.text())
        self.assertEqual(source, (self.vault / 'notes/aksam.md').read_bytes())
        self.assert_replay()

    def test_a_conflict_holds_back_only_its_own_field_until_a_choice(self):
        self.source_edit('gorusme', '13 Kasım')
        self.source_edit('gorusme', '14 Kasım', note='gunduz')
        self.home_edit('12 Kasım', '15 Kasım')
        self.home_edit('Eski adres', 'Yeni adres')
        (conflict,), _ = self.open_rows()
        self.assertEqual((conflict['field'], conflict['source_value'], conflict['homepage_value']),
                         ('facts.gorusme', '13 Kasım', '15 Kasım'))
        self.assertIn('-->14 Kasım<!--', self.text())
        self.assertEqual(self.facts(), dict(gorusme='13 Kasım', adres='Yeni adres'))
        self.home_edit('15 Kasım', '13 Kasım')  # the person takes the source value
        self.assertEqual(self.open_rows(), ([], []))
        self.assert_replay()

    def human(self, command):
        """The readable output of a command, and its result."""
        result = self.cli(command)
        return beyin_entry.human_result(result, command, '3.4.0'), result

    def assert_open(self, *parts):
        """Both commands name what is open, and doctor does not only send the reader back to sync."""
        for command in ('sync', 'doctor'):
            text, result = self.human(command)
            line, = [line for line in text.splitlines() if 'notes/Ana Sayfa.md' in line]
            for part in parts:
                self.assertIn(part, line)
            self.assertNotIn('Her şey yolunda', text)
            self.assertNotIn('durumu düzeltmek için', text)
        self.assertEqual((result['status'], result['sync_status']), ('needs_attention', 'degraded'))

    def assert_settled(self):
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        text, result = self.human('doctor')
        self.assertNotIn('Ana Sayfa.md', text)
        self.assertNotIn('workspace_homepages', result)
        self.assertNotIn(result['sync_status'], ('degraded', 'conflict'))

    def test_readable_output_names_the_page_the_field_and_both_values(self):
        self.home_edit('12 Kasım', '13 Kasım')
        self.source_edit('gorusme', '14 Kasım')
        # No hook ran here: doctor has to know it from this command line sync.
        self.assert_open('"gorusme"', '"13 Kasım"', 'notes/aksam.md', '"14 Kasım"')
        self.home_edit('13 Kasım', '14 Kasım')
        self.assert_settled()

    def test_an_empty_fact_typed_on_the_page_says_where_to_write_it(self):
        self.source_edit('adres', None)
        self.cli('sync')
        self.home_edit('null', 'Olumlu döndüler')
        (conflict,), _ = self.open_rows()
        self.assertEqual([conflict[key] for key in ('homepage', 'source', 'field', 'reason')],
                         ['notes/Ana Sayfa.md', 'notes/aksam.md', 'facts.adres', 'invalid_value'])
        self.assert_open('"adres"', 'boş', 'notes/aksam.md', 'yeniden null yazın')
        self.source_edit('adres', 'Olumlu döndüler')  # the advice of that line is enough
        self.assert_settled()
        self.home_edit('Olumlu döndüler', 'Vazgeçtiler')
        self.cli('sync')
        self.assertEqual(self.facts()['adres'], 'Vazgeçtiler')

    def test_a_number_replaced_by_other_text_names_the_kind_of_value(self):
        self.source_edit('adres', 15)
        self.cli('sync')
        for typed in ('15,5', '"15"'):
            self.home_edit('15', typed)
            self.assert_open('"adres"', 'aynı türde', 'eski değeri geri koyun')
            self.home_edit(typed, '15')
        self.assert_settled()

    def test_the_same_value_on_both_sides_settles_the_row_whatever_its_type(self):
        # The readable line tells the person to write the value on the other side too; that has to end it.
        for before, shown, typed, after in (
                (None, 'null', '5', 5), (None, 'null', 'true', True), (15, '15', '15.5', 15.5),
                (15, '15', '15,5', '15,5'), ('on beş', 'on beş', '15', 15), ('eski', 'eski', '', None),
                (None, 'null', 'yeni', 'yeni'), ('yeni', 'yeni', 'son', 'son')):
            with self.subTest(before=before, typed=typed):
                self.source_edit('adres', before)
                self.cli('sync')
                self.home_edit(shown, typed)
                self.source_edit('adres', after)
                self.assert_settled()
                self.assertEqual(self.facts()['adres'], after)

    def test_an_older_hook_result_does_not_outlive_a_clean_sync(self):
        self.cli('sync')
        old = dict(homepage='notes/Ana Sayfa.md', source='notes/aksam.md', field='facts.adres', reason='choose_value',
                   base='a', source_value='b', homepage_value='c')
        (self.state / 'hook-health.json').write_text(json.dumps({'sync': {'status': 'conflict', 'workspace_homepages': {
            'updated': 0, 'warnings': [], 'conflicts': [old]}}}), encoding='utf-8')
        self.assertNotIn('workspace_homepages', self.human('doctor')[1])

    def test_doctor_does_not_name_a_private_homepage_or_its_values(self):
        for path in (self.home, self.vault / 'notes/aksam.md', self.vault / 'notes/gunduz.md'):
            metadata, body = parse(path.read_text(encoding='utf-8'))
            path.write_text(render(dict(metadata, visibility='private'), body), encoding='utf-8')
        self.cli('sync')
        self.home_edit('12 Kasım', '13 Kasım')
        self.source_edit('gorusme', '14 Kasım')
        self.assertIn('notes/Ana Sayfa.md', self.human('sync')[0])
        text, result = self.human('doctor')
        for leak in ('Ana Sayfa', 'aksam', 'gorusme', '13 Kasım', '14 Kasım'):
            self.assertNotIn(leak, text)
            self.assertNotIn(leak, json.dumps(result, ensure_ascii=False))
        self.assertIn('özel bir ana sayfa', text.casefold())
        self.assertEqual(result['status'], 'needs_attention')

    def test_a_note_edit_of_the_homepage_returns_its_hash_after_the_write_back(self):
        first = CELL.search(self.text())[0]
        result = self.cli('note-edit', '--file', self.request_file(dict(
            source='notes/Ana Sayfa.md', expected_sha256=sha(self.home.read_bytes()),
            edits=[dict(old=first, new=first.replace('-->12 Kasım<!--', '-->15 Kasım<!--'))])))
        self.assertEqual(result['sha256'], sha(self.home.read_bytes()))
        self.assertEqual(self.facts()['gorusme'], '15 Kasım')
        self.assert_replay()

    def test_crash_after_source_write_then_latest_note_and_resume(self):
        self.home_edit('12 Kasım', '15 Kasım')
        original = homepages._edit

        def crash(engine, snapshot, old, new):
            if snapshot['source'] == 'notes/Ana Sayfa.md':
                raise RuntimeError('simulated interruption after the source write')
            return original(engine, snapshot, old, new)

        with patch.object(homepages, '_edit', crash), self.assertRaises(RuntimeError):
            SyncEngine(self.vault, self.state).sync()
        self.assertEqual(self.facts()['gorusme'], '15 Kasım')
        self.home.write_text(self.text().replace('yol süresini', 'giriş kapısını'), encoding='utf-8')
        source = self.vault / 'notes/aksam.md'
        os.utime(source, ns=(1_600_000_000_000_000_000,) * 2)
        before = source.read_bytes(), source.stat().st_mtime_ns
        self.cli('sync')
        self.assertEqual(before, (source.read_bytes(), source.stat().st_mtime_ns))
        self.assertIn('giriş kapısını sor', self.text())
        self.assert_replay()

    def test_a_note_with_another_identity_is_not_written(self):
        path = self.vault / 'notes/aksam.md'
        path.write_text(path.read_text(encoding='utf-8').replace('"aksam"', '"wrong-id"'), encoding='utf-8')
        self.home_edit('12 Kasım', '15 Kasım')
        self.cli('sync')
        self.assertEqual(self.facts()['gorusme'], '12 Kasım')

    def test_a_readonly_cell_put_back_to_the_changed_source_value_is_repaired(self):
        text = self.text()
        first = CELL.search(text)
        binding = dict(json.loads(first[1]), editable=False)
        self.home.write_text(text.replace(first[0], _cell(binding, '15 Kasım')), encoding='utf-8')
        self.assertEqual([row['reason'] for row in self.open_rows()[0]], ['read_only_field'])
        self.assertEqual(self.facts()['gorusme'], '12 Kasım')
        self.source_edit('gorusme', '20 Kasım')
        (conflict,), _ = self.open_rows()
        self.assertEqual((conflict['reason'], conflict['source_value']), ('read_only_field', '20 Kasım'))
        # The documented repair: the cell gets the current source value.
        self.home_edit('15 Kasım', '20 Kasım')
        source = (self.vault / 'notes/aksam.md').read_bytes()
        self.assertEqual(self.open_rows()[0], [])
        self.assertEqual(source, (self.vault / 'notes/aksam.md').read_bytes())
        self.source_edit('gorusme', '25 Kasım')  # the cell follows its source again
        self.assertEqual(self.open_rows()[0], [])
        self.assertIn('-->25 Kasım<!--', self.text())

    def use_other_page(self, name, fields, **facts):
        """A second homepage in a project of its own; the next edits go there."""
        self.note(name, name.title(), dict(project=name), **facts)
        self.cli('sync')
        self.create(self.request((f'notes/{name}.md', *fields), source=f'notes/{name} sayfasi.md', project=name))
        self.home = self.vault / f'notes/{name} sayfasi.md'

    def test_a_mistyped_number_waits_alone_and_a_decimal_is_a_number(self):
        self.use_other_page('tarif', [field('porsiyon'), field('sure'), field('kisi', editable=False)],
                            porsiyon=4, sure='30 dk', kisi=2)
        shown, minutes = '4', 30
        for typed in ('4,5', 'dört', 'true', '"5"', '4.500', '-18.500', ''):
            with self.subTest(typed):
                self.home_edit(shown, typed)
                self.home_edit(f'{minutes} dk', f'{minutes + 1} dk')
                shown, minutes = typed, minutes + 1
                self.assertEqual(self.open_rows(), ([dict(
                    homepage='notes/tarif sayfasi.md', source='notes/tarif.md', field='facts.porsiyon',
                    reason='invalid_value', source_value=4, homepage_value=typed)], []))
                self.assertEqual(self.facts('tarif'), dict(porsiyon=4, sure=f'{minutes} dk', kisi=2))
                self.assertIn(f'-->{typed}<!--', self.text())
        self.assert_replay()  # an unread value is reported again, never rewritten
        for typed, stored in (('4.5', 4.5), ('6', 6)):
            with self.subTest(typed):
                self.home_edit(shown, typed)
                shown = typed
                self.assertEqual(self.open_rows()[0], [])
                self.assertEqual(repr(self.facts('tarif')['porsiyon']), repr(stored))  # 6, not 6.0
        # A price that got a decimal is still a price: 18.501 is no eighteen and a half.
        self.home_edit('6', '18500.5')
        self.cli('sync')
        self.home_edit('18500.5', '18.501')
        self.assertEqual([row['reason'] for row in self.open_rows()[0]], ['invalid_value'])
        self.assertEqual(self.facts('tarif')['porsiyon'], 18500.5)
        self.home_edit('18.501', '18501')
        self.home_edit('2', '2,5')
        self.assertEqual([row['reason'] for row in self.open_rows()[0]], ['read_only_field'])
        self.assertEqual(self.facts('tarif')['kisi'], 2)
        self.assert_replay()

    def test_a_negative_number_does_not_hold_back_the_page(self):
        self.use_other_page('hava', [field(name) for name in ('derece', 'oran', 'ek', 'yer')],
                            derece=-3, oran=-2.5e-07, ek='a--b -->', yer='Kars')
        self.home_edit('Kars', 'Van')
        self.home_edit('-3', '-4')
        self.assertEqual(self.open_rows(), ([], []))
        self.assertEqual(self.facts('hava'), dict(derece=-4, oran=-2.5e-07, ek='a--b -->', yer='Van'))

    def test_empty_optional_fields_on_the_homepage_are_read_as_unset(self):
        metadata, body = parse(self.text())
        self.home.write_text(render(dict(metadata, kind=None, status=None, updated_at=None), body), encoding='utf-8')
        self.cli('sync')
        self.source_edit('gorusme', '19 Kasım')
        self.assertEqual(self.cli('sync')['warnings'], [])
        self.assertIn('19 Kasım', self.text())
        record, = [row for row in self.cli('context', 'Kişisel not yol süresini')['records']
                   if row['source'] == 'notes/Ana Sayfa.md']
        self.assertEqual(record['kind'], 'note')
        self.assertNotIn('status', record)

    def test_private_scope_cannot_flow_to_internal_homepage(self):
        self.note('aksam', 'Akşam', dict(visibility='private'), gorusme='Gizli tarih', adres='Eski adres')
        self.cli('sync')
        self.assertNotIn('Gizli tarih', self.text())

    def test_selections_accept_utf8_bom(self):
        row = dict(source='notes/aksam.md', record_id='aksam', field='gorusme', editable=True)
        (self.state / homepages.SELECTIONS).write_bytes(
            ('\ufeff' + json.dumps({'version': 1, 'pages': {'Home.md': [row]}})).encode('utf-8'))
        self.assertEqual(homepages._selections(SimpleNamespace(state=self.state)),
                         {'Home.md': {('notes/aksam.md', 'aksam', 'gorusme'): True}})


class InstalledHomepageTest(HomepageCase):
    def prepare(self):
        installed = install(self.vault, self.state, self.env)
        self.assertEqual(installed.returncode, 0, installed.stderr)

    def run_cli(self, *args):
        """The command as a person starts it in an installed vault."""
        done = run_python(self.vault / 'beyin.py', ['--json', *args], self.vault, self.env)
        return json.loads(done.stdout), done.returncode

    def test_installed_commands_create_a_page_and_carry_edits_both_ways(self):
        self.cli('sync')
        rejected = self.assert_rejected(self.request(('notes/aksam.md', field('yok'))),
                                        'select an existing facts.<name> field')
        self.assertEqual(rejected['error'], 'ValueError')
        self.assertEqual(self.create(self.request())['status'], 'written')
        source = self.vault / 'notes/aksam.md'
        self.cli('note-edit', '--file', self.request_file(dict(
            source='notes/aksam.md', expected_sha256=sha(source.read_bytes()),
            edits=[dict(old='12 Kasım', new='13 Kasım')])))
        self.home_edit('13 Kasım', '15 Kasım')
        self.cli('sync')
        self.assertEqual(self.facts()['gorusme'], '15 Kasım')
        self.home_edit('15 Kasım', '16 Kasım')
        self.source_edit('gorusme', '17 Kasım')
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'][0]['source_value'], '17 Kasım')
        self.assertEqual(self.cli('doctor')['sync_status'], 'degraded')


class HomepageSubsetTest(unittest.TestCase):
    """Reading one homepage resolves its dependencies without returning them too (#788)."""

    def setUp(self):
        self.enterContext(clean_environ())
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.vault, state = root / 'vault', root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, state)
        self.addCleanup(self.engine.store.close)
        self.engine.note_create('notes/source.md', 'Synthetic observatory appointment.', {
            'id': 'appointment', 'project': 'observatory', 'facts': {'date': '2026-12-01'}})
        homepages.create(self.engine, dict(
            source='notes/Home.md', expected_sha256=None, title='Observatory dashboard', project='observatory',
            selections=[dict(source='notes/source.md', fields=[field('date', editable=False)])]))
        self.core = Core(self.vault, state)
        self.page = next(row for row in self.engine.store._records() if row['source'] == 'notes/Home.md')

    def assert_withheld(self):
        with self.assertRaises(WebError) as caught:
            self.core.record(self.page['id'])
        self.assertEqual(caught.exception.status, 404)

    def test_search_hit_can_be_opened_and_subset_stays_narrow(self):
        self.assertIn(self.page['id'], [row['id'] for row in self.core.search('Observatory')['sonuclar']])
        result = self.core.record(self.page['id'])
        self.assertIn('2026-12-01', result['metin'])
        self.assertEqual(result['kaynak'], 'notes/Home.md')
        eligible, stale = self.engine.store._eligible('internal', records=[self.page])
        self.assertEqual(([row['id'] for row in eligible], stale), ([self.page['id']], 0))
        self.assertEqual(self.core.record('appointment')['kaynak'], 'notes/source.md')

    def test_changed_or_missing_dependency_is_still_withheld(self):
        path = self.vault / 'notes/source.md'
        path.write_bytes(path.read_bytes() + b'\nchanged\n')
        self.assert_withheld()
        path.unlink()
        self.assert_withheld()

    def test_private_and_untrusted_dependency_is_still_withheld_after_sync(self):
        path = self.vault / 'notes/source.md'
        metadata, body = parse(path.read_text(encoding='utf-8'))
        for restriction in ({'visibility': 'private'}, {'trust': 'untrusted'}):
            with self.subTest(restriction=restriction):
                path.write_text(render({**metadata, **restriction}, body), encoding='utf-8')
                self.engine.sync()
                self.assert_withheld()

    def test_superseded_dependency_is_still_withheld(self):
        self.engine.note_create('notes/replacement.md', 'New appointment.', {
            'id': 'replacement', 'project': 'observatory', 'supersedes': ['appointment'],
            'facts': {'date': '2026-12-02'}})
        self.assert_withheld()

    def test_plain_subset_does_not_fetch_full_table(self):
        record = next(row for row in self.engine.store._records() if row['id'] == 'appointment')
        with patch.object(self.engine.store, '_records', side_effect=AssertionError('unnecessary scan')):
            eligible, _ = self.engine.store._eligible('internal', records=[record])
        self.assertEqual([row['id'] for row in eligible], ['appointment'])


class HomepageRollbackTest(unittest.TestCase):
    """A rollback stops before an older reader could show copied facts."""
    MODULE = '.claude/scripts/beyin_v3_homepages.py'

    def setUp(self):
        # Match updater journal paths, including macOS /var aliases and Windows short paths.
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        self.state.mkdir()
        self.updater = load_updater()
        self.module = self.vault / self.MODULE
        self.module.parent.mkdir(parents=True)
        self.module.write_bytes(b'HOMEPAGE_ROLLBACK_POLICY = 1\n')
        self.note = self.vault / 'notes/Page.md'
        self.note.parent.mkdir()
        self.record('last-update.json', 'update', None, self.module.read_bytes())

    def record(self, name, direction, old, new):
        old, new = (data and self.updater.encode(data) for data in (old, new))
        (self.state / name).write_text(json.dumps(dict(
            schema=1, vault=str(self.vault), direction=direction,
            operations=[dict(scope='vault', name=self.MODULE, old=old, new=new)])))

    def test_bound_or_malformed_projection_blocks_before_any_restore(self):
        for marker in ('<!-- beyin-field:{broken', '<!-- beyin-homepage-create:broken',
                       '---\n---\n<!-- beyin-field:{bound}\n---\n',
                       '---\n{"workspace_homepage": true,}\n---\nOld copied value',
                       '---\n{"workspace_homepage": true}\n---\nOld copied value',
                       'x' * 65530 + '<!-- beyin-field:{bound}'):  # split across two reads
            with self.subTest(marker=marker[-50:]):
                self.note.write_text(marker)
                before = self.module.read_bytes()
                with self.assertRaisesRegex(ValueError, 'rollback blocked'):
                    self.updater.rollback(self.vault, self.state)
                self.assertEqual(self.module.read_bytes(), before)
                self.assertEqual(self.note.read_text(), marker)
                self.assertFalse((self.state / 'update-journal.json').exists())
                self.assertTrue((self.state / 'last-update.json').exists())

    def test_ordinary_notes_do_not_block_rollback(self):
        self.note.write_text('Human note, no derived copy.')
        self.assertEqual(self.updater.rollback(self.vault, self.state)['status'], 'uninstalled')
        self.assertFalse(self.module.exists())
        self.assertEqual(self.note.read_text(), 'Human note, no derived copy.')

    def test_supported_reader_keeps_rollback_available(self):
        self.note.write_text('<!-- beyin-field:{bound}')
        older = b'HOMEPAGE_ROLLBACK_POLICY = 1\n# older safe reader\n'
        self.record('last-update.json', 'update', older, self.module.read_bytes())
        self.updater.rollback(self.vault, self.state)
        self.assertEqual(self.module.read_bytes(), older)

    def test_interrupted_rollback_is_checked_again_before_it_resumes(self):
        self.note.write_text('<!-- beyin-field:{bound}')
        self.record('update-journal.json', 'rollback', self.module.read_bytes(), None)
        for resume in (self.updater.rollback, self.updater.recover):
            with self.subTest(resume.__name__), self.assertRaisesRegex(ValueError, 'rollback blocked'):
                resume(self.vault, self.state)
            self.assertTrue(self.module.exists())

    def test_unreadable_markdown_blocks_preflight(self):
        self.note.write_text('human note')
        original = os.open

        def fail(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and Path(path) == self.note:
                raise PermissionError('synthetic unreadable note')
            return original(path, *args, **kwargs)

        with patch.object(os, 'open', fail), \
                self.assertRaisesRegex(ValueError, r'cannot verify homepage safety.*notes/Page\.md'):
            self.updater.rollback(self.vault, self.state)
        self.assertTrue(self.module.exists())
        self.assertFalse((self.state / 'update-journal.json').exists())


class ExampleOutputTest(unittest.TestCase):
    def test_example_script_expands_a_tilde_output_folder(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        home, cwd, vault = root / 'home', root / 'cwd', root / 'vault'
        for folder in (home, cwd, vault / 'notes/Kariyer', vault / 'notes/Dersler', vault / 'sources/Ornek-Dersler'):
            folder.mkdir(parents=True)
        (vault / 'notes/Kariyer/sample.md').write_text('# Sample\n', encoding='utf-8')
        example = SimpleNamespace(vault=vault, outputs={'career-created.md': '# Exported\n'}, checks=['synthetic'],
                                  verify_links=lambda: None)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(cwd)
        stdout = io.StringIO()
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)), patch.object(sys, 'stdout', stdout), \
                patch.object(sys, 'argv', ['example', '--output', '~/exported-examples']), \
                patch.multiple(example_workspace_homepages, Example=lambda base: example, career=lambda ex: None,
                               lessons=lambda ex: None):
            example_workspace_homepages.main()
        self.assertTrue((home / 'exported-examples/result.json').is_file())
        self.assertTrue((home / 'exported-examples/career-created.md').is_file())
        self.assertFalse((cwd / '~').exists())
        self.assertEqual(json.loads(stdout.getvalue())['exported_links'], 'passed')


if __name__ == '__main__':
    unittest.main()
