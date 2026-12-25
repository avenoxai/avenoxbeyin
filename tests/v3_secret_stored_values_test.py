"""Secrets in a note's own fields and in receipts written before a rule existed. Public test phrases only."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / 'template/.claude/scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from beyin_v3_sync import SyncEngine  # noqa: E402

# Published BIP39 test vectors; each holds an eight-letter word, which alone looks like a password.
PHRASES = ('letter advice cage absurd amount doctor acoustic avoid letter advice cage above'.split(),
           'legal winner thank year wave sausage worth useful legal winner thank yellow'.split(),
           'letter advice cage absurd amount doctor acoustic avoid letter advice cage absurd amount doctor'
           ' acoustic avoid letter always'.split())


class StoredValueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='v3-stored-secret-')
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault, self.state = root / 'vault', root / 'state'
        (self.vault / 'notes').mkdir(parents=True)
        (self.vault / 'notes/n.md').write_text('Not.\n', encoding='utf-8')
        self.engine = SyncEngine(self.vault, self.state)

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

    def test_a_receipt_accepted_with_a_token_like_link_still_syncs(self):
        # 3.33.0 did not read `_csrfToken=` as a secret. The receipt cannot be edited, so it must not
        # keep every sync degraded, or be missing from the index of the next device.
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


if __name__ == '__main__':
    unittest.main()
