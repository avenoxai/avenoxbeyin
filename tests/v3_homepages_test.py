"""Two-way homepage sync with synthetic personal notes."""
import hashlib
import json
import os
import sys
import unittest
from unittest.mock import patch

from v3_homepage_create_test import Applications, selection
from v3_homepage_boundaries_test import BoundaryCase, PageCase, ROOT, SyncEngine, parse, render
import beyin_v3_homepages as homepages
from beyin_v3_homepages import CELL, create
import beyin_v3_notes as notes
from beyin_v3_web import Core, WebError


class HomepageTest(Applications):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.creation = self.request()
        self.creation['selections'].append(selection('notes/aksam.md', 'adres'))
        self.create(self.creation)
        self.home.write_text(self.home.read_text(encoding='utf-8') +
            '\nKişisel not: yol süresini ve adresi sor\n\nSerbest metnim.\n', encoding='utf-8')

    def source_edit(self, field, value, *, name='aksam'):
        source = f'notes/{name}.md'
        self.change(source, facts={**self.values(name), field: value})

    def test_yaml_front_matter_keeps_the_persons_comments_and_order(self):
        header = ('---\nid: aksam\n# önce Ayşe\'ye sor\nproject: kariyer  # iş arama\ntags: [iş, "a b"]\nfacts:\n'
                  "  adres: 'Eski adres'  # taşınacaklar\n  gorusme: 12 Kasım  # saati sor\n---\n")
        # The body shows the same front matter as an example, so the header is no unique anchor.
        body = 'Özgün davet.\n\n```\n' + header + '```\n'
        source = self.vault / 'notes/aksam.md'
        source.write_bytes(('\ufeff' + header + body).replace('\n', '\r\n').encode('utf-8'))
        self.cli('sync')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım: 10\'da "ofis" # 2<!--')
        self.home_edit('-->12 Kasım<!--', '-->22 Kasım<!--')
        self.assertEqual(self.cli('sync')['workspace_homepages']['warnings'], [])
        expected = header.replace('gorusme: 12 Kasım ', 'gorusme: "15 Kasım: 10\'da \\"ofis\\" # 2" ')
        self.assertEqual(source.read_bytes().decode('utf-8'), ('\ufeff' + expected + body).replace('\n', '\r\n'))
        self.assertEqual(self.values()['gorusme'], '15 Kasım: 10\'da "ofis" # 2')
        self.assertEqual(self.values('gunduz')['gorusme'], '22 Kasım')
        self.assert_replay()

    def test_an_existing_yaml_page_keeps_its_front_matter_lines(self):
        page = self.vault / 'notes/Plan.md'
        text = '---\n# bu sayfayı elle tutuyorum\nproject: kariyer  # iş arama\ntitle: Planım\naliases:\n  - plan\n---\nGiriş.\n'
        page.write_bytes(text.encode('utf-8'))
        self.create(dict(source='notes/Plan.md', expected_sha256=hashlib.sha256(page.read_bytes()).hexdigest(),
                         selections=[selection('notes/aksam.md', 'gorusme')]))
        self.assertTrue(page.read_text(encoding='utf-8').startswith(
            text.replace('  - plan\n', '  - plan\nworkspace_homepage: true\n') + '\n## Seçilen bilgiler\n'))

    def test_a_source_that_became_a_link_is_judged_where_it_ends(self):
        def page():
            return [r for r in self.engine.store._eligible()[0] if r['source'] == 'notes/Ana Sayfa.md']
        self.cli('sync')
        self.assertIn('12 Kasım', page()[0]['text'])
        source = self.vault/'notes/aksam.md'
        for folder, delivered in (('arsiv', 1), ('private', 0)):
            with self.subTest(folder):
                moved = self.vault/folder/'aksam.md'
                moved.parent.mkdir()
                os.replace(source, moved)
                try:
                    source.symlink_to(moved)
                except (OSError, NotImplementedError):
                    os.replace(moved, source)
                    self.skipTest('symlinks unavailable')
                try:
                    self.assertEqual(len(page()), delivered)
                finally:
                    source.unlink()
                    os.replace(moved, source)

    def test_independent_edits_merge_with_personal_text(self):
        path = self.state / 'homepage-selections.json'
        path.write_bytes(b'\xef\xbb\xbf' + path.read_bytes())
        self.source_edit('adres', 'Yeni adres')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.cli('sync')
        self.assertEqual(self.values(), dict(gorusme='15 Kasım', adres='Yeni adres'))
        self.assert_replay()
        self.assertEqual(self.values('gunduz')['gorusme'], '12 Kasım')
        self.assertIn('yol süresini ve adresi sor', self.home.read_text(encoding='utf-8'))
        self.home_edit('yol süresini ve adresi sor', 'adresi ve giriş kapısını sor')
        self.source_edit('gorusme', '13 Kasım')
        source = (self.vault/'notes/aksam.md').read_bytes()
        self.cli('sync')
        text = self.home.read_text(encoding='utf-8')
        self.assertIn('-->13 Kasım<!--', text)
        self.assertIn('adresi ve giriş kapısını sor', text)
        self.assertEqual(source, (self.vault/'notes/aksam.md').read_bytes())
        self.assert_replay()

    def test_divergence_is_field_local_and_resolved_by_choice(self):
        self.source_edit('gorusme', '13 Kasım')
        self.source_edit('gorusme', '14 Kasım', name='gunduz')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.home_edit('-->Eski adres<!--', '-->Yeni adres<!--')
        conflict, = self.cli('sync')['workspace_homepages']['conflicts']
        self.assertEqual(conflict['field'], 'facts.gorusme')
        self.assertEqual((conflict['source_value'], conflict['homepage_value']), ('13 Kasım', '15 Kasım'))
        self.assertIn('-->14 Kasım<!--', self.home.read_text(encoding='utf-8'))
        self.assertEqual(self.values(), dict(gorusme='13 Kasım', adres='Yeni adres'))
        self.assert_open('gorusme', '15 Kasım', 'notes/aksam.md', '13 Kasım')
        self.home_edit('-->15 Kasım<!--', '-->13 Kasım<!--')
        self.assert_settled()
        self.assert_replay()

    def test_a_typed_web_address_reaches_the_source_unchanged(self):
        address = 'https://ornek.com/ilan?id=5&region=tr&currency=TRY&section=2'
        self.home_edit('-->Eski adres<!--', '-->' + address + '<!--')
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertEqual(self.values()['adres'], address)
        self.assertIn('-->' + address.replace('&', '&amp;') + '<!--', self.home.read_text(encoding='utf-8'))
        self.assertNotIn('workspace_homepages', self.cli('sync'), 'the next sync finds nothing to write')
        self.assertEqual(self.values()['adres'], address)
        self.home_edit(address.replace('&', '&amp;'), address)
        self.assertEqual(self.create(self.creation)['status'], 'unchanged')
        self.home_edit('-->' + address + '<!--', '-->a &lt; b &#124; Ar&Ge &region;<!--')
        self.cli('sync')
        self.assertEqual(self.values()['adres'], 'a < b | Ar&Ge &region;')

    def human(self, command):
        result = self.cli(command)
        with patch.object(sys, 'path', [str(ROOT / 'scripts'), *sys.path]):
            import beyin_entry
        return beyin_entry.human_result(result, command, '3.4.0'), result

    def assert_open(self, *parts):
        for command in ('sync', 'doctor'):
            text, result = self.human(command)
            lines = [line for line in text.splitlines() if self.home.name in line]
            self.assertEqual(len(lines), 1, text)
            for part in parts:
                self.assertIn(part, lines[0])
        self.assertEqual(result['status'], 'needs_attention')
        self.assertEqual(result['sync_status'], 'degraded')

    def assert_settled(self):
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        text, result = self.human('doctor')
        self.assertNotIn('Ana Sayfa.md', text)
        self.assertNotIn('workspace_homepages', result)
        self.assertNotIn(result['sync_status'], ('degraded', 'conflict'))

    def test_an_empty_fact_typed_on_the_page_says_where_to_write_it(self):
        self.source_edit('adres', None)
        self.cli('sync')
        self.home_edit('-->null<!--', '-->Olumlu döndüler<!--')
        warning = self.cli('sync')['workspace_homepages']['conflicts'][0]
        self.assertEqual((warning['homepage'], warning['source'], warning['field']),
                         ('notes/Ana Sayfa.md', 'notes/aksam.md', 'facts.adres'))
        self.assertEqual(warning['reason'], 'invalid_value')
        self.assert_open('"adres"', 'boş', 'notes/aksam.md', 'yeniden null yazın')
        self.source_edit('adres', 'Olumlu döndüler')  # the advice of that line is enough
        self.assert_settled()
        self.assertIn('-->Olumlu döndüler<!--', self.home.read_text(encoding='utf-8'))
        self.home_edit('-->Olumlu döndüler<!--', '-->Vazgeçtiler<!--')
        self.cli('sync')
        self.assertEqual(self.values()['adres'], 'Vazgeçtiler')

    def test_creation_replay_accepts_the_changed_source_value_before_sync(self):
        cases = ((None, 'null', 'A &amp; B Blok', 'A & B Blok'),
                 ('on beş', 'on beş', '15', 15), ('eski', 'eski', '', None))
        for before, shown, typed, after in cases:
            with self.subTest(before=before, typed=typed):
                self.source_edit('adres', before)
                self.cli('sync')
                self.home_edit('-->' + shown + '<!--', '-->' + typed + '<!--')
                self.source_edit('adres', after)
                source = self.vault / 'notes/aksam.md'
                original = source.read_bytes(), self.home.read_bytes()
                self.assertEqual(self.create(self.creation)['status'], 'unchanged')
                self.assertEqual((source.read_bytes(), self.home.read_bytes()), original)
                self.assert_settled()
                self.assertEqual(self.values()['adres'], after)

    def test_creation_replay_still_rejects_a_different_value_after_a_type_change(self):
        from beyin_v3_homepages import UNCONFIRMED, create
        from beyin_v3_notes import NoteConflict
        self.source_edit('adres', None)
        self.cli('sync')
        self.home_edit('-->null<!--', '-->A Blok<!--')
        self.source_edit('adres', 'B Blok')
        with self.assertRaises(NoteConflict) as caught:
            create(self.engine, self.creation)
        self.assertEqual(str(caught.exception), UNCONFIRMED)
        self.assertEqual(self.values()['adres'], 'B Blok')
        self.assertIn('-->A Blok<!--', self.home.read_text(encoding='utf-8'))

    def test_the_same_value_on_both_sides_settles_the_row_whatever_its_type(self):
        cases = ((None, 'null', '5', 5), (None, 'null', 'true', True), (15, '15', '15.5', 15.5), (15, '15', '15,5', '15,5'),
                 (15, '15', '18.501', 18.501), (15, '15', '-18.501', -18.501), (15, '15', '18.501', '18.501'),
                 ('on beş', 'on beş', '15', 15), ('eski', 'eski', '', None))
        for before, shown, typed, after in cases:
            with self.subTest(before=before, typed=typed):
                self.source_edit('adres', before)
                self.cli('sync')
                self.home_edit('-->' + shown + '<!--', '-->' + typed + '<!--')
                self.source_edit('adres', after)
                self.assert_settled()
                self.assertEqual(self.values()['adres'], after)

    def test_an_older_hook_result_does_not_outlive_a_clean_sync(self):
        self.cli('sync')
        self.state.joinpath('hook-health.json').write_text(json.dumps({'sync': {'status': 'conflict', 'workspace_homepages': {
            'updated': 0, 'warnings': [], 'conflicts': [dict(homepage='notes/Ana Sayfa.md', source='notes/aksam.md',
            field='facts.adres', reason='choose_value', base='a', source_value='b', homepage_value='c')]}}}), encoding='utf-8')
        self.assertNotIn('workspace_homepages', self.human('doctor')[1])

    def test_doctor_does_not_name_a_private_homepage_or_its_values(self):
        for path in (self.home, self.vault/'notes/aksam.md', self.vault/'notes/gunduz.md'):
            self.change(path, visibility='private')
        self.cli('sync')
        self.home_edit('-->12 Kasım<!--', '-->13 Kasım<!--')
        self.source_edit('gorusme', '14 Kasım')
        text = self.human('sync')[0]
        self.assertIn('notes/Ana Sayfa.md', text)
        text, result = self.human('doctor')
        for leak in ('Ana Sayfa', 'aksam', 'gorusme', '13 Kasım', '14 Kasım'):
            self.assertNotIn(leak, text)
            self.assertNotIn(leak, json.dumps(result, ensure_ascii=False))
        self.assertIn('özel bir ana sayfa', text.casefold())
        self.assertEqual(result['status'], 'needs_attention')

    def test_crash_after_source_write_then_latest_note_and_resume(self):
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        import beyin_v3_homepages as module
        original = module._edit
        def crash(engine, snapshot, old, new):
            if snapshot['source'] == 'notes/Ana Sayfa.md':
                raise RuntimeError('simulated process interruption after source write')
            return original(engine, snapshot, old, new)
        with patch.object(module, '_edit', crash):
            with self.assertRaises(RuntimeError):
                self.engine.sync()
        self.assertEqual(self.values()['gorusme'], '15 Kasım')
        self.home_edit('yol süresini ve adresi sor', 'adresi ve giriş kapısını sor')
        source_path = self.vault/'notes/aksam.md'
        source = source_path.read_bytes()
        os.utime(source_path, ns=(1_600_000_000_000_000_000,) * 2)
        source_mtime = source_path.stat().st_mtime_ns
        self.cli('sync')
        self.assertEqual(source, source_path.read_bytes())
        self.assertEqual(source_mtime, source_path.stat().st_mtime_ns)
        self.assertIn('adresi ve giriş kapısını sor', self.home.read_text(encoding='utf-8'))
        self.assert_replay()

    def test_identity_scope_and_readonly_are_preserved(self):
        path = self.vault/'notes/aksam.md'
        raw = path.read_text(encoding='utf-8')
        path.write_text(raw.replace('"aksam"', '"wrong-id"'), encoding='utf-8')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.cli('sync')
        self.assertEqual(self.values()['gorusme'], '12 Kasım')

    def test_a_readonly_cell_put_back_to_the_changed_source_value_is_repaired(self):
        from beyin_v3_homepages import _cell
        text = self.home.read_text(encoding='utf-8')
        binding = json.loads(CELL.search(text)[1])
        binding['editable'] = False
        self.home.write_text(text.replace(CELL.search(text)[0], _cell(binding, '15 Kasım')), encoding='utf-8')
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'][0]['reason'], 'read_only_field')
        self.assertEqual(self.values()['gorusme'], '12 Kasım')
        self.source_edit('gorusme', '20 Kasım')
        conflict = self.cli('sync')['workspace_homepages']['conflicts'][0]
        self.assertEqual((conflict['reason'], conflict['source_value']), ('read_only_field', '20 Kasım'))
        self.home_edit('-->15 Kasım<!--', '-->20 Kasım<!--')
        source = (self.vault/'notes/aksam.md').read_bytes()
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
        self.assertEqual(source, (self.vault/'notes/aksam.md').read_bytes())
        self.source_edit('gorusme', '25 Kasım')  # the cell follows its source again
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
        self.assertIn('-->25 Kasım<!--', self.home.read_text(encoding='utf-8'))

    def make_page(self, name, page, facts, readonly=()):
        source = f'notes/{name}.md'
        self.write(source, dict(id=name, project=name, facts=facts), f'# {name}\n')
        fields = selection(source, *facts)
        for item in fields['fields']:
            item['editable'] = item['label'] not in readonly
        self.cli('sync')
        self.create(self.request([fields], source=page, project=name))
        self.home = self.vault / page

    def test_a_mistyped_number_waits_alone_and_a_decimal_is_a_number(self):
        self.make_page('tarif', 'notes/Tarifler.md', dict(porsiyon=4, sure='30 dk', kisi=2), ['kisi'])
        shown, minutes = '4', 30
        for typed in ('4,5', 'dört', 'true', '"5"', '4.500', '-18.500', ''):
            with self.subTest(typed):
                self.home_edit(f'-->{shown}<!--', f'-->{typed}<!--')
                self.home_edit(f'-->{minutes} dk<!--', f'-->{minutes + 1} dk<!--')
                shown, minutes = typed, minutes + 1
                result = self.cli('sync')['workspace_homepages']
                self.assertEqual(self.values('tarif'), dict(porsiyon=4, sure=f'{minutes} dk', kisi=2))
                self.assertEqual(result['conflicts'], [dict(homepage='notes/Tarifler.md', source='notes/tarif.md',
                    field='facts.porsiyon', reason='invalid_value', source_value=4, homepage_value=typed)])
                self.assertEqual(result['warnings'], [])
                self.assertIn(f'-->{typed}<!--', self.home.read_text(encoding='utf-8'))
                self.assert_replay()
                if typed == '4,5':
                    self.assert_open('porsiyon', 'aynı türde')
        for typed, stored in (('4.5', 4.5), ('6', 6), ('18500.5', 18500.5)):
            with self.subTest(typed):
                self.home_edit(f'-->{shown}<!--', f'-->{typed}<!--')
                shown = typed
                self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
                self.assertEqual(repr(self.values('tarif')['porsiyon']), repr(stored))  # 6, not 6.0
        self.home_edit('-->18500.5<!--', '-->18.501<!--')
        self.assertEqual([conflict['reason'] for conflict in self.cli('sync')['workspace_homepages']['conflicts']], ['invalid_value'])
        self.assertEqual(self.values('tarif')['porsiyon'], 18500.5)
        self.home_edit('-->18.501<!--', '-->18501<!--')
        self.home_edit('-->2<!--', '-->2,5<!--')
        result = self.cli('sync')['workspace_homepages']
        self.assertEqual([conflict['reason'] for conflict in result['conflicts']], ['read_only_field'])
        self.assertEqual(self.values('tarif')['kisi'], 2)
        self.assert_replay()

    def test_a_grouped_number_stays_ambiguous_when_only_its_numeric_value_matches(self):
        self.source_edit('adres', 15)
        self.cli('sync')
        self.home_edit('-->15<!--', '-->18.500<!--')
        self.source_edit('adres', 18.5)
        conflict, = self.cli('sync')['workspace_homepages']['conflicts']
        self.assertEqual((conflict['field'], conflict['reason']), ('facts.adres', 'invalid_value'))
        self.assertEqual(self.values()['adres'], 18.5)
        self.assertIn('-->18.500<!--', self.home.read_text(encoding='utf-8'))

    def test_a_negative_number_does_not_hold_back_the_page(self):
        self.make_page('hava', 'notes/Hava sayfasi.md', dict(derece=-3, oran=-2.5e-07, ek='a--b -->', yer='Kars'))
        self.home_edit('-->Kars<!--', '-->Van<!--')
        self.home_edit('-->-3<!--', '-->-4<!--')
        result = self.cli('sync')['workspace_homepages']
        self.assertEqual((result['warnings'], result['conflicts']), ([], []))
        self.assertEqual(self.values('hava'), dict(derece=-4, oran=-2.5e-07, ek='a--b -->', yer='Van'))

    def test_empty_optional_fields_on_the_homepage_are_read_as_unset(self):
        metadata, body = parse(self.home.read_text(encoding='utf-8'))
        metadata.update(kind=None, status=None, updated_at=None)
        self.home.write_text(render(metadata, body), encoding='utf-8')
        self.cli('sync')
        self.source_edit('gorusme', '19 Kasım')
        self.assertEqual(self.cli('sync')['warnings'], [])
        self.assertIn('19 Kasım', self.home.read_text(encoding='utf-8'))
        record, = [r for r in self.cli('context', 'Serbest metnim')['records'] if r['source'] == 'notes/Ana Sayfa.md']
        self.assertEqual(record['kind'], 'note')
        self.assertNotIn('status', record)

    def test_homepage_edit_returns_final_hash_and_keeps_personal_text(self):
        first = CELL.search(self.home.read_text(encoding='utf-8'))[0]
        result = self.edit(self.home, first, first.replace('-->12 Kasım<!--', '-->15 Kasım<!--'))
        self.assertIn('Serbest metnim.', self.home.read_text(encoding='utf-8'))
        self.assertEqual(result['sha256'], hashlib.sha256(self.home.read_bytes()).hexdigest())
        self.assertEqual(self.values()['gorusme'], '15 Kasım')
        self.assert_replay()

    def test_reconcile_preserves_crlf_for_header_only_and_body_sources(self):
        for name, body in [('aksam', ''), ('gunduz', 'Özgün davet.\n')]:
            note = render(dict(id=name, project='kariyer', facts=self.values(name)), body)
            (self.vault / f'notes/{name}.md').write_bytes(('\ufeff' + note).replace('\n', '\r\n').encode())
        self.cli('sync')
        for day in ('19', '22'):
            self.home_edit('-->12 Kasım<!--', f'-->{day} Kasım<!--')
        self.cli('sync')
        for name, day in [('aksam', '19'), ('gunduz', '22')]:
            raw = (self.vault / f'notes/{name}.md').read_bytes()
            self.assertEqual(self.values(name)['gorusme'], f'{day} Kasım')
            self.assertTrue(raw.startswith(b'\xef\xbb\xbf'))
            self.assert_crlf(raw)
        self.assertTrue(raw.decode().endswith('---\r\nÖzgün davet.\r\n'))
        self.assert_replay()


class HomepagePartialWriteSelectionTests(BoundaryCase):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.sync()

    def test_partial_write_keeps_selection_so_homepage_stays_writable(self):
        real_apply = notes._apply

        def fail_after_replace(engine, request, committed, finalize=None):
            result = real_apply(engine, request, committed, finalize)
            committed.update({'source': result['source'], 'written_sha256': result['sha256']})
            raise RuntimeError('simulated post-replace fsync failure')

        with patch.object(notes, '_apply', side_effect=fail_after_replace):
            with self.assertRaises(notes.NotePartialWrite) as ctx:
                homepages.create(self.engine, self.request)
        self.assertTrue(getattr(ctx.exception, 'write_occurred', False))

        page = self.vault / self.page
        page.write_bytes(page.read_bytes().replace(b'-->First<!--', b'-->Second<!--'))
        outcome = self.engine.sync()
        self.assertFalse(outcome.get('workspace_homepages', {}).get('warnings'))
        metadata, _ = parse((self.vault / self.source).read_text(encoding='utf-8'))
        self.assertEqual(metadata['facts']['value'], 'Second')

    def test_pre_write_failure_still_rolls_back_selection(self):
        with patch.object(self.engine, 'note_edit', side_effect=notes.NoteConflict('pre-write conflict')):
            with self.assertRaises(notes.NoteConflict):
                homepages.create(self.engine, self.request)

        self.assertNotIn(self.page, homepages._selections(self.engine))


class HomepageSubsetTest(PageCase):
    def setUp(self):
        super().setUp()
        self.engine = SyncEngine(self.vault, self.state)
        self.addCleanup(self.engine.store.close)
        self.engine.note_create('notes/source.md', 'Synthetic observatory appointment.', {
            'id': 'appointment', 'project': 'observatory',
            'facts': {'date': '2026-12-01'}})
        create(self.engine, {'source': 'notes/Home.md', 'expected_sha256': None,
            'title': 'Observatory dashboard', 'project': 'observatory',
            'selections': [{'source': 'notes/source.md', 'fields': [
                {'field': 'facts.date', 'label': 'Date', 'editable': False}]}]})
        self.core = Core(self.vault, self.state)
        self.page = next(r for r in self.engine.store._records() if r['source'] == 'notes/Home.md')

    def test_search_hit_can_be_opened_and_subset_stays_narrow(self):
        hits = self.core.search('Observatory')['sonuclar']
        self.assertIn(self.page['id'], [r['id'] for r in hits])
        result = self.core.record(self.page['id'])
        self.assertIn('2026-12-01', result['metin'])
        self.assertEqual(result['kaynak'], 'notes/Home.md')
        eligible, stale = self.engine.store._eligible('internal', records=[self.page])
        self.assertEqual([r['id'] for r in eligible], [self.page['id']])
        self.assertEqual(stale, 0)
        self.assertEqual(self.core.record('appointment')['kaynak'], 'notes/source.md')

    def withheld(self):
        with self.assertRaises(WebError) as caught:
            self.core.record(self.page['id'])
        self.assertEqual(caught.exception.status, 404)

    def test_changed_or_missing_or_restricted_dependency(self):
        path = self.vault / 'notes/source.md'
        metadata, body = parse(path.read_text(encoding='utf-8'))
        path.write_bytes(path.read_bytes() + b'\nchanged\n')
        self.withheld()
        path.unlink()
        self.withheld()
        for restriction in ({'visibility': 'private'}, {'trust': 'untrusted'}):
            self.write(path, {**metadata, **restriction}, body)
            self.engine.sync()
            self.withheld()

    def test_superseded_dependency_is_still_withheld(self):
        self.engine.note_create('notes/replacement.md', 'New appointment.', {
            'id': 'replacement', 'project': 'observatory',
            'supersedes': ['appointment'], 'facts': {'date': '2026-12-02'}})
        self.withheld()

    def test_plain_subset_does_not_fetch_full_table(self):
        record = next(r for r in self.engine.store._records() if r['id'] == 'appointment')
        with patch.object(self.engine.store, '_records', side_effect=AssertionError('unnecessary scan')):
            eligible, _ = self.engine.store._eligible('internal', records=[record])
        self.assertEqual([r['id'] for r in eligible], ['appointment'])


if __name__ == '__main__':
    unittest.main()
