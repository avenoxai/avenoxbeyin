"""A YAML word that Python's JSON reader takes for a non-finite number stays text."""

import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_sync import parse


class NonFiniteFrontmatterTest(unittest.TestCase):
    def test_nan_and_infinity_words_stay_text_and_serialize_as_strict_json(self):
        # json.loads accepts NaN, Infinity and 1e999 (inf); YAML reads the words as text,
        # and json.dumps would write them back as bare NaN/Infinity, which is not JSON.
        for value in ('Infinity', '-Infinity', 'NaN', '1e999', 'Infinity # albüm adı'):
            with self.subTest(value=value):
                metadata, _ = parse(f'---\ntitle: {value}\n---\nGövde.\n')
                self.assertEqual(metadata['title'], value.split(' #')[0])
                json.loads(json.dumps(metadata, allow_nan=False))

    def test_non_finite_words_stay_text_inside_values_and_json_frontmatter(self):
        # A task update rewrites YAML frontmatter as JSON, so an older version may have stored a bare
        # Infinity there; a nested value must not take the whole note out of the index either.
        for header, expected in (
                ('{"title": Infinity, "score": 1e999, "x": [-Infinity]}',
                 {'title': 'Infinity', 'score': '1e999', 'x': ['-Infinity']}),
                ('x: {"a": NaN, "b": 2}', {'x': {'a': 'NaN', 'b': 2}}),
                ('x: [{"a": 1e999}, 1.5]', {'x': [{'a': '1e999'}, 1.5]}),
                ('x: [NaN, 1]', {'x': ['NaN', 1]}),
                ('x:\n  a: Infinity\n  b: 1', {'x': {'a': 'Infinity', 'b': 1}})):
            with self.subTest(header=header):
                metadata, _ = parse(f'---\n{header}\n---\nGövde.\n')
                self.assertEqual(metadata, expected)
                json.dumps(metadata, allow_nan=False)

    def test_finite_numbers_keep_their_type(self):
        metadata, _ = parse('---\npriority: 2 # yüksek\nscore: 1.5e3\n---\nGövde.\n')
        self.assertEqual((metadata['priority'], metadata['score']), (2, 1500.0))


if __name__ == '__main__':
    unittest.main()
