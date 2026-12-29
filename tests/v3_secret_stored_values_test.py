"""What the vault keeps when the secret filter is on: notes, tasks, receipts, metadata, facts and later
edits, and what leaves it for Jev and Ruya. All fixtures are synthetic."""
from itertools import product
import json
from pathlib import Path
import re
from re import _constants as op, _parser
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from v3_in_process import as_text, run_here
from v3_package_helpers import inherited_env

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_secrets as secrets
from beyin_v3_hook import drain_queue
from beyin_v3_jev import _safe
from beyin_v3_preferences import save
from beyin_v3_secrets import redact
from beyin_v3_sync import SyncEngine

ABANDON = 'abandon ability able about above absent absorb abstract absurd abuse access accident'.split()
# Published BIP39 test vectors; each holds an eight-letter word, which alone looks like a password.
PHRASES = ('letter advice cage absurd amount doctor acoustic avoid letter advice cage above'.split(),
           'legal winner thank year wave sausage worth useful legal winner thank yellow'.split(),
           'letter advice cage absurd amount doctor acoustic avoid letter advice cage absurd amount doctor'
           ' acoustic avoid letter always'.split())
# #76. Quoted values with a quote or a backslash: (text, a part of the value).
QUOTED = (
    ('password: "Xk9\'mQ2!vL"', "Xk9'mQ2!vL"), ("password: 'Pa\"ssword123'", 'Pa"ssword123'),
    ('password: "abc\\\\defghij"', 'abc\\\\defghij'), ('password: "it\'sasecret1"', "it'sasecret1"),
    ('{"password": "Xk9\'mQ2!vLzz"}', "Xk9'mQ2!vLzz"), ('{"password": "abc\\"defghij"}', 'abc\\"defghij'),
    ('Set password: "hunter2hunter2".', 'hunter2hunter2'),
)
# What the write filter masks whole. The same status sentence can also be a synthetic password fixture.
MUST_MASK = (
    'apiKey: `Synth3ticValue99`', 'setx API_KEY Synth3ticValue99', 'apiKey: Synth3ticValue99',
    'API_KEY=Synth3ticValue99', 'clientSecret = "Synth3ticValue99"', 'accessToken: Synth3ticValue99',
    'parola: Synth3ticValue99', 'Parola: Synth3ticValue99', 'PAROLA=Synth3ticValue99', 'şifre: Synth3ticValue99',
    'Şifre: Synth3ticValue99', 'ŞİFRE: Synth3ticValue99', 'sifre: Synth3ticValue99', 'SIFRE=Synth3ticValue99',
    'şifrem: Synth3ticValue99', 'parolası: Synth3ticValue99', '"privateKey": "Synth3ticValue99"',
    'ENCRYPTION_KEY=Synth3ticValue99', 'APP_SIGNING_KEY="Synth3ticValue99"', 'masterKey = Synth3ticValue99',
    'DB_SIFRE=Synth3ticValue99', 'Authorization: apikey Synth3ticValue99', 'Authorization: Api-Key Synth3ticValue99',
    'setx CLIENT_SECRET "Synth3ticValue99"', 'appClientSecret: Synth3ticValue99', 'Şifre: sentetikdeneme.',
    'Şifre=değiştirilmedi.', 'Şifre: "değiştirilmedi."', 'Parola: `yenilenecek.`', '"Şifre": "değiştirilmedi."',
    'DB_SIFRE: yenilenecek.', 'SIFRE:yenilenecek.', 'Şifre: Yenilenecek.', 'Şifre: yenilenecek9.',
    'Şifre: yenilenecek!', 'password: yenilenecek.', 'Şifre: yenilenecek', 'Şifre: sen\u200btetikdeneme.',
    'Şi\u200bfre: yenilenecek.', 'Şifre: değiştirilmedi.9', 'Şifre: yenilenecek.123', 'parola: zorbalikxq.',
    'şifre: zorbalikxq.', 'Parola: değişkenparola.', 'Şifre: değiştirilmedi', 'Password: unchanged.',
)
# What it keeps as written.
MUST_KEEP = (
    'Şifre değiştirme ekranı yenilendi.', 'parola politikası toplantısı yarın', 'token sayısı 4000 oldu',
    'keyboard: türkçe q', 'monkey: 3', 'passwordless giriş açıldı', 'anahtar teslim proje',
    'Şifre sıfırlama bağlantısı e-postayla gönderildi.', 'Sifre belirleme adımını kullanıcı tamamladı.',
    'Parola ekranında iki yeni seçenek var.', 'Yeni API anahtarı yalnızca test ortamında kullanılacak.',
    'Yerel ayarları açmak için kısayolu kullan.', 'Giriş yöntemi: parola veya güvenlik anahtarı.',
    'şifre: "her ay değiştirilmeli"', 'ENCRYPTION_KEY_PATH=/etc/keys/app.pem', 'clientKeyword: description',
    'The keyboard layout is Turkish Q.', 'Rotate the password every month.', 'The token count reached 4000.',
    'Set up passwordless sign-in for the demo.', 'The client key is stored in the keychain.',
    'The master key can be rotated in settings.', 'API key: `OPENAI_API_KEY` kullanılır.',
    'setx API_KEY komutunu kullan.', 'Şifre: değiştirilmedi.', 'Parola: yenilenecek.',
    'Authorization: API-Key credentials are required.', 'The configuration field clientSecret must be present.',
    'ŞİFRE: yenilenecek.', 'SIFRE: değiştirilmedi.', 'sifre: yenilenecek.', 'şifrem: değiştirilmedi.',
    'parolası: yenilenecek.', 'PAROLA: değiştirilmedi.', 'Şifre: değiştirilmiştir.',
    'The token expires in November.', 'The signing key rotates monthly.',
    'Update the encryption key after the meeting.', 'Parola değişikliği ertelendi.',
    'Şifreyi değiştirmek için ayarları aç.', 'Bir sonraki toplantıda parola konuşulacak.', 'Şifre: sıfırlanacak.',
    'Parola: güncellendi.', 'sifre: doğrulandı.', 'Parola: unchanged.',
    # Too short or too plain to be read as a secret, a known limit.
    'apiKey: abc', 'API_KEY=abc', 'clientSecret = "abc"', 'accessToken: abc', 'parola: abc', 'Parola: abc',
    'PAROLA=abc', 'şifre: abc', 'Şifre: abc', 'ŞİFRE: abc', 'sifre: abc', 'SIFRE=abc', 'şifrem: abc',
    'parolası: abc', 'parola: "synthetic pass phrase 98"', '"privateKey": "abc"', 'setx API_KEY abc',
)


class SecretCase(unittest.TestCase):
    """A fresh vault and its real local store, shared by the write and send gate tests."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()
        self.engine = SyncEngine(self.vault, self.state)
        self.store = self.engine.store
        self.addCleanup(self.store.close)


class SecretWriteTest(SecretCase):
    token = 'sk-' + ('SyntheticOnly' * 3)

    def filter_on(self):
        save(self.vault, {'secret_filter': True})

    def content(self, source):
        return (self.vault / source).read_text(encoding='utf-8')

    def note(self, name, text='Gövde.', metadata=None):
        """The stored text of a new note."""
        return self.content(self.engine.note_create(f'notes/{name}.md', text, metadata=metadata)['source'])

    def task(self, name, **metadata):
        return self.engine.task_create(f'tasks/{name}.md', 'Body.', {
            'id': name, 'title': 'Task', 'status': 'active', 'owner': 'me', **metadata})

    def edit(self, source, old, new):
        return self.engine.note_edit({'source': source, 'edits': [{'old': old, 'new': new}],
                                      'expected_sha256': self.engine.note_read(source)['sha256']})

    def assert_gone(self, words, text):
        self.assertEqual([word for word in words if word in text], [])

    def test_default_off_preserves_text(self):
        result = self.engine.note_create('notes/default.md', 'Demo '+self.token)
        self.assertEqual(result['secrets_redacted'], 0)
        self.assertIn(self.token, (self.vault/'notes/default.md').read_text())

    def test_every_write_path_is_filtered_and_counted(self):  # Stripe receipt and index, #151
        self.filter_on()
        (self.vault / 'reference.md').write_text('Synthetic reference.\n', encoding='utf-8')
        self.engine.sync()
        key = 'sk_live_' + '1'*24
        note = self.engine.note_create('notes/filtered.md', 'Demo ' + self.token)
        task = self.engine.task_create('tasks/filtered.md', 'Bearer ' + 'x'*24, {
            'id': 'filtered-task', 'title': 'Synthetic', 'status': 'active', 'owner': 'Synthetic Owner'})
        receipt = self.engine.receipt('filtered-event', f'api_key={self.token} and {key} today.',
                                      ['reference.md'], 'codex')
        for result in (note, task, receipt):
            self.assertGreaterEqual(result['redacted'], 1)
            self.assertIn('[REDACTED]', self.content(result['source']))
            self.assert_gone((self.token, key, 'x'*24), self.content(result['source']))
        self.engine.sync()
        for database in self.state.rglob('*.sqlite3*'):
            self.assert_gone((self.token.encode(), key.encode()), database.read_bytes())
        doctor = as_text(run_here(ROOT / 'scripts/beyin_v3.py', ['--vault', self.vault, '--state', self.state, 'doctor'],
                                  ROOT, inherited_env()))
        self.assertEqual(doctor.returncode, 0, doctor.stderr)
        self.assertGreaterEqual(json.loads(doctor.stdout)['secret_filter']['total'], 4)
        drain_queue(self.vault, self.state)
        hook_health = json.loads((self.state/'hook-health.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(hook_health['sync']['secrets_redacted'], 4)

    def test_a_custom_literal_is_masked_and_never_written_to_health(self):
        self.filter_on()
        literal = 'CUSTOM-SYNTHETIC-CANARY'
        (self.state/'secret-patterns.txt').write_text(literal+'\n', encoding='utf-8')
        result = self.engine.note_create('knowledge/custom.md', 'Value '+literal)
        self.assertEqual(result['secrets_redacted'], 1)
        self.assertNotIn(literal, self.content('knowledge/custom.md'))
        self.assertNotIn(literal.encode(), (self.state/'secret-filter.sqlite3').read_bytes())

    def test_what_the_write_filter_masks_and_keeps(self):
        self.filter_on()
        for text in MUST_MASK:
            with self.subTest(mask=text):
                self.assertEqual(self.engine._protect(text), ('[REDACTED]', 1))
                self.assertEqual(redact(text, self.state), ('[REDACTED]', 1))
        self.assertEqual(self.engine._protect('Parola: yenilenecek mi?'), ('[REDACTED] mi?', 1))
        for text in MUST_KEEP:
            with self.subTest(keep=text):
                self.assertEqual(self.engine._protect(text), (text, 0))

    def test_status_line_in_note_and_literal_override(self):
        save(self.vault, {'secret_filter': True})
        status = 'Şifre: değiştirilmedi.'
        body = status + '\r\nŞİFRE: Synth3ticValue99\nSon satır.\u200b'
        result = self.engine.note_create('notes/status.md', body)
        self.assertEqual(result['secrets_redacted'], 1)
        content = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn(status + '\n[REDACTED]\nSon satır.', content)
        self.assertNotIn('Synth3ticValue99', content)
        self.assertEqual(redact(status, self.state), ('[REDACTED]', 1))
        (self.state / 'secret-patterns.txt').write_text('değiştirilmedi.\n', encoding='utf-8')
        self.assertEqual(self.engine._protect(status), ('Şifre: [REDACTED]', 1))

    def test_status_exception_in_free_text_metadata_only(self):
        save(self.vault, {'secret_filter': True})
        result = self.engine.task_create('tasks/status.md', 'Body.', {
            'id': 'status-example', 'status': 'active', 'owner': 'Synthetic',
            'title': 'Şifre: değiştirilmedi.', 'facts': {'Şifre': 'değiştirilmedi.'},
        })
        self.assertEqual(result['title'], 'Şifre: değiştirilmedi.')
        self.assertEqual(result['facts'], {'Şifre': '[REDACTED]'})
        self.assertEqual(result['secrets_redacted'], 1)

    def test_a_value_below_a_secret_name_is_masked_when_it_is_written(self):
        self.filter_on()
        result = self.task('nested', facts={'wifi_sifresi': {'ev': 'Kx7mQ2vLp9', 'kat': {'alt': 'Zr4tBn8Wd3'}}, 'telefon': {'ev': 'Kx7mQ2vLp9'}})
        self.assertEqual(result['facts'], {'wifi_sifresi': {'ev': '[REDACTED]', 'kat': {'alt': '[REDACTED]'}},
                                           'telefon': {'ev': 'Kx7mQ2vLp9'}})
        about = {'parola': {'son_degisim': '2026-12-29', 'sorumlu': 'mehmet.kaya', 'uzunluk': 12}}
        self.assertEqual(self.task('about', facts=about)['facts'], about)

    def test_structural_fields_keep_their_value(self):
        self.filter_on()
        result = self.task('sk-quarterly-planning-review', title='Setup postgres://admin:dbpass123@host:5432/db',
                           next_action='token=mysecrettokenval123',
                           facts={'password': 'hunter2hunter2', 'environment': 'production'})
        self.assertGreaterEqual(result['secrets_redacted'], 3)
        self.assertEqual(result['id'], 'sk-quarterly-planning-review')
        content = self.content(result['source'])
        self.assert_gone(('dbpass123', 'mysecrettokenval123', 'hunter2hunter2'), content)
        self.assertIn('sk-quarterly-planning-review', content)
        # A second id of the same shape does not collide with the first.
        self.assertEqual(self.task('sk-second-planning-review')['id'], 'sk-second-planning-review')
        content = self.note('superseding', metadata={
            'id': 'sk-note-record', 'title': 'Note superseding sk-quarterly-planning-review',
            'supersedes': ['sk-quarterly-planning-review']})
        self.assertIn('sk-quarterly-planning-review', content)
        self.assertIn('sk-note-record', content)
        updated = self.engine.update_task('sk-quarterly-planning-review', 1, {
            'next_action': 'password=updatedsecretpass123', 'facts': {'api_key': 'newkeytokenval123'},
            'supersedes': ['sk-second-planning-review']})
        self.assertGreaterEqual(updated['secrets_redacted'], 2)
        content = self.content(result['source'])
        self.assert_gone(('updatedsecretpass123', 'newkeytokenval123'), content)
        self.assertIn('sk-second-planning-review', content)

    def test_quoted_secrets_never_reach_note_or_task_files(self):
        self.filter_on()
        for number, (text, secret) in enumerate(QUOTED):
            with self.subTest(text=text):
                note = self.engine.note_create(f'notes/planted-{number}.md', 'Body ' + text, {'title': 'Note ' + text})
                task = self.task(f'planted-{number}', next_action=text)
                self.assertGreaterEqual(note['secrets_redacted'], 2)
                self.assertGreaterEqual(task['secrets_redacted'], 1)
                for result in (note, task):
                    self.assertNotIn(re.split(r'[\'"\\]', secret)[-1], self.content(result['source']))

    def test_facts_are_masked_by_their_name(self):
        self.filter_on()
        facts = {'password': 'şifre12345', 'token': "Xk9'mQ2!vL", 'secret': 'abc\\defghij',
                 'passwd': 'hunter2hunter2', 'api_key': [['güvenlik2026']], 'environment': 'production'}
        result = self.task('tr-task', facts=facts)
        self.assertEqual(result['facts'], dict({key: '[REDACTED]' for key in facts},
                                               api_key=[['[REDACTED]']], environment='production'))
        self.assertGreaterEqual(result['secrets_redacted'], 5)
        content = self.content(result['source'])
        self.assert_gone(('ifre12345', 'mQ2!vL', 'defghij', 'hunter2hunter2', 'venlik2026'), content)
        self.assertIn('production', content)
        updated = self.engine.update_task('tr-task', 1, {
            'facts': {'password': 'güçlüParola99', 'token': "it'sasecret1"},
            'next_action': 'password: "Pa\\"ssword123"'})
        self.assertEqual(updated['facts'], {'password': '[REDACTED]', 'token': '[REDACTED]'})
        self.assertGreaterEqual(updated['secrets_redacted'], 3)
        self.assert_gone(('Parola99', 'sasecret1', 'ssword123'), self.content(result['source']))

    def test_every_field_a_writer_fills_is_masked(self):
        self.filter_on()
        token, value = 'ghp_' + 'B' * 36, 'Xy7kL9am2pQ4zR8w'
        metadata = {'summary': f'Anahtar {token}', 'tags': ['plan', token], 'aliases': [token], 'owner': token,
                    'baglanti': {'adres': f'https://x.example/?access_token={token}', 'notlar': [[token], {'k': token}]},
                    'api_key': 'Synth3ticValue99', 'description': 'Parola: gerekli', 'sira': 3, 'taslak': True}
        content = self.note('ust-bilgi', metadata=metadata)
        self.assert_gone((token, 'Synth3ticValue99'), content)
        for kept in ('Anahtar', 'plan', 'Parola: gerekli', '"sira": 3', '"taslak": true'):
            self.assertIn(kept, content)
        content = self.content(self.task('sahip-1', owner=token, project='atlas')['source'])
        self.assertNotIn(token, content)
        self.assertIn('atlas', content)
        # A field name that completes the secret in its value.
        content = self.note('baslik', metadata={
            'headers': {'Authorization': f'Token {value}'}, 'Authorization': f'ApiKey {value}',
            'source': f'https://x.example/?access_token={value}', 'description': 'Parola: gerekli'})
        self.assertNotIn(value, content)
        self.assertIn('https://x.example/', content)
        self.assertIn('Parola: gerekli', content)

    def test_completion_criterion_is_masked_like_other_free_text(self):
        self.filter_on()
        created = self.task('strict-task', completion_contract='strict',
                            completion_criterion='Deploy with token=abcdefghijkl')
        self.assertEqual(created['completion_criterion'], 'Deploy with [REDACTED]')
        updated = self.engine.update_task('strict-task', 1, {'completion_criterion': 'Rotate '+self.token})
        self.assertGreaterEqual(updated['secrets_redacted'], 1)
        self.assertEqual(updated['completion_criterion'], 'Rotate [REDACTED]')
        self.assert_gone(('abcdefghijkl', self.token), self.content(created['source']))

    def test_a_word_list_in_a_note_header_is_not_a_recovery_phrase(self):
        self.filter_on()
        words = 'music art garden history school travel science sport kitchen coffee family winter river city'.split()
        keys = 'müzik sanat bahçe tarih okul gezi bilim spor mutfak kahve aile kış nehir şehir'.split()
        for name, metadata in (('harita', {'kelimeler': dict(zip(keys, words))}),
                               ('satirlar', {'kelimeler': [{key: word} for key, word in zip(keys, words)]}),
                               ('seviye', {'words': [{'word': word, 'level': n % 3 + 1} for n, word in enumerate(words)]}),
                               ('puan', {'tags': words[:7], 'yil': 2024, 'puan': 4, 'konular': words[7:]}),
                               ('etiketler', {'tags': words[:7], 'yil': 2024, 'aliases': words[7:]})):
            with self.subTest(name=name):
                result = self.engine.note_create(f'notes/{name}.md', 'Gövde.', metadata=metadata)
                self.assertEqual(result['secrets_redacted'], 0)
                content = self.content(result['source'])
                self.assertEqual([word for word in words if word not in content], [])

    def test_a_recovery_phrase_in_a_note_header_is_masked(self):
        self.filter_on()
        words = ABANDON
        rows = [{'no': no + 1, 'kelime': words[no]} for half in range(6) for no in (half, half + 6)]
        for name, header in (
                ('liste', {'seed phrase': words}),
                # Numbered, in any order.
                ('kart', {'puanlar': list(range(1, 13)), 'kart': rows}),
                ('dolgu', {'kart': [{**row, 'no': f'{row["no"]:04d}'} for row in rows]}),
                ('anahtar', {'kart': {f'kart2_{row["no"]}': {'kelime': row['kelime']} for row in rows}}),
                ('kelimeler', {f'kelime{number}': word for number, word in enumerate(PHRASES[1], 1)}),
                # Laid out in columns.
                ('iki', {'type': 'note', 'kart': [[words[n], words[n + 6]] for n in range(6)], 'proje': 'home'}),
                ('uc', {'type': 'note', 'kart': [[words[n], words[n + 4], words[n + 8]] for n in range(4)],
                        'proje': 'home'}),
                ('yan', {'type': 'note', 'kart': [{'sol': words[n], 'sag': words[n + 6]} for n in range(6)],
                         'proje': 'home'})):
            with self.subTest(name=name):
                phrase = PHRASES[1] if name == 'kelimeler' else words
                self.assert_gone([f'"{word}"' for word in phrase], self.note(name, metadata=header))

    def test_a_receipt_an_earlier_release_stored_can_be_sent_again(self):
        self.engine.note_create('notes/el.md', 'Gövde.')
        summary = 'npm ayarı //registry.npmjs.org/:_authToken=Zq7Xw9Kt2Lm4Pq8R yapıldı'
        links = ['https://ornek.example/x?_csrfToken=Zq7Xw9Kt2Lm4Pq8R']
        send = lambda text, links, id='eski': self.engine.receipt(id, text, ['notes/el.md'], 'claude', links=links)
        # Neither rule existed there: the text and the address were stored as given.
        with patch.object(SyncEngine, '_links', lambda self, links, stored=False: links):
            send(summary, links)
        save(self.vault, {'secret_filter': True})
        stored = {path: path.read_bytes() for path in (self.vault / 'receipts').glob('*.md')}
        self.assertEqual(send(summary, links)['secrets_redacted'], 0)
        self.assertEqual({path: path.read_bytes() for path in (self.vault / 'receipts').glob('*.md')}, stored)
        with self.assertRaisesRegex(ValueError, 'collision'):
            send(summary + ' başka', links)
        with self.assertRaisesRegex(ValueError, 'link contains a secret'):
            send('temiz', links, 'yeni')
        # The person deleted the file: nothing brings the secret back.
        for path in stored:
            path.unlink()
        with self.assertRaises(ValueError):
            send(summary, links)
        self.assertEqual(list((self.vault / 'receipts').glob('*.md')), [])

    def test_a_receipt_accepted_with_a_token_like_link_still_syncs(self):
        # 3.33.0 did not read `_csrfToken=` as a secret. The receipt cannot be edited, so it must not
        # keep every sync degraded, or be missing from the index of the next device.
        self.note('n')
        link = 'https://example.com/sayfa?_csrfToken=Zq7Xw9Kt2Lm4'
        source = self.vault / self.engine.receipt('olay-1', 'Sayfa incelendi.', ['notes/n.md'], 'claude',
                                                  links=['https://example.com/sayfa'])['source']
        source.write_text(source.read_text(encoding='utf-8').replace('https://example.com/sayfa', link), encoding='utf-8')
        other = SyncEngine(self.vault, self.state.with_name('ikinci-cihaz'))
        for _ in range(2):
            result = other.sync()
            self.assertEqual((result['status'], result['warnings']), ('succeeded', []))
        with other.store._connect() as db:
            self.assertEqual([json.loads(row[0])['links'] for row in db.execute('SELECT payload FROM receipts')], [[link]])
        with self.assertRaisesRegex(ValueError, 'link contains a secret'):  # a new one is still refused
            self.engine.receipt('olay-2', 'Sayfa incelendi.', ['notes/n.md'], 'claude', links=[link])

    def test_a_masked_field_does_not_lock_the_note_against_later_edits(self):
        self.filter_on()
        content = self.note('kilit', 'Eski satır.', {'wifi_parolası': 'Synth3ticValue99'})
        self.assertIn('"wifi_parolası": "[REDACTED]"', content)
        self.edit('notes/kilit.md', 'Eski satır.', 'Yeni satır.')
        self.assertIn('Yeni satır.', self.content('notes/kilit.md'))
        with self.assertRaises(ValueError):
            self.edit('notes/kilit.md', 'Yeni satır.', 'parola: Synth3ticValue77')

    def test_a_masked_value_with_marks_around_it_is_not_masked_again(self):
        self.filter_on()
        lines = ('Şifre: [REDACTED].', '(şifre: [REDACTED])', 'Şifre: **[REDACTED]**', 'Şifre: `[REDACTED]`…',
                 'api_key=[REDACTED]!')
        for line in lines:
            with self.subTest(line=line):
                self.assertEqual(redact(line, self.state), (line, 0))
        for index, line in enumerate(lines):
            with self.subTest(edited=line):
                self.note(f'maskeli-{index}', line + '\nEski satır.\n')
                self.edit(f'notes/maskeli-{index}.md', 'Eski', 'Yeni')
                self.assertIn(line + '\nYeni satır.', self.content(f'notes/maskeli-{index}.md'))
        # What is glued to the mask, or fills a field on a line written with an escaped break, is masked.
        for text in ('Şifre: [REDACTED]Synth3ticValue99', 'Şifre: Synth3ticValue99[REDACTED]',
                     'Şifre: [REDACTED].Synth3ticValue99', '"şifre: [REDACTED]\\nparola:Synth3ticValue99"',
                     'parola: [REDACTED]\\nPGPASSWORD=galatasaray'):
            with self.subTest(text=text):
                shown, count = redact(text, self.state)
                self.assertEqual(count, 1)
                self.assertNotRegex(shown, 'Synth3ticValue99|galatasaray')
        chain = 'password:[REDACTED]\\n' * 300
        self.assertEqual(redact(chain, self.state), (chain, 0))

    def masked(self, metadata):
        self.engine.secret_policy = 'mask'
        protected, count = self.engine._protect_metadata(metadata)
        self.assertGreater(count, 0)
        return json.dumps(protected, ensure_ascii=False)

    def test_many_phrases_in_one_value_are_read_in_one_pass(self):
        phrase = 'legal winner thank year wave sausage worth useful legal winner thank yellow. 1x! '
        start = time.perf_counter()
        masked = self.masked({'summary': [phrase * 6000, 'b']})
        self.assertLess(time.perf_counter() - start, 6)
        self.assertNotIn('sausage', masked)

    def test_a_mask_in_an_open_quote_hides_no_rest_of_the_value(self):
        self.assertNotIn('uRRnMr', self.masked({'facts': {'mnemonic': 'session_token : "[REDACTED] uRRnMr"'}}))

    def test_a_recovery_phrase_under_a_secret_name_is_masked_whole(self):
        for name in ('mnemonic', 'walletMnemonic', 'seed_phrase', '_walletMnemonic', '_authToken'):
            for words in PHRASES:
                for value in (list(words), {str(i): word for i, word in enumerate(words, 1)},
                              [' '.join(words[:5]), ' '.join(words[5:])]):
                    for metadata in ({'facts': {name: value}}, {name: value}):
                        with self.subTest(name=name, words=len(words), shape=type(value).__name__):
                            text = self.masked(metadata)
                            self.assertEqual([word for word in words if f'"{word}"' in text or f'{word} ' in text], [])
        self.assertIn('sera notu', self.masked({'facts': {'mnemonic': PHRASES[0], 'aciklama': 'sera notu'}}))
        # Masking the first phrase brings the word `cüzdan` close to the second, which is masked for that label only.
        near = {'not': 'cüzdan ' + ', '.join(PHRASES[1] + PHRASES[0]) + ' && toplantı', '_mySecret':
                'movie suffer cereal aim blade group twelve mosquito inner guilt advance foot scare horse inject'.split()}
        text = self.masked({'facts': near})
        self.assertEqual([word for word in near['_mySecret'] if f'"{word}"' in text], [])

    def test_a_named_value_is_not_settled_by_a_rule_that_masks_a_part_of_it(self):
        rest = 'Authorization: Bearer Kz77bba5ypkeumr'
        text = self.masked({'facts': {'parola': f'"_authToken": "Qw94cym51czzd0" ; {rest}\n'}})
        self.assertNotIn('Kz77bba5ypkeumr', text)
        # Fourteen words of this value read as a phrase of their own; the rest belongs to the phrase around it.
        words = ('million deliver super match town', 'depart grain speak parade avoid chef napkin rare finger tissue elbow '
                 'pole fun margin library weekend negative iron cave')
        text = self.masked({'facts': {'mnemonic': list(words)}})
        self.assertEqual([word for word in ' '.join(words).split() if word in text], [])

    def test_jev_does_not_send_a_card_with_a_secret(self):
        # JSON escapes a line break, so a key at the start of a later line needs the raw text as well.
        statements = ['Setup notes\npassword: hunter2hunter2', 'Deploy\ttoken=abcdefghijkl',
                      'Windows notes\r\nsecret=abcdefghijkl', 'Kurulum\npassword: şifre12345']
        statements += ['Notes\n' + text for text, _ in QUOTED]
        statements += [json.dumps({'text': 'config: {"api_key": "synthetic_key_123456"}'})]
        for statement in statements:
            for card in (dict(id='c', title='t', statement=statement, scope='s', domains=['d']),
                         dict(id='c', title=statement, statement='clean', scope='s', domains=['d'])):
                with self.subTest(statement=statement, title=card['title']), self.assertRaisesRegex(
                        ValueError, '^advisor_sensitive_input$'):
                    _safe(self.store, ['query', [card]])
        clean = dict(id='c', title='t', statement='Setup notes\nrotate the password monthly', scope='s', domains=['d'])
        self.assertIsNone(_safe(self.store, ['query', [clean]]))

    def test_a_number_under_a_secrets_name_is_masked_and_refused(self):
        from beyin_v3_sync import OutsideSecretRefused
        save(self.vault, {'secret_filter': True})
        counts = {'port': 8080, 'telefon': 5321234567, 'oran': 0.75, 'toplam_token': 12500000, 'max_tokens': [12500000],
                  'sifre_tarihi': 20261220, 'parola': None, 'sifre': True}
        payload = {'modem_sifre': 12345678, 'facts': {'api_key': 987654321, 'wifi': {'parola': [112233445]}, **counts}}
        protected, redacted = self.engine._protect_metadata(payload)
        self.assertEqual(protected, {'modem_sifre': '[REDACTED]', 'facts': {
            'api_key': '[REDACTED]', 'wifi': {'parola': ['[REDACTED]']}, **counts}})
        self.assertEqual(redacted, 3)
        self.engine.secret_policy = 'refuse'
        with self.assertRaises(OutsideSecretRefused):
            self.engine._protect_metadata(payload)
        self.assertEqual(self.engine._protect_metadata({'facts': counts}), ({'facts': counts}, 0))


def _spellings(kind, value):
    """What one item can match, casefolded, when that is only a few fixed spellings. Otherwise None."""
    if kind is op.LITERAL:
        return [chr(value).casefold()]
    if kind is op.IN and len(value) < 9 and all(what is op.LITERAL for what, _ in value):
        return [chr(letter).casefold() for _, letter in value]
    if kind is op.BRANCH and len(value[1]) < 9:
        parts = [[_spellings(*item) for item in part] for part in value[1]]
        if all(choice and len(part) < 9 for part in parts for choice in part):
            return [''.join(letters) for part in parts for letters in product(*part)]
    return None


def _holds_word(items, words):
    """Whether whatever `items` match holds one of `words`. False when that cannot be shown."""
    runs = {''}
    for kind, value in items:
        choices = _spellings(kind, value)
        if choices is not None:
            runs = {(run + choice)[-40:] for run in runs for choice in choices}
            runs = {run for run in runs if not any(word in run for word in words)}
            if not runs:
                return True
            continue
        inside = (value[-1] if kind is op.SUBPATTERN else value if kind is op.ATOMIC_GROUP else value[1] if kind is op.ASSERT
                  else value[2] if kind in (op.MAX_REPEAT, op.MIN_REPEAT) and value[0] else None)
        if (inside is not None and _holds_word(inside, words)
                or kind is op.BRANCH and all(_holds_word(part, words) for part in value[1])):
            return True
        if kind not in (op.ASSERT, op.ASSERT_NOT, op.AT):
            runs = {''}
    return False


class SecretNeedsTest(unittest.TestCase):
    def test_every_match_of_a_skipped_rule_holds_its_word(self):
        rules = {rule for rule in (*secrets.BUILTIN_PATTERNS, *secrets._PROVIDER_TOKEN_PATTERNS) if rule in secrets._NEEDS}
        self.assertGreater(len(rules), 80)
        for rule, words in secrets._NEEDS.items():
            with self.subTest(rule.pattern[:70], words=words):
                checked = secrets._APP_PASSWORD_LABEL if rule is secrets._APP_PASSWORD else rule
                self.assertTrue(_holds_word(_parser.parse(checked.pattern, checked.flags & ~re.UNICODE), words))
                self.assertFalse(checked.flags & re.IGNORECASE and any('i' in word for word in words))
                self.assertFalse(any(word in 'redacted' or set(word) & set('[]') for word in words))

    def test_ignoring_case_means_the_same_to_a_rule_and_to_the_word_check(self):
        letters = sorted(set(''.join(word for words in secrets._NEEDS.values() for word in words)) - {'i'})
        for letter in letters:
            same = re.compile('(?i)' + re.escape(letter)).findall(''.join(map(chr, range(0x110000))))
            self.assertEqual({other.casefold() for other in same}, {letter})

    def test_a_plain_note_is_not_searched_for_labels_and_tokens(self):
        with tempfile.TemporaryDirectory() as state, patch.object(
                secrets, '_secret_spans', wraps=secrets._secret_spans) as searched:
            text = 'Bugün %40 indirim konuşuldu, karar yarına kaldı.'
            self.assertEqual(secrets.redact(text, state), (text, 0))
            self.assertLess(searched.call_count, 20)
            self.assertNotIn(secrets._BELOW_LABEL, [call.args[0] for call in searched.call_args_list])


class SecretLiteralOverlapTest(unittest.TestCase):
    def test_shorter_prefix_literal_does_not_leak_longer_literal_suffix(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            out, count = secrets.redact("key is acme_token_prod_998877 and acme_token", state)
            self.assertEqual(out, "key is [REDACTED] and [REDACTED]")
            self.assertEqual(count, 2)
            self.assertNotIn("998877", out)

    def test_overlapping_custom_literals_merge_without_leaking_tail(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "secret_1234\n1234_prod_99\n",
                encoding="utf-8",
            )
            out, count = secrets.redact("value=secret_1234_prod_99 end", state)
            self.assertEqual(out, "value=[REDACTED] end")
            self.assertEqual(count, 1)
            self.assertNotIn("prod_99", out)

    def test_overlapping_literals_with_invisible_chars_and_adjacent_builtin_secret(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            text = "val acme\u200b_token_prod_998877&nbsp;api_key=Zq7Xw9Kt2Lm4Np8R"
            out, count = secrets.redact(text, state)
            self.assertNotIn("998877", out)
            self.assertNotIn("Zq7Xw9Kt2Lm4Np8R", out)
            self.assertGreaterEqual(count, 2)

    def test_a_value_that_repeats_itself_and_a_line_copied_from_an_answer_stay_masked(self):
        for listed, text, shown in (("k6Sxk6Sx\nMYjk6Sx", "MYjk6Sxk6Sxk6Sx.", "[REDACTED]."),
                                    ("Gülşen\n[REDACTED] Yılmaz", "Gülşen Yılmaz geldi", "[REDACTED] geldi")):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as state:
                (Path(state) / "secret-patterns.txt").write_text(listed, encoding="utf-8")
                self.assertEqual(secrets.redact(text, state)[0], shown)

    def test_plain_turkish_prose_untouched_with_custom_literals(self):
        with tempfile.TemporaryDirectory() as state:
            (Path(state) / "secret-patterns.txt").write_text(
                "acme_token\nacme_token_prod_998877\n",
                encoding="utf-8",
            )
            prose = "Toplantı notlarını güncelledik; şifresini değiştirdik ve yeni anahtarları kasaya aldık."
            out, count = secrets.redact(prose, state)
            self.assertEqual(out, prose)
            self.assertEqual(count, 0)


if __name__ == '__main__':
    unittest.main()
