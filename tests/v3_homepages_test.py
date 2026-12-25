"""Acceptance through ordinary CLI sync/note-edit; only synthetic vaults."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_sync import SyncEngine, parse, render
from beyin_v3_homepages import CELL
from v3_package_helpers import ScratchDirectory, inherited_env, install, isolated_env


class HomepageTest(unittest.TestCase):
    installed = False
    def setUp(self):
        self.tmp = ScratchDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = Path(self.tmp.name) / 'vault'
        self.vault.mkdir()
        self.state = Path(self.tmp.name) / 'state'
        self.engine = SyncEngine(self.vault, self.state)
        (self.vault / 'notes').mkdir()
        for name in ('aksam', 'gunduz'):
            (self.vault / ('notes/' + name + '.md')).write_text(render(dict(id=name, kind='note',
                project='kariyer', facts=dict(gorusme='12 Kasım', adres='Eski adres')),
                'Özgün davet: [PDF](davet.pdf)\n'), encoding='utf-8')
        self.home = self.vault / 'notes/Ana Sayfa.md'
        self.env = isolated_env(Path(self.tmp.name)/'home')
        if self.installed:
            installed = install(self.vault, self.state, self.env)
            self.assertEqual(installed.returncode, 0, installed.stderr)
        self.cli('sync')
        request = Path(self.tmp.name)/'homepage-create.json'
        selections = [dict(source='notes/'+name+'.md', fields=[dict(
            field='facts.gorusme', label='Görüşme tarihi', editable=True)])
            for name in ('aksam', 'gunduz')]
        selections.append(dict(source='notes/aksam.md', fields=[dict(
            field='facts.adres', label='Adres', editable=True)]))
        creation = dict(source='notes/Ana Sayfa.md', expected_sha256=None,
            title='Başvurularım', project='kariyer', selections=selections)
        request.write_text(json.dumps(creation), encoding='utf-8')
        self.cli('homepage-create', '--file', str(request))
        self.home.write_text(self.home.read_text(encoding='utf-8') +
            '\nKişisel not: yol süresini ve adresi sor\n\nSerbest metnim.\n', encoding='utf-8')

    def cli(self, *args):
        run = subprocess.run([sys.executable, str(self.vault/'beyin.py' if self.installed else ROOT/'scripts/beyin_v3.py'), '--vault', str(self.vault),
            '--state', str(self.state), '--json', *args], capture_output=True, text=True,
            encoding='utf-8', env=self.env, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return json.loads(run.stdout)

    def source_edit(self, field, value, *, name='aksam', cli=False):
        path = self.vault/('notes/'+name+'.md')
        raw_bytes = path.read_bytes()
        raw = raw_bytes.decode('utf-8')
        metadata, body = parse(raw)
        metadata['facts'][field] = value
        new = render(metadata, body)
        if cli:
            request = Path(self.tmp.name)/'edit.json'
            request.write_text(json.dumps(dict(source=path.relative_to(self.vault).as_posix(),
                expected_sha256=hashlib.sha256(raw_bytes).hexdigest(), edits=[dict(old=raw, new=new)])), encoding='utf-8')
            return self.cli('note-edit', '--file', str(request))
        path.write_text(new, encoding='utf-8')

    def home_edit(self, old, new):
        raw = self.home.read_bytes()
        self.home.write_bytes(raw.replace(old.encode(), new.encode(), 1))

    def values(self, name='aksam'):
        return parse((self.vault/('notes/'+name+'.md')).read_text(encoding='utf-8'))[0]['facts']

    def assert_replay(self):
        before = {p:p.read_bytes() for p in self.vault.rglob('*.md')}
        stats = {p:p.stat().st_mtime_ns for p in before}
        self.cli('sync')
        self.assertEqual(before, {p:p.read_bytes() for p in before})
        self.assertEqual(stats, {p:p.stat().st_mtime_ns for p in before})

    def test_a_pasted_link_reaches_the_source_as_typed(self):
        link = 'https://example.com/ilan?id=7&region=tr&copy=2'
        self.home_edit('-->12 Kasım<!--', '-->' + link + ' &amp; harita<!--')
        self.cli('sync')
        self.assertEqual(self.values()['gorusme'], link + ' & harita')
        self.assert_replay()

    def test_yaml_front_matter_keeps_the_persons_comments_and_order(self):
        header = ('---\nid: aksam\nproject: kariyer  # iş arama\ntags: [iş, "a b"]\nfacts:\n'
                  "  adres: 'Eski adres'  # taşınacaklar\n  gorusme: 12 Kasım  # saati sor\n---\n")
        # The body shows the same front matter as an example, so the header is no unique anchor.
        body = 'Özgün davet.\n\n```\n' + header + '```\n'
        source = self.vault / 'notes/aksam.md'
        source.write_bytes(('\ufeff' + header + body).replace('\n', '\r\n').encode('utf-8'))
        self.cli('sync')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım: 10\'da "ofis" # 2<!--')
        self.assertEqual(self.cli('sync')['workspace_homepages']['warnings'], [])
        expected = header.replace('gorusme: 12 Kasım ', 'gorusme: "15 Kasım: 10\'da \\"ofis\\" # 2" ')
        self.assertEqual(source.read_bytes().decode('utf-8'), ('\ufeff' + expected + body).replace('\n', '\r\n'))
        self.assertEqual(self.values()['gorusme'], '15 Kasım: 10\'da "ofis" # 2')
        self.assert_replay()

    def test_an_existing_yaml_page_keeps_its_front_matter_lines(self):
        page = self.vault / 'notes/Plan.md'
        text = '---\nproject: kariyer  # iş arama\ntitle: Planım\naliases:\n  - plan\n---\nGiriş.\n'
        page.write_bytes(text.encode('utf-8'))
        request = Path(self.tmp.name) / 'attach.json'
        request.write_text(json.dumps(dict(source='notes/Plan.md',
            expected_sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(), selections=[dict(source='notes/aksam.md',
                fields=[dict(field='facts.gorusme', label='Tarih', editable=True)])])), encoding='utf-8')
        self.cli('homepage-create', '--file', str(request))
        self.assertTrue(page.read_text(encoding='utf-8').startswith(
            text.replace('  - plan\n', '  - plan\nworkspace_homepage: true\n') + '\n## Seçilen bilgiler\n'))

    def test_a_source_that_became_a_link_is_judged_where_it_ends(self):
        probe = self.vault.parent / 'link-probe'
        try:
            probe.symlink_to(self.vault, target_is_directory=True)
        except OSError as exc:  # Skip the whole test: a skip inside subTest continues with moved files.
            self.skipTest(f'symlinks unavailable: {exc.errno}')
        probe.unlink()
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
                except OSError as exc:
                    self.skipTest(f'symlinks unavailable: {exc.errno}')
                self.assertEqual(len(page()), delivered)
                source.unlink()
                os.replace(moved, source)

    def test_canonical_cli_edit_updates_only_correct_row(self):
        other = (self.vault/'notes/gunduz.md').read_bytes()
        self.source_edit('gorusme', '13 Kasım', cli=True)
        text = self.home.read_text(encoding='utf-8')
        self.assertIn('-->13 Kasım<!--', text)
        self.assertIn('yol süresini ve adresi sor', text)
        self.assertEqual(other, (self.vault/'notes/gunduz.md').read_bytes())
        self.assertIn('Serbest metnim.', text)
        self.assert_replay()

    def test_home_edit_and_independent_source_edit_merge(self):
        self.source_edit('adres', 'Yeni adres')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.cli('sync')
        self.assertEqual(self.values(), dict(gorusme='15 Kasım', adres='Yeni adres'))
        self.assertEqual(self.values('gunduz')['gorusme'], '12 Kasım')
        self.assertIn('yol süresini ve adresi sor', self.home.read_text(encoding='utf-8'))
        self.assert_replay()

    def test_interrupted_canonical_write_keeps_latest_note(self):
        self.source_edit('gorusme', '13 Kasım')
        self.home_edit('yol süresini ve adresi sor', 'adresi ve giriş kapısını sor')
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
        result = self.cli('sync')
        conflicts = result['workspace_homepages']['conflicts']
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]['field'], 'facts.gorusme')
        self.assertEqual(conflicts[0]['source_value'], '13 Kasım')
        self.assertEqual(conflicts[0]['homepage_value'], '15 Kasım')
        self.assertIn('-->14 Kasım<!--', self.home.read_text(encoding='utf-8'))
        self.assertEqual(self.values()['gorusme'], '13 Kasım')
        # User chooses source value for this field only.
        self.home_edit('-->15 Kasım<!--', '-->13 Kasım<!--')
        self.cli('sync')
        self.assert_replay()

    def test_conflict_does_not_block_another_fact_on_same_record(self):
        self.source_edit('gorusme', '13 Kasım')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        self.home_edit('-->Eski adres<!--', '-->Yeni adres<!--')
        result = self.cli('sync')
        self.assertEqual(len(result['workspace_homepages']['conflicts']), 1)
        self.assertEqual(self.values(), dict(gorusme='13 Kasım', adres='Yeni adres'))

    def test_same_concurrent_value_does_not_ask(self):
        self.source_edit('gorusme', '15 Kasım')
        self.home_edit('-->12 Kasım<!--', '-->15 Kasım<!--')
        result = self.cli('sync')
        self.assertFalse(result.get('workspace_homepages', {}).get('conflicts'))
        self.assert_replay()

    def source_address(self):
        return parse((self.vault/'notes/aksam.md').read_text(encoding='utf-8'))[0]['facts']['adres']

    def test_a_typed_web_address_reaches_the_source_unchanged(self):
        # `&region`, `&currency` and `&section` start with the old entity names reg, curren and sect.
        address = 'https://ornek.com/ilan?id=5&region=tr&currency=TRY&section=2'
        self.home_edit('-->Eski adres<!--', '-->' + address + '<!--')
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        self.assertEqual(self.source_address(), address)
        self.assertIn('-->' + address.replace('&', '&amp;') + '<!--', self.home.read_text(encoding='utf-8'))
        self.assertNotIn('workspace_homepages', self.cli('sync'), 'the next sync finds nothing to write')
        self.assertEqual(self.source_address(), address)
        # A closed reference still stands for its character, as the page itself writes them.
        self.home_edit(address.replace('&', '&amp;'), 'a &lt; b &#124; Ar&Ge &region;')
        self.cli('sync')
        self.assertEqual(self.source_address(), 'a < b | Ar&Ge &region;')

    def test_replaying_the_request_reads_a_typed_web_address_as_sync_does(self):
        address = 'https://ornek.com/ilan?id=5&region=tr'
        self.home_edit('-->Eski adres<!--', '-->' + address + '<!--')
        self.source_edit('adres', address)
        self.assertEqual(self.cli('homepage-create', '--file', str(Path(self.tmp.name)/'homepage-create.json'))['status'], 'unchanged')

    def human(self, command):
        """The readable output of a command, and its result."""
        result = self.cli(command)
        sys.path.insert(0, str(ROOT / 'scripts'))
        self.addCleanup(sys.path.remove, str(ROOT / 'scripts'))
        import beyin_entry
        return beyin_entry.human_result(result, command, '3.4.0'), result

    def assert_open(self, *parts, times=1):
        """Both commands name what is open, and doctor does not only send the reader back to sync."""
        for command in ('sync', 'doctor'):
            text, result = self.human(command)
            lines = [line for line in text.splitlines() if 'notes/Ana Sayfa.md' in line]
            self.assertEqual(len(lines), times, text)
            for part in parts:
                self.assertIn(part, lines[0])
            self.assertNotIn('Her şey yolunda', text)
            self.assertNotIn('durumu düzeltmek için', text)
        self.assertEqual(result['status'], 'needs_attention')
        self.assertEqual(result['sync_status'], 'degraded')

    def assert_settled(self):
        self.assertEqual(self.cli('sync')['status'], 'succeeded')
        text, result = self.human('doctor')
        self.assertNotIn('Ana Sayfa.md', text)
        self.assertNotIn('workspace_homepages', result)
        self.assertNotIn(result['sync_status'], ('degraded', 'conflict'))

    def test_readable_output_names_the_page_the_field_and_both_values(self):
        self.home_edit('-->12 Kasım<!--', '-->13 Kasım<!--')
        self.source_edit('gorusme', '14 Kasım')
        # No hook ran here: doctor has to know it from this command line sync.
        self.assert_open('"gorusme"', '"13 Kasım"', 'notes/aksam.md', '"14 Kasım"')
        self.home_edit('-->13 Kasım<!--', '-->14 Kasım<!--')
        self.assert_settled()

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
        self.assertEqual(self.source_address(), 'Vazgeçtiler')

    def test_a_number_replaced_by_other_text_names_the_kind_of_value(self):
        self.source_edit('adres', 15)
        self.cli('sync')
        for typed in ('15,5', '"15"'):
            self.home_edit('-->15<!--', '-->' + typed + '<!--')
            self.assert_open('"adres"', 'aynı türde', 'eski değeri geri koyun')
            self.home_edit('-->' + typed + '<!--', '-->15<!--')
        self.assert_settled()

    def test_the_same_value_on_both_sides_settles_the_row_whatever_its_type(self):
        # The readable line tells the person to write the value on the other side too; that has to end it.
        cases = ((None, 'null', '5', 5), (None, 'null', 'true', True), (15, '15', '15.5', 15.5), (15, '15', '15,5', '15,5'),
                 ('on beş', 'on beş', '15', 15), ('eski', 'eski', '', None))
        for before, shown, typed, after in cases:
            with self.subTest(before=before, typed=typed):
                self.source_edit('adres', before)
                self.cli('sync')
                self.home_edit('-->' + shown + '<!--', '-->' + typed + '<!--')
                self.source_edit('adres', after)
                self.assert_settled()
                self.assertEqual(self.source_address(), after)

    def test_an_older_hook_result_does_not_outlive_a_clean_sync(self):
        self.cli('sync')
        self.state.joinpath('hook-health.json').write_text(json.dumps({'sync': {'status': 'conflict', 'workspace_homepages': {
            'updated': 0, 'warnings': [], 'conflicts': [dict(homepage='notes/Ana Sayfa.md', source='notes/aksam.md',
            field='facts.adres', reason='choose_value', base='a', source_value='b', homepage_value='c')]}}}), encoding='utf-8')
        self.assertNotIn('workspace_homepages', self.human('doctor')[1])

    def test_doctor_does_not_name_a_private_homepage_or_its_values(self):
        for path in (self.home, self.vault/'notes/aksam.md', self.vault/'notes/gunduz.md'):
            metadata, body = parse(path.read_text(encoding='utf-8'))
            path.write_text(render(dict(metadata, visibility='private'), body), encoding='utf-8')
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

    def test_readonly_and_arbitrary_numeric_recipe_fact(self):
        text = self.home.read_text(encoding='utf-8')
        first = CELL.search(text)[0]
        binding = json.loads(CELL.search(text)[1])
        binding['editable'] = False
        from beyin_v3_homepages import _cell
        self.home.write_text(text.replace(first, _cell(binding, '15 Kasım')), encoding='utf-8')
        result = self.cli('sync')
        self.assertEqual(result['workspace_homepages']['conflicts'][0]['reason'], 'read_only_field')
        self.assertEqual(self.values()['gorusme'], '12 Kasım')
        # A second purpose uses an arbitrary numeric fact, with no domain/kind catalog.
        recipe = self.vault/'notes/tarif.md'
        recipe.write_text(render(dict(id='tarif', kind='note', project='tarifler',
            facts={'porsiyon': 4}), 'Aile tarifi.\n'), encoding='utf-8')
        recipe_home = self.vault/'notes/Tarifler.md'
        request = Path(self.tmp.name)/'recipe-homepage-create.json'
        request.write_text(json.dumps(dict(source='notes/Tarifler.md', expected_sha256=None,
            title='Tarifler', project='tarifler', selections=[dict(source='notes/tarif.md',
                fields=[dict(field='facts.porsiyon', label='Porsiyon', editable=True)])])), encoding='utf-8')
        self.cli('sync')
        self.cli('homepage-create', '--file', str(request))
        recipe_home.write_text(recipe_home.read_text(encoding='utf-8').replace('-->4<!--', '-->6<!--'), encoding='utf-8')
        self.cli('sync')
        self.assertEqual(parse(recipe.read_text(encoding='utf-8'))[0]['facts']['porsiyon'], 6)
        self.assert_replay()

    def test_a_readonly_cell_put_back_to_the_changed_source_value_is_repaired(self):
        from beyin_v3_homepages import _cell
        text = self.home.read_text(encoding='utf-8')
        binding = json.loads(CELL.search(text)[1])
        binding['editable'] = False
        self.home.write_text(text.replace(CELL.search(text)[0], _cell(binding, '15 Kasım')), encoding='utf-8')
        self.source_edit('gorusme', '20 Kasım')
        conflict = self.cli('sync')['workspace_homepages']['conflicts'][0]
        self.assertEqual((conflict['reason'], conflict['source_value']), ('read_only_field', '20 Kasım'))
        # The documented repair: the cell gets the current source value.
        self.home_edit('-->15 Kasım<!--', '-->20 Kasım<!--')
        source = (self.vault/'notes/aksam.md').read_bytes()
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
        self.assertEqual(source, (self.vault/'notes/aksam.md').read_bytes())
        self.source_edit('gorusme', '25 Kasım')  # the cell follows its source again
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
        self.assertIn('-->25 Kasım<!--', self.home.read_text(encoding='utf-8'))

    def test_a_mistyped_number_waits_alone_and_a_decimal_is_a_number(self):
        recipe = self.vault/'notes/tarif.md'
        recipe.write_text(render(dict(id='tarif', kind='note', project='tarifler',
            facts=dict(porsiyon=4, sure='30 dk', kisi=2)), 'Aile tarifi.\n'), encoding='utf-8')
        self.cli('sync')
        request = Path(self.tmp.name)/'recipe-homepage-create.json'
        request.write_text(json.dumps(dict(source='notes/Tarifler.md', expected_sha256=None,
            title='Tarifler', project='tarifler', selections=[dict(source='notes/tarif.md', fields=[
                dict(field='facts.porsiyon', label='Porsiyon', editable=True),
                dict(field='facts.sure', label='Süre', editable=True),
                dict(field='facts.kisi', label='Kişi', editable=False)])])), encoding='utf-8')
        self.cli('homepage-create', '--file', str(request))
        self.home = self.vault/'notes/Tarifler.md'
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
        self.assert_replay()  # an unread value is reported again, never rewritten
        for typed, stored in (('4.5', 4.5), ('6', 6)):
            with self.subTest(typed):
                self.home_edit(f'-->{shown}<!--', f'-->{typed}<!--')
                shown = typed
                self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
                self.assertEqual(repr(self.values('tarif')['porsiyon']), repr(stored))  # 6, not 6.0
        # A price that got a decimal is still a price: 18.501 is no eighteen and a half.
        self.home_edit('-->6<!--', '-->18500.5<!--')
        self.cli('sync')
        self.home_edit('-->18500.5<!--', '-->18.501<!--')
        self.assertEqual([conflict['reason'] for conflict in self.cli('sync')['workspace_homepages']['conflicts']], ['invalid_value'])
        self.assertEqual(self.values('tarif')['porsiyon'], 18500.5)
        self.home_edit('-->18.501<!--', '-->18501<!--')
        self.home_edit('-->2<!--', '-->2,5<!--')
        result = self.cli('sync')['workspace_homepages']
        self.assertEqual([conflict['reason'] for conflict in result['conflicts']], ['read_only_field'])
        self.assertEqual(self.values('tarif')['kisi'], 2)
        self.assert_replay()

    def test_a_negative_number_does_not_hold_back_the_page(self):
        note = self.vault/'notes/hava.md'
        note.write_text(render(dict(id='hava', kind='note', project='hava',
            facts=dict(derece=-3, oran=-2.5e-07, ek='a--b -->', yer='Kars')), 'Hava.\n'), encoding='utf-8')
        self.cli('sync')
        request = Path(self.tmp.name)/'weather-homepage-create.json'
        request.write_text(json.dumps(dict(source='notes/Hava sayfasi.md', expected_sha256=None, title='Hava', project='hava',
            selections=[dict(source='notes/hava.md', fields=[dict(field='facts.' + name, label=name, editable=True)
                                                             for name in ('derece', 'oran', 'ek', 'yer')])])), encoding='utf-8')
        self.cli('homepage-create', '--file', str(request))
        self.home = self.vault/'notes/Hava sayfasi.md'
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

    def test_private_scope_cannot_flow_to_internal_homepage(self):
        path = self.vault/'notes/aksam.md'
        metadata, body = parse(path.read_text(encoding='utf-8'))
        metadata['visibility'] = 'private'
        metadata['facts']['gorusme'] = 'Gizli tarih'
        path.write_text(render(metadata, body), encoding='utf-8')
        self.cli('sync')
        self.assertNotIn('Gizli tarih', self.home.read_text(encoding='utf-8'))

    def test_homepage_note_edit_cli_returns_current_hash(self):
        raw = self.home.read_bytes()
        request = Path(self.tmp.name)/'home-edit.json'
        request.write_text(json.dumps(dict(source='notes/Ana Sayfa.md', expected_sha256=hashlib.sha256(raw).hexdigest(),
            edits=[dict(old='-->12 Kasım<!--', new='-->15 Kasım<!--')])), encoding='utf-8')
        # Anchor occurs twice: target the complete first cell to keep normal CAS unambiguous.
        data = json.loads(request.read_text())
        first = CELL.search(raw.decode())[0]
        data['edits'] = [dict(old=first, new=first.replace('-->12 Kasım<!--', '-->15 Kasım<!--'))]
        request.write_text(json.dumps(data), encoding='utf-8')
        result = self.cli('note-edit', '--file', str(request))
        self.assertEqual(result['sha256'], hashlib.sha256(self.home.read_bytes()).hexdigest())
        self.assertEqual(self.values()['gorusme'], '15 Kasım')
        self.assert_replay()

    def test_reconcile_preserves_crlf_for_header_only_and_body_sources(self):
        aksam = self.vault / 'notes/aksam.md'
        aksam_meta = dict(id='aksam', kind='note', project='kariyer',
                          facts=dict(gorusme='12 Kasım', adres='Eski adres'))
        aksam_crlf = '\ufeff' + render(aksam_meta, '').replace('\n', '\r\n')
        aksam.write_bytes(aksam_crlf.encode('utf-8'))

        gunduz = self.vault / 'notes/gunduz.md'
        gunduz_meta = dict(id='gunduz', kind='note', project='kariyer',
                           facts=dict(gorusme='12 Kasım', adres='Diğer adres'))
        gunduz_crlf = '\ufeff' + render(gunduz_meta, 'Özgün davet.\r\n').replace('\r\n', '\n').replace('\n', '\r\n')
        gunduz.write_bytes(gunduz_crlf.encode('utf-8'))

        self.cli('sync')
        self.home_edit('-->12 Kasım<!--', '-->19 Kasım<!--')
        self.home_edit('-->12 Kasım<!--', '-->22 Kasım<!--')
        self.cli('sync')

        aksam_raw = aksam.read_bytes()
        gunduz_raw = gunduz.read_bytes()
        self.assertEqual(self.values('aksam')['gorusme'], '19 Kasım')
        self.assertEqual(self.values('gunduz')['gorusme'], '22 Kasım')
        self.assertTrue(aksam_raw.startswith(b'\xef\xbb\xbf'))
        self.assertTrue(gunduz_raw.startswith(b'\xef\xbb\xbf'))
        for label, raw in (('header_only', aksam_raw), ('with_body', gunduz_raw)):
            with self.subTest(case=label):
                self.assertIn(b'\r\n', raw)
                self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
                self.assertNotIn(b'\r\r\n', raw)
        self.assertTrue(gunduz_raw.decode('utf-8').endswith('---\r\nÖzgün davet.\r\n'))
        self.assert_replay()

    def test_selections_accept_utf8_bom(self):
        from types import SimpleNamespace
        import beyin_v3_homepages as homepages
        sel = self.state / homepages.SELECTIONS
        sel.parent.mkdir(parents=True, exist_ok=True)
        payload = {'version': 1, 'pages': {'Home.md': [
            {'source': 'notes/aksam.md', 'record_id': 'aksam', 'field': 'gorusme', 'editable': True}]}}
        sel.write_bytes(('\ufeff' + json.dumps(payload)).encode('utf-8'))
        self.assertEqual(
            homepages._selections(SimpleNamespace(state=self.state)),
            {'Home.md': {('notes/aksam.md', 'aksam', 'gorusme'): True}},
        )


    def test_a_write_back_never_deletes_the_comments_of_a_hand_written_header(self):
        aksam = self.vault / 'notes/aksam.md'
        written = ('---\nid: aksam\nkind: note\n# önce Ayşe\'ye sor\nproject: kariyer\n'
                   'facts:\n  gorusme: 12 Kasım  # davette böyle yazıyor\n  adres: Eski adres\n'
                   '---\nÖzgün davet.\n')
        aksam.write_text(written, encoding='utf-8', newline='\n')
        self.cli('sync')
        self.home_edit('-->12 Kasım<!--', '-->19 Kasım<!--')
        self.home_edit('-->12 Kasım<!--', '-->22 Kasım<!--')
        self.assertEqual(self.cli('sync')['workspace_homepages']['conflicts'], [])
        now = aksam.read_text(encoding='utf-8')
        self.assertIn("# önce Ayşe'ye sor\n", now)
        self.assertIn('  gorusme: "19 Kasım"  # davette böyle yazıyor\n', now)
        self.assertEqual((self.values('aksam')['gorusme'], self.values('gunduz')['gorusme']), ('19 Kasım', '22 Kasım'))

    def test_adding_selections_never_deletes_the_comments_of_an_existing_page(self):
        page = self.vault / 'notes/elle.md'
        written = b'---\ntitle: Elle\n# bu sayfay\xc4\xb1 elle tutuyorum\nproject: kariyer\n---\nKendi metnim.\n'
        page.write_bytes(written)
        self.cli('sync')
        request = Path(self.tmp.name)/'elle.json'
        request.write_text(json.dumps(dict(source='notes/elle.md',
            expected_sha256=hashlib.sha256(written).hexdigest(), title='Elle', project='kariyer',
            selections=[dict(source='notes/gunduz.md', fields=[dict(
                field='facts.adres', label='Adres', editable=True)])])), encoding='utf-8')
        self.cli('homepage-create', '--file', str(request))
        now = page.read_text(encoding='utf-8')
        self.assertTrue(now.startswith('---\ntitle: Elle\n# bu sayfayı elle tutuyorum\nproject: kariyer\n'), now)
        self.assertIn('Kendi metnim.\n', now)


class InstalledHomepageTest(HomepageTest):
    installed = True


if __name__ == '__main__':
    unittest.main()
