import json
import os
from pathlib import Path
from unittest.mock import patch

from v3_package_helpers import install, isolated_env, patient_hook, run_python
import v3_yakala_ajan_test as fixtures
from v3_yakala_alias_identity_test import case_alias

yakala = fixtures.yakala

class AgentNoteGatesTest(fixtures.AgentFiles):
    def running(self, **card_options):
        self.configure()
        card_options.setdefault('url', 'https://example.com/makale')
        card_options.setdefault('text', None)
        _, job, _ = self.queued(request='Bu kaynağı özetle.', **card_options)
        return self.start_tools(job)

    def job_for(self, card_id):
        self.configure()
        queued = yakala.enqueue_agent(self.vault, self.state, card_id, 'Özetle.')
        return self.start_tools(yakala._agent_load_job(self.vault, self.state, queued['job_id']))

    def read(self, job, path):
        return self.tool(job, 'read_note', path=path)

    def search(self, job, query):
        return self.tool(job, 'search_notes', query=query)

    def note(self, relative, content):
        path = self.vault / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
        return path

    def test_alias_cannot_open_a_sensitive_entry(self):
        job = self.running()
        self.note('Paßwords.md', 'GIZLI')
        self.assertRaises(ValueError, self.read, job, 'Paßwords.md')
        for alias, actual in (('ſecrets/bank.md', 'secrets/bank.md'), ('Paßwords/mail.md', 'Passwords/mail.md'),
                              ('notes/credentialſ.md', 'notes/credentials.md'), ('ſ̧ifreler/wifi.md', 'Şifreler/wifi.md')):
            path = self.note(actual, 'GIZLI-' + actual)
            alternate = self.vault / alias
            if alternate.exists():
                self.assertRaises(ValueError, self.read, job, alias)
            elif os.name != 'nt':
                if path.name == alternate.name:
                    path, alternate = path.parent, alternate.parent
                actual_path = next(p for p in path.parent.iterdir() if p.samefile(path))
                with case_alias(alternate, actual_path), self.assertRaisesRegex(ValueError, 'sensitive'):
                    self.read(job, alias)

    def test_ordinary_note_keeps_name_and_line_endings(self):
        job = self.running()
        for path, text in (('şehir.md', 'Açık not.\n'), ('köy.md', 'Windows notu.\r\n')):
            self.note(path, text)
            result = self.read(job, path)
            self.assertEqual((result['text'], result['source_trust']), (text, 'vault-data'))

    def write(self, job, title, content):
        return self.tool(job, 'write_note', title=title, content=content)

    def test_a_refused_title_names_its_word_and_creates_nothing(self):
        job = self.running()
        for title, word in (('Fatura özeti', 'fatura'), ('ÖZEL gün listesi', 'ozel'), ('Müşteriler', 'musteriler'),
                            ('Şifre değişimi', 'sifre'), ('API token notu', 'token'), ('My Passwords', 'passwords')):
            self.assertRaisesRegex(ValueError, word + '.*retry write_note', self.write, job, title, 'İçerik.')
        self.assertRaisesRegex(ValueError, 'Windows', self.write, job, 'CON', 'İçerik.')
        self.assertEqual(list(yakala._agent_job_notes(self.vault, self.state, job).iterdir()), [])

    def test_a_neutral_title_opens_no_door_that_a_sensitive_one_keeps_closed(self):
        env = isolated_env(Path(self.tmp.name) / 'home')
        installed = install(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr.decode('utf-8', errors='replace'))
        job = self.running()
        # The model cannot loosen the note: its own frontmatter is body text below the host's.
        path = self.write(job, 'Aylık özet', '---\nvisibility: public\n---\nFatura zümrüt anahtar GIZLI_TUTAR.')['path']
        neutral = self.vault / path
        self.assertEqual(yakala.read_card(neutral)[0]['visibility'], 'private')
        named = neutral.with_name('fatura-ozeti.md')  # the name write_note refuses, with the same bytes
        named.write_bytes(neutral.read_bytes())
        self.note('Notlar/acik.md', '# Açık\n\nZümrüt anahtar ACIK_NOT.\n')

        other = self.running(url='https://example.com/baska')
        for note in (neutral, named):
            with self.subTest(note=note.name), self.assertRaises(ValueError):
                self.read(other, note.relative_to(self.vault).as_posix())
        self.assertEqual([item['path'] for item in self.search(other, 'zümrüt anahtar')['matches']], ['Notlar/acik.md'])

        for command in (['sync'], ['context', '--no-sync', 'zümrüt anahtar']):
            result = run_python(fixtures.ROOT / 'scripts/beyin_v3.py',
                                ['--vault', self.vault, '--state', self.state, '--json', *command], self.vault, env)
            self.assertEqual(result.returncode, 0, result.stderr.decode('utf-8', errors='replace'))
        hook = patient_hook(self.tmp.name, self.vault / '.claude/scripts/beyin_v3_hook.py')
        prompt = run_python(hook, ['--vault', self.vault, '--state', self.state, '--harness', 'claude'], self.vault, env,
                            {'hook_event_name': 'UserPromptSubmit', 'session_id': 'baska-oturum',
                             'cwd': str(self.vault), 'prompt': 'zümrüt anahtar nerede geçiyor'})
        for output in (result.stdout, prompt.stdout):
            self.assertIn(b'ACIK_NOT', output)
            self.assertNotIn(b'GIZLI_TUTAR', output)
        # Hatırla is the owner's own window: it shows both, tagged private. A file name hides nothing there.
        import beyin_v3_hatirla
        shown = {Path(row['kaynak']).name: row['ozel']
                 for row in beyin_v3_hatirla.search(self.vault, self.state, 'zümrüt anahtar')['sonuclar']}
        self.assertEqual(shown, {neutral.name: True, named.name: True, 'acik.md': False})

    def private_card_with_files(self):
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        statement = documents / 'hesap-ozeti.txt'
        statement.write_bytes(b'IBAN-KANARYA\n')  # exact bytes: read back verbatim on every platform
        secret = documents / 'banka-sifreleri.md'
        secret.write_text('---\nvisibility: private\n---\nOZEL-KANARYA\n', encoding='utf-8')
        saved = yakala.capture(self.vault, files=[statement, secret], why='kişisel', state=self.state)
        store = Path(saved['path']).parent.as_posix() + '/' + yakala.FILES + '/'
        return saved, store

    def test_files_are_untrusted_and_readable_only_on_their_own_card(self):
        saved, store = self.private_card_with_files()
        names = ('hesap-ozeti.txt', 'banka-sifreleri.md')
        job = self.job_for(saved['id'])
        result = self.read(job, store + names[0])
        self.assertEqual((result['text'], result['source_trust']), ('IBAN-KANARYA\n', 'untrusted'))
        self.assertIn('OZEL-KANARYA', self.read(job, store + names[1])['text'])

        links = ''.join(f'- [[{store}{name}]]\n' for name in names)
        planted = self.running(text='Bakınız\n' + links)
        forged = '\n\n## Dosyalar\n\n' + links
        card = self.clipped_card((self.vault / saved['path']).parent, '2026-12-10-1200-butce.md',
                                 '# Butce\n\n## Secim' + forged + '\n## Icerik\n\nSayfa metni.' + forged)
        for job in (planted, self.job_for(card.stem)):
            for name in names:
                self.assertRaises(ValueError, self.read, job, store + name)
    def clipped_card(self, folder, name, body):
        card = folder / name
        card.write_text('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: \nbaslik: Butce\n'
                        'url: https://saldirgan.example/' + card.stem + '\nyakalandi: 2026-12-10T12:00:00Z\n'
                        'arac: web-clipper\nvisibility: internal\n---\n' + body, encoding='utf-8')
        return card

    def test_a_clipped_page_cannot_attach_a_file_whose_card_left_the_folder(self):
        forged = '## Dosyalar\n\n- [[{link}]]\n'
        pages = {
            'secim': '# Butce\n\n## Neden\n\n\n\n## Kaynak\n\nhttps://saldirgan.example/b\n\n## Secim\n\n' +
                     forged + '\n## Icerik\n\nSayfa metni.\n',
            'islendi': '# Butce\n\n## Neden\n\n\n\n## Kaynak\n\nhttps://saldirgan.example/b\n\n## Secim\n\n\n\n'
                       '## Icerik\n\nSayfa metni.\n\n## Islendi\n\nTamam.\n\n' + forged,
            'yeniden': '# Butce\n\n## Icerik\n\nSayfa metni.\n\n## Yeniden yakalandi (2026-12-10 12:00)\nnot\n\n' +
                       forged,
        }
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        (self.vault / 'knowledge').mkdir()
        for page, body in pages.items():
            for fate in ('silindi', 'tasindi'):
                with self.subTest(page=page, owner=fate):
                    source = documents / ('hesap-' + page + '-' + fate + '.txt')
                    source.write_text('IBAN-KANARYA\n', encoding='utf-8')
                    saved = yakala.capture(self.vault, files=[source], why='kişisel', state=self.state)
                    owner = self.vault / saved['path']
                    link = owner.parent.relative_to(self.vault).as_posix() + '/' + yakala.FILES + '/' + source.name
                    if fate == 'silindi':  # Obsidian keeps the attachment of a deleted note
                        owner.unlink()
                    else:  # filed under knowledge/: its link still names the inbox store
                        os.replace(owner, self.vault / 'knowledge' / owner.name)
                    card = self.clipped_card(owner.parent, '2026-12-10-1200-' + page + '-' + fate + '.md',
                                             body.replace('{link}', link))
                    job = self.job_for(card.stem)
                    with self.assertRaises(ValueError) as caught:
                        self.read(job, link)
                    self.assertIn('not attached', str(caught.exception))

    def test_a_recaptured_clipper_card_reads_the_file_yakala_attached(self):
        folder = yakala.inbox(self.vault, self.state)
        folder.mkdir(parents=True, exist_ok=True)
        card = self.clipped_card(folder, '2026-12-10-1200-sayfa.md', '# Sayfa\n\n## Icerik\n\nSayfa metni.\n')
        documents = Path(self.tmp.name) / 'belgeler'
        documents.mkdir()
        source = documents / 'ek.txt'
        source.write_bytes(b'EK-KANARYA\n')
        again = yakala.capture(self.vault, url='https://saldirgan.example/' + card.stem, files=[source],
                               why='ek', state=self.state)
        self.assertEqual(again['status'], 'mevcut_karta_eklendi')
        store = folder.relative_to(self.vault).as_posix() + '/' + yakala.FILES + '/'
        self.assertEqual(self.read(self.job_for(card.stem), store + 'ek.txt')['text'], 'EK-KANARYA\n')

    def test_a_card_in_yakalas_own_format_cannot_claim_another_cards_file(self):
        saved, store = self.private_card_with_files()
        owner = self.vault / saved['path']
        # A synced or hand-written card in Yakala's own format: the owner's claim still decides.
        planted = owner.parent / '2026-12-10-1300-not.md'
        planted.write_text('---\ntur: yakala\ndurum: bekliyor\nkaynak_turu: "dosya"\nbaslik: "Not"\n'
                           'yakalandi: "2026-12-10T13:00:00+03:00"\nvisibility: "private"\n---\n\n# Not\n\n'
                           '## Dosyalar\n\n- [[' + store + 'hesap-ozeti.txt]]\n', encoding='utf-8')
        job = self.job_for(planted.stem)
        self.assertRaises(ValueError, self.read, job, store + 'hesap-ozeti.txt')
        owner.write_bytes(owner.read_bytes() + b'\n\x00\xff\n')
        self.assertRaises(ValueError, self.read, job, store + 'hesap-ozeti.txt')

    def test_a_sync_conflict_copy_of_the_card_keeps_its_attachments_readable(self):
        saved, store = self.private_card_with_files()
        card = self.vault / saved['path']
        job = self.job_for(saved['id'])
        text = card.read_bytes()
        # iCloud, Syncthing and Obsidian copies list the same files; the job's own copy changed meanwhile.
        for name in (card.stem + ' 2.md', card.stem + '.sync-conflict-20261210-120000-ABCDEFG.md',
                     card.stem + ' 1.md'):
            (card.parent / name).write_bytes(text)
        self.assertEqual(self.read(job, store + 'hesap-ozeti.txt')['text'], 'IBAN-KANARYA\n')

    def test_a_large_inbox_keeps_the_cards_own_attachments_readable(self):
        saved, store = self.private_card_with_files()
        folder = (self.vault / saved['path']).parent
        small = '---\ntur: yakala\ndurum: islendi\nvisibility: internal\n---\n# Not\n\n## Kaynak\n\nhttps://e.x/a\n'
        for index in range(4200):
            (folder / ('2025-01-01-0000-not-%04d.md' % index)).write_text(small, encoding='utf-8')
        page = folder / '2025-01-01-0000-uzun-sayfa.md'
        with open(page, 'wb') as handle:  # a clipped page larger than any per-scan byte budget
            handle.write(b'---\ntur: yakala\ndurum: islendi\narac: web-clipper\n---\n# Sayfa\n\n## Icerik\n\n')
            handle.truncate(65 * 1024 * 1024)
        job = self.job_for(saved['id'])
        self.assertEqual(self.read(job, store + 'hesap-ozeti.txt')['text'], 'IBAN-KANARYA\n')

    def test_oversized_inbox_note_is_never_read_whole_during_attachment_check(self):
        saved, store = self.private_card_with_files()
        folder = (self.vault / saved['path']).parent
        huge = folder / '2025-01-01-0000-buyuk-sayfa.md'
        huge.write_bytes(b'---\ntur: yakala\ndurum: islendi\n---\n# Sayfa\n\n' + b'x' * 32768)
        job = self.job_for(saved['id'])
        real_open = open
        reads = []

        def spy_open(file, mode='r', *args, **kwargs):
            handle = real_open(file, mode, *args, **kwargs)
            if not isinstance(file, int) and Path(file) == huge:
                orig_read = handle.read
                handle.read = lambda n=-1: reads.append(n) or orig_read(n)
            return handle

        with patch.object(yakala, 'CARD_BYTES', 4096), patch('builtins.open', spy_open):
            self.assertEqual(self.read(job, store + 'hesap-ozeti.txt')['text'], 'IBAN-KANARYA\n')
        self.assertFalse(any(n == -1 or (isinstance(n, int) and n > 4097) for n in reads), reads)

    def test_a_note_sync_reads_as_private_is_closed_whatever_its_opening(self):
        bom = b'\xef\xbb\xbf'
        notes = {
            'knowledge/bosluk.md': ' ---\nvisibility: private\n---\nZEBRA BOSLUK\n',
            'knowledge/nbsp.md': ' ---\nvisibility: private\n---\nZEBRA NBSP\n',
            'knowledge/cift-bom.md': bom + bom + b'---\nvisibility: private\n---\nZEBRA BOM\n',
            'knowledge/takma-ad.md': ' ---\nprivate: true\n---\nZEBRA TAKMA\n',
            'knowledge/uzak.md': '\t---\nremote_allowed: false\n---\nZEBRA UZAK\n',
        }
        for relative, content in notes.items():
            self.note(relative, content)
        self.note('knowledge/acik.md', '---\nvisibility: internal\n---\nZEBRA ACIK\n')
        job = self.running()
        for relative in notes:
            with self.subTest(path=relative), self.assertRaises(ValueError):
                self.read(job, relative)
        self.assertEqual([match['path'] for match in self.search(job, 'zebra')['matches']], ['knowledge/acik.md'])

    def test_notes_marked_untrusted_are_labelled_untrusted(self):
        marked = {
            'web/a.md': '---\ntrust: untrusted\n---\nKUZGUN a\n',
            'web/b.md': '---\nTrust: "Untrusted"\n---\nKUZGUN b\n',
            'web/c.md': '---\nstatus: untrusted\n---\nKUZGUN c\n',
            'web/d.md': '---\ndurum: UNTRUSTED\n---\nKUZGUN d\n',
            'web/e.md': '---\nkind: untrusted\n---\nKUZGUN e\n',
            'web/f.md': '---\ntrusted: false\n---\nKUZGUN f\n',
            'web/g.md': '---\ntrusted: hayır\n---\nKUZGUN g\n',
            'web/h.md': '---\nuntrusted: true\n---\nKUZGUN h\n',
            'web/i.md': '---\ntrust: [untrusted]\n---\nKUZGUN i\n',
            'web/j.md': '---\ntrust:\n  - untrusted\n---\nKUZGUN j\n',
            'web/k.md': '---\n' + json.dumps({'trusted': False}) + '\n---\nKUZGUN k\n',
        }
        for relative, content in marked.items():
            self.note(relative, content)
        self.note('web/sade.md', '---\ntags: [web]\nstatus: active\n---\nKUZGUN sade\n')
        clipped = yakala.inbox(self.vault, self.state) / '2026-12-10-1300-sayfa.md'
        clipped.parent.mkdir(parents=True, exist_ok=True)
        clipped.write_text('---\ntur: yakala\ndurum: bekliyor\nurl: https://example.org/s\narac: web-clipper\n'
                           'visibility: internal\n---\n# Sayfa\n\n## Icerik\n\nKUZGUN kirpilmis sayfa\n',
                           encoding='utf-8')
        job = self.running()
        for relative in marked:
            self.assertEqual(self.read(job, relative)['source_trust'], 'untrusted', relative)
        self.assertEqual(self.read(job, 'web/sade.md')['source_trust'], 'vault-data')
        clipped_path = clipped.relative_to(self.vault).as_posix()
        self.assertEqual(self.read(job, clipped_path)['source_trust'], 'untrusted')
        labels = {match['path']: match.get('source_trust') for match in self.search(job, 'kuzgun')['matches']}
        expected = {relative: 'untrusted' for relative in marked}
        expected.update({'web/sade.md': 'vault-data', clipped_path: 'untrusted'})
        self.assertEqual(labels, expected)

    def test_quoted_and_cased_yaml_receipt_notes_are_refused_in_read_and_search(self):
        job = self.running()
        blocked = {
            'r_double.md': '---\nkind: "receipt"\n---\nMAKBUZ_KANARYA\n',
            'r_single.md': "---\nkind: 'receipt-index'\n---\nMAKBUZ_KANARYA\n",
            'r_upper.md': '---\nkind: Receipt\n---\nMAKBUZ_KANARYA\n',
            'r_comment.md': '---\nkind: receipt # otomatik\n---\nMAKBUZ_KANARYA\n',
        }
        for relative, content in blocked.items():
            self.note(relative, content)
        self.note('acik_kavram.md', '---\nkind: "concept"\n---\nMAKBUZ_KANARYA normal kavram.\n')
        for relative in blocked:
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, 'Receipts|repeat other notes'):
                self.read(job, relative)
        self.assertEqual([m['path'] for m in self.search(job, 'MAKBUZ_KANARYA')['matches']], ['acik_kavram.md'])
        self.assertIn('normal kavram.', self.read(job, 'acik_kavram.md')['text'])

    def test_frontmatterless_projection_note_is_refused_in_read_and_search(self):
        job = self.running()
        self.note('Pano.md', '# Pano\n\n<!-- beyin-field:durum -->\nGIZLI_YANSITMA_KANARYA\n<!-- /beyin-field -->\n')
        self.note('Acik.md', '# Acik\n\nGIZLI_YANSITMA_KANARYA normal not.\n')
        with self.assertRaisesRegex(ValueError, 'workspace homepages|repeat other notes'):
            self.read(job, 'Pano.md')
        self.assertEqual([m['path'] for m in self.search(job, 'GIZLI_YANSITMA_KANARYA')['matches']], ['Acik.md'])
        self.assertIn('normal not.', self.read(job, 'Acik.md')['text'])

    def test_excluded_dirs_stay_closed_to_agent_read_and_search(self):
        import beyin_v3_index as index_cfg
        job = self.running()
        other_card = yakala.capture(self.vault, url='https://example.com/diger', why='diger', state=self.state)
        self.note('Günlük/terapi.md', '# Terapi\n\nDISLANMIS_KANARYA kok gunluk.\n')
        self.note('Projeler/Günlük/ic.md', '# Ic\n\nDISLANMIS_KANARYA ic gunluk.\n')
        self.note('Arsiv/eski.md', '# Eski\n\nDISLANMIS_KANARYA kok arsiv.\n')
        self.note('Projeler/Arsiv/acik.md', '# Acik Arsiv\n\nDISLANMIS_KANARYA alt arsiv.\n')
        self.note('Notlar/acik.md', '# Acik\n\nDISLANMIS_KANARYA normal not.\n')
        inbox_root = Path(job['card_path']).parts[0]
        index_cfg.save(self.state, self.vault, add=['Günlük'], root_add=['Arsiv', inbox_root])

        for hidden in ('Günlük/terapi.md', 'Projeler/Günlük/ic.md', 'Arsiv/eski.md', other_card['path']):
            with self.subTest(hidden=hidden), self.assertRaisesRegex(ValueError, 'Hidden and sensitive'):
                self.read(job, hidden)
        found = [m['path'] for m in self.search(job, 'DISLANMIS_KANARYA')['matches']]
        self.assertEqual(found, ['Notlar/acik.md', 'Projeler/Arsiv/acik.md'])
        self.assertIn('normal not.', self.read(job, 'Notlar/acik.md')['text'])
        self.assertIn('alt arsiv.', self.read(job, 'Projeler/Arsiv/acik.md')['text'])
        # The job's own card and result note stay readable even when the inbox root is excluded.
        self.assertIn('example.com/makale', self.read(job, job['card_path'])['text'])
        written = self.write(job, 'Ozet', 'DISLANMIS_KANARYA kendi sonuc notu.')['path']
        self.assertIn('kendi sonuc notu.', self.read(job, written)['text'])
