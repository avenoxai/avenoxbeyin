import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'template/.claude/scripts'))
from beyin_v3_sync import parse

class NonFiniteFrontmatterTest(unittest.TestCase):
    def test_numbers_in_yaml_and_json_frontmatter(self):
        words = ('Infinity', '-Infinity', 'NaN', '1e999', 'Infinity # albüm adı')
        cases = [(f'title: {value}', {'title': value.split(' #')[0]}) for value in words]
        for header, expected in cases + [
                ('priority: 2 # yüksek\nscore: 1.5e3', {'priority': 2, 'score': 1500.0}),
                ('{"title": Infinity, "score": 1e999, "x": [-Infinity]}',
                 {'title': 'Infinity', 'score': '1e999', 'x': ['-Infinity']}),
                ('x: {"a": NaN, "b": 2}', {'x': {'a': 'NaN', 'b': 2}}),
                ('x: [{"a": 1e999}, 1.5]', {'x': [{'a': '1e999'}, 1.5]}),
                ('x: [NaN, 1]', {'x': ['NaN', 1]}),
                ('x:\n  a: Infinity\n  b: 1', {'x': {'a': 'Infinity', 'b': 1}})]:
            with self.subTest(header=header):
                metadata, _ = parse(f'---\n{header}\n---\nGövde.\n')
                self.assertEqual(metadata, expected)
                json.dumps(metadata, allow_nan=False)

if __name__ == '__main__':
    unittest.main()
