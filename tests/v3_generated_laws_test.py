"""Rules that must hold for any text, tried on thousands of generated ones. A failure names its seed."""
from pathlib import Path
import random
import sys
import tempfile
import unicodedata
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))

import beyin_v3 as core
import beyin_v3_notes as notes
import beyin_v3_passage as passage
import beyin_v3_secrets as secrets
import beyin_v3_sync as sync


class GeneratedLawsTest(unittest.TestCase):
    def examples(self, count):
        for self.seed in range(count):
            pick = random.Random(self.seed).choice
            yield pick, lambda: ''.join(pick('aöşıİüğZ19') for _ in range(6))

    def _formatMessage(self, msg, standardMsg):
        return super()._formatMessage(msg, standardMsg) + f' (seed {self.seed})'

    def setUp(self):
        self.seed = None

    def test_search_folds_a_word_the_same_however_it_is_written(self):
        for pick, word in self.examples(3000):
            root, plural, at = pick((('kitap', 'lar', 'da'), ('örnek', 'ler', 'de'), ('şehir', 'ler', 'de'), ('çocuk', 'lar', 'da')))
            text = word() + pick(('', '𝐀', '㎒', 'ℂ', '𝐏𝐋𝐀𝐍')) + root
            folded = core._fold(text)
            self.assertEqual(folded, core._fold(folded))
            self.assertEqual(folded, core._fold(unicodedata.normalize('NFD', text)))
            self.assertEqual(core._stem(core._fold(root + plural + pick(('', at)))), core._fold(root))

    def test_bold_letters_of_a_copied_post_are_found(self):
        self.assertEqual(core._tokens('🚀 𝐘𝐄𝐍İ 𝐊𝐀𝐌𝐏𝐀𝐍𝐘𝐀'), core._tokens('yeni kampanya'))
        self.assertIn('plan', passage._passage_tokens(passage._PROBE))  # so an older passage index is rebuilt

    def test_an_edit_changes_its_own_place_only(self):
        for pick, word in self.examples(3000):
            line = pick(('\n', '\r\n'))
            left, right = pick(('', '\ufeff')) + word() + line, word()
            old, new = '@' + word() + line + '!', word() + '\n' + word()
            text = left + old + right
            spans = notes._anchor_matches(text, old.replace('\r\n', '\n'), line == '\r\n')
            self.assertEqual(spans, [(len(left), len(left + old))])
            self.assertEqual(notes._replace_anchor(text, *spans[0], new, line == '\r\n'),
                             left + new.replace('\n', line) + right)

    def test_passages_leave_no_word_out(self):
        for pick, word in self.examples(1500):
            intro = '# ' + word() + pick(('\n', '\r\n'))
            text = intro + (word() + pick(('', ' ', '. ', '\n'))) * pick((1, 4, 20, 80))
            size, seen = pick((16, 31, 64)), set()
            for _, start, end in passage.split_blocks(text, size, 5):
                self.assertTrue(len(intro) <= start < end <= len(text) and end - start <= size + 5)
                seen.update(range(start, end))
            self.assertFalse([i for i in range(len(intro), len(text)) if i not in seen and not text[i].isspace()])

    def test_a_secret_is_masked_once_and_completely(self):
        with tempfile.TemporaryDirectory() as state:
            for pick, word in self.examples(400):
                value = 'Z9' + word() + 'Fx37'
                text = pick(('password', 'token', 'şifre', 'api_key')) + pick(('=', ': ', ' = ')) + value + pick(('', '.', '\nnot: a'))
                masked, count = secrets.redact(text, state)
                self.assertTrue(count and value not in masked)
                self.assertEqual(secrets.redact(masked, state), (masked, 0))

    def test_a_private_note_stays_private_after_its_title_changes(self):
        spell = {'i': ('i', 'I', 'İ', 'ı', 'I\u0307')}
        for pick, word in self.examples(2000):
            key, value = (''.join(pick(spell.get(c, (c, c.upper()))) for c in part) for part in pick((
                ('visibility', 'private'), ('private', 'yes'), ('gizli', 'evet'), ('özel', '1'), ('tags', '#gizli/ev'), ('etiket', 'özel'))))
            text = pick(('\n', '\r\n')).join(('---', f'{key}: "{value}"', '---', word()))
            metadata, body = sync.parse(text)
            self.assertEqual(core.effective_visibility(metadata), 'private')
            self.assertTrue(sync.header_hides(sync.rewrite_header(text, body, dict(metadata, title='a')) + body))


if __name__ == '__main__':
    unittest.main()
