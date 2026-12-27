"""Shortcuts taken for speed must give the answer of the longer way they replace."""
from pathlib import Path
import contextlib
import io
import itertools
import json
import os
import random
import re
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / 'template/.claude/scripts'
sys.path.insert(0, str(SCRIPTS))
import beyin_v3 as core
import beyin_v3_homepages as homepages
import beyin_v3_hook as hook
import beyin_v3_projections as projections
import beyin_v3_sync as sync


def python(*arguments, cwd=None):
    return subprocess.run([sys.executable, *map(str, arguments)], cwd=cwd, capture_output=True, text=True)


class VaultCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.vault, self.state = self.root / 'vault', self.root / 'state'
        self.vault.mkdir()


class LabelLineTest(unittest.TestCase):
    def test_text_without_invisible_characters_gets_the_full_patterns_answer(self):
        import beyin_v3_companion as companion
        rng = random.Random(1)
        pieces = [*companion._HEADER_LINES, '[a]', '[[a]]', '[a] b', '<x>', '<x]', ' ', '\t', '\u00a0', '\u3000',
                  '\n', '\r', '\x0b', '\x85', '\u2028', 'Latest', 'receipt', '(', ']', '[', 'ş', 'İ',
                  'Project  rules [', "'", '\u200b', '\ufeff']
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
        rng = random.Random(2)
        words = ['--vault', '/k v', '--state', '/s', '--harness', 'claude', 'codex', 'emacs', '--event', 'Stop',
                 '--worker', '--maintenance', '--warm-passages', '--warm_passages', '--metadata-only',
                 '--drain-queue', '--vault=/k', '--work', '--help', '-x', '', '--', '-5']
        installed = ['--vault', '/k', '--state', '/s', '--harness', 'claude']
        cases = [installed, installed + ['--worker', '--maintenance'],
                 installed + ['--event', 'Stop', '--metadata-only']]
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
        for missing in (False, True):  # with a pidfd, and as on a system without one
            absent = patch.object(hook.os, 'pidfd_open', side_effect=OSError, create=True)
            with self.subTest(missing), absent if missing else contextlib.nullcontext():
                done = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(3)'])
                self.assertEqual(hook._wait_worker(done, 30), 3)
                self.assertEqual((hook._wait_worker(done, 0), done.returncode), (3, 3))
                slow = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
                try:
                    started = time.monotonic()
                    with self.assertRaises(subprocess.TimeoutExpired):
                        hook._wait_worker(slow, 0.2)
                    # Windows clocks move in steps of 16 ms.
                    self.assertGreaterEqual(time.monotonic() - started, 0.15)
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
        done = python('-B', '-c', code, SCRIPTS)
        self.assertEqual(done.returncode, 0, done.stderr)


class RememberedGateTest(unittest.TestCase):
    """The privacy and trust gates remember folders, keys and markers; every answer stays the one of
    the plain rule, also the second time and for spellings that pathlib rewrites."""

    KEYS = ('visibility', 'Visibility', 'VISIBILITY ', 'private', 'Private', 'G\u0130ZL\u0130', 'gizli', 'tags', 'Tag',
            'trust', 'Trust', 'trusted', 'TRUSTED', 'untrusted', 'status', 'Durum', 'kind', 'title', 'tur', 'arac',
            1, True, None)
    VALUES = ('private', 'Private ', 'internal', 'public', 'untrusted', 'Untrusted', True, False, 0, 1, None, '',
              'hay\u0131r', 'no', ['private'], ['#gizli/terapi'], 'a, private', ['untrusted'], [], {'x': 1}, 'yakala',
              'web-clipper', 'x' * 200)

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
        names = ('a.md', 'Kasa', 'kasa.md', '', '.', '..', '\u015eifreler', 'Yazar Kasa', 'M\u00dc\u015eTER\u0130LER',
                 'c:x', 'Kasa\\not.md', 'notlar')
        for parts in itertools.product(names, repeat=3):
            for source in ('/'.join(parts), '/' + '/'.join(parts), '//' + parts[0] + '/' + parts[1]):
                expected = any(core.sensitive_excluded(part) for part in Path(source.replace('\\', '/')).parts[:-1])
                self.assertEqual(core.sensitive_source(source), expected, source)
                self.assertEqual(core.sensitive_source(source), expected, source)
        self.assertFalse(core.sensitive_source(None))


class CertifiedSupersedesTest(VaultCase):
    def test_the_certificate_gives_the_answer_of_decoding_every_note(self):
        import beyin_v3_learning as learning
        engine = sync.SyncEngine(self.vault, self.state)

        def note(name, extra=''):
            (self.vault / (name + '.md')).write_text(f'---\nid: {name}\n{extra}---\nMetin {name}.\n', encoding='utf-8')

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
        done = python('-W', 'error', '-B', '-c', script, SCRIPTS, cwd=SCRIPTS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertGreater(int(done.stdout), 100)

    def test_the_secret_patterns_compile_only_when_a_text_asks_for_them(self):
        code = ('import re, sys; sys.path.insert(0, sys.argv[1]); import beyin_v3_secrets as secrets\n'
                'print([name for name, value in vars(secrets).items() if isinstance(value, re.Pattern)\n'
                '       or type(value).__name__ == "_Later" and "pattern" in vars(value)])\n'
                'print(secrets.redact("//registry.npmjs.org/:_authToken=${NPM_TOKEN}", sys.argv[2])[0])')
        with tempfile.TemporaryDirectory(prefix='v3-secret-patterns-') as state:
            done = python('-c', code, SCRIPTS, state)
        self.assertEqual((done.stdout.splitlines(), done.stderr),
                         (['[]', '//registry.npmjs.org/:_authToken=${NPM_TOKEN}'], ''))

    def test_a_module_alone_in_a_folder_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            alone = Path(folder) / 'beyin_v3_managed.py'
            alone.write_bytes((SCRIPTS / 'beyin_v3_managed.py').read_bytes())
            done = python('-I', '-B', '-c', 'import runpy, sys; runpy.run_path(sys.argv[1])', alone, cwd=folder)
        self.assertEqual(done.returncode, 0, done.stderr)


class UnchangedSkillsTest(VaultCase):
    def test_a_sync_without_a_change_writes_nothing_and_reports_the_same(self):
        import beyin_v3_skills as skills
        source = self.vault / '.claude/skills/deneme/SKILL.md'
        source.parent.mkdir(parents=True)
        (self.vault / '.agents/skills').mkdir(parents=True)
        self.state.mkdir()
        source.write_text('---\nname: deneme\n---\nBir\n', encoding='utf-8')
        skills.sync_skills(self.vault, self.state)
        # Past the window in which a tree's signature is not trusted yet.
        later = time.time_ns() + skills._RACY_NS + 10**9
        with patch.object(skills.time, 'time_ns', lambda: later):
            first = skills.sync_skills(self.vault, self.state)
            before = (self.state / 'skills.sqlite3').read_bytes()
            self.assertEqual(skills.sync_skills(self.vault, self.state), first)
        self.assertIn('deneme', first['synced'])
        self.assertEqual((self.state / 'skills.sqlite3').read_bytes(), before)
        source.write_text('---\nname: deneme\n---\n\u0130ki\n', encoding='utf-8')
        skills.sync_skills(self.vault, self.state)
        self.assertNotEqual((self.state / 'skills.sqlite3').read_bytes(), before)
        self.assertEqual((self.vault / '.agents/skills/deneme/SKILL.md').read_bytes(), source.read_bytes())


class FoldTest(unittest.TestCase):
    def test_fold_gives_the_answer_of_full_normalization(self):
        texts = [chr(cp) for cp in range(0x10000) if not 0xD800 <= cp <= 0xDFFF]
        texts += ['', None, ''.join(map(chr, range(128))), 'PLAN-2026\tI' * 100, 'İğne ı 🧭 列車 Café ᄒ ᅡ ᆫ' * 100,
                  '\uff21 \u212a Straße İ é â ‐', ''.join(map(chr, range(768, 880))) * 100,
                  'İstanbul IĞDIR ılık ŞİŞLİ Öğrenci Üzüm', 'Sunucu yeniden başlatma — K-42',
                  'café naïve résumé ÂÎÛâîû']
        for text in texts:
            plain = unicodedata.normalize('NFKD', str(text)).casefold()
            expected = ''.join(c for c in plain if not unicodedata.combining(c)).replace('ı', 'i').replace('ə', 'e')
            self.assertEqual(core._fold(text), expected, ascii(text))


class UnchangedGapsFileTest(VaultCase):
    """A warm sync writes no receipt-gaps.json, and still repairs one that is wrong."""

    def setUp(self):
        super().setUp()
        (self.vault / 'note.md').write_text('---\ntitle: A\nvisibility: internal\n---\nBody\n', encoding='utf-8')
        self.engine = sync.SyncEngine(self.vault, self.state)
        self.engine.sync()
        self.gaps = self.state / 'receipt-gaps.json'

    def test_refreshing_an_unchanged_file_does_not_rewrite_it(self):
        seen = []
        for _ in range(2):
            with self.engine.store._connect() as db:
                projections.refresh_gaps(self.engine, db)
            info = self.gaps.stat()
            seen.append((info.st_ino, info.st_mtime_ns))
        self.assertEqual(seen[0], seen[1])

    def test_the_gaps_file_and_its_counts_come_from_one_reading(self):
        now = time.time()
        with self.engine.store._connect() as db:
            projections._checkpoint_schema(db, state=self.engine.state)
            for name, edit, prompt in (('edited', now - 5, now - 9), ('read-only', 0, now - 9), ('no-prompt', 0, 0)):
                db.execute("INSERT INTO receipt_checkpoints"
                           "(harness,session,at,turn_at,project,project_id,edit_at,prompt_at) "
                           "VALUES('claude',?,?,?,'P','p1',?,?)", (name, now, prompt, edit, prompt))
            with patch.object(projections, '_latest_receipts', wraps=projections._latest_receipts) as scan:
                projections.refresh_gaps(self.engine, db)
            self.assertEqual(scan.call_count, 1)
        found = json.loads(self.gaps.read_text(encoding='utf-8'))
        self.assertEqual({item['session']: item.get('no_observed_edit', False) for item in found['checkpoints']},
                         {'edited': False, 'read-only': True})
        self.assertEqual((found['potential_missing_receipts'], found['no_observed_edit']), (2, 1))
        self.assertEqual(found['checkpoints'][0], {
            'harness': 'claude', 'session': 'edited', 'checkpoint_at': now, 'turn_at': now - 9,
            'scope': 'turn', 'project': 'P', 'project_id': 'p1'})

    def test_a_warm_sync_writes_no_gaps_file_but_repairs_a_changed_or_damaged_one(self):
        intact = self.gaps.read_bytes()
        with patch.object(sync, 'atomic', wraps=sync.atomic) as atomic:
            self.engine.sync()
            self.assertNotIn(self.gaps.name, [Path(call.args[0]).name for call in atomic.call_args_list])
            for content in (b'{}', b'\xff\xfe{'):
                atomic.reset_mock()
                self.gaps.write_bytes(content)
                self.engine.sync()
                self.assertIn(self.gaps.name, [Path(call.args[0]).name for call in atomic.call_args_list])
                self.assertEqual(self.gaps.read_bytes(), intact)
        self.assertEqual(json.loads(intact)['checkpoints'], [])

    @unittest.skipIf(os.name == 'nt', 'POSIX file modes')
    def test_an_unchanged_gaps_file_others_can_read_is_made_private_again(self):
        self.gaps.chmod(0o644)
        self.engine.sync()
        self.assertEqual(stat.S_IMODE(self.gaps.stat().st_mode), 0o600)

    def test_a_link_with_the_same_content_is_replaced_by_a_file(self):
        elsewhere = self.root / 'elsewhere.json'
        self.gaps.replace(elsewhere)
        try:
            self.gaps.symlink_to(elsewhere)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        if os.name != 'nt' and os.chmod in os.supports_follow_symlinks:
            os.chmod(self.gaps, 0o600, follow_symlinks=False)  # macOS: the link itself can carry the private mode
        self.engine.sync()
        self.assertFalse(self.gaps.is_symlink())
        self.assertEqual(self.gaps.read_bytes(), elsewhere.read_bytes())

    def test_a_vault_without_a_homepage_has_nothing_to_reconcile(self):
        self.assertEqual(homepages.reconcile(self.engine), {'updated': 0, 'conflicts': [], 'warnings': []})


if __name__ == '__main__':
    unittest.main()
