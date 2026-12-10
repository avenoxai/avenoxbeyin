"""Frontmatter flow lists parse in linear time; deep nesting is an ordinary per-note error."""

import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / 'template/.claude/scripts/beyin_v3_sync.py'
UNSUPPORTED = 'unsupported YAML metadata; use JSON frontmatter'
TOO_DEEP = 'frontmatter nested too deeply (at most 64 levels)'


def load_module():
    spec = importlib.util.spec_from_file_location('beyin_v3_sync_flow_list_subject', MODULE)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    scripts = str(MODULE.parent)
    sys.path.insert(0, scripts)
    old = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = old
        sys.path.remove(scripts)
    return module


def note(value, body='Body.\n'):
    return '---\ntags: ' + value + '\n---\n' + body


class FlowListParseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_module()

    def test_large_flow_list_parses_in_linear_time(self):
        # About 1.4 MB of `a,a,a,...`: the tail-reslicing parser needed tens of seconds here.
        count = 700_000
        text = note('[' + ','.join(['a'] * count) + ']')
        started = time.perf_counter()
        metadata, body = self.module.parse(text)
        elapsed = time.perf_counter() - started
        self.assertEqual(len(metadata['tags']), count)
        self.assertEqual(set(metadata['tags']), {'a'})
        self.assertEqual(body, 'Body.\n')
        self.assertLess(elapsed, 8.0, f'flow list of {count} items took {elapsed:.1f} s')

    def test_large_spaced_flow_list_parses_in_linear_time(self):
        count = 300_000
        text = note('[ ' + ' ,  '.join(["'x'", '"y"', 'zz'] * (count // 3)) + ' ]')
        started = time.perf_counter()
        metadata, _ = self.module.parse(text)
        elapsed = time.perf_counter() - started
        self.assertEqual(metadata['tags'][:3], ['x', 'y', 'zz'])
        self.assertEqual(len(metadata['tags']), count)
        self.assertLess(elapsed, 8.0, f'flow list of {count} items took {elapsed:.1f} s')

    def test_ordinary_flow_lists_keep_their_values(self):
        cases = {
            '[a, b]': ['a', 'b'],
            '[a,b]': ['a', 'b'],
            '[ a , b ]': ['a', 'b'],
            '[a b, c]': ['a b', 'c'],
            '[research, test]': ['research', 'test'],
            '[GİZLİ, private/banka]': ['GİZLİ', 'private/banka'],
            '["#private"]': ['#private'],
            '["x, y", \'it\'\'s\']': ['x, y', "it's"],
            '[\'a\' ,  "b" ,c]': ['a', 'b', 'c'],
            '["a\\"b", c]': ['a"b', 'c'],
            '[a, b ]': ['a', 'b'],
            '[1, true, null]': [1, True, None],
            '[one, 2]': ['one', '2'],
            '[]': [],
            '[ ]': [],
            '[a, b]   ': ['a', 'b'],
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(self.module.parse(note(value))[0]['tags'], expected)

    def test_malformed_flow_lists_are_still_rejected(self):
        for value in ('[a, b,]', '[a,,b]', '[,a]', '[a, [b]]', '[a, {b}]', '["a" b, c]', "['a' b]",
                      '[a, b] # yorum', '[a, "b]', '[a, #b]', '[a, b', '[a, - b]', '[a, b: c]'):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.module.parse(note(value))

    def test_deeply_nested_flow_value_is_a_value_error(self):
        depth = 100_000
        hostile = (
            note('[' * depth + ']' * depth),
            note('[' * depth),
            '---\nmeta:\n  key: ' + '[' * depth + ']' * depth + '\n---\nBody.\n',
            '---\nmeta:\n  key: ' + '[' * depth + '\n---\nBody.\n',
        )
        for text in hostile:
            with self.subTest(head=text[:24]):
                with self.assertRaises(ValueError):
                    self.module.parse(text)

    def test_deeply_nested_json_frontmatter_is_a_value_error(self):
        depth = 100_000
        text = '---\n{"a": ' + '[' * depth + ']' * depth + '}\n---\nBody.\n'
        with self.assertRaises(ValueError):
            self.module.parse(text)

    def test_one_depth_rule_whatever_the_decoder_reaches(self):
        # The note is level 1: a flow or JSON value opens level 2, a nested mapping's value level 3.
        # One bracket past the deepest accepted value, and far past the decoder's own limit, the
        # reason is the same.
        forms = ((63, lambda depth: note('[' * depth + ']' * depth)),
                 (62, lambda depth: '---\nmeta:\n  key: ' + '[' * depth + ']' * depth + '\n---\nBody.\n'),
                 (63, lambda depth: '---\n{"a": ' + '[' * depth + ']' * depth + '}\n---\nBody.\n'))
        for deepest, form in forms:
            with self.subTest(head=form(1)[:16], depth=deepest):
                self.module.parse(form(deepest))
            for depth in (deepest + 1, 100, 100_000):
                with self.subTest(head=form(1)[:16], depth=depth):
                    with self.assertRaises(ValueError) as caught:
                        self.module.parse(form(depth))
                    self.assertEqual(str(caught.exception), TOO_DEEP)


class FlowListSyncTest(unittest.TestCase):
    def setUp(self):
        self.module = load_module()
        self.tmp = tempfile.TemporaryDirectory(prefix='beyin-sync-flow-list-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.vault = root / 'vault'
        (self.vault / 'notes').mkdir(parents=True)
        self.engine = self.module.SyncEngine(self.vault, root / 'state')
        self.addCleanup(lambda: getattr(self.engine.store, 'close', lambda: None)())

    def test_deeply_nested_note_is_one_source_warning(self):
        depth = 100_000
        (self.vault / 'notes/hostile.md').write_text(note('[' * depth + ']' * depth), encoding='utf-8')
        # A JSON header the decoder cannot finish gets the same reason in the scan.
        (self.vault / 'notes/hostile-json.md').write_text(
            '---\n{"a": ' + '[' * depth + ']' * depth + '}\n---\nBody.\n', encoding='utf-8')
        (self.vault / 'notes/plain.md').write_text(note('[zirkon, test]', 'Zirkon flow canary.\n'),
                                                   encoding='utf-8')
        result = self.engine.sync()
        # One unreadable source degrades the run; it does not abort it.
        self.assertEqual(result['status'], 'degraded', json.dumps(result, default=str)[:400])
        self.assertEqual(result['indexed'], 1)
        self.assertEqual(sorted(result['warnings'], key=lambda warning: warning['source']),
                         [{'source': 'notes/hostile-json.md', 'reason': TOO_DEEP},
                          {'source': 'notes/hostile.md', 'reason': TOO_DEEP}])
        records = self.engine.store.retrieve('Zirkon flow canary')['records']
        self.assertTrue(any(record.get('source') == 'notes/plain.md' for record in records))


if __name__ == '__main__':
    unittest.main()
