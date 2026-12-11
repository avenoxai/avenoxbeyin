"""Recovery-phrase detector precision.

A wallet recovery phrase carries its own check: a BIP39 phrase has 12, 15, 18, 21 or 24
words and a checksum over them, an Electrum seed a version prefix. An ordinary English
word list (tags, enum values, a grocery list) made only of words from the BIP39 list
usually has neither, so it stays text unless a recovery-phrase label stands next to it, or
it is numbered, laid out as a card, or kept one word per key or record (twelve list words or
more of those are masked whole, as the plain run rule did, see v3_secret_phrase_numbered_test).
Every window of a phrase length is checked wherever it starts (recall comes first, see
v3_secret_phrase_recall_test), so a longer list has more windows that can pass by chance:
the share of ordinary lists still masked is measured here against the documented numbers
(the plain run rule, the first form of this detector, masked all of them). Only the phrase
itself is masked, and a phrase split over two top-level request fields is named. All
phrases are public test vectors and hold no funds.
"""
from pathlib import Path
import json
import random
import subprocess
import sys
import tempfile
import types
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
from beyin_v3_preferences import save  # noqa: E402
from beyin_v3_secrets import _BIP39_ENGLISH, redact, secret_field  # noqa: E402
from beyin_v3_sync import SyncEngine  # noqa: E402

PHRASE_12 = 'legal winner thank year wave sausage worth useful legal winner thank yellow'.split()
PHRASE_24 = ['abandon'] * 23 + ['art']
ELECTRUM_12 = 'wild father tree among universe such mobile favorite target dynamic credit identify'.split()

# Ordinary lists whose every word happens to be on the BIP39 list.
TAGS = ['music', 'video', 'travel', 'health', 'family', 'work', 'home', 'food', 'sport',
        'news', 'game', 'movie']
GROCERY = ['milk', 'bread', 'cheese', 'egg', 'apple', 'butter', 'sugar', 'salt', 'rice',
           'fish', 'chicken', 'onion']
ENUM_FACTS = {'status': 'open', 'priority': 'high', 'area': 'health', 'type': 'task',
              'owner': 'team', 'step': 'review', 'size': 'small', 'risk': 'high',
              'feel': 'happy', 'season': 'winter', 'device': 'phone', 'place': 'office'}
# Everyday words that are on the BIP39 list, the stuff of tag and enum lists.
TAG_VOCABULARY = """angry animal apple art aunt autumn baby banana beach bike biology bird book
bread brother budget bus busy butter cable calm camera car cat charge cheese chicken child city
close cloud code coffee country cousin dance desert design dinner doctor dog door draft dream egg
energy family father fish fitness flight focus food forest friend game garden gift habit happy
health high history holiday home horse hospital hotel idea idle island juice kitchen language
laptop large later learn lemon lesson light love lunch math milk morning mother mountain movie
music nature news note nurse ocean office onion open orange paper party pencil phone photo pizza
potato print project rain rent report review rice ride river room run sad salad salt school
science screen sister skill sleep small snow solar sport spring student sugar summer sunny swim
task taxi team ticket tired today tomato train travel trip uncle video walk water weather wedding
window winter work""".split()
# The share of ordinary lists of n list words that is still masked, as stated in
# docs/v3/PREFERENCES.md. A window of 12 words passes the BIP39 check once in 16, longer ones
# once in 32 to 256, an Electrum window about once in 215; a list of n words has n - 11
# windows of 12, so the share is about 1 - exp(-expected passing windows).
STATED_SHARE = {12: 0.07, 16: 0.35, 20: 0.57, 24: 0.76, 40: 0.97}

# Lists keep the order their author gave them, so the wallet check can tell them apart.
ORDINARY_FACTS = (
    {'tags': TAGS},
    {'alisveris': GROCERY},
    {'renkler': ['blue', 'green', 'yellow', 'orange', 'black', 'pink'],
     'malzeme': ['milk', 'bread', 'cheese', 'egg', 'apple', 'butter']},
    # Fewer than twelve one-word entries next to a list: the run is still checked.
    {'tags': TAGS[:8], 'status': 'open', 'area': 'health', 'size': 'small'},
)
# Twelve one-word entries or more of a map or of records have no order of their own (keys may
# come sorted in any way), so they are masked whole, as the plain run rule did: the price of not
# losing a phrase kept one word per key.
ENTRY_FACTS = (
    ENUM_FACTS,
    {f'bayrak_{n}': value for n, value in enumerate(['true', 'false', 'true', 'true', 'false',
                                                     'false', 'true', 'false', 'true', 'true',
                                                     'false', 'true'], 1)},
    {'aylar': [{'durum': 'open', 'oncelik': 'high', 'alan': 'health'},
               {'durum': 'open', 'oncelik': 'high', 'alan': 'family'},
               {'durum': 'open', 'oncelik': 'small', 'alan': 'travel'},
               {'durum': 'open', 'oncelik': 'high', 'alan': 'work'}]},
)


class RecoveryPhrasePrecisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.vault = self.root / 'vault'
        self.vault.mkdir()
        self.state = self.root / 'state'
        self.engine = SyncEngine(self.vault, self.state)

    def test_ordinary_english_word_lists_stay_text(self):
        for words in (TAGS, GROCERY, list(ENUM_FACTS.values())):
            for text in (' '.join(words), ', '.join(words), '\n'.join('- ' + w for w in words),
                         'Etiketler: ' + ', '.join(words)):
                with self.subTest(text=text):
                    self.assertEqual(redact(text, self.state), (text, 0))
                    self.assertIsNone(secret_field({'text': text}, self.state, ''))

    def test_ordinary_facts_are_not_refused_masked_or_blocked(self):
        from beyin_v3_jev import _safe
        store = types.SimpleNamespace(state_dir=self.state)
        save(self.vault, {'secret_filter': True})
        for n, facts in enumerate(ORDINARY_FACTS):
            with self.subTest(facts=facts):
                self.assertIsNone(secret_field({'text': 'Not.', 'metadata': {'facts': facts}},
                                               self.state, ''))
                _safe(store, {'facts': facts})
                result = self.engine.note_create(f'notes/liste-{n}.md', 'Not.\n',
                                                 metadata={'facts': facts})
                self.assertEqual(result['redacted'], 0)
                stored = (self.vault / result['source']).read_text(encoding='utf-8')
                self.assertNotIn('[REDACTED]', stored)

    def test_one_word_entries_of_maps_and_records_are_masked_as_before(self):
        save(self.vault, {'secret_filter': True})
        for n, facts in enumerate(ENTRY_FACTS):
            with self.subTest(facts=facts):
                self.assertIsNotNone(secret_field({'text': 'Not.', 'metadata': {'facts': facts}},
                                                  self.state, ''))
                result = self.engine.note_create(f'notes/girdi-{n}.md', 'Not.\n',
                                                 metadata={'facts': facts})
                self.assertGreaterEqual(result['redacted'], 1)

    def test_ordinary_tag_lists_are_masked_at_the_stated_rate(self):
        # A fixed corpus of tag lists, in a row, as a comma list and as a facts list: the
        # share taken for a phrase is the documented one (the plain run rule masked every one of them).
        for size, stated in STATED_SHARE.items():
            rng = random.Random(105 + size)
            lists = [rng.sample(TAG_VOCABULARY, size) for _ in range(300)]
            for layout, flagged in (
                    ('in a row', lambda tags: redact(' '.join(tags), self.state)[1] > 0),
                    ('a comma list', lambda tags: redact(', '.join(tags), self.state)[1] > 0),
                    ('facts', lambda tags: secret_field(
                        {'metadata': {'facts': {'tags': tags}}}, self.state, '') is not None)):
                with self.subTest(size=size, layout=layout):
                    share = sum(map(flagged, lists)) / len(lists)
                    self.assertLess(abs(share - stated), 0.08, share)

    def test_real_phrases_are_still_masked(self):
        cases = (
            ' '.join(PHRASE_12),
            ' '.join(PHRASE_24),
            ' '.join(ELECTRUM_12),
            '\n'.join(f'{n}. {w}' for n, w in enumerate(ELECTRUM_12, 1)),
            # List words right next to the phrase do not hide it.
            'main ' + ' '.join(PHRASE_12) + ' keep safe',
            'open high ' + ' '.join(ELECTRUM_12),
            ' '.join(PHRASE_24) + '. Never share this, keep it safe.',
            ' '.join(PHRASE_12) + '\nAlso write this copy',
            # Two phrases one after the other.
            ' '.join(PHRASE_12) + '\n\n' + ' '.join(ELECTRUM_12),
        )
        for text in cases:
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                for word in ('sausage', 'yellow', 'abandon', 'universe', 'identify'):
                    self.assertNotIn(word, filtered)
                self.assertEqual(secret_field({'text': text}, self.state, ''), 'text')

    def test_a_label_keeps_a_phrase_without_a_checksum(self):
        # A partial phrase or one from a wallet with another check still has its label.
        for text in ('Seed phrase: ' + ' '.join(TAGS),
                     'Kurtarma kelimeleri:\n' + '\n'.join(f'{n}. {w}' for n, w in enumerate(TAGS, 1)),
                     '> [!warning] Cüzdan kurtarma kelimeleri\n> ' + ' '.join(GROCERY),
                     'mnemonic: abstract absurd ' + ' '.join(PHRASE_12[:-1])):
            with self.subTest(text=text):
                filtered, count = redact(text, self.state)
                self.assertGreaterEqual(count, 1)
                self.assertNotIn('movie', filtered)
                self.assertNotIn('onion', filtered)
                self.assertNotIn('sausage', filtered)
        for facts in ({'seed': TAGS}, {'kurtarma_kelimeleri': {str(n): w for n, w in enumerate(TAGS, 1)}},
                      {'mnemonic': [{'no': n, 'kelime': w} for n, w in enumerate(GROCERY, 1)]}):
            with self.subTest(facts=facts):
                self.assertTrue(secret_field({'metadata': {'facts': facts}}, self.state, ''))

    def test_only_the_phrase_is_masked_inside_a_longer_value(self):
        save(self.vault, {'secret_filter': True})
        head = 'Mart ayinda kagida yazip kasaya koydugum kelimeler: '
        facts = {'not': [head + ' '.join(PHRASE_12[:6])] + PHRASE_12[6:9]
                 + [' '.join(PHRASE_12[9:]) + '. Kasanin anahtari annemde.'], 'tarih': '2026-12-11'}
        result = self.engine.note_create('notes/kasa.md', 'Yedek.\n', metadata={'facts': facts})
        self.assertEqual(result['redacted'], 1)
        stored = (self.vault / result['source']).read_text(encoding='utf-8')
        self.assertIn('Mart ayinda kagida yazip kasaya', stored)
        self.assertIn('Kasanin anahtari annemde.', stored)
        self.assertIn('2026-12-11', stored)
        for word in PHRASE_12:
            self.assertNotIn(word, stored)

    def test_a_phrase_split_over_two_top_level_fields_is_named(self):
        request = {'source': 'notes/x.md', 'text': 'Kurtarma: ' + ' '.join(PHRASE_12[:6]),
                   'metadata': {'title': ' '.join(PHRASE_12[6:])}}
        found = secret_field(request, self.state, '')
        self.assertTrue(found)
        self.assertNotIn('sausage', found)
        self.assertTrue(secret_field({f'kelime_{n}': w for n, w in enumerate(PHRASE_12, 1)},
                                     self.state, ''))

    def test_the_cli_outside_the_vault(self):
        from v3_package_helpers import inherited_env, isolated_env
        env = inherited_env(**isolated_env(self.root / 'home'), BEYIN_V3_SKIP='1',
                            BEYIN_V3_INTERNAL='1')
        outside = self.root / 'elsewhere'
        outside.mkdir()
        cli = [sys.executable, str(ROOT / 'scripts/beyin_v3.py'), '--vault', str(self.vault),
               '--state', str(self.state), '--json', 'note-create']

        def create(name, payload):
            done = subprocess.run(cli, cwd=outside, env=env, capture_output=True, timeout=300,
                                  input=json.dumps(dict(payload, source=f'notes/{name}.md')).encode())
            path = self.vault / 'notes' / f'{name}.md'
            return done, path.read_text(encoding='utf-8') if path.exists() else None

        done, stored = create('etiket', {'text': 'Etiketler.', 'metadata': {'facts': {'tags': TAGS}}})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('movie', stored)
        done, stored = create('bolunmus', {'text': 'Kurtarma: ' + ' '.join(PHRASE_12[:6]),
                                           'metadata': {'title': ' '.join(PHRASE_12[6:])}})
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(stored)


if __name__ == '__main__':
    unittest.main()
