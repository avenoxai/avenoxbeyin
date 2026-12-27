"""Shortcuts taken for speed must give the answer of the longer way they replace."""
from pathlib import Path
import contextlib
import itertools
import random
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'template/.claude/scripts'))
import beyin_v3 as core


class LabelLineTest(unittest.TestCase):
    def test_text_without_invisible_characters_gets_the_full_patterns_answer(self):
        import beyin_v3_companion as companion
        rng = random.Random(1)
        pieces = [*companion._HEADER_LINES, '[a]', '[[a]]', '[a] b', '<x>', '<x]', ' ', '\t', '\u00a0', '\u3000', '\n', '\r',
                  '\x0b', '\x85', '\u2028', 'Latest', 'receipt', '(', ']', '[', 'ş', 'İ', 'Project  rules [', "'", '\u200b', '\ufeff']
        full = companion._label_line(True)
        for _ in range(3000):
            text = ''.join(rng.choice(pieces) for _ in range(rng.randrange(1, 9)))
            expected = full.sub(lambda match: match[1] + '(', text)
            self.assertEqual(companion.inert_labels(text), expected, ascii(text))

class HookArgumentsTest(unittest.TestCase):
    def test_the_short_way_agrees_with_argparse_or_steps_aside(self):
        import beyin_v3_hook as hook
        installed = ['--vault', '/k v', '--state', '/s', '--harness', 'claude']
        for extra in ([], ['--worker', '--maintenance'], ['--worker', '--warm-passages'],
                      ['--event', 'Stop', '--metadata-only'], ['--drain-queue']):
            argv = installed + extra
            with patch.object(sys, 'argv', ['hook', *argv]):
                self.assertEqual(vars(hook._plain_arguments(argv)), vars(hook._parsed_arguments()), argv)
        for extra in (['--help'], ['--work'], ['-x'], ['--event'], ['--drain_queue'],
                      ['--state', '--worker'], ['--harness', 'emacs']):
            self.assertIsNone(hook._plain_arguments(installed + extra))


class WaitWorkerTest(unittest.TestCase):
    def test_it_ends_with_the_worker_and_at_the_timeout(self):
        import beyin_v3_hook as hook
        for missing in (False, True):  # with a pidfd, and as on a system without one
            with self.subTest(missing), patch.object(hook.os, 'pidfd_open', side_effect=OSError, create=True) if missing else contextlib.nullcontext():
                done = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(3)'])
                self.assertEqual(hook._wait_worker(done, 30), 3)
                self.assertEqual((hook._wait_worker(done, 0), done.returncode), (3, 3))
                slow = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
                try:
                    started = time.monotonic()
                    with self.assertRaises(subprocess.TimeoutExpired):
                        hook._wait_worker(slow, 0.08)
                    self.assertGreaterEqual(time.monotonic() - started, 0.04)  # Windows clocks move in steps of 16 ms
                    self.assertIsNone(slow.returncode)
                finally:
                    slow.kill()
                    slow.wait()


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


class RememberedGateTest(unittest.TestCase):
    KEYS = ('visibility', 'Visibility', 'VISIBILITY ', 'private', 'Private', 'G\u0130ZL\u0130', 'gizli', 'tags', 'Tag', 'trust',
            'Trust', 'trusted', 'TRUSTED', 'untrusted', 'status', 'Durum', 'kind', 'title', 'tur', 'arac', 1, True, None)
    VALUES = ('private', 'Private ', 'internal', 'public', 'untrusted', 'Untrusted', True, False, 0, 1, None, '', 'hay\u0131r',
              'no', ['private'], ['#gizli/terapi'], 'a, private', ['untrusted'], [], {'x': 1}, 'yakala', 'web-clipper', 'x' * 200)

    @staticmethod
    def visibility(record):
        vis = record.get('visibility', 'internal')
        if vis not in core.VALID_VISIBILITIES or vis == 'private':
            return vis
        fold = core._folded_token.__wrapped__
        for key, value in record.items():
            folded = fold(key) if isinstance(key, str) else ''
            if key != 'visibility' and folded == 'visibility' and (not isinstance(value, str) or fold(value) != vis):
                return 'private'
            if folded in core.PRIVACY_ALIAS_KEYS and core._is_privacy_truthy(value):
                return 'private'
        return vis if core._privacy_tag_match(record) is None else 'private'

    def test_records(self):
        chance = random.Random(7)
        for _ in range(6000):
            record = {key: chance.choice(self.VALUES) for key in chance.sample(self.KEYS, chance.randint(0, 6))}
            if not isinstance(record.get('visibility'), (str, type(None))):
                del record['visibility']
            untrusted = (core._untrusted_canonical(record) or core._trust_variant(record.items()) is not None
                         or core._web_clipper_card(record))
            for _again in range(2):
                self.assertEqual(core.effective_visibility(record), self.visibility(record), record)
                self.assertEqual(core._untrusted(record), untrusted, record)

    def test_equal_keys_of_another_type(self):
        self.assertEqual(core.effective_visibility({1: 'private'}), 'internal')
        self.assertEqual(core.effective_visibility({True: 'private'}), 'internal')

    def test_sources(self):
        names = ('a.md', 'Kasa', 'kasa.md', '', '.', '..', '\u015eifreler', 'Yazar Kasa', 'M\u00dc\u015eTER\u0130LER', 'c:x', 'Kasa\\not.md', 'notlar')
        for parts in itertools.product(names, repeat=3):
            for source in ('/'.join(parts), '/' + '/'.join(parts), '//' + parts[0] + '/' + parts[1]):
                expected = any(core.sensitive_excluded(part) for part in Path(source.replace('\\', '/')).parts[:-1])
                self.assertEqual(core.sensitive_source(source), expected, source)
                self.assertEqual(core.sensitive_source(source), expected, source)
        self.assertFalse(core.sensitive_source(None))


class CertifiedSupersedesTest(unittest.TestCase):
    def test_the_certificate_gives_the_answer_of_decoding_every_note(self):
        import beyin_v3_learning as learning
        from beyin_v3_sync import SyncEngine
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        vault = root / 'vault'
        vault.mkdir()
        engine = SyncEngine(vault, root / 'state')
        self.addCleanup(engine.store.close)

        def check(count, independent):
            with engine.store._connect() as db:
                issues, flag = engine._supersedes_issues(db)
                self.assertEqual((len(issues), flag), (count, independent))
                with patch.object(learning, '_verified_map', return_value=None):
                    self.assertEqual((issues, flag), engine._supersedes_issues(db))

        (vault / 'a.md').write_text('---\nid: a\n---\nMetin a.', encoding='utf-8')
        for ref, count in (('', 0), ('a', 0), ('yok', 1), ('', 0)):
            extra = f'supersedes: [{ref}]\n' if ref else ''
            (vault / 'b.md').write_text(f'---\nid: b\n{extra}---\nMetin b.', encoding='utf-8')
            engine.sync()
            check(count, not ref)
        with engine.store._connect() as db:
            db.execute("INSERT INTO records VALUES ('d', ?)", ('{"id":"other","supersedes":["yok"]}',))
        check(1, False)


class LaterPatternTest(unittest.TestCase):
    def test_every_pattern_of_the_runtime_compiles(self):
        script = """
import importlib, pathlib, re, sys
import beyin_v3_patterns as patterns
made, first = [], patterns._Later.__init__
def record(self, pattern, flags):
    first(self, pattern, flags)
    made.append(self)
patterns._Later.__init__ = record
for path in sorted(pathlib.Path(sys.argv[1]).glob('beyin_v3*.py')):
    if '_pattern(' in path.read_text(encoding='utf-8'):
        importlib.import_module(path.stem)
for later in made:
    assert isinstance(later.pattern, (str, bytes)) and isinstance(later.flags, int)
print(len(made))
"""
        folder = ROOT / 'template/.claude/scripts'
        done = subprocess.run([sys.executable, '-W', 'error', '-B', '-c', script, str(folder)], cwd=folder, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertGreater(int(done.stdout), 100)

    def test_the_secret_patterns_compile_only_when_a_text_asks_for_them(self):
        code = ('import re, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_secrets as secrets\n'
                'print([name for name, value in vars(secrets).items() if isinstance(value, re.Pattern)\n'
                '       or type(value).__name__ == "_Later" and "pattern" in vars(value)])\n'
                'print(secrets.redact("//registry.npmjs.org/:_authToken=${NPM_TOKEN}", sys.argv[2])[0])')
        with tempfile.TemporaryDirectory(prefix='v3-secret-patterns-') as state:
            done = subprocess.run([sys.executable, '-c', code, str(ROOT / 'template/.claude/scripts'), state],
                                  capture_output=True, text=True)
        self.assertEqual((done.stdout.splitlines(), done.stderr),
                         (['[]', '//registry.npmjs.org/:_authToken=${NPM_TOKEN}'], ''))

    def test_a_module_alone_in_a_folder_still_loads(self):
        for name in ('beyin_v3_managed.py', 'beyin_v3.py', 'beyin_v3_skills.py'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                alone = Path(folder) / name
                alone.write_bytes((ROOT / 'template/.claude/scripts' / name).read_bytes())
                code = 'import runpy, sys; module = runpy.run_path(sys.argv[1])'
                if name == 'beyin_v3_skills.py':
                    code += '; module["sync_skills"]("vault", "state", mode="copy")'
                done = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(alone)],
                                      cwd=folder, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
