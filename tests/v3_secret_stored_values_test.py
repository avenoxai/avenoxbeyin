"""What the vault keeps when the secret filter is on: notes, tasks, receipts, metadata, facts and later
edits, and what leaves it for Jev and Ruya. All fixtures are synthetic."""
from itertools import product
import base64
import json
from pathlib import Path
import re
from re import _constants as op, _parser
import sys
import random
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from v3_in_process import as_text, install_here, run_here
from v3_package_helpers import inherited_env, isolated_env, run_python

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3_secrets as secrets
from beyin_v3_hook import drain_queue
from beyin_v3_jev import _safe
from beyin_v3_preferences import save
import beyin_v3_jev as advisor
from beyin_v3_secrets import redact, secret_field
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

    def test_task_update_masks_body_and_metadata_together(self):
        self.filter_on()
        self.task('body-task')
        result = self.engine.update_task('body-task', 1, {'text': 'Body ' + self.token, 'title': self.token})
        self.assertEqual(result['text'], 'Body [REDACTED]\n')
        self.assertEqual(result['secrets_redacted'], 2)
        self.assertNotIn(self.token, self.content(result['source']))

    def test_task_update_does_not_mask_a_secret_already_in_the_body(self):
        source = 'tasks/old.md'
        self.engine.task_create(source, 'Body ' + self.token, {'id': 'old', 'status': 'active', 'owner': 'me'})
        before = self.content(source)
        self.filter_on()
        for body in ('Body ' + self.token + '\nNew line', 'Key (' + self.token + ').'):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
                    self.engine.update_task('old', 1, {'text': body, 'status': 'done'})
                self.assertEqual(self.content(source), before)
        fresh = 'sk-' + 'AnotherSynthetic' * 3
        updated = self.engine.update_task('old', 1, {'text': 'Key (' + fresh + ').'})
        self.assertEqual((updated['revision'], updated['text']), (2, 'Key ([REDACTED]).\n'))

    def test_task_update_keeps_a_custom_secret_when_its_quotes_change(self):
        source = 'tasks/literal.md'
        value = 'blue.orchard-1234'
        self.engine.task_create(source, f'Value: "{value}"', {'id': 'literal', 'status': 'active', 'owner': 'me'})
        before = self.content(source)
        (self.state / 'secret-patterns.txt').write_text(value + '\n', encoding='utf-8')
        self.filter_on()
        with self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
            self.engine.update_task('literal', 1, {'text': f'Value: [{value}]'})
        self.assertEqual(self.content(source), before)

    def test_task_update_checks_the_value_inside_a_masked_assignment(self):
        source = 'tasks/label.md'
        self.engine.task_create(source, 'token=' + self.token, {'id': 'label', 'status': 'active', 'owner': 'me'})
        before = self.content(source)
        self.filter_on()
        with self.assertRaisesRegex(ValueError, 'secret_filter rejected'):
            self.engine.update_task('label', 1, {'text': f'Key ({self.token}).'})
        self.assertEqual(self.content(source), before)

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

    def test_a_count_file_left_empty_by_a_full_disk_counts_as_none(self):
        import beyin_v3_secret_health as secret_health
        (self.state / 'secret-filter.sqlite3').write_bytes(b'')
        self.assertEqual(secret_health.health(self.state), {'total': 0, 'last_count': 0, 'last_at': None})
        secret_health.record(self.state, 2)
        self.assertEqual(secret_health.health(self.state)['total'], 2)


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


class SecretNeedsTest(SecretCase):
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
        with patch.object(secrets, '_secret_spans', wraps=secrets._secret_spans) as searched:
            text = 'Bugün %40 indirim konuşuldu, karar yarına kaldı.'
            self.assertEqual(secrets.redact(text, self.state), (text, 0))
            self.assertLess(searched.call_count, 20)
            self.assertNotIn(secrets._BELOW_LABEL, [call.args[0] for call in searched.call_args_list])


class SecretLiteralOverlapTest(SecretCase):
    def test_overlapping_and_repeated_custom_literals(self):
        for listed, text, expected, min_count in (
            ("acme_token\nacme_token_prod_998877\n", "key is acme_token_prod_998877 and acme_token",
             "key is [REDACTED] and [REDACTED]", 2),
            ("secret_1234\n1234_prod_99\n", "value=secret_1234_prod_99 end", "value=[REDACTED] end", 1),
            ("k6Sxk6Sx\nMYjk6Sx", "MYjk6Sxk6Sxk6Sx.", "[REDACTED].", 1),
            ("Gülşen\n[REDACTED] Yılmaz", "Gülşen Yılmaz geldi", "[REDACTED] geldi", 2),
            ("acme_token\nacme_token_prod_998877\n",
             "Toplantı notlarını güncelledik; şifresini değiştirdik ve yeni anahtarları kasaya aldık.",
             "Toplantı notlarını güncelledik; şifresini değiştirdik ve yeni anahtarları kasaya aldık.", 0),
        ):
            with self.subTest(text=text):
                self.state.mkdir(parents=True, exist_ok=True)
                (self.state / "secret-patterns.txt").write_text(listed, encoding="utf-8")
                out, count = secrets.redact(text, self.state)
                self.assertEqual((out, count), (expected, min_count))

    def test_overlapping_literals_with_invisible_chars_and_adjacent_builtin_secret(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / "secret-patterns.txt").write_text("acme_token\nacme_token_prod_998877\n", encoding="utf-8")
        out, count = secrets.redact("val acme\u200b_token_prod_998877&nbsp;api_key=Zq7Xw9Kt2Lm4Np8R", self.state)
        self.assertNotIn("998877", out)
        self.assertNotIn("Zq7Xw9Kt2Lm4Np8R", out)
        self.assertGreaterEqual(count, 2)


GHP = 'ghp_' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4i'
SK = 'sk-proj-' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3Cd5Ef'
PAT = 'github_pat_' + '11ABCDEFG0' + 'a1B2c3D4e5' * 8 + 'Xy'
SLACK = 'xoxb-' + '1234567890-1234567890-' + 'abcdefghijABCDEFGHIJ1234'
STRIPE = 'sk_live_' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
AKIA = 'AKIA' + 'QW7ERT9YUI2OPAS4'
# '~' is token punctuation: Azure AD client secrets (..8Q~..) and OpenShift sha256~ tokens.
AZURE = 'abc8Q~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1U'
OPENSHIFT = 'sha256~' + 'Ab3Cd5Ef7Gh9Ij1Kl3Mn5Op7Qr9St1Uv3Wx5Yz7Ab3C'
NORM_TOKENS = (GHP, SK, PAT, SLACK, STRIPE, AKIA, AZURE, OPENSHIFT)
NORM_PW = 'Xy7kL9amN2pQ4zR8'
NORM_ASSIGNMENTS = (('API_KEY=' + NORM_PW, NORM_PW), ('db.password = ' + NORM_PW, NORM_PW), ('Şifre: ' + NORM_PW, NORM_PW),
               ('password: ' + NORM_PW, NORM_PW))
KEY = 'sk-' + 'A' * 40
NORM_ENCODED = base64.b64encode(KEY.encode()).decode('ascii')

GHP_TAIL = 'abcdefghijklmnopqrstuvwxyz1234'
SK_TAIL = 'proj-abcdefghijklmnopqrstuvwxyz1234'
MIXED_TAIL = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4'
WORD = 's3cr3tOrnek98765'
BASIC = base64.b64encode(b'demo:s3cr3t-ornek').decode('ascii')
PEM_BODY = 'MIIEowIBAAKCAQEAq7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4iQ7xK2mN9pL4vR8tZ'
PEM = ('-----BEGIN RSA PRIVATE KEY-----\n' + PEM_BODY + '\n' + PEM_BODY[::-1]
       + '\n-----END RSA PRIVATE KEY-----')

# References for the blank between a label and its value. A space, tab or no-break space renders
# as itself; a line break reference renders as a blank.
BLANK_REFERENCES = ('&#32;', '&#x20;', '&#160;', '&#xA0;', '&#9;', '&#8199;', '&#10;', '&#13;&#10;')

# Characters that render as nothing (or as a blank) and are not Unicode category Cf.
INVISIBLE = ('\u034f', '\ufe0f', '\ufe00', '\u2800', '\u3164', '\u115f', '\u17b4', '\u180b',
             '\uffa0', '\U000e0100', '\U000e0041')
SPACES = ('\u00a0', '\u202f', '\u2009', '\u3000')


def mid(value, ch):
    return value[:len(value) // 2] + ch + value[len(value) // 2:]


def markdown_escaped(text):
    # What an HTML-to-Markdown escaper, Pandoc (also '~') and a careful writer produce.
    return text.replace('_', '\\_').replace('-', '\\-').replace('.', '\\.').replace('~', '\\~')


def entity_encoded(text, *, hexadecimal=False):
    table = {c: (f'&#x{ord(c):x};' if hexadecimal else f'&#{ord(c)};') for c in '_-.~'}
    return ''.join(table.get(c, c) for c in text)


def all_punctuation_escaped(text):
    # A Markdown escape is valid before any ASCII punctuation; a JSON encoder escapes '/'.
    return ''.join('\\' + c if c in '_-.~:/+=' else c for c in text)


def escape_between_references(text):
    # Neither neighbour of the backslash is a token character before the references are read.
    out = []
    for i, c in enumerate(text):
        before = i + 1 < len(text) and text[i + 1] in '_-.~' and c not in '_-.~'
        after = i > 0 and text[i - 1] in '_-.~' and c not in '_-.~'
        if c in '_-.~':
            out.append('\\' + c)
        elif before or after:
            out.append(f'&#{ord(c)};')
        else:
            out.append(c)
    return ''.join(out)


def hidden_forms(value):
    yield 'markdown escape', markdown_escaped(value)
    yield 'every punctuation escaped', all_punctuation_escaped(value)
    yield 'escape between references', escape_between_references(value)
    yield 'escape next to a zero-width reference', (
        markdown_escaped(value).replace('\\', '&#8203;\\', 1)
        .replace('\\_', '\\_&#x200b;').replace('\\-', '\\-&#x200b;'))
    yield 'decimal entity', entity_encoded(value)
    yield 'hex entity', entity_encoded(value, hexadecimal=True)
    yield 'padded entity', value.replace('_', '&#0095;').replace('-', '&#00045;')
    yield 'letter entity', '&#' + str(ord(value[0])) + ';' + value[1:]
    yield 'zero-width entity', mid(value, '&#8203;')
    for ch in INVISIBLE:
        yield f'U+{ord(ch):04X} inside', mid(value, ch)
    yield 'U+034F between every character', '\u034f'.join(value)
    yield 'escape after a zero-width space', mid(markdown_escaped(value), '\u200b')
    yield 'escape and joiner', mid(markdown_escaped(value), '\u034f')
    for ref in BLANK_REFERENCES:
        yield f'blanks as {ref}', value.replace(' ', ref)


NAMED_REFERENCES = (
    (f'Authorization: Bearer&nbsp;{WORD}extra123456', WORD), (f'Authorization: Bearer&Tab;{WORD}extra123456', WORD),
    (f'Authorization: Bearer&NewLine;{WORD}extra123456', WORD),
    (f'Authorization: Bearer&ZeroWidthSpace; {WORD}extra123456', WORD), (f'ghp_&shy;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&zwnj;{GHP_TAIL}', GHP_TAIL[-10:]), (f'ghp_&zwj;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'ghp_&lrm;{GHP_TAIL}', GHP_TAIL[-10:]), (f'ghp_&rlm;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'setx DB_PASSWORD&nbsp;{WORD}', WORD), (f'mysql --password&nbsp;{WORD}', WORD),
    (f'API_KEY&equals;{WORD}', WORD), (f'password&colon; {WORD}', WORD), (f'ghp&lowbar;{GHP_TAIL}', GHP_TAIL[-10:]),
    (f'sk&hyphen;{SK_TAIL}', SK_TAIL[-10:]), (f'sk&dash;{SK_TAIL}', SK_TAIL[-10:]),
    (f'sk&minus;{SK_TAIL}', SK_TAIL[-10:]), (f'Authorization: Api&hyphen;Key&nbsp;{WORD}', WORD),
    (f'https://user&colon;{WORD}@db.example.org/app', WORD),
    (f'https://user:{WORD}&commat;db.example.org/app', WORD), (f'&lt;password&gt;{WORD}&lt;/password&gt;', WORD),
    (PEM.replace('RSA ', '').replace('-', '&minus;'), PEM_BODY[10:30]), (f'API&lowbar;KEY&equals;{WORD}', WORD),
    (f'db&period;password&equals;{WORD}', WORD),
)
PADDED_REFERENCES = (
    (f'&#00000115;k-{SK_TAIL}', SK_TAIL[-10:]), (f'&#x0000073;k-{SK_TAIL}', SK_TAIL[-10:]),
    (f'ghp&#000000000095;{GHP_TAIL}', GHP_TAIL[-10:]), (f'API_KEY&#000000061;{WORD}', WORD),
)
JSON_ESCAPES = (
    ('ghp\\u005f' + 'A' * 36, 'A' * 36), ('ghp\\\\u005f' + 'A' * 36, 'A' * 36), ('\\u0073k-' + 'B' * 24, 'B' * 24),
    ('sk\\u002d' + 'C' * 24, 'C' * 24), ('hf\\u005f' + 'D' * 34, 'D' * 34),
    ('\\u0070assword=s3cr3t-ornek-12345', 'ornek'), ('password\\u003ds3cr3t-ornek-12345', 'ornek'),
    ('password\\u003a s3cr3t-ornek-12345', 'ornek'), ('gsk\\u005f' + 'E1f2' * 13, 'E1f2'),
    ('ghp_\\u200b' + MIXED_TAIL, MIXED_TAIL),
)
PERCENT_ESCAPES = (
    ('ghp%5f' + MIXED_TAIL, MIXED_TAIL), ('sk%2d' + MIXED_TAIL, MIXED_TAIL), ('hf%5f' + 'A' * 34, 'A' * 34),
    ('gsk%5f' + 'A' * 52, 'A' * 52), ('AK%49A1234567890ABCDEF', '1234567890ABCDEF'),
    ('password%3ds3cr3tOrnek99', 's3cr3tOrnek99'), ('password%3a%20s3cr3tOrnek99', 's3cr3tOrnek99'),
    ('%70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
    ('Authorization:%20Bearer%20AbCdEfGhIjKlMnOpQrStUvWx', 'AbCdEfGhIjKlMnOpQrStUvWx'),
    ('curl%20-u%20user:s3cr3tOrnek99%20https://example.com', 's3cr3tOrnek99'),
)
HEX_ESCAPES = (
    (r'ghp\x5f' + MIXED_TAIL, MIXED_TAIL), (r'ghp\\x5f' + MIXED_TAIL, MIXED_TAIL),
    (r'sk\x2d' + MIXED_TAIL, MIXED_TAIL), (r'hf\x5f' + 'A' * 34, 'A' * 34), (r'gsk\x5f' + 'A' * 52, 'A' * 52),
    (r'AK\x49A1234567890ABCDEF', '1234567890ABCDEF'), (r'password\x3ds3cr3tOrnek99', 's3cr3tOrnek99'),
    (r'password\x3a s3cr3tOrnek99', 's3cr3tOrnek99'), (r'\x70assword=s3cr3tOrnek99', 's3cr3tOrnek99'),
    (r'curl -u user\x3as3cr3tOrnek99 https://example.com', 's3cr3tOrnek99'),
)
CODED_BLANK_IN_THE_VALUE = (
    ('{"url":"https:\\/\\/ali:Zeytin%2099Agac@db.test\\/x"}', '99'), ('s\u0327ifre: Zeytin%2C99Agaci', '99'),
    ('{"api\\_key": "Gizli%2099Parola"}', '99'), ('{"api\\_key": "Gizli\\u002099Parola"}', '99'),
)
CODED_CHARACTER_ELSEWHERE = (
    ('-----BEGIN&nbsp;PRIVATE KEY-----\n\n' + 'QUJDQUJDQUJD\n\n' * 6 + '-----END PRIVATE KEY-----', 'QUJD'),
    ('<password>&lt;![CDATA[\n\nTest987654]]></password>', 'Test9'),
    ('Private-Lines%3A 1\r\nQUJDQUJDQUJD\r\n\r\nson', 'QUJD'),
    ('password&#37;3DTest987654\n\n100%25 tamam', 'Test9'),
)

STAYS_TEXT = (
    'Fonksiyonun adı my\\_helper\\_name olsun.', 'Değişken: snake\\_case\\_word, bir de kebab\\-case\\-word.',
    '\\_\\_init\\_\\_ ve \\*\\*kalın\\*\\* yazı.', 'Teşekkürler \u2764\ufe0f harika oldu \U0001f44d\U0001f3fd',
    'Tom &#38; Jerry, 3 &#60; 5 ve &#95;&#95;init&#95;&#95;', 'Klasör: C:\\Users\\_temp\\-eski',
    'password=&#42;&#42;&#42;&#42;', 'Boşluk\u2800ile\u3164ayrılmış kelimeler',
    '\u1100\u1161\u11a8 ve \u115f\u1160 ayrık Hangul', '\\- madde değil\n\\* yıldız değil\n1\\. sıra değil',
    'Yaklaşık\\~5 dakika, \\~\\~eski fiyat\\~\\~ ve H\\~2\\~O', 'Fiyat:&#160;100&#32;TL, süre:&#9;3&#10;gün',
    'password:&#32;&#42;&#42;&#42;&#42; ve Şifre:&#160;\\_\\_\\_\\_', 'Tom &amp; Jerry ve 3 &lt; 5',
    'Fiyat:&nbsp;100&nbsp;TL, kargo:&nbsp;yok', 'Telif &copy; 2026 &trade; ornek',
    'password&equals;&lowbar;&lowbar;&lowbar;&lowbar;', 'API_KEY&colon; &lowbar;&lowbar;&lowbar;&lowbar;',
    'Merhaba kasa-ornek notu, \\u00e7ok temiz.', 'Path C:\\users\\ornek\\not.md',
    'Invalid surrogate \\ud800 stays intact.', 'Short token: kisa stays text.', '100%25 ok, discount 20% done',
    'https://example.com/hello%20world', r'bytes = b"\x00\x01\x02"', 'dosya yolu C:\\Users\\user\\kasa-ornek\\not.md',
    NORM_ENCODED,  # base64 is not decoded, except after a Basic scheme with a colon in it
    'Basic anVzdHVzZXJuYW1l', 'Basic anVz\u200bdHVzZXJuYW1l', 'Basic information about the project.',
)


class HiddenTextTest(SecretCase):
    def custom_literals(self, text):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text(text, encoding='utf-8')

    def assert_masked(self, text, value):
        result, count = redact(text, self.state)
        self.assertGreaterEqual(count, 1)
        self.assertNotIn(value, result)
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def assert_secret(self, text, value):
        for form in (text, 'Servis notu: ' + text + ' (deneme)',
                     json.dumps({'note': text}, ensure_ascii=False)):
            with self.subTest(text=form):
                self.assert_masked(form, value[-10:])
                with self.assertRaises(ValueError):
                    _safe(self.store, {'statement': form})

    def test_tokens_and_assignments_in_hidden_forms_are_secrets(self):
        for line, value in (*zip(NORM_TOKENS, NORM_TOKENS), *NORM_ASSIGNMENTS):
            for _, text in hidden_forms(line):
                self.assert_secret(text, value)

    def test_a_referenced_blank_between_label_and_value_is_read(self):
        for label in ('Şifre:', 'password:', 'API_KEY=', 'token:', 'db.password ='):
            for ref in BLANK_REFERENCES:
                self.assert_secret(label + ref + NORM_PW, NORM_PW)
        result = redact('Not: password:&#10;' + NORM_PW + '\nsonraki satır', self.state)
        self.assertEqual(result, ('Not: [REDACTED]\nsonraki satır', 1))

    def test_escaped_url_and_bot_token_punctuation_is_read(self):
        # PHP and some loggers write every '/' in a JSON string as '\\/'.
        telegram = '123456789:AA' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2e'
        webhook = 'https://hooks.slack.com/services/' + 'T0A1B2C3D/B4E5F6G7H/' + 'Zq9Wm2Lp7Rt4Kx8Vb3Nc6Hd'
        for text, value in ((telegram.replace(':', '\\:'), telegram),
                            (webhook.replace('/', '\\/'), webhook),
                            ('AWS_SECRET_ACCESS_KEY\\=' + NORM_PW, NORM_PW)):
            self.assert_secret(text, value)

    def test_an_escaped_private_key_block_is_a_secret(self):
        for text in (markdown_escaped(PEM), entity_encoded(PEM), PEM.replace('\n', '\u034f\n')):
            with self.subTest(text=text[:20]):
                self.assert_masked(text, PEM_BODY[20:40])
                self.assertIn('son', redact('Anahtar:\n' + text + '\nson', self.state)[0])
                self.assert_masked('Anahtar:\n' + text + '\nson', PEM_BODY[20:40])
                with self.assertRaises(ValueError):
                    _safe(self.store, {'statement': text})

    def test_coded_characters_do_not_hide_a_secret(self):
        for rows in (NAMED_REFERENCES, PADDED_REFERENCES, JSON_ESCAPES, PERCENT_ESCAPES, HEX_ESCAPES,
                     CODED_BLANK_IN_THE_VALUE, CODED_CHARACTER_ELSEWHERE):
            for text, value in rows:
                with self.subTest(text=text):
                    self.assert_masked(text, value)

    def test_blanks_other_than_a_space_do_not_hide_a_secret(self):
        for sp in SPACES:
            for text, value in (
                (f'Authorization:{sp}Api-Key{sp}{WORD}', WORD), (f'Authorization:{sp}Token{sp}{WORD}', WORD),
                (f'Authorization{sp}:{sp}ApiKey{sp}{WORD}', WORD), (f'mysql --password{sp}{WORD}', WORD),
                (f'gh auth login --with-token{sp}{WORD}', WORD), (f'setx DB_PASSWORD{sp}{WORD}', WORD),
                (f'setx{sp}/M{sp}DB_PASSWORD{sp}{WORD}', WORD), (f'set -x API_KEY{sp}{WORD}', WORD),
                (f'Private-Lines:{sp}1\n{PEM_BODY}', PEM_BODY[10:30]),
                (f'-----BEGIN{sp}PRIVATE{sp}KEY-----\n{PEM_BODY}\n-----END{sp}PRIVATE{sp}KEY-----',
                 PEM_BODY[10:30]),
                (f'<password{sp}name="db">{WORD}</password>', WORD),
            ):
                with self.subTest(sp=hex(ord(sp)), text=text):
                    self.assert_masked(text, value)

    def test_basic_auth_in_hidden_forms_is_masked_whole(self):
        slashed = base64.b64encode(b'demo:s3c?>~~').decode('ascii')
        self.assertTrue({'/', '+'} <= set(slashed))
        for credential in (
            BASIC, *(BASIC[:6] + ch + BASIC[6:] for ch in ('\u200b', '\u200c', '\u00ad', '\ufeff')),
            f'{BASIC[:6]}&#{ord(BASIC[6])};{BASIC[7:]}', slashed.replace('+', r'\+').replace('/', r'\/'),
        ):
            with self.subTest(credential=credential):
                self.assertEqual(redact('Authorization: Basic ' + credential, self.state),
                                 ('Authorization: [REDACTED]', 1))
        self.assertEqual(redact(f'Authorization: Basic\u200b {BASIC}', self.state),
                         ('Authorization: [REDACTED]', 1))
        groq = 'gsk_' + 'A1' * 26
        self.assertEqual(redact(f'{groq} Authorization: Basic {BASIC[:6]}\u200b{BASIC[6:]}', self.state),
                         ('[REDACTED] Authorization: [REDACTED]', 2))

    def test_the_mask_covers_the_whole_written_token(self):
        for value in (GHP, SK):
            for name, text in hidden_forms(value):
                with self.subTest(form=name, value=value[:4]):
                    result = redact('önce ' + text + ' sonra', self.state)
                    self.assertEqual(result, ('önce [REDACTED] sonra', 1))
        self.assertEqual(redact('prefix ghp\\u005fZz9Yy8Xx7Ww6Vv5Uu4Tt3Ss2Rr1Q suffix', self.state),
                         ('prefix [REDACTED] suffix', 1))

    def test_format_characters_keep_the_text_around_the_secret(self):
        cases = [('Before (sk-' + ch + 'A' * 40 + ') after.', 'Before ([REDACTED]) after.', 1)
                 for ch in ('\u200b', '\u200c', '\u200d', '\u2060', '\ufeff', '\u200e', '\u202e', '\u2066')]
        cases += [
            ('\u200b'.join(KEY), '[REDACTED]', 1),
            ('Before\u200b (' + KEY + ') after\u2060.', 'Before\u200b ([REDACTED]) after\u2060.', 1),
            ('x\u200b' + KEY, 'x\u200b[REDACTED]', 1), ('hf_' + 'A' * 34 + '\u2060B', '[REDACTED]\u2060B', 1),
            ('sk-' + 'A' * 25 + '\u200b' + 'B' * 25, '[REDACTED]', 1),
            ('x\u200b' + KEY + ' / sk-\u2060' + 'B' * 40, 'x\u200b[REDACTED] / [REDACTED]', 2),
            ('xsk-' + 'A' * 40 + ' ordinary\u200btext', 'xsk-' + 'A' * 40 + ' ordinary\u200btext', 0),
        ]
        for value, expected, count in cases:
            with self.subTest(value=value):
                self.assertEqual(redact(value, self.state), (expected, count))
                self.assertEqual(redact(expected, self.state), (expected, 0))

    def test_a_value_that_holds_a_reference_is_hidden_whole(self):
        labels = ('pass\u200bword', 'API\\_KEY', unicodedata.normalize('NFD', 'şifre'), 'api\u200b-key', 'password')
        texts = [f'{label}="Qw7rT2{reference}Zx9kLm4Pv8"' for label in labels
                 for reference in ('&lt;', '&nbsp;', '&quot;', '&zwnj;', '&NewLine;')]
        texts += ['api\\_key="Qw7r%20T2&lt;Zx9kLm"', 'password&#61;Qw7r%2CT2&nbsp;x  api%5Fkey%3DZx9kLm4Pv8Tt']
        for text in texts:
            with self.subTest(text=text):
                result = redact(text, self.state)[0]
                self.assertNotIn('Qw7r', result)
                self.assertNotIn('Zx9kLm', result)

    def test_a_coded_label_or_tag_hides_the_value_below_a_blank_line(self):
        # Every reading covers the whole text: one paragraph at a time is faster and loses each of these.
        far = 'Düz bir paragraf.\n\n' * 5
        for text in ('şifre%3D\n\nQw7rT2Zx9kLm4Pv8', 'parola\\u003d\r\n \r\nQw7rT2Zx9kLm4Pv8',
                     '&lt;password&gt;\n\nQw7rT2Zx9kLm4Pv8\n\n&lt;/password&gt;'):
            with self.subTest(text=text):
                out, _ = redact(far + text + '\n\n' + far, self.state)
                self.assertNotIn('Qw7r', out)
                self.assertEqual((out.count(far), out.startswith(far)), (2, True))

    def test_ordinary_text_with_the_same_characters_stays_text(self):
        spaced = [text for sp in SPACES for text in (
            f'mysql --password-file{sp}/etc/db.pass', f'setx DB_PASSWORD{sp}komutunu kullan',
            f'Private-Lines:{sp}abc', f'Fiyat:{sp}100{sp}TL')]
        for text in (*STAYS_TEXT, *spaced):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertIsNone(secret_field({'text': text}, self.state, ''))
                _safe(self.store, {'statement': text})

    def test_many_blanks_after_a_key_header_stay_fast(self):
        text = '-----BEGIN' + ' ' * 40000 + 'x'
        started = time.perf_counter()
        self.assertEqual(redact(text, self.state), (text, 0))
        self.assertLess(time.perf_counter() - started, 10)  # it took minutes

    def test_a_custom_literal_is_found_in_its_hidden_forms(self):
        self.custom_literals('kurum_gizli.degeri\nmy-\u200bsecret\nMavi%20Kuş99\n')
        for text in ('kurum\\_gizli\\.degeri', 'kurum&#95;gizli&#46;degeri', mid('kurum_gizli.degeri', '\ufe0f')):
            with self.subTest(text=text):
                self.assertEqual(redact('x ' + text + ' y', self.state), ('x [REDACTED] y', 1))
        for text in ('my-secret', 'my-\u200bsecret', 'my-\u2060secret'):
            with self.subTest(text=ascii(text)):
                self.assertEqual(redact('Before\u200b (' + text + ') after\u2060.', self.state),
                                 ('Before\u200b ([REDACTED]) after\u2060.', 1))
                with self.assertRaisesRegex(ValueError, '^advisor_sensitive_input$'):
                    _safe(self.store, {'statement': text})
        self.assertNotIn('Kuş99', redact('Mavi Kuş99\n\nmerhaba&nbsp;dünya', self.state)[0])

    def test_a_custom_literal_that_shrinks_too_far_keeps_its_exact_match_only(self):
        # Below four characters, or equal to the mask itself, once the hidden characters are gone.
        clean = 'Bu not tamamen zararsiz bir metin; anahtar yok.'
        for literal, untouched in (
            ('\ufeff\ufeff\ufeffa', clean), ('\ufeff' * 4, clean), ('\u200bab\u200b', clean), ('a\u2060bc', clean),
            ('a\\_b', 'a_b ve __x ve KzQ kelimeleri'), ('a\\_b', 'snake a\\-b'),
            ('&#95;&#95;x', 'a_b ve __x ve KzQ kelimeleri'), ('Kz\u034fQ', 'a_b ve __x ve KzQ kelimeleri'),
            ('[RE\u200bDACTED]', 'Already [REDACTED].'),
            ('prefix[RE\u200bDACTED]suffix', 'Already prefix[REDACTED]suffix.'),
            ('RE\u200bDA', '[REDACTED]'), ('RE\u200bDA', 'ordinary REDA text'),
        ):
            with self.subTest(literal=ascii(literal), untouched=untouched):
                self.custom_literals(literal + '\n')
                self.assertEqual(redact('değer ' + literal + ' burada', self.state), ('değer [REDACTED] burada', 1))
                self.assertEqual(redact(literal, self.state), ('[REDACTED]', 1))
                self.assertEqual(redact(untouched, self.state), (untouched, 0))
                self.assertIsNone(_safe(self.store, {'statement': untouched}))

    def test_the_write_filter_stores_no_hidden_token(self):
        save(self.vault, {'secret_filter': True})
        lines = [text for value in NORM_TOKENS for _, text in hidden_forms(value)]
        lines += ['Before (sk-\u200b' + 'A' * 40 + ') after.']
        result = self.engine.note_create('notes/servis.md', 'Servis notu\n\n' + '\n'.join(lines) + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        for value in (*NORM_TOKENS, KEY):
            self.assertNotIn(value[-10:], stored)
        self.assertIn('Servis notu', stored)
        self.assertIn('Before ([REDACTED]) after.', stored)
        self.assertGreaterEqual(result['redacted'], len(lines))

    def test_the_refusal_never_quotes_a_secret_used_as_a_field_name(self):
        field = secret_field({'facts': {GHP: 'etiket'}}, self.state, '')
        self.assertTrue(field)
        self.assertNotIn(GHP, field)

    def test_the_cli_refuses_hidden_tokens_from_outside_the_vault(self):
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1', BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        args = ['--vault', self.vault, '--state', self.state, '--json', 'note-create']
        forms = {'escape': markdown_escaped(GHP), 'joiner': mid(SK, '\u034f'),
                 'braille': mid(GHP, '\u2800'), 'entity': entity_encoded(SK),
                 'tilde': markdown_escaped(AZURE), 'blank': 'Şifre:&#32;' + NORM_PW}
        for name, text in forms.items():
            with self.subTest(form=name):
                payload = {'source': f'notes/{name}.md', 'text': 'Token notu\n\n' + text + '\n'}
                run = run_python if name == 'escape' else run_here  # one of them as an agent starts it
                done = run(ROOT / 'scripts/beyin_v3.py', args, outside, env, payload)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(b'secret', done.stderr)
                self.assertFalse((self.vault / 'notes' / f'{name}.md').exists())

    def test_the_installed_cli_masks_hidden_keys_and_keeps_base64(self):
        env = inherited_env(**isolated_env(self.root / 'home'))
        save(self.vault, {'secret_filter': True})
        installed = install_here(self.vault, self.state, env)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for number, (value, expected) in enumerate((
            ('sk-\u200b' + 'A' * 40, '[REDACTED]'), ('x\u200b' + KEY, 'x\u200b[REDACTED]'),
            ('hf_' + 'A' * 34 + '\u2060B', '[REDACTED]\u2060B'), (NORM_ENCODED, NORM_ENCODED),
        )):
            with self.subTest(number=number):
                run = run_here if number else run_python
                done = run(self.vault / 'beyin.py', ['note-create', '--json'], self.vault, env,
                           {'source': f'notes/cli-{number}.md', 'text': value})
                self.assertEqual(done.returncode, 0, done.stderr)
                result = json.loads(done.stdout)
                self.assertEqual(result['redacted'], int(value != expected))
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertIn(expected, stored)
                self.assertNotIn('A' * 20, stored)


BODY = ('lQOYBGVwZHkBCADSynthetic0nlyNotARealKeyAAAAAAAAAAAAAAAAAAAAAAAAAAA',
        'SyntheticBodyLine2xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx',
        'U3ludGhldGljQm9keUxpbmUzMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAw')


def PAT_armor(label, headers=('Version: GnuPG v2', 'Comment: synthetic backup'), crc='=Ab3D',
          end=True):
    lines = ['-----BEGIN ' + label + '-----', *headers, '', *BODY]
    if crc:
        lines.append(crc)
    if end:
        lines.append('-----END ' + label + '-----')
    return '\n'.join(lines)


PAT_PUTTY = '\n'.join((
    'PuTTY-User-Key-File-3: ssh-ed25519', 'Encryption: none', 'Comment: synthetic-key', 'Public-Lines: 2',
    'AAAAC3NzaC1lZDI1NTE5AAAAIPublicSyntheticLine0000000000000000000000', 'AAAA', 'Private-Lines: 2', BODY[0],
    BODY[2],
    'Private-MAC: 0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'))

PAT_PW = 'Synth3tic'
PAT_URL_SECRETS = (
    'mysql://root:' + PAT_PW + '#Value99@localhost/db', 'postgres://app:' + PAT_PW + '?Value99@db.example.com/app',
    'redis://:' + PAT_PW + '/Value99@cache.internal:6379/0',
    'DATABASE_URL=postgresql://app:' + PAT_PW + '#Value99@db.example.com:5432/app',
    'postgres://u:' + PAT_PW + '/cd+ef==@h/db', 'amqp://user:' + PAT_PW + '@#x/y@broker.example.com:5672/vhost',
    'Bağlantı: (mysql://root:' + PAT_PW + '#Value99@localhost).',
    # An @ before the #, ? or / in the password: the whole password goes.
    'mysql://root:P@ss#' + PAT_PW + '@localhost/db', 'postgres://u:P@ss?' + PAT_PW + '@host/db',
    'postgres://u:P@ss/' + PAT_PW + '@host/db', 'mongodb://u:P@ss?' + PAT_PW + '@10.0.0.5:27017/?authSource=admin',
    # An @ and later a colon with digits in the password is not a host and port.
    'mysql://root:P@ss:1234' + PAT_PW + '@db.example.com/app',
    'postgres://app:Passw@rd:2024' + PAT_PW + '@db.example.com/app',
    'DATABASE_URL=postgresql://app:Pa@ss:5432' + PAT_PW + '@db.internal:5432/app',
    'amqp://guest:G@ss:1234xyz' + PAT_PW + '@localhost:5672/', 'redis://:P@ss:1234' + PAT_PW + '@cache.example.com:6379/0',
    # An e-mail address as the user name, as in SMTP and IMAP URLs.
    'smtp://user@example.com:Xy7k#' + PAT_PW + '@smtp.example.com:587',
    'smtps://ali@firma.com.tr:Sifre?' + PAT_PW + '@mail.firma.com.tr:465/',
    # An inner @ in the password whose label looks like a host and is followed by a quote or a
    # separator is not the host either; the last @ before the path is.
    'postgres://u:P@ss.w0rd"' + PAT_PW + '@db.example.com/app',
    "postgres://u:Ali@ev.tr'nin2024" + PAT_PW + '@db.example.com/app',
    "mysql://root:Adm1n@corp.io'24" + PAT_PW + '@localhost:3306/app',
    'mysql://root:x7@Ws:9)Tq' + PAT_PW + '@localhost:3306/app',
    'DATABASE_URL=postgresql://app:Pa@ss:5432,' + PAT_PW + '@db.internal:5432/app',
    'mysql://root:x7@Ws:9]Tq' + PAT_PW + '@10.0.0.5:3306/app', 'postgres://u:P@ss:12;' + PAT_PW + '@db.example.com/app',
    'postgres://u:P@ss:12>' + PAT_PW + '@db.example.com/app', 'postgres://u:P@ss:12\\' + PAT_PW + '@db.example.com/app',
)
PAT_URL_TEXT = (
    'https://example.com/path?x=a:b@c', 'https://example.com/#a:b@c', 'http://localhost:3000/@vite/client',
    'https://medium.com:443/@user/post', 'http://[::1]:8080/@scope/pkg',
    'docker://registry.example.com:5000/img@sha256:0123456789abcdef', 'https://api.example.com:8443?email=a@b.com',
    'ssh://git@github.com:22/org/repo.git', 'pip install git+ssh://git@github.com:org/repo.git@v2.1.0',
    # A placeholder port before a path segment that opens with @.
    'http://localhost:${PORT}/@vite/client', 'http://localhost:PORT/@vite/client', 'https://HOST:PORT/@user/post',
    'Open http://<host>:<port>/@vite/client in the browser', 'http://127.0.0.1:port/@fs/Users/x',
    'http://localhost:${PORT}/@vite/client@x',
    # A user name with @ before a host and a path or port, not a password.
    'ssh://git@github.com:org/repo.git@v1.0', 'pip install git+ssh://git@github.com:org/repo.git#egg=x@1',
    'http://a@localhost:3000?email=b@c.com', 'http://a@localhost:3000#b@c.com', 'http://me@host.com:8080/?q=x@y.com',
)
# A credentialed URL with a bare service host (db, postgres, cache) inside compact JSON or an
# env line: only its user and password go, the fields after it stay.
PAT_URL_FIELDS = (
    ('["DATABASE_URL=postgres://app:Pw4Xk9zz@db/app","ADMIN_EMAIL=admin@example.com","TZ=UTC"]',
     '["DATABASE_URL=postgres://[REDACTED]@db/app","ADMIN_EMAIL=admin@example.com","TZ=UTC"]'),
    ('{"mcpServers":{"pg":{"env":{"PG_URL":"postgresql://app:Pw4Xk9zz@postgres/app"},'
     '"owner":"ops@example.com"}}}',
     '{"mcpServers":{"pg":{"env":{"PG_URL":"postgresql://[REDACTED]@postgres/app"},'
     '"owner":"ops@example.com"}}}'),
    ('{"DATABASE_URL":"postgres://app:Pw4Xk9zz@db/app","ADMIN_EMAIL":"admin@example.com",'
     '"DEBUG":true}',
     '{"DATABASE_URL":"postgres://[REDACTED]@db/app","ADMIN_EMAIL":"admin@example.com",'
     '"DEBUG":true}'),
    ('{"redis":"redis://:pw4Xk9@cache/0","admin":"admin@example.com"}',
     '{"redis":"redis://[REDACTED]@cache/0","admin":"admin@example.com"}'),
    ('DATABASE_URL=postgres://app:Pw4Xk9zz@db/app;ADMIN=ops@example.com',
     'DATABASE_URL=postgres://[REDACTED]@db/app;ADMIN=ops@example.com'),
    ('DATABASE_URL=postgres://app:Pw4Xk9zz@db/app,ADMIN_EMAIL=ops@example.com',
     'DATABASE_URL=postgres://[REDACTED]@db/app,ADMIN_EMAIL=ops@example.com'),
    ('amqp://guest:Gst4Xk9zz@rabbitmq//,mailto:ops@example.com',
     'amqp://[REDACTED]@rabbitmq//,mailto:ops@example.com'),
    # The same with a dotted host and a port, and a # password in a JSON string.
    ('{"url":"mysql://root:P@ss#Xk9zz@db.example.com:3306","owner":"ops@example.com"}',
     '{"url":"mysql://[REDACTED]@db.example.com:3306","owner":"ops@example.com"}'),
)

PAT_PROSE = (
    '## API key:\nAşağıdaki adımları izleyin.', 'Token:\n\nKurulumdan sonra panelden alınır.',
    '### Password:\nRemember to rotate it monthly.', 'Şifre:\nkullanıcının kendisi belirler.',
    '- API key:\n  Aşağıdaki adımları izleyin.', '- Password:\r\n  Ayarlar menüsünden değiştirilir.',
    'API Token\n=============\nBu bölüm anahtarı anlatır.', 'Password\n: Kullanıcının belirlediği gizli ifade.',
    '{"password":"","user":"ahmet","role":"admin"}', '{"token":"abc","next":"https://example.com/page"}',
    '{"password":"kisa","user":"ahmetcan","role":"administrator"}', '{"password":"","user":"ahmetcanadmin12"}',
    "{'password':'','user':'ahmetcanadmin12'}", 'Token:\n2024-12-10 tarihinde yenilendi.', 'Password:\nZorunludur.',
    '## API key:\n1. Panele gir.', 'Token :\nKurulumdan sonra panelden alınır.',
)

# 35 characters after the colon, as in a real bot token. Built in two parts so the
# synthetic value does not read as a token in the source.
TG_SECRET = 'AAF' + 'q7Zr2LxN9vKpT4mWc8YsBd1HgJ5eUo3i'
TG_TOKEN = '7012345678:' + TG_SECRET
TG_FORMS = (
    'curl -s https://api.telegram.org/bot' + TG_TOKEN + '/getMe',
    'INFO httpx: HTTP Request: POST https://api.telegram.org/bot' + TG_TOKEN
    + '/getUpdates "HTTP/1.1 200 OK"',
    'requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: '
    'https://api.telegram.org/bot' + TG_TOKEN + '/sendMessage',
    'https://api.telegram.org/file/bot' + TG_TOKEN + '/photos/file_1.jpg',
    'https://api.telegram.org/bot' + TG_TOKEN + '/setWebhook?url=https://example.org/hook',
    # A colon copied percent-encoded from a browser address bar.
    'https://api.telegram.org/bot7012345678%3A' + TG_SECRET + '/getMe',
    'https://example.org/hook?token=7012345678%3a' + TG_SECRET + '&chat=1',
)

B1 = 'MIIEowIBAAKCAQEAuSyntheticBodyLineOneAbCdEfGhIjKlMnOpQrStUvWxYz0123'
B2 = 'SyntheticBodyLineTwoQrStUvWxYz0123456789AbCdEfGhIjKlMnOpQrStUvWx'


def pem(kind='RSA PRIVATE KEY'):
    return f'-----BEGIN {kind}-----\n{B1}\n{B2}\n-----END {kind}-----'


def pgp():
    return ('-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: GnuPG v2\n\n' + B1 + '\n' + B2
            + '\n=Ab3D\n-----END PGP PRIVATE KEY BLOCK-----')


# (text, text around the key that stays readable)
LABELED_KEYS = (
    ('private_key: ' + pem(), None), ('SSH_PRIVATE_KEY=' + pem('OPENSSH PRIVATE KEY'), None),
    ('Sunucu erişimi\n\nPrivate key:\n' + pem(), 'Sunucu erişimi'),
    ('Deploy anahtarı şifre: ' + pem(), 'Deploy anahtarı'),
    ('deploy:\n  private_key: ' + pem('EC PRIVATE KEY'), 'deploy:'),
    ('export DEPLOY_PRIVATE_KEY=' + pem('PRIVATE KEY') + '\nnpm start', 'npm start'),
    ('gpg_private_key: ' + pgp(), None),
    ('Parolam: ' + pem('ENCRYPTED PRIVATE KEY') + '\nsonra devam', 'sonra devam'),
    (json.dumps({'type': 'service_account', 'private_key': pem('PRIVATE KEY') + '\n',
                 'client_email': 'bot@example.iam.gserviceaccount.com'}), 'client_email'),
)


# (text, the text after redaction)
EXACT = (
    *PAT_URL_FIELDS, ('postgres://app:' + PAT_PW + 'Value99@db.example.com/app', 'postgres://[REDACTED]@db.example.com/app'),
    (PAT_URL_SECRETS[0], 'mysql://[REDACTED]@localhost/db'),
    (PAT_URL_SECRETS[6], 'Bağlantı: (mysql://[REDACTED]@localhost).'),
    ('mysql://root:P@ss:1234@db.example.com/app', 'mysql://[REDACTED]@db.example.com/app'),
    ('amqp://guest:G@ss:1234xyz@localhost:5672/', 'amqp://[REDACTED]@localhost:5672/'),
    ('smtp://user@example.com:Xy7k#L9amN2pQ@smtp.example.com:587',
     'smtp://[REDACTED]@smtp.example.com:587'),
    ('postgres://u:P#x@h1:5432,h2:5432/db', 'postgres://[REDACTED]@h1:5432,h2:5432/db'),
    ('{"password":"Synth3ticValue99","user":"ahmet","role":"admin"}',
     '{[REDACTED],"user":"ahmet","role":"admin"}'),
    ("{'apiKey':'Synth3ticValue99','mode':'fast'}", "{[REDACTED],'mode':'fast'}"),
    ('{"password":"Xy7\\"kL9amN2","user":"ahmet"}', '{[REDACTED],"user":"ahmet"}'),
    ('{\\"password\\":\\"Synth3ticValue99\\",\\"user\\":\\"ahmet\\"}',
     '{[REDACTED],\\"user\\":\\"ahmet\\"}'),
    ('password: "Xy7\\"kL9amN2" sonra', '[REDACTED] sonra'), ('password: "Xk9\'mQ2!vL" sonra', '[REDACTED] sonra'),
    ("password: 'Pa\"ssword123' sonra", '[REDACTED] sonra'),
    ('setx API_KEY "Synth3ticValue99","next"', '[REDACTED],"next"'),
    ("$env:API_KEY = 'Xy7k''L9amN2pQ'", '$env:[REDACTED]'),
    ("db:\n  password: 'Xy7k''L9amN2pQ'\n  host: x", 'db:\n  [REDACTED]\n  host: x'),
    ("setx DB_PASSWORD 'Xy7k''L9amN2pQ'", '[REDACTED]'),
    ("mysql --password 'Xy7k''L9amN2pQ' -h db", 'mysql [REDACTED] -h db'),
    ("export DB_PASSWORD='Xy7k'\"'\"'L9amN2pQ'", 'export [REDACTED]'),
    ("export DB_PASSWORD='Xy7k'\\''L9amN2pQ'", 'export [REDACTED]'), ('DB_PASSWORD="Xy7k""L9amN2pQ"', '[REDACTED]'),
    ('password = """Xy7kL9amN2pQ"""', '[REDACTED]'), ("PASSWORD = '''Xy7kL9amN2pQ'''", '[REDACTED]'),
    ('setx API_KEY """Xy7kL9amN2pQ"""', '[REDACTED]'), ('--password ""Xy7kL9amN2pQ""', '[REDACTED]'),
    ("password=''Xy7kL9amN2pQ''", '[REDACTED]'), ('token = ""Xy7kL9amN2pQ""', '[REDACTED]'),
    # The escape may also be the first character of the value (shlex.quote output).
    ("export DB_PASSWORD=''\"'\"'Xy7kL9amN2pQ'", 'export [REDACTED]'),
    ("export DB_PASSWORD=''\\''Xy7kL9amN2pQ'", 'export [REDACTED]'),
    ('$env:DB_PASSWORD = """""Xy7kL9amN2pQ"', '$env:[REDACTED]'),
    # PowerShell escapes a quote inside a double-quoted string with a backtick: the value goes on to
    # its real closing quote.
    ('$env:DB_PASSWORD = "Xy7k`"L9amN2pQ"', '$env:[REDACTED]'),
    ('[Environment]::SetEnvironmentVariable("API_KEY","Xy7k`"L9amN2pQ","User")',
     '[Environment]::[REDACTED],"User")'),
    ('setx API_KEY "Xy7k`"L9amN2pQ"', '[REDACTED]'), ('$Password = "Pa`"ss`$w0rdL9amN2pQ"', '$[REDACTED]'),
    ('$env:DB_PASSWORD = "Xy7kL9am`"N2pQ4567"', '$env:[REDACTED]'),
    ('mysql --password "Xy7k`"L9amN2pQ" -h db', 'mysql [REDACTED] -h db'),
    ('{"password":"Xy7k`"L9amN2pQ","user":"ahmet"}', '{[REDACTED],"user":"ahmet"}'),
    # The escape may also be the first character of the value.
    ('$env:DB_PASSWORD = "`"Xy7kL9amN2pQ"', '$env:[REDACTED]'),
    ('[Environment]::SetEnvironmentVariable("API_KEY","`"Xy7kL9amN2pQ","User")',
     '[Environment]::[REDACTED],"User")'),
    ('setx API_KEY "`"Xy7kL9amN2pQ"', '[REDACTED]'),
    ('mysql --password "`"Xy7kL9amN2pQ" -h db', 'mysql [REDACTED] -h db'),
    ('$Password = "`"Pa`$sL9amN2pQ"', '$[REDACTED]'), ('password: "`"Xy7kL9amN2pQ"', '[REDACTED]'),
    ('`password="Xy7kL9amN2pQ"` ayarla', '`[REDACTED]` ayarla'),
    # The backslash of the closing quote counts toward the eight characters.
    ('{\\"password\\":\\"Xy7kL9a\\",\\"user\\":\\"ahmet\\"}', '{[REDACTED],\\"user\\":\\"ahmet\\"}'),
    # A lone token under its label, or an indented line.
    ('Password:\nXy7kL9amN2pQ', '[REDACTED]'), ('Wifi parolası:\nXy7kL9amN2pQ', 'Wifi [REDACTED]'),
    ('API key:\nXy7kL9amN2pQ4zR8\nBu anahtar gizli.', '[REDACTED]\nBu anahtar gizli.'),
    ('password =\nXy7kL9amN2pQ', '[REDACTED]'), ('Password:\r\nXy7kL9amN2pQ\r\nsonra', '[REDACTED]\r\nsonra'),
    ('Password:\n\n\nXy7kL9amN2pQ', '[REDACTED]'), ('password:\n\tXy7kL9amN2pQ', '[REDACTED]'),
    ('password:\n  Xy7kL9amN2pQ', '[REDACTED]'),
    ('db:\n  password:\n    "Xy7kL9amN2pQ"\n  host: x', 'db:\n  [REDACTED]\n  host: x'),
    ('API_KEY=Synth3ticValue99\nsonraki satir', '[REDACTED]\nsonraki satir'),
    ('## API key: Synth3ticValue99\nmetin', '## [REDACTED]\nmetin'), ('Token:\tSynth3ticValue99', '[REDACTED]'),
    ('password :  Synth3ticValue99', '[REDACTED]'),
)
# Text the filter must not touch: prose after a label line, short or empty fields, shapes near a token.
STAYS_TEXT = (
    *PAT_URL_TEXT, *PAT_PROSE, 'Private-Lines: alanı .ppk dosyasında anahtarı taşır.',
    'bot12345:Abc ve saat 12:30', 'robot 7012345678:Abc', 'https://api.telegram.org/bot<TOKEN>/getMe',
    'https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/getMe', 'abot7012345678:' + TG_SECRET[:20],
    'id 17012345678%3Aabc', 'Şifreniz:\nZorunludur.', '## Wi-Fi şifresi:\nModem arkasında yazar.',
    json.dumps({'command': 'Write-Host "`"done`""'}),
    json.dumps(json.dumps({'password': '', 'user': 'ahmetcanadmin12'})),
    json.dumps(json.dumps({'password': '`', 'user': 'ahmetcanadmin12'})),
    json.dumps({'command': "password='' ; echo 'tamamlandi bitti'"}),
    # The JSON form of a label that ends its line keeps its next line of prose.
    json.dumps('Token:\nSonraki satir 2024 tarihinde'), json.dumps('Password:\r\nZorunludur ve gizli.'),
    json.dumps('Parolası:\nSonraki satir 2024 tarihinde', ensure_ascii=False),
)
# Commands and code with a quote or a backslash inside the value, all before PAT_PW.
QUOTED_COMMANDS = (
    '$env:DB_PASSWORD = "`"Xy7k{pw}"; npm start', '$env:DB_PASSWORD = "Xy7k`"{pw}"; npm start',
    '$env:DB_PASSWORD = "Xy7k""{pw}"; npm start', 'export DB_PASSWORD="Xy7k\\"{pw}"; npm start',
    "export DB_PASSWORD='Xy7k'\\''{pw}'; npm start", "export DB_PASSWORD='Xy7k'\"'\"'{pw}'; npm start",
    'mysql --password "Xy7k`"{pw}" -h db', 'password = """Xy7k{pw}"""', '--password ""Xy7k{pw}"" -h db',
    # A value whose first character is an escaped quote.
    'export DB_PASSWORD="\\"Xy7k{pw}"; npm start', 'export DB_PASSWORD="\\"\\"Xy7k{pw}"; npm start',
    "export DB_PASSWORD=''\"'\"'Xy7k{pw}'; npm start", "export DB_PASSWORD=''\\''Xy7k{pw}'; npm start",
    '$env:DB_PASSWORD = """""Xy7k{pw}"; npm start', 'mysql --password "\\"Xy7k{pw}" -h db',
    # PowerShell, YAML and shell single quotes keep a backslash as written and double the quote.
    '$env:DB_PASSWORD = "Xy7k\\""{pw}"; npm start', "$env:DB_PASSWORD = 'Xy7k\\''{pw}'; npm start",
    "password: 'Xy7k\\''{pw}'", "export DB_PASSWORD='Xy7k\\'\"'\"'{pw}'",
    '$env:DB_PASSWORD = "\\""Xy7k{pw}"; npm start',
    # A backslash doubled by an outer string literal does not close the value either.
    "password = 'Xy7k\\',{pw}'", "const password = 'Xy7k\\');{pw}';", "$password = 'Xy7k\\'];{pw}';",
    "password = 'Xy7kL9am\\',{pw}'", "const cfg = JSON.parse('{\"password\":\"Xy7k\\\\\",{pw}\",\"user\":\"bob\"}');",
    "cfg = json.loads('{\"password\": \"Xy7kL9am\\\\\",{pw}\"}')", "run('export DB_PASSWORD=\"Xy7k\\\\\";{pw}\"')",
    # A value that opens with \r, \R or \N, not a line break after its label.
    'export API_KEY=\\rT9x{pw}', 'DB_PASSWORD=\\Rk{pw}7', 'set "DB_PASSWORD=\\N<3{pw}" && echo ok',
    'API_KEY: \\R{pw}7 # prod', 'environment:\n  - DB_PASSWORD=\\Rk7{pw}\n  - TZ=UTC',
)


class SecretValuePatternsTest(SecretCase):
    def stored(self, name, text):
        """The note as the write filter stores it."""
        save(self.vault, {'secret_filter': True})
        result = self.engine.note_create(f'notes/{name}.md', text)
        self.assertGreaterEqual(result['redacted'], 1)
        return (self.vault / result['source']).read_text(encoding='utf-8')

    def assert_refused(self, text):
        self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
        with self.assertRaisesRegex(ValueError, 'advisor_sensitive_input'):
            advisor._safe(self.engine.store, {'statement': text})

    def assert_secret(self, text, leaked):
        for preserve in (True, False):  # as the write filter calls it, and alone
            result, count = redact(text, self.state, preserve_status=preserve)
            self.assertGreaterEqual(count, 1, text)
            for part in leaked:
                self.assertNotIn(part, result)
        self.assert_refused(text)
        return result

    def assert_text(self, text):
        self.assertEqual(redact(text, self.state), (text, 0))
        self.assertIsNone(secret_field({'text': text}, self.state, ''))
        advisor._safe(self.engine.store, {'statement': text})

    def test_a_value_is_masked_to_its_end_and_no_further(self):
        for text, expected in EXACT:
            with self.subTest(text=text):
                for preserve in (True, False):
                    self.assertEqual(redact(text, self.state, preserve_status=preserve), (expected, 1))
                if 'SetEnvironmentVariable' not in text:  # not read in its JSON form
                    self.assertGreaterEqual(redact(json.dumps(text, ensure_ascii=False), self.state)[1], 1)
                self.assert_refused(text)
        for text, leaked in (
                # A quote inside an unescaped value still ends it; the head never shows.
                ('password="Xy7#kL9a"mN2$pQ4!', 'kL9a'),
                # A value that really ends with a backtick before its closing quote.
                ('{"password":"Synth3tic`","user":"x"}', PAT_PW)):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[1], 1)
                self.assertNotIn(leaked, redact(text, self.state)[0])

    def test_ordinary_text_stays(self):
        for text in STAYS_TEXT:
            with self.subTest(text=text):
                self.assert_text(text)

    def test_openpgp_private_key_armor_is_masked(self):
        for label in ('PGP PRIVATE KEY BLOCK', 'PGP SECRET KEY BLOCK'):
            for block in (PAT_armor(label), PAT_armor(label, headers=()), PAT_armor(label, crc=''),
                          PAT_armor(label, end=False), PAT_armor(label, crc='', end=False)):
                with self.subTest(label=label, block=block[-40:]):
                    result = self.assert_secret('GPG yedeğim:\n\n' + block + '\nsonra devam', BODY)
                    self.assertTrue(result.startswith('GPG yedeğim:\n\n'), result)
                    self.assertTrue(result.endswith('\nsonra devam'), result)
                    if not block.endswith('-----'):
                        continue
                    # A complete block also in the JSON form Jev scans, as a PEM block is.
                    escaped = json.dumps(block)
                    self.assertGreaterEqual(redact(escaped, self.state)[1], 1)
                    self.assertFalse(any(part in redact(escaped, self.state)[0] for part in BODY))

    def test_putty_private_lines_are_masked(self):
        result = self.assert_secret(PAT_PUTTY, (BODY[0], BODY[2]))
        self.assertIn('PuTTY-User-Key-File-3: ssh-ed25519', result)
        self.assertIn('AAAAC3NzaC1lZDI1NTE5AAAAIPublicSyntheticLine', result)
        for text in (PAT_armor('PGP PUBLIC KEY BLOCK'), PAT_armor('PGP SIGNATURE'),
                     PAT_armor('PGP MESSAGE'), PAT_PUTTY.split('Private-Lines')[0]):
            with self.subTest(text=text[:40]):
                self.assert_text(text)

    def test_url_password_with_reserved_characters_is_masked(self):
        for text in PAT_URL_SECRETS:
            with self.subTest(text=text):
                self.assertIn('://[REDACTED]@', self.assert_secret(text, (PAT_PW,)))

    def test_telegram_bot_token_in_a_bot_api_url_is_masked(self):
        for text in TG_FORMS:
            for form in (text, json.dumps({'log': text})):
                with self.subTest(text=form):
                    result = self.assert_secret(form, (TG_SECRET,))
                    self.assertIn('telegram.org/' if 'telegram' in form else 'example.org/', result)

    def test_a_private_key_after_a_label_is_masked_whole(self):
        for text, kept in LABELED_KEYS:
            for form in (text, json.dumps({'note': text})):
                with self.subTest(text=form[:60]):
                    result = self.assert_secret(form, (B1, B2, 'PRIVATE KEY', 'END ', 'Ab3D'))
                    if kept and form is text:
                        self.assertIn(kept, result)

    def test_a_quoted_command_held_in_a_json_string_stays_masked(self):
        # A command or config kept as a JSON string (tasks.json, an MCP or hook config, a notebook cell)
        # writes each quote as \" and each backslash as \\: the same value must be hidden at any depth.
        for command in QUOTED_COMMANDS:
            source = command.replace('{pw}', PAT_PW)
            once = json.dumps({'label': 'dev', 'command': source})
            cell = json.dumps({'cell_type': 'code', 'source': [source]})
            twice = json.dumps({'args': [once]})
            for text in (source, once, twice, json.dumps([twice]), '```json\n' + once + '\n```',
                         '```json\n' + cell + '\n```'):
                with self.subTest(text=text):
                    self.assertEqual('"label' in self.assert_secret(text, (PAT_PW,)), 'label' in text)

    def test_any_space_but_a_line_break_may_surround_the_separator(self):
        for space in (' ', ' ', ' ', '　', '\x0b', '\x0c', '\x85', '\u2028'):
            for text in ('password:' + space + 'Xy7kL9amN2pQ',
                         'Mot de passe / password' + space + ': Xy7kL9amN2pQ',
                         'API_KEY' + space + '=' + space + 'Xy7kL9amN2pQ'):
                with self.subTest(text=text):
                    self.assert_secret(text, ('Xy7kL9amN2pQ',))

    def test_possessive_turkish_labels_follow_the_same_value_rules(self):
        # The label list decides what is a secret name; the value rule decides where the value
        # ends. A possessive label (şifrem, parolası) is read with every value shape above.
        values = ('"Xy7k`"' + PAT_PW + '"', '"Xy7k""' + PAT_PW + '"', "'Xy7k''" + PAT_PW + "'",
                  '"Xy7k\\"' + PAT_PW + '"', "'Xy7k'\\''" + PAT_PW + "'", '"""Xy7k' + PAT_PW + '"""')
        for label in ('şifrem: ', 'parolası = ', 'Wi-Fi şifresi: ', '$ŞİFRENİZ = ', 'sifremiz='):
            for value in values:
                text = label + value + '; npm start'
                for depth in range(3):
                    with self.subTest(text=text):
                        self.assert_secret(text, (PAT_PW,))
                    text = json.dumps({'command': text}, ensure_ascii=False)
        for text, kept in (('{"şifrem":"Synth3ticValue99","user":"ahmet"}', '"user":"ahmet"'),
                           ("{'parolası':'Synth3ticValue99','mode':'fast'}", "'mode':'fast'"),
                           (json.dumps({'note': json.dumps({'şifreniz': 'Synth3ticValue99', 'role': 'x'},
                                                           ensure_ascii=False)}, ensure_ascii=False),
                            'role')):
            with self.subTest(text=text):
                self.assertIn(kept, self.assert_secret(text, ('Synth3ticValue99',)))
        for text in ('Şifrem:\nLone7Token99', 'parolası:\n  Ind3ntedValue99',
                     json.dumps('Şifreniz:\nLone7Token99', ensure_ascii=False)):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state)[0].count('[REDACTED]'), 1)
        # A recovery phrase quoted after its label is masked whole.
        phrase = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
        for text in ('mnemonic: "' + phrase + '"', json.dumps({'seed_phrase': phrase}),
                     json.dumps(json.dumps({'mnemonic': phrase}))):
            with self.subTest(text=text):
                result = self.assert_secret(text, phrase.split()[1:2])
                self.assertFalse(any(word in result for word in ('winner', 'sausage', 'yellow')))

    def test_the_write_filter_keeps_prose_and_masks_secrets(self):
        doc = (PAT_URL_FIELDS[1][0] + '\n\n' + PAT_PROSE[0] + '\n\n' + PAT_PROSE[1] + '\n\n```json\n'
               '{"password":"Synth3ticValue99","user":"ahmet","role":"admin"}\n```\n\n'
               + PAT_URL_SECRETS[0] + '\n\n' + PAT_armor('PGP PRIVATE KEY BLOCK') + '\n\n'
               'Wifi parolası:\nLone7Token99\n\npassword: Nbsp7Value99\n\n'
               "$env:API_KEY = 'Dbl7''Quote99x'\n\nmysql://root:P@ss#Hash7Tail99@localhost/db\n\n"
               'http://localhost:${PORT}/@vite/client\n')
        stored = self.stored('kurulum', doc)
        for kept in ('## API key:', 'Aşağıdaki adımları', 'Token:', 'Kurulumdan sonra',
                     '"user":"ahmet"', '"role":"admin"', 'mysql://[REDACTED]@localhost/db',
                     'http://localhost:${PORT}/@vite/client', PAT_URL_FIELDS[1][1]):
            self.assertIn(kept, stored)
        for secret in ('Synth3ticValue99', PAT_PW, *BODY, 'Lone7Token99', 'Nbsp7Value99', 'Quote99x',
                       'Hash7Tail99', 'Pw4Xk9zz'):
            self.assertNotIn(secret, stored)
        stored = self.stored('hermes', 'Hermes kurulum notu:\n\n' + TG_FORMS[1] + '\n')
        self.assertNotIn(TG_SECRET, stored)
        self.assertIn('https://api.telegram.org/', stored)
        self.assertIn('/getUpdates "HTTP/1.1 200 OK"', stored)
        for index, (text, kept) in enumerate(LABELED_KEYS):
            with self.subTest(text=text[:60]):
                stored = self.stored(f'anahtar-{index}', text + '\n')
                self.assertNotIn(B1, stored)
                self.assertNotIn(B2, stored)
                self.assertIn(kept or '[REDACTED]', stored)

    def test_masks_every_secret_character_that_3_24_masked(self):
        # Differential property against the 3.24.0 value rule, rebuilt from the same module
        # with only its quoted value and separator put back: whatever quoting a password uses,
        # every character of it that 3.24.0 masked is masked now. The shapes that may keep
        # more text are structural (a short or empty complete value, a label that ends its
        # line); the fields after a value and prose after a label keep their text.
        base_quoted = r"""\\{0,8}["\']\S{8,}\\{0,8}["\']"""
        gap = secrets._SPACE + '*(?::=|=>|[:=])' + secrets._VALUE_GAP
        value = ('(?:' + base_quoted + '|' + secrets._EMPTY_ASSIGNMENT + secrets._backtick_span()
                 + '|' + secrets._unquoted_value() + ')')
        # The recovery-phrase rule is not a compiled pattern and holds no quoted value.
        base = [re.compile(p.pattern.replace(gap, r'\s*(?::=|=>|[:=])\s*')
                           .replace(secrets._SECRET_VALUE, value).replace(secrets._QUOTED_VALUE, base_quoted))
                for p in secrets.BUILTIN_PATTERNS
                if isinstance(getattr(p, 'pattern', None), str) and secrets._QUOTED_ALTERNATIVES in p.pattern]
        self.assertTrue(all(secrets._QUOTED_ALTERNATIVES not in p.pattern for p in base))
        # The login pair, the assignment, the assignment with a Markdown label (#1753), setx and
        # the long flag.
        self.assertEqual(len(base), 5)

        def masked(text):
            spans, positions = [], list(range(len(text)))

            def collect(masks):
                nonlocal positions
                mapped, end = [], 0
                for start, stop, value in masks:
                    spans.append((positions[start], positions[stop - 1] + 1))
                    mapped.extend(positions[end:start])
                    mapped.extend([positions[start]] * len(value))
                    end = stop
                mapped.extend(positions[end:])
                positions = mapped

            secrets._redact_secrets(text, (), False, collect)
            return {index for start, stop in spans for index in range(start, stop)}

        plain = 'Xy7kL9amN2pQSynth3tic0123,;)]}#@:=!$%&*+-./<>?|~^'
        dialects = (  # opening, closing, atoms that put a quote or a backslash inside
            ('"', '"', ('\\"', '\\\\', '\\$', "'", '\\`')),                 # bash, double
            ("'", "'", ("'\\''", "'\"'\"'", '\\', '"', '`')),               # bash, single
            ('"', '"', ('`"', '""', '``', '\\', "'", '`$')),                # PowerShell, double
            ("'", "'", ("''", '\\', '"', '`')),                             # PowerShell, single
            ('"', '"', ('""', '^', '\\', "'")),                             # cmd
            ("'", "'", ("''", '\\', '"')),                                  # YAML, single
            ('"', '"', ('\\"', '\\\\', "'")),                               # YAML and JSON
            ('"""', '"""', ('"x', '\\"', "'", '\\\\')),                     # Python, triple
            ("'", "'", ("\\'", '"', '\\\\')),                               # Python, JS, PHP single
            ('"', '"', ('\\\\"', "'")),                  # JSON text inside a single-quoted literal
            ('', '', ('\\r', '\\R', '\\N', '\\t')))                         # unquoted, escapes
        labels = ('password=', 'PASSWORD: ', 'export DB_PASSWORD=', '$env:DB_PASSWORD = ',
                  '{"password":', '"api_key": ', 'setx API_KEY ', '--password ', 'token := ',
                  'SetEnvironmentVariable("DB_PASSWORD", ', "os.environ['SECRET_KEY'] = ", 'parola: ',
                  # Possessive Turkish labels: the value rule is the same after them.
                  'şifrem: ', 'parolası = ', 'Wi-Fi şifresi: ', '"şifreniz": ', 'PAROLAMIZ=',
                  '$sifren = ')
        suffixes = ('', '; npm start', ' # yorum', ',"user":"bob"}', '}', ')', ' && echo ok', '\n',
                    ', "Machine")', 'x', 'Tail9', '.', '", "', "'", '"', '\\n', ',', ';x"', ')y')

        def encode(text, depth):
            for _ in range(depth):
                text = json.dumps(text, ensure_ascii=False)[1:-1]
            return text

        for seed in (7, 11, 13):
            rng = random.Random(seed)
            for _ in range(700):
                opening, closing, atoms = rng.choice(dialects)
                body = ''.join(rng.choice(atoms) if rng.random() < 0.45 else
                               ''.join(rng.choice(plain) for _ in range(rng.randint(1, 5)))
                               for _ in range(rng.randint(1, 8)))
                while len(body) < 8 or not any(c.isalnum() for c in body):
                    body += rng.choice(plain)
                depth = rng.choice((0, 0, 1, 2, 3))
                pieces = [encode(piece, depth) for piece in
                          (rng.choice(labels), opening, body, closing, rng.choice(suffixes))]
                text = ''.join(pieces)
                start = len(pieces[0]) + len(pieces[1])
                secret = set(range(start, start + len(pieces[2])))
                covered = masked(text)
                before = {index for pattern in base for match in pattern.finditer(text)
                          for index in range(*match.span())}
                with self.subTest(seed=seed, text=text):
                    self.assertFalse((before & secret) - covered)
                    # The spans above are the ones redact() replaces.
                    shown = redact(text, self.state)[0]
                    self.assertEqual(shown.replace('[REDACTED]', ''), ''.join(
                        char for index, char in enumerate(text) if index not in covered))
            # Compact JSON keeps the fields after a password, raw and in the JSON form Jev scans.
            for _ in range(100):
                password = ''.join(rng.choice(plain) for _ in range(rng.randint(8, 20)))
                for text in (json.dumps({'password': password, 'user': 'bob'}, separators=(',', ':')),
                             json.dumps({'note': json.dumps({'api_key': password, 'role': 'admin'})})):
                    with self.subTest(seed=seed, text=text):
                        shown, count = redact(text, self.state)
                        self.assertEqual(count, 1)
                        self.assertNotIn(password, shown)
                        self.assertTrue('"user":"bob"' in shown or 'role' in shown)

    def test_set_environment_variable_values_still_mask(self):
        for text, secret in (
                ('[Environment]::SetEnvironmentVariable("API_KEY", `$Xy7kL9am2, "User")', 'Xy7kL9am2'),
                ('[Environment]::SetEnvironmentVariable("API_KEY",`Xy7kL9amN2pQ`,"User")', 'Xy7kL9amN2pQ'),
                ('setx API_KEY `Xy7kL9amN2pQ`', 'Xy7kL9amN2pQ'),
                ('setx API_KEY `Xy7kLamNpQzR`Q4', 'Xy7kLamNpQzR')):
            with self.subTest(text=text):
                self.assert_secret(text, (secret,))

    def test_set_environment_variable_chain_is_scanned_in_linear_time(self):
        # A long run with no space and no digit used to start a new scan to the end of the run
        # at every repetition. Linear text of this size takes a small fraction of a second.
        units = ('SetEnvironmentVariable("TOKEN",', "SetEnvironmentVariable('TOKEN',",
                 'SetEnvironmentVariable("TOKEN",`', 'SetEnvironmentVariable("TOKEN","')
        for unit in units:
            text = (unit * (400_000 // len(unit) + 1))[:400_000]
            with self.subTest(unit=unit):
                started = time.perf_counter()
                redact(text, self.state)
                self.assertLess(time.perf_counter() - started, 3.0)

    def test_hostile_shapes_stay_linear(self):
        for text in ('x://u:' + '#' * 50000 + '@', 'x://u:' + '@a' * 30000,
                     'password: "' + '\\"' * 30000, 'password:' + '\n ' * 30000,
                     '-----BEGIN PGP PRIVATE KEY BLOCK-----\n' + 'Comment: x\n' * 20000,
                     'Private-Lines: 9\n' + 'AAAA\n' * 30000, 'x://u:' + '/@' * 30000, 'x://u:p#q@' * 30000,
                     'password:' + '\\n\\t' * 30000, 'password:\n\n\n' * 10000,
                     'password: "a' + '"' * 30000, "password: 'a" + "'\\''" * 10000,
                     'x://a@b:' + '#' * 50000 + '@', 'x://a@b:#' + ',x=' * 30000,
                     'x://u:p@db/' + ';x=' * 30000 + '@a.b',
                     'password: "a' + '`"' * 30000, 'x://u:p' + '@a.b"' * 30000, 'x://u:p@a.b' + '"' * 50000 + '@',
                     'password: \\"a' + '\\"\\"' * 30000, 'password: \\"a' + '\\\\\\"' * 30000,
                     'password: \\"' + '`\\"' * 30000, "password: 'a" + "'\\\\''" * 20000,
                     ('password: \\"aaaa\\"\\"bbbbbbbb\\" ') * 20000, 'password: \\"\\"\\"' + 'a\\"\\"\\"' * 20000,
                     'password: "' + '""' * 50000, "password: '" + "'\"'\"'" * 20000,
                     'password: \\"' + '\\"\\"' * 50000, 'password: \\"' + '\\\\\\"' * 50000,
                     'password: "' + 'a"x' * 50000, 'password: "abcdefgh' + '\\\\' * 50000 + 'x',
                     'password: \\"abcdefgh' + '\\\\\\\\' * 30000 + 'x', 'password="' * 20000,
                     'password = """' + 'a"' * 50000, 'password=' + '"""""""a' * 20000,
                     '{"password":"ab","user":"x"}' * 10000,
                     "password = 'Xy7k" + "\\\\'," * 30000, 'API_KEY=' + '\\R' * 50000,
                     'password:' + '\\N' * 50000 + 'x1'):
            with self.subTest(text=text[:20]):
                started = time.monotonic()
                redact(text, self.state)
                self.assertLess(time.monotonic() - started, 5)


if __name__ == '__main__':
    unittest.main()
