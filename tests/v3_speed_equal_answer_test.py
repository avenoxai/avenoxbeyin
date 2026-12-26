"""Shortcuts taken for speed must give the answer of the longer way they replace."""
from pathlib import Path
import contextlib
import io
import itertools
import random
import re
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
                        hook._wait_worker(slow, 0.2)
                    self.assertGreaterEqual(time.monotonic() - started, 0.15)  # Windows clocks move in steps of 16 ms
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
    """The privacy and trust gates remember folders, keys and markers; every answer stays the one of
    the plain rule, also the second time and for spellings that pathlib rewrites."""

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
        import beyin_v3_sync as sync
        with tempfile.TemporaryDirectory() as folder:
            vault, state = Path(folder).resolve() / 'vault', Path(folder).resolve() / 'state'
            vault.mkdir()
            note = lambda name, extra='': (vault / (name + '.md')).write_text(f'---\nid: {name}\n{extra}---\nMetin {name}.\n', encoding='utf-8')
            engine = sync.SyncEngine(vault, state)

            def answers():
                with engine.store._connect() as db:
                    certified = learning._verified_map(db)
                    short = engine._supersedes_issues(db)
                    with patch.object(learning, '_verified_map', lambda db: None):
                        self.assertEqual(short, engine._supersedes_issues(db))
                return certified, short

            for name in 'abc':
                note(name)
            engine.sync()
            self.assertEqual(answers(), ('independent', ([], True)))
            note('b', 'supersedes: [a]\n')
            engine.sync()
            self.assertEqual(answers()[1], ([], False))
            note('b', 'supersedes: [yok]\n')
            engine.sync()
            self.assertEqual(len(answers()[1][0]), 1)
            note('b')
            engine.sync()
            self.assertEqual(answers(), ('independent', ([], True)))
            with engine.store._connect() as db:  # another writer, without a sync
                db.execute("INSERT INTO records VALUES ('d', ?)", ('{"id":"other","supersedes":["yok"]}',))
            certified, (issues, independent) = answers()
            self.assertEqual((certified, len(issues), independent), (None, 1, False))


class LaterPatternTest(unittest.TestCase):
    """Patterns that compile on first use behave as the compiled ones and are all valid."""

    def test_a_later_pattern_is_the_compiled_one(self):
        import beyin_v3_patterns as patterns
        pattern, plain = patterns.later(r'(?P<ad>\w+)-(\d+)', re.ASCII), re.compile(r'(?P<ad>\w+)-(\d+)', re.ASCII)
        for text in ('a-1 b-22', '\u015f-1', ''):
            for _again in range(2):
                self.assertEqual(pattern.findall(text), plain.findall(text))
                self.assertEqual(pattern.sub(r'\2', text), plain.sub(r'\2', text))
                self.assertEqual([m.span() for m in pattern.finditer(text)], [m.span() for m in plain.finditer(text)])
                self.assertEqual(bool(pattern.fullmatch(text, 0, 3)), bool(plain.fullmatch(text, 0, 3)))
        self.assertEqual((pattern.pattern, pattern.flags, pattern.groups, dict(pattern.groupindex)),
                         (plain.pattern, plain.flags, plain.groups, dict(plain.groupindex)))
        with self.assertRaises(AttributeError):
            pattern.no_such_method

    def test_every_pattern_of_the_runtime_compiles(self):
        # A mistake in one would otherwise show only when a hook first needs it.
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
        with tempfile.TemporaryDirectory() as folder:
            alone = Path(folder) / 'beyin_v3_managed.py'
            alone.write_bytes((ROOT / 'template/.claude/scripts/beyin_v3_managed.py').read_bytes())
            done = subprocess.run([sys.executable, '-I', '-B', '-c', 'import runpy, sys; runpy.run_path(sys.argv[1])', str(alone)],
                                  cwd=folder, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class UnchangedSkillsTest(unittest.TestCase):
    def test_a_sync_without_a_change_writes_nothing_and_reports_the_same(self):
        import beyin_v3_skills as skills
        with tempfile.TemporaryDirectory() as folder:
            vault, state = Path(folder).resolve() / 'vault', Path(folder).resolve() / 'state'
            source = vault / '.claude/skills/deneme/SKILL.md'
            source.parent.mkdir(parents=True)
            (vault / '.agents/skills').mkdir(parents=True)
            state.mkdir()
            source.write_text('---\nname: deneme\n---\nBir\n', encoding='utf-8')
            skills.sync_skills(vault, state)
            time.sleep(2.1)  # past the window in which a tree's signature is not trusted yet
            first = skills.sync_skills(vault, state)
            before = (state / 'skills.sqlite3').read_bytes()
            self.assertEqual(skills.sync_skills(vault, state), first)
            self.assertIn('deneme', first['synced'])
            self.assertEqual((state / 'skills.sqlite3').read_bytes(), before)
            source.write_text('---\nname: deneme\n---\n\u0130ki\n', encoding='utf-8')
            skills.sync_skills(vault, state)
            self.assertNotEqual((state / 'skills.sqlite3').read_bytes(), before)
            self.assertEqual((vault / '.agents/skills/deneme/SKILL.md').read_bytes(), source.read_bytes())


if __name__ == '__main__':
    unittest.main()
