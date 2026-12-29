"""#299: a file card reads only what was captured into its own `dosyalar/`."""
import json
import os
import unicodedata
import unittest

from v3_yakala_helpers import NO_TOOLS, YakalaCase, yakala

class FileCardFolderTest(YakalaCase):
    def setUp(self):
        super().setUp()
        kasa = self.vault / '🔐 Kasa'
        kasa.mkdir()
        (kasa / 'Şifreler.md').write_text('KASA-SIFRESI-1234', encoding='utf-8')
        plugin = self.vault / '.obsidian/plugins/ornek'
        plugin.mkdir(parents=True)
        (plugin / 'data.json').write_text('{"token": "EKLENTI-ANAHTARI"}', encoding='utf-8')
        (self.vault / 'Müşteri.md').write_text('MUSTERI-NOTU', encoding='utf-8')
        self.new = yakala.capture(self.vault, files=[self.file('Toplantı özeti.txt', 'Bu dosya açıkça yakalandı.')])
        self.card = yakala.find_card(self.vault, self.new['id'])

    def relink(self, link):
        self.edit(self.card['path'], '## Dosyalar\n\n- [[' + link + ']]\n')
        self.card = yakala.find_card(self.vault, self.new['id'])

    def assert_refused(self, link):
        self.relink(link)
        with self.assertRaisesRegex(ValueError, 'kartin dosyalar klasorunde degil'):
            yakala.extract(self.vault, self.card, NO_TOOLS)

    def test_captured_file_is_read_and_other_vault_files_are_refused(self):
        self.assertIn('açıkça yakalandı', yakala.extract(self.vault, self.card, NO_TOOLS)[0])
        inbox = yakala.inbox(self.vault).relative_to(self.vault).as_posix()
        (yakala.inbox(self.vault) / 'baska-kart-notu.md').write_text('KOMSU-KART', encoding='utf-8')
        for link in ('🔐 Kasa/Şifreler.md', '.obsidian/plugins/ornek/data.json', 'Müşteri.md',
                     inbox + '/baska-kart-notu.md'):
            with self.subTest(link=link):
                self.assert_refused(link)
                self.assertEqual(self.isle(self.new['id'], retry=True)[0]['durum'], 'hata')
                self.assertEqual(list(yakala.inbox(self.vault).glob('.ham/*.md')), [])

    def test_link_spelling_does_not_decide_the_folder(self):
        link = (yakala.inbox(self.vault) / yakala.FILES / 'Toplantı özeti.txt').relative_to(self.vault).as_posix()
        for variant in (unicodedata.normalize('NFD', link), link.replace('dosyalar', 'DOSYALAR')):
            if not (self.vault / variant).is_file():
                continue  # this file system keeps the spellings apart: the link names no file here
            self.relink(variant)
            with self.subTest(variant=variant):
                self.assertIn('açıkça yakalandı', yakala.extract(self.vault, self.card, NO_TOOLS)[0])

    def test_dosyalar_linked_elsewhere_in_the_vault_is_refused(self):
        files = yakala.inbox(self.vault) / yakala.FILES
        files.rename(files.with_name('eski-dosyalar'))
        self.link(files, self.vault / '🔐 Kasa', folder=True)
        self.assert_refused(files.relative_to(self.vault).as_posix() + '/Şifreler.md')

    @unittest.skipUnless(os.name == 'nt', 'junction is Windows only')
    def test_windows_junction_for_dosyalar_is_refused(self):
        import _winapi
        files = yakala.inbox(self.vault) / yakala.FILES
        files.rename(files.with_name('eski-dosyalar'))
        _winapi.CreateJunction(str(self.vault / '🔐 Kasa'), str(files))
        self.addCleanup(os.rmdir, files)
        self.assert_refused(files.relative_to(self.vault).as_posix() + '/Şifreler.md')


class CapturedMarkdownIndexTest(YakalaCase):
    def test_the_copy_of_a_captured_note_is_not_indexed_beside_its_private_card(self):
        from beyin_v3_sync import SyncEngine
        own = self.vault / 'notes/dosyalar/liste.md'  # the person's own folder of that name stays in
        own.parent.mkdir(parents=True)
        own.write_text('Zirkon listem.\n', encoding='utf-8')
        (own.parent / '.gitignore').write_bytes(b'*\n')  # kept out of Git by the person, as Yakala does
        (own.parents[1] / 'plan.md').write_text('---\ntur: plan\n---\nPlan.\n', encoding='utf-8')
        engine = SyncEngine(self.vault, self.state)
        self.addCleanup(engine.store.close)
        for name in ('Yakala', 'Gelenler'):  # the second is named with `kur --klasor`
            (self.vault / name).mkdir()
            (self.state / yakala.STATE_FILE).write_text(json.dumps({'klasor': name}), encoding='utf-8')
            saved = yakala.capture(self.vault, files=[self.file('Tahlil.md', '# Tahlil\n\nZirkon sonucu.\n')], state=self.state)
            self.assertTrue((self.vault / name / 'dosyalar/Tahlil.md').is_file())
            self.assertEqual(yakala.find_card(self.vault, saved['id'], self.state)['meta']['visibility'], 'private')
            engine.sync()
            with self.subTest(inbox=name):
                found = engine.store.retrieve('zirkon', explicit=True)['records']
                self.assertEqual([item['source'] for item in found], ['notes/dosyalar/liste.md'])

    def test_reports_leave_out_the_copy_of_a_captured_note(self):
        from beyin_v3_audit import audit_memory
        from beyin_v3_hygiene import cap_scan
        from beyin_v3_lint import generate_moc, lint_vault
        words = 'Kolesterol ferritin tiroid hemoglobin trigliserit sonucu. [[Zirkon]]\n'
        own = self.vault / 'notes/dosyalar/liste.md'  # the person's own folder of that name stays in
        own.parent.mkdir(parents=True)
        own.write_text('# Listem\n\n' + words, encoding='utf-8')
        self.state.mkdir(exist_ok=True)
        inboxes = ('Yakala', 'Gelenler')  # the second is named with `kur --klasor`
        for name in inboxes:
            (self.vault / name).mkdir()
            (self.state / yakala.STATE_FILE).write_text(json.dumps({'klasor': name}), encoding='utf-8')
            yakala.capture(self.vault, files=[self.file('Tahlil.md', f'# {name}\n\n' + words)], state=self.state)
            self.assertTrue((self.vault / name / 'dosyalar/Tahlil.md').is_file())
            with self.subTest(inbox=name), self.assertRaisesRegex(ValueError, 'target is private'):
                audit_memory(self.vault, self.state, f'{name}/dosyalar/Tahlil.md')
        reports = {'lint': lint_vault(self.vault, state=self.state), 'cap': cap_scan(self.vault, 3, state=self.state),
                   'audit': audit_memory(self.vault, self.state, threshold=0.1, min_shared=1)}
        for name, report in reports.items():
            with self.subTest(report=name):
                self.assertNotIn('Tahlil', json.dumps(report, ensure_ascii=False))
        self.assertEqual([row['source'] for row in reports['lint']['broken_links']], ['notes/dosyalar/liste.md'])
        self.assertIn('notes/dosyalar/liste.md', [row['file'] for row in reports['cap']['over']])
        for name in ('notes', *inboxes):
            generate_moc(self.vault, name)
            with self.subTest(moc=name):
                listed = (self.vault / name / 'MOC.md').read_text(encoding='utf-8')
                self.assertEqual('dosyalar/' in listed, name == 'notes', listed)
