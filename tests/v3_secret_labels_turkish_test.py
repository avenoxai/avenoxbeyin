"""Turkish password labels and wallet recovery phrases.

The secret detector must read the everyday Turkish forms of the password label
(şifresi, şifreniz, parolanız, parolam, şifremiz), and a run of BIP39 recovery
words, the same way it reads Şifre: and password:, in the write filter and in
the outside-the-vault check. All values are synthetic; the recovery phrases are
the public BIP39 test vectors and hold no funds.
"""
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as runtime  # noqa: E402
import beyin_v3_jev as advisor  # noqa: E402
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

VALUE = 'Synth3ticValue99'
PHRASE_12 = 'legal winner thank year wave sausage worth useful legal winner thank yellow'
PHRASE_24 = ' '.join(['abandon'] * 23 + ['art'])

TURKISH_LABELS = (
    'Wi-Fi şifresi: {}', 'Geçici şifreniz: {}', 'Parolanız: {}', 'Parolam: {}',
    'E-posta şifremiz: {}', 'Banka şifresi = {}', 'ŞİFRESİ: {}', 'PAROLANIZ={}',
    'Şifren: {}', 'parolasi: {}', 'sifreniz: {}', 'WIFI_SIFRESI={}', 'parolamız: {}',
    '<şifresi>{}</şifresi>',
)
# Labels that name the act or the policy, not a value, and status lines.
TURKISH_PROSE = (
    'Şifreleme: AES256GCM ile yapılıyor',
    'parolasız: girişlerde kullanılabilir',
    'Şifreyi değiştirmek için ayarları aç.',
    'Parolanızı kimseyle paylaşmayın.',
)

SEED_CASES = (
    'Cüzdan kurtarma kelimeleri: ' + PHRASE_12,
    'seed phrase: ' + PHRASE_12,
    'mnemonic = "' + PHRASE_12 + '"',
    PHRASE_12.upper(),
    PHRASE_24,
    '\n'.join(f'{n}. {word}' for n, word in enumerate(PHRASE_12.split(), 1)),
    '\n'.join('- ' + word for word in PHRASE_12.split()),
    ', '.join(PHRASE_12.split()),
    'Yedek: ' + PHRASE_12 + '. Kasada saklı.',
    'MNEMONIC=' + PHRASE_12.replace(' ', '_'),
)
_WORDS_12 = PHRASE_12.split()
# A phone keyboard capitalizes the first word of every sentence and line, so a phrase
# typed on a phone starts with a capital; a capital must not break the run.
AUTO_CAPITALIZED = (
    ' '.join([_WORDS_12[0].title()] + _WORDS_12[1:]),
    '\n'.join(word.title() for word in _WORDS_12),
    '\n'.join(f'{n}. {word.title()}' for n, word in enumerate(_WORDS_12, 1)),
    'Kurtarma kelimeleri:\n' + ' '.join([_WORDS_12[0].title()] + _WORDS_12[1:]),
    'Legal Winner Thank Year Wave Sausage Worth Useful Legal Winner Thank Yellow',
    'Legal winner thank year wave sausage. Worth useful legal winner thank yellow.',
)
# Layouts a copied phrase takes in a vault: a Markdown table, a web page with no-break
# spaces, a JSON array, and other numbering styles and separators.
COPIED_LAYOUTS = (
    '\n'.join(f'| {n} | {word} |' for n, word in enumerate(_WORDS_12, 1)),
    ' '.join(_WORDS_12),
    '　'.join(_WORDS_12),
    '\r'.join(_WORDS_12),
    '[' + ', '.join(f'"{word}"' for word in _WORDS_12) + ']',
    '{"mnemonic": [' + ', '.join(f'"{word}"' for word in _WORDS_12) + ']}',
    ' '.join(f'({n}) {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'- {n}. {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'{n} - {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'#{n} {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'{n:03d} {word}' for n, word in enumerate(_WORDS_12, 1)),
    '; '.join(_WORDS_12),
    ' | '.join(_WORDS_12),
    ' / '.join(_WORDS_12),
    # An Obsidian callout or a blockquote starts every line with `>`.
    ('> [!warning] Cüzdan kurtarma kelimeleri\n> ' + ' '.join(_WORDS_12[:6]) + '\n> '
     + ' '.join(_WORDS_12[6:])),
    '\n'.join(f'> {n}. {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join('> > ' + word for word in _WORDS_12),
    '\n'.join('>' + word for word in _WORDS_12),
    '\r\n'.join('> - ' + word for word in _WORDS_12),
    # A number with a colon (a YAML map), and typographic dashes and bullets.
    'kelimeler:\n' + '\n'.join(f'  {n}: {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'{n} – {word}' for n, word in enumerate(_WORDS_12, 1)),
    '\n'.join(f'{n} — {word}' for n, word in enumerate(_WORDS_12, 1)),
    ' · '.join(_WORDS_12),
    '\n'.join('◦ ' + word for word in _WORDS_12),
    '\n'.join('▪ ' + word for word in _WORDS_12),
    # A numbered JSON map, as front matter stores one, compact and indented.
    '{' + ', '.join(f'"{n}": "{word}"' for n, word in enumerate(_WORDS_12, 1)) + '}',
    '{\n' + ',\n'.join(f'    "{n}": "{word}"' for n, word in enumerate(_WORDS_12, 1)) + '\n}',
)
SEED_PROSE = (
    # Eleven wordlist words, one short of a phrase, in any case or layout.
    ' '.join(_WORDS_12[:11]),
    ' '.join(word.title() for word in _WORDS_12[:11]),
    '\n'.join(f'| {n} | {word} |' for n, word in enumerate(_WORDS_12[:11], 1)),
    # English prose: function words such as "the", "to" and "we" are not BIP39 words.
    'We need to review the budget and plan the next release with the whole team after lunch today.',
    'The Legal Winner Of The Year Was Thanked With A Wave And A Sausage.',
    'Kasım ayında yeni cüzdan uygulamasını deneyip kurtarma ifadesini kağıda yazmayı planlıyorum.',
    # Mixed case and glued words are not phrase words.
    'LEgal WInner THank YEar WAve SAusage WOrth USeful LEgal WInner THank YEllow',
    'use_mnemonic = True',
    'random seed = 42',
)


class TurkishPasswordLabelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def test_possessive_labels_are_masked_by_the_write_filter(self):
        save(self.vault, {'secret_filter': True})
        lines = [label.format(VALUE) for label in TURKISH_LABELS]
        result = self.engine.note_create('notes/ev.md', '\n'.join(lines) + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertNotIn(VALUE, stored)
        self.assertEqual(result['redacted'], len(lines))

    def test_possessive_labels_are_seen_by_the_outside_write_check(self):
        for label in TURKISH_LABELS:
            text = label.format(VALUE)
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn(VALUE, filtered)
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def test_status_lines_and_prose_stay_text(self):
        for text in ('Şifreniz: değiştirildi.', 'Parolanız: yenilenecek.', 'Şifresi: sıfırlandı.'):
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state, preserve_status=True), (text, 0))
        for text in TURKISH_PROSE:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))


class RecoveryPhraseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def test_recovery_phrases_are_masked_whole(self):
        for text in SEED_CASES:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                for word in ('sausage', 'SAUSAGE', 'useful', 'yellow', 'abandon'):
                    self.assertNotIn(word, filtered)
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')
        # A label rule must not take the first long word alone and leave the rest visible.
        filtered, _ = redact('mnemonic: abstract absurd ' + PHRASE_12[:-len(' yellow')], self.state)
        self.assertNotIn('absurd', filtered)
        self.assertNotIn('sausage', filtered)
        self.assertEqual(redact('Yedek: ' + PHRASE_12 + '. Kasada saklı.', self.state),
                         ('Yedek: [REDACTED]. Kasada saklı.', 1))

    def test_capitalized_and_copied_layouts_are_masked(self):
        for text in AUTO_CAPITALIZED + COPIED_LAYOUTS:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                for word in ('sausage', 'useful', 'yellow'):
                    self.assertNotIn(word, filtered.lower())
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def test_write_filter_stores_no_capitalized_or_copied_phrase(self):
        save(self.vault, {'secret_filter': True})
        for n, text in enumerate(AUTO_CAPITALIZED + COPIED_LAYOUTS):
            with self.subTest(text=text):
                result = self.engine.note_create(f'notes/cuzdan-{n}.md', text + '\n')
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertNotIn('sausage', stored.lower())
                self.assertIn('[REDACTED]', stored)

    def test_zero_width_character_does_not_hide_a_phrase(self):
        text = PHRASE_12.replace('thank year', 'thank​ year', 1).replace('worth', 'wo​rth')
        filtered, count = redact(text, self.state)
        self.assertGreaterEqual(count, 1)
        self.assertNotIn('sausage', filtered)

    def test_write_filter_stores_no_phrase(self):
        save(self.vault, {'secret_filter': True})
        result = self.engine.note_create('notes/cuzdan.md', SEED_CASES[0] + '\n' + SEED_CASES[5] + '\n')
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertNotIn('sausage', stored)
        self.assertIn('[REDACTED]', stored)

    def test_wordlist_is_the_published_bip39_english_list(self):
        import hashlib
        import beyin_v3_secrets
        words = beyin_v3_secrets._BIP39_ENGLISH.split()
        self.assertEqual(len(words), 2048)
        self.assertEqual(hashlib.sha256(('\n'.join(words) + '\n').encode()).hexdigest(),
                         '2f5eed53a4727b4bf8880d8f3f199efc90e58503646d9ff8eff3a2ed3b24dbda')

    def test_prose_and_short_word_runs_stay_text(self):
        for text in SEED_PROSE:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))


class RecoveryPhraseListTest(unittest.TestCase):
    """A phrase sent as a list inside a structured request, one word per element."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def facts_cases(self):
        title = [word.title() for word in _WORDS_12]
        return (
            {'kurtarma_kelimeleri': list(_WORDS_12)},
            {'seed': title},
            {'yedek': [{'kelimeler': list(_WORDS_12)}]},
            {'yedek': [[*_WORDS_12[:6]], [*_WORDS_12[6:]]]},
            {'kelimeler': [f'{n}. {word}' for n, word in enumerate(_WORDS_12, 1)]},
            # The same phrase split over an object: a numbered map, a list of objects, one
            # key per word, two halves under two keys.
            {'kurtarma_kelimeleri': {str(n): word for n, word in enumerate(_WORDS_12, 1)}},
            {'kurtarma': [{'no': n, 'kelime': word} for n, word in enumerate(_WORDS_12, 1)]},
            {'kurtarma': [{'no': str(n), 'kelime': word} for n, word in enumerate(_WORDS_12, 1)]},
            {f'kelime_{n}': word for n, word in enumerate(_WORDS_12, 1)},
            {'ilk': list(_WORDS_12[:6]), 'son': list(_WORDS_12[6:])},
            # A masked element before the words must not stop the words from being read.
            {'cuzdan': ['Şifre: ' + VALUE] + list(_WORDS_12)},
            {'cuzdan': {'sifre': VALUE, **{str(n): word for n, word in enumerate(_WORDS_12, 1)}}},
        )

    def test_the_outside_write_check_reads_a_list_as_one_text(self):
        for facts in self.facts_cases():
            request = {'source': 'notes/c.md', 'text': 'Cüzdan yedeği.', 'metadata': {'facts': facts}}
            with self.subTest(facts=facts):
                found = secret_field(request, self.state, '')
                self.assertIsNotNone(found)
                self.assertTrue(found.startswith('metadata.facts'), found)
        self.assertEqual(secret_field(list(_WORDS_12), self.state, '--tag'), '--tag')
        # The answer names the field that holds the whole phrase, never a word of it.
        numbered = {str(n): word for n, word in enumerate(_WORDS_12, 1)}
        self.assertEqual(secret_field({'metadata': {'facts': {'kelimeler': numbered}}}, self.state, ''),
                         'metadata.facts.kelimeler')
        self.assertEqual(secret_field(tuple(_WORDS_12), self.state, 'stdin'), 'stdin')

    def test_the_write_filter_masks_a_facts_list(self):
        save(self.vault, {'secret_filter': True})
        for n, facts in enumerate(self.facts_cases()):
            with self.subTest(facts=facts):
                result = self.engine.note_create(f'notes/liste-{n}.md', 'Cüzdan yedeği.\n',
                                                 metadata={'facts': facts})
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                for word in ('sausage', 'useful', 'yellow', VALUE.lower()):
                    self.assertNotIn(word, stored.lower())
                self.assertIn('[REDACTED]', stored)
                self.assertGreaterEqual(result['redacted'], 1)

    def test_the_refuse_policy_refuses_a_facts_list(self):
        from beyin_v3_secrets import OutsideSecretRefused
        self.engine.secret_policy = 'refuse'
        for n, facts in enumerate(self.facts_cases()):
            with self.subTest(facts=facts):
                with self.assertRaises(OutsideSecretRefused):
                    self.engine.note_create(f'notes/ret-{n}.md', 'Cüzdan yedeği.\n',
                                            metadata={'facts': facts})
                self.assertFalse((self.vault / f'notes/ret-{n}.md').exists())

    def test_short_lists_and_ordinary_tags_stay(self):
        save(self.vault, {'secret_filter': True})
        facts = {'etiketler': list(_WORDS_12[:11]), 'renkler': ['red', 'blue', 'green'],
                 'sayilar': [1, 2, 3]}
        self.assertIsNone(secret_field({'metadata': {'facts': facts}}, self.state, ''))
        result = self.engine.note_create('notes/etiket.md', 'Etiketler.\n', metadata={'facts': facts})
        self.assertEqual(result['redacted'], 0)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn('sausage', stored)
        others = (
            {'harita': {str(n): word for n, word in enumerate(_WORDS_12[:11], 1)}},
            {'kayitlar': [{'no': n, 'kelime': word} for n, word in enumerate(_WORDS_12[:11], 1)]},
            # Short values under a secret-like key are not one long value when read together.
            {'token': ['none', 'expired'], 'parola': ['güçlü', 'uzun'], 'secret': ['yok', 'var']},
        )
        for n, facts in enumerate(others):
            with self.subTest(facts=facts):
                self.assertIsNone(secret_field({'metadata': {'facts': facts}}, self.state, ''))
                result = self.engine.note_create(f'notes/diger-{n}.md', 'Etiketler.\n',
                                                 metadata={'facts': facts})
                self.assertEqual(result['redacted'], 0)

    def test_only_the_strings_of_the_phrase_are_masked(self):
        save(self.vault, {'secret_filter': True})
        facts = {'proje': 'Cüzdan yedeği', 'tarih': '2026-12-10',
                 'kelimeler': {str(n): word for n, word in enumerate(_WORDS_12, 1)}}
        result = self.engine.note_create('notes/kismi.md', 'Yedek.\n', metadata={'facts': facts})
        self.assertEqual(result['redacted'], 1)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn('Cüzdan yedeği', stored)
        self.assertIn('2026-12-10', stored)
        self.assertNotIn('sausage', stored)
        self.assertEqual(stored.count('[REDACTED]'), 12)

    def test_a_deeply_nested_request_is_read_once(self):
        # Every level used to join and read all the strings below it again.
        nested = ['x' * 20000, 'y' * 20000]
        for _ in range(300):
            nested = [nested]
        self.assertIsNone(secret_field({'metadata': {'facts': {'k': nested}}}, self.state, ''))
        self.assertEqual(self.engine._protect_metadata({'facts': {'k': nested}})[1], 0)

    def test_the_jev_gate_refuses_a_phrase_split_over_values(self):
        import types
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        for facts in self.facts_cases():
            with self.subTest(facts=facts):
                with self.assertRaises(ValueError):
                    _safe(store, {'facts': facts})
        _safe(store, {'facts': {'etiketler': list(_WORDS_12[:11]), 'durum': ['none', 'expired']}})

    def test_the_cli_refuses_or_masks_callouts_and_facts_lists(self):
        import json
        import subprocess
        from v3_package_helpers import inherited_env, isolated_env
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1',
                            BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        cli = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), '--json']
        callout = COPIED_LAYOUTS[14]
        self.assertTrue(callout.startswith('> [!warning]'))
        numbered = {str(n): word for n, word in enumerate(_WORDS_12, 1)}
        payloads = (('callout', {'text': callout}),
                    ('facts', {'text': 'Cüzdan yedeği.',
                               'metadata': {'facts': {'kurtarma_kelimeleri': list(_WORDS_12)}}}),
                    ('map', {'text': 'Cüzdan yedeği.', 'metadata': {'facts': {'kelimeler': numbered}}}),
                    ('objects', {'text': 'Cüzdan yedeği.', 'metadata': {'facts': {'kurtarma': [
                        {'no': n, 'kelime': word} for n, word in enumerate(_WORDS_12, 1)]}}}),
                    ('keys', {'text': 'Cüzdan yedeği.', 'metadata': {'facts': {
                        f'kelime_{n}': word for n, word in enumerate(_WORDS_12, 1)}}}),
                    ('masked-first', {'text': 'Cüzdan yedeği.', 'metadata': {'facts': {
                        'cuzdan': ['Şifre: ' + VALUE] + list(_WORDS_12)}}}))

        def create(name, cwd, payload):
            done = subprocess.run(cli + ['note-create'], cwd=cwd, env=env, capture_output=True,
                                  input=json.dumps(dict(payload, source=f'notes/{name}.md')).encode(),
                                  timeout=300)
            path = self.vault / 'notes' / f'{name}.md'
            return done, path.read_text(encoding='utf-8') if path.exists() else None

        for name, payload in payloads:
            with self.subTest(where='outside, filter off', payload=name):
                done, stored = create(name + '-out', outside, payload)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIsNone(stored)
        save(self.vault, {'secret_filter': True})
        for name, payload in payloads:
            with self.subTest(where='inside, filter on', payload=name):
                done, stored = create(name + '-in', self.vault, payload)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('sausage', stored)
                self.assertNotIn(VALUE, stored)
                self.assertIn('[REDACTED]', stored)


def nfd(text):
    return unicodedata.normalize('NFD', text)


# (text, what the filter leaves of it), in the composed (NFC) spelling. macOS file names and some
# PDF and web copies hold the decomposed one: `s` + U+0327 instead of `ş`.
DECOMPOSED_SECRETS = (
    ('Şifre: ' + VALUE, '[REDACTED]'),
    ('ŞİFRE: ' + VALUE, '[REDACTED]'),
    ('Müşteri paneli, şifreniz: ' + VALUE + ' (değiştir)', 'Müşteri paneli, [REDACTED] (değiştir)'),
    ('**Şifre:** ' + VALUE + ' gün içinde', '**Şifre:** [REDACTED] gün içinde'),
    ('| Şifre | ' + VALUE + ' | açıklama |', '| Şifre | [REDACTED] | açıklama |'),
    ('<şifre>' + VALUE + '</şifre>', '<şifre>[REDACTED]</şifre>'),
    ('özel anahtar: ' + VALUE, '[REDACTED]'),
    ('Özel anahtar 0x' + 'ab12' * 16 + ' güncel', 'Özel anahtar [REDACTED] güncel'),
    ('erişim anahtarı: ' + VALUE, '[REDACTED]'),
    ('DB_ŞİFRE=' + VALUE, '[REDACTED]'),
    ('{"şifre": "' + VALUE + '", "ölçü": "ağır"}', '{[REDACTED], "ölçü": "ağır"}'),
    # The value itself starts or ends with a decomposed letter: no half letter stays behind.
    ('Şifre: Synth3ticş', '[REDACTED]'),
    ('parola: üç9Synth3tiç, sonra', '[REDACTED], sonra'),
    ('**şifre:** çSynth3ticğ', '**şifre:** [REDACTED]'),
)
DECOMPOSED_PROSE = TURKISH_PROSE + (
    'Müşteri görüşmesi öğleden sonra; ölçüm sonuçları çoğaltıldı.',
    'Şifre değiştirme ekranı güncellendi.',
    'Dosya yaklaşık 5,2 bin token: özetlemeden sonra',
    'Parola: değişti',
    'şifre: ölçüldü',
    '**Şifre:** güncellendi',
    '| şifre | değiştirildi |',
    'Şifreler: güncel liste aşağıda',
)


class DecomposedTurkishLabelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        self.vault.mkdir()
        self.state = root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def literals(self, *values):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'secret-patterns.txt').write_text('\n'.join(values) + '\n', encoding='utf-8')

    def test_a_decomposed_label_is_masked_like_the_composed_one(self):
        store = runtime.MemoryStore(self.state, self.vault)
        for text, expected in DECOMPOSED_SECRETS:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (expected, 1))
                self.assertEqual(redact(nfd(text), self.state), (nfd(expected), 1))
                self.assertEqual(redact(nfd(expected), self.state), (nfd(expected), 0))
                self.assertEqual(secret_field({'text': nfd(text)}, self.state, ''), 'text')
                with self.assertRaises(ValueError):
                    advisor._safe(store, {'statement': nfd(text)})

    def test_every_possessive_label_is_masked_decomposed(self):
        for label in TURKISH_LABELS:
            for text in (nfd(label.format(VALUE)), nfd('Güncel not: ' + label.format(VALUE)),
                         nfd(label.format(VALUE)).replace('i', 'i\u200b', 1)):
                with self.subTest(text=text):
                    filtered, count = redact(text, self.state)
                    self.assertEqual(count, 1)
                    self.assertNotIn(VALUE, filtered)

    def test_decomposed_prose_stays_as_written(self):
        for text in DECOMPOSED_PROSE:
            with self.subTest(text=text):
                self.assertEqual(redact(text, self.state), (text, 0))
                self.assertEqual(redact(nfd(text), self.state), (nfd(text), 0))
        for text in ('Şifreniz: değiştirildi.', 'Parolanız: güncellendi.', 'Şifresi: sıfırlanmış.'):
            with self.subTest(text=text):
                self.assertEqual(redact(nfd(text), self.state, preserve_status=True), (nfd(text), 0))

    def test_the_write_filter_keeps_the_decomposed_rest_of_the_note(self):
        save(self.vault, {'secret_filter': True})
        body = nfd('Müşteri görüşmesi\n\nŞifre: ' + VALUE + '\nŞifre: değiştirildi.\nÖğleden sonra ölçüm.\n')
        result = self.engine.note_create('notes/ayrisik.md', body)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertEqual(result['redacted'], 1)
        self.assertIn(body.replace(nfd('Şifre: ') + VALUE, '[REDACTED]').strip(), stored)

    def test_custom_literals_match_in_either_unicode_form(self):
        literal = 'gizliçözümkodu'
        for stored in (literal, nfd(literal)):
            self.literals(stored)
            for text in ('Şu ' + literal + ' öğesi', nfd('Şu ' + literal + ' öğesi')):
                with self.subTest(stored=ascii(stored), text=ascii(text)):
                    self.assertEqual(redact(text, self.state), (text.replace(
                        literal, '[REDACTED]').replace(nfd(literal), '[REDACTED]'), 1))
            # Dropping the marks instead of composing them would mask this other word.
            self.assertEqual(redact('gizlicozumkodu', self.state), ('gizlicozumkodu', 0))

    def test_a_short_decomposed_value_under_an_ascii_label_stays_masked(self):
        # 3.31.0 masked these: the raw text holds eight characters. Only a word is let through.
        for text, count in (('password: üçşğö12', 1), ('Parola: Ağ12xYz', 1), ('password=GüZeLiM', 1), ('Parola: değişti', 0)):
            with self.subTest(text=text):
                self.assertEqual(redact(nfd(text), self.state)[1], count)

    def test_a_circumflex_literal_matches_in_either_unicode_form(self):
        self.literals('kâğıt-gemi')
        for text in ('kod kâğıt-gemi son', nfd('kod kâğıt-gemi son')):
            with self.subTest(text=ascii(text)):
                self.assertEqual(redact(text, self.state), ('kod [REDACTED] son', 1))

    def test_a_custom_literal_still_matches_exactly_as_written(self):
        # The literal ends in a bare `s` that a mark follows in the text, or is short once composed.
        for literal, text, expected in (
                (nfd('kodş') + 'es', 'x ' + nfd('kodşeş') + ' y', 'x [REDACTED] y'),
                (nfd('şş'), 'x ' + nfd('şş') + ' y', 'x [REDACTED] y'),
                ('kodes', 'x ' + nfd('kodeş') + ' y', 'x [REDACTED] y')):
            with self.subTest(literal=ascii(literal)):
                self.literals(literal)
                self.assertEqual(redact(text, self.state), (expected, 1))

    def test_a_token_before_a_combining_mark_is_still_masked(self):
        token = 'ghp_' + 'Q7xK2mN9pL4vR8tZ1wY6sB3dF5hJ0cA2eG4s'
        self.assertEqual(redact('x ' + token + '\u0327 y', self.state), ('x [REDACTED] y', 1))

    def test_decomposed_runs_stay_linear(self):
        for text in (nfd('ş') * 150000, 's' + '\u0327\u0301' * 150000, nfd('Şifre: ') * 40000,
                     nfd('Şifre: ') + nfd('ş') * 150000, 'token: ' + 's' + '\u0327\u0301' * 100000,
                     nfd('Şifre: ' + VALUE + '\n') * 10000):
            with self.subTest(text=ascii(text[:12]), length=len(text)):
                started = time.monotonic()
                redact(text, self.state)
                self.assertLess(time.monotonic() - started, 15.0)


if __name__ == '__main__':
    unittest.main()
