"""Secrets in a note's own fields and in receipts written before a rule existed. Public test phrases only."""
import json
from pathlib import Path
import sys
import tempfile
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


if __name__ == '__main__':
    unittest.main()
