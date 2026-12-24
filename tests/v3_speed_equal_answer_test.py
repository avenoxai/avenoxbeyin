"""Shortcuts taken for speed must give the answer of the longer way they replace."""
from pathlib import Path
import contextlib
import io
import random
import subprocess
import sys
import unittest
from unittest.mock import patch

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


class HookArgumentsTest(unittest.TestCase):
    def test_the_short_way_agrees_with_argparse_or_steps_aside(self):
        import beyin_v3_hook as hook
        rng = random.Random(2)
        words = ['--vault', '/k v', '--state', '/s', '--harness', 'claude', 'codex', 'emacs', '--event', 'Stop', '--worker', '--maintenance',
                 '--warm-passages', '--warm_passages', '--metadata-only', '--drain-queue', '--vault=/k', '--work', '--help', '-x', '', '--', '-5']
        installed = ['--vault', '/k', '--state', '/s', '--harness', 'claude']
        cases = [installed, installed + ['--worker', '--maintenance'], installed + ['--event', 'Stop', '--metadata-only']]
        cases += [installed + rng.choices(words, k=rng.randrange(4)) for _ in range(1500)]
        cases += [rng.choices(words, k=rng.randrange(9)) for _ in range(1500)]
        short = 0
        for argv in cases:
            plain = hook._plain_arguments(argv)
            if plain is None:
                continue
            short += 1
            with patch.object(sys, 'argv', ['hook', *argv]), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(vars(plain), vars(hook._parsed_arguments()), argv)
        self.assertTrue(all(hook._plain_arguments(argv) for argv in cases[:3]))
        self.assertGreater(short, 200)


class ImportsTest(unittest.TestCase):
    def test_a_session_start_does_not_load_the_http_client_until_it_asks(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import beyin_v3, beyin_v3_releases as releases\n'
                'assert not {"http.client", "ssl", "difflib", "urllib.request"} & set(sys.modules)\n'
                'try: releases.safe_url("http://example.org")\n'
                'except releases.ReleaseError: pass\n'
                'else: raise SystemExit("accepted")\n'
                'assert issubclass(releases.OfficialRedirect, releases.urllib.request.HTTPRedirectHandler)')
        done = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'template/.claude/scripts')], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == '__main__':
    unittest.main()
