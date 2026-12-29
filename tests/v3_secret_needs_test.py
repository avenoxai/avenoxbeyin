"""A rule is skipped only where it cannot match: every word it is skipped without stands in all its matches."""
from itertools import product
from pathlib import Path
import re
from re import _constants as op, _parser
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3_secrets as secrets


def spellings(kind, value):
    """What one item can match, casefolded, when that is only a few fixed spellings. Otherwise None."""
    if kind is op.LITERAL:
        return [chr(value).casefold()]
    if kind is op.IN and len(value) < 9 and all(what is op.LITERAL for what, _ in value):
        return [chr(letter).casefold() for _, letter in value]
    if kind is op.BRANCH and len(value[1]) < 9:
        parts = [[spellings(*item) for item in part] for part in value[1]]
        if all(choice and len(part) < 9 for part in parts for choice in part):
            return [''.join(letters) for part in parts for letters in product(*part)]
    return None


def holds_word(items, words):
    """Whether whatever `items` match holds one of `words`. False when that cannot be shown."""
    runs = {''}  # the letters that may stand right before this item
    for kind, value in items:
        choices = spellings(kind, value)
        if choices is not None:
            runs = {(run + choice)[-40:] for run in runs for choice in choices}
            runs = {run for run in runs if not any(word in run for word in words)}
            if not runs:
                return True
            continue
        inside = (value[-1] if kind is op.SUBPATTERN else value if kind is op.ATOMIC_GROUP else value[1] if kind is op.ASSERT
                  else value[2] if kind in (op.MAX_REPEAT, op.MIN_REPEAT) and value[0] else None)
        if (inside is not None and holds_word(inside, words)
                or kind is op.BRANCH and all(holds_word(part, words) for part in value[1])):
            return True
        if kind not in (op.ASSERT, op.ASSERT_NOT, op.AT):  # those take no letter of the text
            runs = {''}
    return False


class SecretNeedsTest(unittest.TestCase):
    def test_every_match_of_a_skipped_rule_holds_its_word(self):
        rules = {rule for rule in (*secrets.BUILTIN_PATTERNS, *secrets._PROVIDER_TOKEN_PATTERNS) if rule in secrets._NEEDS}
        self.assertGreater(len(rules), 80)
        for rule, words in secrets._NEEDS.items():
            with self.subTest(rule.pattern[:70], words=words):
                checked = secrets._APP_PASSWORD_LABEL if rule is secrets._APP_PASSWORD else rule
                self.assertTrue(holds_word(_parser.parse(checked.pattern, checked.flags & ~re.UNICODE), words))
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


if __name__ == '__main__':
    unittest.main()
