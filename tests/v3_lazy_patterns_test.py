"""beyin_v3_patterns.later stands in for re.compile: nothing compiles at import, the first use does."""
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
import beyin_v3_patterns as patterns


class LaterTest(unittest.TestCase):
    def test_nothing_compiles_until_the_first_use(self):
        with patch.object(patterns.re, 'compile', wraps=re.compile) as compile_:
            pattern = patterns.later(r'(\d+)-(\d+)')
            self.assertEqual(compile_.call_count, 0)
            self.assertEqual(pattern.fullmatch('12-34').groups(), ('12', '34'))
            self.assertEqual(compile_.call_count, 1)
            # Later uses go straight to the compiled pattern's method.
            self.assertEqual(pattern.fullmatch('5-6').groups(), ('5', '6'))
            self.assertIsNone(pattern.fullmatch('x'))
            self.assertEqual(pattern.findall('1-2 3-4'), [('1', '2'), ('3', '4')])
            self.assertEqual(compile_.call_count, 2)  # once per method name, never per call

    def test_methods_and_attributes_match_re_compile(self):
        source, flags = r'(?P<word>ı+)', re.IGNORECASE
        pattern, compiled = patterns.later(source, flags), re.compile(source, flags)
        for text in ('aıııb', 'İI', ''):
            with self.subTest(text=text):
                self.assertEqual(bool(pattern.search(text)), bool(compiled.search(text)))
                self.assertEqual(pattern.sub('-', text), compiled.sub('-', text))
                self.assertEqual(pattern.split(text), compiled.split(text))
        self.assertEqual((pattern.pattern, pattern.flags, pattern.groupindex),
                         (compiled.pattern, compiled.flags, compiled.groupindex))

    def test_a_bad_pattern_fails_at_first_use_not_at_import(self):
        pattern = patterns.later('(')
        with self.assertRaises(re.error):
            pattern.search('x')

    def test_dunder_lookups_are_not_forwarded(self):
        # A compiled pattern has __copy__; copy, pickle and the like must not compile it through the proxy.
        self.assertTrue(hasattr(re.compile('a'), '__copy__'))
        pattern = patterns.later('a')
        with patch.object(patterns.re, 'compile', wraps=re.compile) as compile_:
            with self.assertRaises(AttributeError):
                pattern.__copy__
            self.assertFalse(hasattr(pattern, '__deepcopy__'))
            self.assertEqual(compile_.call_count, 0)
        self.assertEqual(list(vars(pattern)), ['_source'])


if __name__ == '__main__':
    unittest.main()
