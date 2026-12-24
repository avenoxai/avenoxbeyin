"""Shortcuts taken for speed must give the answer of the longer way they replace."""
from pathlib import Path
import random
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))


class LabelLineTest(unittest.TestCase):
    def test_text_without_invisible_characters_gets_the_full_patterns_answer(self):
        import beyin_v3_companion as companion
        rng = random.Random(1)
        pieces = [*companion._HEADER_LINES, '[a]', '[[a]]', '[a] b', '<x>', '<x]', ' ', '\t', '\u00a0', '\u3000', '\n', '\r',
                  '\x0b', '\x85', '\u2028', 'Latest', 'receipt', '(', ']', '[', 'ş', 'İ', 'Project  rules [', "'", '\u200b', '\ufeff']
        full, light = companion._label_line(True), companion._label_line(False)
        changed = 0
        for _ in range(20000):
            text = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 9)))
            expected = full.sub(lambda match: match[1] + '(', text)
            self.assertEqual(companion.inert_labels(text), expected, ascii(text))
            if '\u200b' not in text and '\ufeff' not in text:
                self.assertEqual(light.sub(lambda match: match[1] + '(', text), expected, ascii(text))
                changed += expected != text
        self.assertGreater(changed, 1000)


if __name__ == '__main__':
    unittest.main()
